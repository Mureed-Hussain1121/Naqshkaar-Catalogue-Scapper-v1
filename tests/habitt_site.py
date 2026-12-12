"""A fake habitt.com built from the fixture files, served through httpx.MockTransport."""

import re
from pathlib import Path

import httpx

from catalogue.core.fetcher import Fetcher

FIXTURES = Path(__file__).parent / "fixtures" / "habitt"
PRODUCT_PAGES = {
    "/products/osborne-sofa-hld-24-1": "product_full.html",
    "/products/rubic-sofa": "product_no_dims.html",
    "/products/cloud-sofa": "product_out_of_stock.html",
    "/products/lark-jsonld": "product_jsonld.html",
}
PAGINATED = {"/collections/sofa-set-price-in-pakistan", "/collections/chairs"}


def read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeHabitt:
    """Callable transport handler that also records every request path.

    broken             paths that answer 404
    hide               product handles removed from the category pages (a product that vanished)
    overrides          product path -> replacement HTML (a product page that changed)
    empty_collections  every category page lists no products
    """

    def __init__(
        self,
        robots: str = "User-agent: *\nDisallow: /cart\n",
        broken: set[str] | None = None,
        hide: set[str] | None = None,
        overrides: dict[str, str] | None = None,
        empty_collections: bool = False,
    ):
        self.robots = robots
        self.broken = broken or set()
        self.hide = hide or set()
        self.overrides = overrides or {}
        self.empty_collections = empty_collections
        self.requests: list[str] = []

    def _listing(self, name: str) -> str:
        html = read(name)
        for handle in self.hide:
            html = re.sub(
                rf'<div class="card">(?:(?!</div>).)*?/products/{re.escape(handle)}(?:(?!</div>).)*?</div>',
                "",
                html,
                flags=re.S,
            )
        return html

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(path + (f"?{request.url.query.decode()}" if request.url.query else ""))
        if path == "/robots.txt":
            return httpx.Response(200, text=self.robots)
        if path in self.broken:
            return httpx.Response(404)
        if path in PAGINATED:
            page = request.url.params.get("page", "1")
            name = {"1": "collection_page1.html", "2": "collection_page2.html"}.get(
                page, "collection_empty.html"
            )
            if self.empty_collections:
                name = "collection_empty.html"
            return httpx.Response(200, text=self._listing(name))
        if path.startswith("/collections/"):
            return httpx.Response(200, text=read("collection_empty.html"))
        if path in self.overrides:
            return httpx.Response(200, text=self.overrides[path])
        if path in PRODUCT_PAGES:
            return httpx.Response(200, text=read(PRODUCT_PAGES[path]))
        return httpx.Response(404)


def make_fetcher(site: FakeHabitt, **kwargs) -> Fetcher:
    kwargs.setdefault("delay_seconds", 0)
    kwargs.setdefault("respect_robots", True)
    return Fetcher(
        user_agent="Test-Bot/1.0",
        transport=httpx.MockTransport(site),
        sleep=lambda s: None,
        **kwargs,
    )
