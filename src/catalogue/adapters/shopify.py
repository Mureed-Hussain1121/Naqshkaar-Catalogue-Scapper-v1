"""What every Shopify store has in common. A store's own adapter adds only its own page layout.

  * collection (category) pages list products as links to /products/<handle>, with ?page=N
  * OpenGraph/product meta tags carry the price, stock and main picture of the FIRST variant
  * themes put the whole product on its page as JSON (<script type="application/json"> with a
    "product" that has "variants"): every colour and size with its own price (in paisa), stock and
    picture, and every picture with its full resolution. That JSON is read from the product page
    itself, so a product costs one request however many variants it has.

Nothing here cleans data: values are returned as found; catalogue.cleaning does the rest.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from catalogue.adapters.base import StoreConfig
from catalogue.cleaning.text import clean_text, clean_title
from catalogue.cleaning.variants import size_words
from catalogue.core.extractors import StructuredProduct, extract_structured_product
from catalogue.core.fetcher import (
    Fetcher,
    FetchError,
    RobotsDisallowed,
    RobotsUnavailable,
    StoreBlocked,
)
from catalogue.core.logging import event, get_logger
from catalogue.schema import RawProduct

log = get_logger("shopify")

_PRODUCT_PATH = re.compile(r"/products/([^/?#\s]+)")
_PRICE_TEXT = re.compile(r"current price\s*(?:rs\.?|pkr)?\s*([\d,\.]+)", re.I)
_ORIGINAL_PRICE_TEXT = re.compile(r"original price\s*(?:rs\.?|pkr)?\s*([\d,\.]+)", re.I)
_IMAGE_EXT = re.compile(r"\.(?:jpe?g|png|webp|avif)$", re.I)
_DROP_QUERY = {"width", "height", "crop"}
_NO_BRAND = {"", "furniture", "home"}  # what Habitt writes where a brand belongs
_NO_VARIANT = "default title"  # what Shopify calls the only variant of a product without options


class ShopifyAdapter:
    store_slug = ""
    main_selector = "main"

    def __init__(self, config: StoreConfig):
        self.config = config
        self._category_hints: dict[str, list[str]] = {}
        self.discovery_warnings: list[str] = []
        self.take: dict[str, int] = {}  # category (any case) -> product pages at most; empty: all

    # ---------------------------------------------------------------- a store's own page layout

    def about_section(self, main_text: str) -> str | None:
        """The part of the page text that describes the product, if the theme marks one."""
        return None

    def description_from(self, section: str | None) -> str | None:
        return clean_text(section) if section else None

    def spec_table(self, section: str | None) -> dict[str, str]:
        return {}

    # ------------------------------------------------------------------ discovery

    def canonical_product_url(self, href: str) -> str | None:
        """'/collections/x/products/some-handle?variant=1' -> 'https://habitt.com/products/some-handle'"""
        match = _PRODUCT_PATH.search(urlsplit(href).path)
        if not match:
            return None
        handle = match.group(1)
        if handle.endswith((".js", ".json", ".oembed")):
            return None
        return f"{self.config.base_url}/products/{handle}"

    def product_links(self, html: str) -> list[str]:
        """Canonical product URLs found on a collection page, in page order, without duplicates."""
        found: list[str] = []
        for node in HTMLParser(html).css("a[href]"):
            url = self.canonical_product_url(node.attributes.get("href") or "")
            if url and url not in found:
                found.append(url)
        return found

    def discover_product_urls(self, fetcher: Fetcher, *, limit: int | None = None) -> Iterator[str]:
        self.discovery_warnings = []
        yielded: set[str] = set()
        left = {name.casefold(): n for name, n in self.take.items()}
        for collection in self.config.collections:
            if not collection.enabled:
                continue
            category = collection.category.strip().casefold()
            if left and left.get(category, 0) <= 0:
                continue  # not asked for, or enough of this category already
            hint = [part.strip() for part in collection.category.split(">") if part.strip()]
            seen_here: set[str] = set()
            for page in range(1, self.config.max_pages + 1):
                sep = "&" if "?" in collection.url else "?"
                url = collection.url if page == 1 else f"{collection.url}{sep}page={page}"
                try:
                    html = fetcher.get(url).text
                except (RobotsDisallowed, RobotsUnavailable, StoreBlocked):
                    raise  # never scrape without a readable, permissive robots.txt
                except FetchError as exc:
                    if exc.status_code is None:
                        raise  # no HTTP answer at all: the network is down, so stop instead of retrying 17 times
                    # Carry on with the other collections, but remember that this one is incomplete:
                    # the products behind it were never seen and must not be treated as gone.
                    self.discovery_warnings.append(
                        f"{collection.category}: {url} failed ({exc}); its products were not seen"
                    )
                    event(log, "collection page failed, moving on", url=url, problem=str(exc))
                    break
                new = [u for u in self.product_links(html) if u not in seen_here]
                if not new:
                    break  # an empty (or repeated) page means the collection is finished
                seen_here.update(new)
                event(log, "collection page", url=url, products=len(new))
                for product_url in new:
                    if product_url in yielded:
                        continue  # already found in an earlier collection: first category wins
                    if left:
                        if left[category] <= 0:
                            break
                        left[category] -= 1
                    yielded.add(product_url)
                    self._category_hints[product_url] = hint
                    yield product_url
                    if limit is not None and len(yielded) >= limit:
                        return
                if left and left[category] <= 0:
                    break  # enough of this category: do not ask for its next page

    # ------------------------------------------------------------------ extraction

    def extract(self, url: str, fetcher: Fetcher) -> RawProduct:
        canonical = self.canonical_product_url(url) or url
        html = fetcher.get(canonical).text
        return self.parse_product_page(html, canonical)

    def extract_all(self, url: str, fetcher: Fetcher) -> list[RawProduct]:
        canonical = self.canonical_product_url(url) or url
        return self.parse_variants(fetcher.get(canonical).text, canonical)

    def parse_product_page(self, html: str, url: str) -> RawProduct:
        """Build a RawProduct from the HTML of one product page (no network)."""
        structured = extract_structured_product(html, url) or StructuredProduct()
        tree = HTMLParser(html)
        main = tree.css_first(self.main_selector) or tree.body or tree.root
        main_html = main.html if main is not None else html
        main_text = clean_text(main_html) or ""

        section = self.about_section(main_text)
        description = self.description_from(section) or structured.description
        spec_table = self.spec_table(section)

        handle_match = _PRODUCT_PATH.search(urlsplit(url).path)
        handle = handle_match.group(1) if handle_match else None
        price_raw = structured.price_raw
        original_raw = structured.original_price_raw
        if price_raw is None:  # fallback: the visible price text ("Current price Rs.52,260")
            m = _PRICE_TEXT.search(main_text)
            price_raw = m.group(1) if m else None
        if original_raw is None:
            m = _ORIGINAL_PRICE_TEXT.search(main_text)
            original_raw = m.group(1) if m else None

        return RawProduct(
            store_slug=self.store_slug,
            source_url=url,
            source_product_id=handle,
            title=self._title(tree, main, structured),
            price_raw=price_raw,
            original_price_raw=original_raw,
            currency_raw=structured.currency_raw,
            description=description,
            brand=self._brand(structured.brand),
            category_path=self._category_hints.get(url) or structured.category_path,
            image_urls=self._images(main, structured, url),
            spec_table=spec_table,
            availability_raw=structured.availability_raw,
            extra={
                "sku": structured.sku,
                "handle": handle,
                "structured_sources": structured.sources,
                "about_section_found": section is not None,
            },
        )

    def parse_variants(self, html: str, url: str) -> list[RawProduct]:
        """One record per colour and size. A page without variants gives exactly parse_product_page."""
        base = self.parse_product_page(html, url)
        product = self.product_json(html)
        return [base] if product is None else self.records(base, product, url)

    def _brand(self, vendor: str | None) -> str | None:
        name = clean_title(vendor)
        return self.config.default_brand if (name or "").casefold() in _NO_BRAND else name

    def api_base(self, node: dict[str, Any], url: str) -> RawProduct:
        """What parse_product_page gives, from the Storefront API's product (adapters/storefront.py)."""
        section = clean_text(node.get("descriptionHtml"))
        title = clean_title(node.get("title"))
        first = next(iter(node["variants"]["nodes"]), {})
        stock = {True: "in stock", False: "out of stock"}.get(first.get("availableForSale"))
        return RawProduct(
            store_slug=self.store_slug,
            source_url=url,
            source_product_id=node["handle"],
            title=title,
            price_raw=(first.get("price") or {}).get("amount"),
            original_price_raw=(first.get("compareAtPrice") or {}).get("amount"),
            currency_raw=(first.get("price") or {}).get("currencyCode"),
            description=self.description_from(section),
            brand=self._brand(node.get("vendor")),
            category_path=self._category_hints.get(url) or [],
            spec_table=self.spec_table(section),
            availability_raw=stock,
            extra={
                "sku": first.get("sku"),
                "handle": node["handle"],
                "read_from": "storefront_api",
                "about_section_found": section is not None,
            },
        )

    def records(self, base: RawProduct, product: dict[str, Any], url: str) -> list[RawProduct]:
        """One record per colour and size, from the product as the store's own JSON describes it."""
        pictures = self._pictures(product, url)
        if pictures:
            base.image_urls = [p["url"] for p in pictures]
            base.image_sizes = {p["url"]: p["size"] for p in pictures if p["size"]}
        base.line_id = f"{self.store_slug}:{product['id']}"
        variants = [v for v in product["variants"] if isinstance(v, dict) and v.get("id")]
        if len(variants) < 2:
            if variants and str(variants[0].get("title") or "").casefold() != _NO_VARIANT:
                self._name_variant(base, product, variants[0])
            if variants:
                base.extra["only_variant"] = str(variants[0]["id"])
            return [base]

        claimed = {u for v in variants for u in self._own_pictures(v, pictures, url)}
        shared = [p["url"] for p in pictures if p["url"] not in claimed]
        handle = base.source_product_id
        sizes = {size_words(str(v.get("title") or "")) for v in variants}
        records = []
        for n, variant in enumerate(variants):
            raw = base.model_copy(deep=True)
            raw.source_product_id = f"{handle}~{variant['id']}"
            raw.source_url = f"{url}?variant={variant['id']}"
            self._name_variant(raw, product, variant)
            raw.price_raw = self._money(variant.get("price"))
            raw.original_price_raw = self._money(variant.get("compare_at_price"))
            raw.availability_raw = {True: "in stock", False: "out of stock"}.get(
                variant.get("available")
            )
            # Its own pictures first, then those no variant claims. Another variant's pictures are
            # left out: a red sofa never gets the cream sofa's photo.
            own = self._own_pictures(variant, pictures, url)
            # none of its own and none unclaimed: the page's, and a person looks
            raw.image_urls = own or shared or base.image_urls
            raw.picture_unsure = not own
            raw.image_sizes = {u: s for u, s in base.image_sizes.items() if u in raw.image_urls}
            raw.extra = {
                **raw.extra,
                "sku": variant.get("sku") or raw.extra.get("sku"),
                "variant_id": str(variant["id"]),
                "first_variant": n == 0,
                "unassigned_images": shared if own else [],
            }
            if len(sizes) > 1:
                raw.extra["sizes_differ"] = True
            records.append(raw)
        return records

    def product_json(self, html: str) -> dict[str, Any] | None:
        """The product as the theme's own script tag carries it, or None."""
        for node in HTMLParser(html).css('script[type="application/json"]'):
            text = node.text() or ""
            if '"variants"' not in text:
                continue
            try:
                data = json.loads(text)
            except ValueError:
                continue
            product = data.get("product", data) if isinstance(data, dict) else None
            if (
                isinstance(product, dict)
                and product.get("id")
                and isinstance(product.get("variants"), list)
            ):
                return product
        return None

    # ---------------------------------------------------------------- helpers

    def _name_variant(self, raw: RawProduct, product: dict[str, Any], variant: dict) -> None:
        names = [
            str(o.get("name") if isinstance(o, dict) else o) for o in product.get("options") or []
        ]
        values = [str(v) for v in variant.get("options") or [] if v]
        raw.variant_label = clean_title(variant.get("title")) or " / ".join(values) or None
        raw.variant_options = dict(zip(names, values, strict=False))

    @staticmethod
    def _money(paisa: object) -> str | None:
        """Shopify's JSON counts in hundredths: 3399900 is Rs. 33,999.00."""
        if not isinstance(paisa, int) or isinstance(paisa, bool):
            return None
        return f"{Decimal(paisa) / 100:.2f}"

    def _pictures(self, product: dict[str, Any], page_url: str) -> list[dict[str, Any]]:
        """Every picture of the product in page order, at full resolution, with its size."""
        found: list[dict[str, Any]] = []
        for media in product.get("media") or []:
            if not isinstance(media, dict) or media.get("media_type") != "image":
                continue
            url = self._picture_url(media.get("src"), page_url)
            if url is None or any(p["url"] == url for p in found):
                continue
            width, height = media.get("width"), media.get("height")
            size = (width, height) if isinstance(width, int) and isinstance(height, int) else None
            found.append({"url": url, "size": size})
        return found

    def _own_pictures(
        self, variant: dict[str, Any], pictures: list[dict[str, Any]], page_url: str
    ) -> list[str]:
        image = variant.get("featured_image")
        url = self._picture_url(image.get("src"), page_url) if isinstance(image, dict) else None
        return [url] if url and (not pictures or any(p["url"] == url for p in pictures)) else []

    @staticmethod
    def _picture_url(src: object, page_url: str) -> str | None:
        if not isinstance(src, str) or not src.strip():
            return None
        parts = urlsplit(urljoin(page_url, src.strip()))
        if not _IMAGE_EXT.search(parts.path):
            return None
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k not in _DROP_QUERY])
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))

    def _title(self, tree: HTMLParser, main, structured: StructuredProduct) -> str | None:
        heading = (main.css_first("h1") if main is not None else None) or tree.css_first("h1")
        title = clean_title(heading.text(separator=" ", strip=True)) if heading else None
        title = title or clean_title(structured.name)
        suffix = self.config.title_suffix
        if title and suffix and title.endswith(suffix):
            title = title[: -len(suffix)].rstrip()
        return title

    def _images(self, main, structured: StructuredProduct, page_url: str) -> list[str]:
        """Main image first (og:image), then the gallery. Sizes are stripped so one picture is one URL."""
        candidates = list(structured.image_urls)
        if main is not None:
            for img in main.css("img"):
                src = img.attributes.get("src") or img.attributes.get("data-src") or ""
                if "/cdn/shop/" in src and "preview_images" not in src:
                    candidates.append(src)
        images: list[str] = []
        seen: set[str] = set()
        for raw in candidates:
            absolute = urljoin(page_url, raw.strip())
            parts = urlsplit(absolute)
            if not _IMAGE_EXT.search(parts.path):
                continue
            key = f"{parts.netloc}{parts.path}"
            if key in seen:
                continue
            seen.add(key)
            query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k not in _DROP_QUERY])
            images.append(urlunsplit((parts.scheme, parts.netloc, parts.path, query, "")))
        return images
