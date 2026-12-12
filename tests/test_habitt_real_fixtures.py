"""Checks any REAL saved Habitt page (tests/fixtures/habitt/real_*.html) for basic sanity.

Save pages with:  python -m catalogue.cli save-fixture <url> real_<name> --store habitt
Files named real_collection_*.html are treated as category pages, everything else as product pages.
"""

import re

import pytest

from catalogue.adapters.base import StoreConfig
from catalogue.adapters.habitt import HabittAdapter
from catalogue.cleaning import CleaningContext, clean
from catalogue.config import get_settings
from habitt_site import FIXTURES

REAL = sorted(FIXTURES.glob("real_*.html"))


@pytest.fixture(scope="module")
def adapter():
    return HabittAdapter(StoreConfig.load(get_settings().config_dir, "habitt"))


@pytest.mark.skipif(
    not REAL, reason="No real_*.html fixtures saved yet (see tests/fixtures/habitt/README.md)"
)
@pytest.mark.parametrize("path", REAL, ids=[p.name for p in REAL])
def test_real_page(path, adapter):
    html = path.read_text(encoding="utf-8")
    if path.name.startswith("real_collection_"):
        links = adapter.product_links(html)
        assert links, "no product links found on a real collection page"
        assert all(re.fullmatch(r"https://habitt\.com/products/[^/]+", u) for u in links)
        return
    og = re.search(r'property="og:url" content="([^"]+)"', html)
    url = og.group(1) if og else f"https://habitt.com/products/{path.stem.removeprefix('real_')}"
    raw = adapter.parse_product_page(html, url)
    ctx = CleaningContext.from_config(get_settings().config_dir, "habitt")
    adapter._category_hints[url] = ["Sofas"]
    product = clean(raw, ctx)  # raises RecordRejected if title/price/image/id are missing
    assert product.title and product.price > 0 and product.image_urls and product.source_product_id
    print(
        f"\n{path.name}: {product.title} | {product.price} | "
        f"{product.width_cm}x{product.depth_cm}x{product.height_cm} "
        f"({product.dimension_source}/{product.dimension_confidence}) | {product.review_reasons}"
    )
