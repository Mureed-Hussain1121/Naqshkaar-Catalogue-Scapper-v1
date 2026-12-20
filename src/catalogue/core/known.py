"""Visit only the products we already have: today's price, stock, size and pictures (`scrape --known`).

The weekly run. It reads no category page, so it costs one request per product page whatever the
store's size, and it finds no new products (a normal scrape does that). A page the store has taken
down (404 or 410) switches its products off; nothing is deleted.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import Engine, select

from catalogue.adapters.base import BaseAdapter
from catalogue.core.fetcher import Fetcher
from catalogue.db.models import Product, Store
from catalogue.db.models import RawProduct as RawProductRow
from catalogue.db.session import session_scope
from catalogue.schema import RawProduct

AT_ONCE = 25


class KnownProducts:
    """A store adapter whose discovery is our own database. It only reads: `run_scrape` switches off
    what a page no longer has, so a dry run changes nothing."""

    follows_pages = True

    def __init__(self, adapter: BaseAdapter, engine: Engine):
        self._adapter, self._engine = adapter, engine
        self.store_slug, self.config = adapter.store_slug, adapter.config
        self.discovery_warnings: list[str] = []
        self.delay_seconds = getattr(adapter, "delay_seconds", None)
        self.gone = 0  # counted by run_scrape

    def pages(self) -> dict[str, list[str]]:
        """Product page -> the category it was filed under when it was first read."""
        with session_scope(self._engine) as session:
            urls = session.scalars(
                select(Product.source_url)
                .join(Store, Store.id == Product.store_id)
                .where(Store.slug == self.store_slug, Product.is_active.is_(True))
                .order_by(Product.last_scraped_at.asc().nulls_first(), Product.id)
            ).all()
            paths = {
                url.split("?", 1)[0]: payload.get("category_path") or []
                for url, payload in session.execute(
                    select(RawProductRow.source_url, RawProductRow.payload)
                    .join(Store, Store.id == RawProductRow.store_id)
                    .where(Store.slug == self.store_slug)
                    .order_by(RawProductRow.fetched_at, RawProductRow.id)
                )
            }
        pages = dict.fromkeys(url.split("?", 1)[0] for url in urls)
        return {page: paths.get(page, []) for page in pages}

    def discover_product_urls(self, fetcher: Fetcher, *, limit: int | None = None) -> Iterator[str]:
        self._paths = self.pages()
        urls = list(self._paths)[:limit]
        prefetch = getattr(self._adapter, "prefetch", None)
        if prefetch is None:
            yield from urls
            return
        for start in range(0, len(urls), AT_ONCE):  # an API gives many products in one answer
            prefetch(urls[start : start + AT_ONCE], fetcher)
            yield from urls[start : start + AT_ONCE]

    def extract(self, url: str, fetcher: Fetcher) -> RawProduct:
        return self.extract_all(url, fetcher)[0]

    def extract_all(self, url: str, fetcher: Fetcher) -> list[RawProduct]:
        raws = self._adapter.extract_all(url, fetcher)
        for raw in raws:  # no category page was read: keep the category it was found in
            raw.category_path = self._paths.get(url) or raw.category_path
        return raws


class MissingSizes(KnownProducts):
    """The fallback: read the page of each product whose size the API's text does not have.

    Pages are what stores limit, so this is a run of its own, slow, and only for these products. What
    the page says is kept: a later API run does not put the category's typical size back over it."""

    def pages(self) -> dict[str, list[str]]:
        everything = super().pages()
        with session_scope(self._engine) as session:
            rows = session.execute(
                select(Product.source_url, Product.dimension_source, Product.attributes)
                .join(Store, Store.id == Product.store_id)
                .where(Store.slug == self.store_slug, Product.is_active.is_(True))
            ).all()
        missing = {
            url.split("?", 1)[0]
            for url, source, attributes in rows
            if source in (None, "category_default")
            and (attributes.get("extra") or {}).get("page_read") is None
        }
        return {page: path for page, path in everything.items() if page in missing}

    def extract_all(self, url: str, fetcher: Fetcher) -> list[RawProduct]:
        raws = super().extract_all(url, fetcher)
        for raw in raws:
            raw.extra["page_read"] = True
        return raws


class ListedPages(KnownProducts):
    """Exactly the product pages in a list, in its order: for products someone asks for by name."""

    def __init__(self, adapter: BaseAdapter, engine: Engine, pages: dict[str, list[str]]):
        super().__init__(adapter, engine)
        self._listed = pages

    def pages(self) -> dict[str, list[str]]:
        return self._listed


def read_page_list(text: str, base_url: str, categories: set[str]) -> dict[str, list[str]]:
    """Lines of '<product page> <category>', the category as in the store's config. '#' starts a comment.

    A page of another site, a page that is no product page or an unknown category is refused: this list must
    never lead the scraper somewhere its rules were not checked for."""
    names = {c.casefold(): c for c in categories}
    out: dict[str, list[str]] = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        url, _, category = line.partition(" ")
        page = url.split("?", 1)[0].rstrip("/")
        if not page.startswith(f"{base_url.rstrip('/')}/products/"):
            raise ValueError(f"line {number}: {url} is not a product page of {base_url}")
        if category.strip().casefold() not in names:
            raise ValueError(
                f"line {number}: '{category.strip()}' is not one of: {', '.join(sorted(categories))}"
            )
        out[page] = [names[category.strip().casefold()]]
    if not out:
        raise ValueError("the list has no pages")
    return out
