"""A Shopify store read through its own Storefront API instead of page by page.

https://shopify.dev/docs/api/storefront: the public GraphQL API every Shopify store offers. Products and
collections need no token. One request brings up to a hundred products with every colour and size, price,
stock, picture (with its full size) and the description the size stands in.

The answer is turned into the same shape as the product JSON on a page, so everything after it (variants,
pictures, names, cleaning, ids) is the page reader's own code, and a product read either way is the same row.

Verified on 2026-12-20 (docs/recon_storefront.md): a query may cost 1,000 points; the API gives a variant
WITHOUT a picture of its own the product's first picture; `tags` and stock counts need a token (not used).
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import urlsplit

from catalogue.adapters.base import StoreConfig
from catalogue.adapters.shopify import ShopifyAdapter
from catalogue.core.fetcher import Fetcher, FetchError
from catalogue.core.logging import event, get_logger
from catalogue.schema import RawProduct

log = get_logger("storefront")

PICTURES = 20  # per product in a list
VARIANTS = 30  # a product with more is asked for alone
MOST_VARIANTS = 250
BY_HANDLE = 25  # products asked for by name in one request
SMALLEST_PAGE = 5

PRODUCT = """
fragment P on Product {
  id handle title vendor productType descriptionHtml updatedAt
  images(first: $pictures) { nodes { url width height } }
  variants(first: $variants) {
    pageInfo { hasNextPage }
    nodes { id title sku availableForSale price { amount currencyCode } compareAtPrice { amount }
            selectedOptions { name value } image { url } }
  }
}
"""
LIST = (
    "query($handle: String!, $first: Int!, $after: String, $pictures: Int!, $variants: Int!) {"
    " collection(handle: $handle) { products(first: $first, after: $after) {"
    " pageInfo { hasNextPage endCursor } nodes { ...P } } } }" + PRODUCT
)


class Progress(Protocol):
    """Where the last unfinished run stopped (db/progress.py). Kept after every request."""

    def load(self) -> dict[str, Any]: ...

    def save(self, state: dict[str, Any]) -> None: ...

    def clear(self) -> None: ...


class StorefrontAdapter:
    """Reads what `pages` (the store's page adapter) would, through the API."""

    follows_pages = True  # an answer is complete for its product: a colour it lacks is gone

    def __init__(self, pages: ShopifyAdapter, progress: Progress | None = None):
        assert pages.config.api is not None
        self.pages, self.progress = pages, progress
        self.store_slug, self.api = pages.store_slug, pages.config.api
        self.discovery_warnings: list[str] = []
        self.gone = 0  # counted by run_scrape
        self.seen_before: set[str] = set()  # product pages an earlier, unfinished run has read
        self.products_before = 0
        # url -> the API's product; None when it is no longer sold
        self._ready: dict[str, dict[str, Any] | None] = {}

    @property
    def config(self) -> StoreConfig:
        return self.pages.config

    @property
    def take(self) -> dict[str, int]:
        return self.pages.take

    @take.setter
    def take(self, value: dict[str, int]) -> None:
        self.pages.take = value

    @property
    def delay_seconds(self) -> float:
        return self.api.delay_seconds

    # ------------------------------------------------------------------ asking

    def _ask(self, fetcher: Fetcher, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.config.base_url}/api/{self.api.version}/graphql.json"
        answer = fetcher.post_json(
            url,
            {"query": query, "variables": variables},
            refused=lambda a: "THROTTLED" in _codes(a),
        )
        if not isinstance(answer, dict):
            raise FetchError(f"{url} answered with something that is not GraphQL", url)
        codes = _codes(answer)
        if "MAX_COMPLEXITY_EXCEEDED" in codes:
            raise TooMuch(f"{url}: the query asks for too much at once", url)
        if answer.get("errors") or not isinstance(answer.get("data"), dict):
            first = str((answer.get("errors") or ["no data"])[0])[:300]
            raise FetchError(f"{url} refused the query: {first}", url)
        cost = ((answer.get("extensions") or {}).get("cost") or {}).get("requestedQueryCost")
        event(log, "storefront answer", cost=cost)
        return answer["data"]

    def _url(self, node: dict[str, Any]) -> str:
        return f"{self.config.base_url}/products/{node['handle']}"

    # ------------------------------------------------------------------ discovery

    def discover_product_urls(self, fetcher: Fetcher, *, limit: int | None = None) -> Iterator[str]:
        """Every product of the configured collections. The products come with the list, so the
        runner's next step asks for nothing. After each request's products are saved, the place is
        written down; a run that was cut short goes on from there."""
        # a limited run is a sample: it neither continues a sweep nor leaves one behind
        progress = self.progress if limit is None and not self.take else None
        state = progress.load() if progress else {}
        # what the run before could not read is still not read: this one must not think that it has seen everything
        self.discovery_warnings = list(state.get("warnings") or [])
        done: list[str] = list(state.get("done") or [])
        seen: set[str] = set(state.get("seen") or [])
        self.seen_before, self.products_before = set(seen), int(state.get("products") or 0)
        products = self.products_before
        left = {name.casefold(): n for name, n in self.take.items()}
        given = 0
        size = self.api.page_size
        for collection in self.config.collections:
            handle = urlsplit(collection.url).path.rstrip("/").rsplit("/", 1)[-1]
            category = collection.category.strip().casefold()
            if not collection.enabled or handle in done or (left and left.get(category, 0) <= 0):
                continue
            hint = [part.strip() for part in collection.category.split(">") if part.strip()]
            cursor = state.get("cursor") if state.get("collection") == handle else None
            while True:
                try:
                    data = self._ask(
                        fetcher,
                        LIST,
                        {"handle": handle, "first": size, "after": cursor}
                        | {"pictures": PICTURES, "variants": VARIANTS},
                    )
                except TooMuch:
                    if size // 2 < SMALLEST_PAGE:
                        raise
                    size //= 2  # the limit counts what is asked for, not what comes back
                    continue
                if data.get("collection") is None:
                    self.discovery_warnings.append(
                        f"{collection.category}: the store has no collection '{handle}'; nothing was read"
                    )
                    break
                page = data["collection"]["products"]
                for node in page["nodes"]:
                    url = self._url(node)
                    if url in seen:
                        continue  # in an earlier collection too: the first category wins
                    if left:
                        if left[category] <= 0:
                            break
                        left[category] -= 1
                    seen.add(url)
                    products += max(1, len(node["variants"]["nodes"]))
                    self.pages._category_hints[url] = hint
                    self._ready[url] = node
                    yield url
                    self._ready.pop(url, None)
                    given += 1
                    if limit is not None and given >= limit:
                        return
                # here everything of this answer has been saved
                cursor = page["pageInfo"]["endCursor"] if page["pageInfo"]["hasNextPage"] else None
                if cursor is None or (left and left[category] <= 0):
                    break
                if progress:
                    progress.save(
                        _place(done, handle, cursor, seen, products, self.discovery_warnings)
                    )
            done.append(handle)
            if progress:
                progress.save(_place(done, None, None, seen, products, self.discovery_warnings))
        if progress:
            progress.clear()

    def prefetch(self, urls: list[str], fetcher: Fetcher) -> None:
        """Ask for these products by name, many at once (`--known`, `--pages`)."""
        for start in range(0, len(urls), BY_HANDLE):
            chunk = urls[start : start + BY_HANDLE]
            names = {f"p{n}": url.rsplit("/", 1)[-1] for n, url in enumerate(chunk)}
            heads = "".join(f", ${k}: String!" for k in names)
            fields = " ".join(f"{k}: product(handle: ${k}) {{ ...P }}" for k in names)
            query = f"query($pictures: Int!, $variants: Int!{heads}) {{ {fields} }}" + PRODUCT
            data = self._ask(fetcher, query, {"pictures": PICTURES, "variants": VARIANTS, **names})
            for key, url in zip(names, chunk, strict=True):
                self._ready[url] = data.get(key)

    # ------------------------------------------------------------------ one product

    def extract(self, url: str, fetcher: Fetcher) -> RawProduct:
        return self.extract_all(url, fetcher)[0]

    def extract_all(self, url: str, fetcher: Fetcher) -> list[RawProduct]:
        if url not in self._ready:
            self.prefetch([url], fetcher)
        node = self._ready[url]
        if node is None:
            raise FetchError(f"the store no longer sells {url}", url, 404)
        if node["variants"]["pageInfo"]["hasNextPage"]:
            query = "query($handle: String!, $pictures: Int!, $variants: Int!) { p: product(handle: $handle) { ...P } }"
            node = self._ask(
                fetcher,
                query + PRODUCT,
                {"handle": node["handle"], "pictures": PICTURES, "variants": MOST_VARIANTS},
            )["p"]
            if node is None:
                raise FetchError(f"the store no longer sells {url}", url, 404)
        return self.pages.records(self.pages.api_base(node, url), as_page_json(node), url)


class TooMuch(FetchError):
    """The query costs more than the API allows in one request."""


def _place(
    done: list[str],
    collection: str | None,
    cursor: str | None,
    seen: set[str],
    products: int,
    warnings: list[str],
) -> dict[str, Any]:
    return {
        "done": done,
        "collection": collection,
        "cursor": cursor,
        "seen": sorted(seen),
        "products": products,
        "warnings": list(warnings),
    }


def _codes(answer: Any) -> set[str]:
    errors = answer.get("errors") if isinstance(answer, dict) else None
    if not isinstance(errors, list):
        return set()
    return {str((e.get("extensions") or {}).get("code")) for e in errors if isinstance(e, dict)}


def _number(gid: str) -> int:
    return int(gid.rsplit("/", 1)[-1].split("?", 1)[0])


def _paisa(money: dict[str, Any] | None) -> int | None:
    return int(Decimal(money["amount"]) * 100) if money else None


def as_page_json(node: dict[str, Any]) -> dict[str, Any]:
    """The API's product in the shape of the product JSON themes put on a page."""
    variants = node["variants"]["nodes"]
    pictures = node["images"]["nodes"]
    first = pictures[0]["url"] if pictures else None
    shown = [(v.get("image") or {}).get("url") for v in variants]
    out = []
    for variant, picture in zip(variants, shown, strict=True):
        if picture == first and shown.count(first) > 1:
            picture = None  # what the API gives to every variant that has no picture of its own
        out.append(
            {
                "id": _number(variant["id"]),
                "title": variant["title"],
                "sku": variant.get("sku"),
                "available": variant["availableForSale"],
                "price": _paisa(variant["price"]),
                "compare_at_price": _paisa(variant.get("compareAtPrice")),
                "featured_image": {"src": picture} if picture else None,
                "options": [o["value"] for o in variant["selectedOptions"]],
            }
        )
    return {
        "id": _number(node["id"]),
        "options": [o["name"] for o in variants[0]["selectedOptions"]] if variants else [],
        "variants": out,
        "media": [
            {"media_type": "image", "src": p["url"], "width": p["width"], "height": p["height"]}
            for p in pictures
        ],
    }
