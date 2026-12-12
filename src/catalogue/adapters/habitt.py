"""Habitt adapter (https://habitt.com, a Shopify store).

What was verified on the live site (see docs/recon_habitt.md):
  * collection (category) pages list products as links like
    /collections/<collection>/products/<handle>; the canonical product URL is /products/<handle>
  * product page <head> carries OpenGraph/product meta: product:price:amount, product:price:currency,
    og:price:standard_amount (price before discount), product:availability,
    product:retailer_item_id (SKU), og:image, og:title ("Name - Habitt")
  * the page body has an "About the Product" block: a description followed by a "Product Details"
    list of "Key: value" lines, including dimensions such as
    "2 Seater Dimensions: 48 L × 30 W × 36 H Inches"
  * gallery images are served from /cdn/shop/... with a width parameter

Nothing here cleans data: values are returned as found; catalogue.cleaning does the rest.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from catalogue.adapters.base import StoreConfig
from catalogue.cleaning.text import clean_text, clean_title
from catalogue.core.extractors import StructuredProduct, extract_structured_product
from catalogue.core.fetcher import Fetcher, FetchError, RobotsDisallowed, RobotsUnavailable
from catalogue.core.logging import event, get_logger
from catalogue.schema import RawProduct

log = get_logger("habitt")

_PRODUCT_PATH = re.compile(r"/products/([^/?#\s]+)")
_ABOUT_START = re.compile(r"^\s*about the product\s*$", re.I | re.M)
_ABOUT_END = re.compile(
    r"^\s*(?:delivery information|delivery\s*(?:&|and)\s*shipping|returns,?\s*exchanges.*|disclaimer)\s*$",
    re.I | re.M,
)
_KEY_VALUE = re.compile(r"^\s*[-•*·]?\s*(?P<key>[^:\n]{2,60}?)\s*:\s*(?P<value>\S.*)$")
_PRICE_TEXT = re.compile(r"current price\s*(?:rs\.?|pkr)?\s*([\d,\.]+)", re.I)
_ORIGINAL_PRICE_TEXT = re.compile(r"original price\s*(?:rs\.?|pkr)?\s*([\d,\.]+)", re.I)
_IMAGE_EXT = re.compile(r"\.(?:jpe?g|png|webp|avif)$", re.I)
_DROP_QUERY = {"width", "height", "crop"}


class HabittAdapter:
    store_slug = "habitt"

    def __init__(self, config: StoreConfig):
        self.config = config
        self._category_hints: dict[str, list[str]] = {}
        self.discovery_warnings: list[str] = []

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
        for collection in self.config.collections:
            if not collection.enabled:
                continue
            hint = [part.strip() for part in collection.category.split(">") if part.strip()]
            seen_here: set[str] = set()
            for page in range(1, self.config.max_pages + 1):
                sep = "&" if "?" in collection.url else "?"
                url = collection.url if page == 1 else f"{collection.url}{sep}page={page}"
                try:
                    html = fetcher.get(url).text
                except (RobotsDisallowed, RobotsUnavailable):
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
                    yielded.add(product_url)
                    self._category_hints[product_url] = hint
                    yield product_url
                    if limit is not None and len(yielded) >= limit:
                        return

    # ------------------------------------------------------------------ extraction

    def extract(self, url: str, fetcher: Fetcher) -> RawProduct:
        canonical = self.canonical_product_url(url) or url
        html = fetcher.get(canonical).text
        return self.parse_product_page(html, canonical)

    def parse_product_page(self, html: str, url: str) -> RawProduct:
        """Build a RawProduct from the HTML of one product page (no network)."""
        structured = extract_structured_product(html, url) or StructuredProduct()
        tree = HTMLParser(html)
        main = tree.css_first("#site-main") or tree.body or tree.root
        main_html = main.html if main is not None else html
        main_text = clean_text(main_html) or ""

        section = self._about_section(main_text)
        description = self._description_from(section) or structured.description
        spec_table = self._spec_table(section)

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
            brand=structured.brand or self.config.default_brand,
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

    # ---------------------------------------------------------------- helpers

    def _title(self, tree: HTMLParser, main, structured: StructuredProduct) -> str | None:
        heading = (main.css_first("h1") if main is not None else None) or tree.css_first("h1")
        title = clean_title(heading.text(separator=" ", strip=True)) if heading else None
        title = title or clean_title(structured.name)
        suffix = self.config.title_suffix
        if title and suffix and title.endswith(suffix):
            title = title[: -len(suffix)].rstrip()
        return title

    @staticmethod
    def _about_section(main_text: str) -> str | None:
        """Text between the 'About the Product' heading and the delivery/returns blocks."""
        start = _ABOUT_START.search(main_text)
        if not start:
            return None
        rest = main_text[start.end() :]
        end = _ABOUT_END.search(rest)
        section = rest[: end.start()] if end else rest
        return section.strip() or None

    @staticmethod
    def _description_from(section: str | None) -> str | None:
        if not section:
            return None
        lines = section.split("\n")
        if lines and lines[0].strip().lower() == "description":
            lines = lines[1:]  # drop the 'Description' label
        return clean_text("\n".join(lines))

    @staticmethod
    def _spec_table(section: str | None) -> dict[str, str]:
        """'Key: value' lines of the Product Details list ('2 Seater Dimensions: 48 L x ...')."""
        spec: dict[str, str] = {}
        for line in (section or "").split("\n"):
            m = _KEY_VALUE.match(line)
            if not m:
                continue
            key, value = m.group("key").strip(), m.group("value").strip()
            if key.lower() in {"note", "disclaimer", "description"} or key in spec:
                continue
            spec[key] = value
        return spec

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
