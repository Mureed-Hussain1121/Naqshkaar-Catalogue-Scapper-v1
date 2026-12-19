"""Visit only the products we already have: today's price, stock, size and pictures (`scrape --known`).

The weekly run. It reads no category page, so it costs one request per product page whatever the
store's size, and it finds no new products (a normal scrape does that). A page the store has taken
down (404 or 410) switches its products off; nothing is deleted.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import Engine, select, update

from catalogue.adapters.base import BaseAdapter
from catalogue.core.fetcher import Fetcher, FetchError
from catalogue.db.models import Product, Store
from catalogue.db.models import RawProduct as RawProductRow
from catalogue.db.session import session_scope
from catalogue.schema import RawProduct

GONE = (404, 410)


class KnownProducts:
    """A store adapter whose discovery is our own database."""

    def __init__(self, adapter: BaseAdapter, engine: Engine):
        self._adapter, self._engine = adapter, engine
        self.store_slug, self.config = adapter.store_slug, adapter.config
        self.discovery_warnings: list[str] = []
        self.gone = 0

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
        yield from list(self._paths)[:limit]

    def extract(self, url: str, fetcher: Fetcher) -> RawProduct:
        return self.extract_all(url, fetcher)[0]

    def extract_all(self, url: str, fetcher: Fetcher) -> list[RawProduct]:
        try:
            raws = self._adapter.extract_all(url, fetcher)
        except FetchError as exc:
            if exc.status_code in GONE:
                self._switch_off(url)
            raise
        for raw in raws:  # no category page was read: keep the category it was found in
            raw.category_path = self._paths.get(url) or raw.category_path
        return raws

    def _switch_off(self, page: str) -> None:
        with session_scope(self._engine) as session:
            store_id = session.scalar(select(Store.id).where(Store.slug == self.store_slug))
            result = session.execute(
                update(Product)
                .where(
                    Product.store_id == store_id,
                    Product.is_active.is_(True),
                    (Product.source_url == page) | Product.source_url.startswith(f"{page}?"),
                )
                .values(is_active=False)
            )
            self.gone += result.rowcount or 0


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
