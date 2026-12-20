from dataclasses import replace
from decimal import Decimal as D

import httpx
import pytest

from catalogue.adapters.base import CollectionSpec, StoreConfig, StoreConfigError
from catalogue.adapters.habitt import HabittAdapter
from catalogue.adapters.registry import available_stores, get_adapter
from catalogue.cleaning import CleaningContext, clean
from catalogue.core.fetcher import FetchError, RobotsDisallowed, RobotsUnavailable
from habitt_site import FakeHabitt, make_fetcher, read

BASE = "https://habitt.com"


@pytest.fixture(scope="module")
def config(config_dir):
    return StoreConfig.load(config_dir, "habitt")


@pytest.fixture
def adapter(config):
    return HabittAdapter(config.only_category("Sofas"))


@pytest.fixture(scope="module")
def ctx(config_dir):
    return CleaningContext.from_config(config_dir, "habitt")


# ---------- configuration ----------


def test_real_store_config_loads(config):
    assert (config.slug, config.base_url, config.delay_seconds) == (
        "habitt",
        "https://habitt.com",
        60.0,  # Habitt answered 429 at 4 s and at 20 s
    )
    config.require_permission()  # its terms were read and do not forbid it
    assert len(config.collections) >= 10 and all(
        c.url.startswith(BASE + "/collections/") for c in config.collections
    )


def test_every_configured_category_exists_in_our_category_tree(config, ctx):
    names = {c.name for c in ctx.categories.values() if c.default_dims}
    assert {c.category for c in config.collections} <= names


def test_only_category_filters_case_insensitively(config):
    beds = config.only_category("beds")
    assert len(beds.collections) == 3 and {c.category for c in beds.collections} == {"Beds"}
    assert config.only_category("nonsense").collections == ()


def test_registry(config_dir):
    assert available_stores() == ["habitt", "interwood"]
    assert isinstance(get_adapter("habitt", config_dir), HabittAdapter)
    with pytest.raises(KeyError, match="Unknown store"):
        get_adapter("nope", config_dir)


def test_store_config_errors(tmp_path):
    (tmp_path / "stores").mkdir()
    with pytest.raises(StoreConfigError, match="No store configuration"):
        StoreConfig.load(tmp_path, "ghost")
    (tmp_path / "stores" / "x.yaml").write_text("slug: x\nname: X\n")
    with pytest.raises(StoreConfigError, match="base_url"):
        StoreConfig.load(tmp_path, "x")
    (tmp_path / "stores" / "x.yaml").write_text(
        "slug: x\nname: X\nbase_url: https://x.test\ncollections:\n  - {url: https://x.test/c}\n"
    )
    with pytest.raises(StoreConfigError, match="category"):
        StoreConfig.load(tmp_path, "x")


# ---------- discovery ----------


@pytest.mark.parametrize(
    "href,expected",
    [
        (
            "/collections/prestige-sofas/products/rovak-sofa-set-bundle-3-2-seater-grey",
            f"{BASE}/products/rovak-sofa-set-bundle-3-2-seater-grey",
        ),
        ("/products/cloud-sofa", f"{BASE}/products/cloud-sofa"),
        (
            "https://habitt.com/collections/x/products/osborne-sofa?variant=123#reviews",
            f"{BASE}/products/osborne-sofa",
        ),
        ("/products/foo.json", None),
        ("/products/foo.js", None),
        ("/collections/prestige-sofas", None),
        ("/pages/contact-us", None),
        ("", None),
    ],
)
def test_canonical_product_url(adapter, href, expected):
    assert adapter.canonical_product_url(href) == expected


def test_product_links_are_canonical_unique_and_in_page_order(adapter):
    assert adapter.product_links(read("collection_page1.html")) == [
        f"{BASE}/products/osborne-sofa-hld-24-1",
        f"{BASE}/products/rubic-sofa",
        f"{BASE}/products/cloud-sofa",
    ]
    assert adapter.product_links(read("collection_empty.html")) == []


def test_discovery_follows_pagination_until_an_empty_page_and_skips_repeats(adapter):
    site = FakeHabitt()
    with make_fetcher(site) as fetcher:
        urls = list(adapter.discover_product_urls(fetcher))
    assert urls == [
        f"{BASE}/products/{h}"
        for h in ("osborne-sofa-hld-24-1", "rubic-sofa", "cloud-sofa", "lark-jsonld")
    ]
    pages = [r for r in site.requests if r.startswith("/collections/")]
    assert pages == [
        "/collections/sofa-set-price-in-pakistan",
        "/collections/sofa-set-price-in-pakistan?page=2",
        "/collections/sofa-set-price-in-pakistan?page=3",
    ]


def test_discovery_stops_at_the_limit_without_fetching_more_pages(adapter):
    site = FakeHabitt()
    with make_fetcher(site) as fetcher:
        assert len(list(adapter.discover_product_urls(fetcher, limit=2))) == 2
    assert not any("page=" in r for r in site.requests)


def test_category_comes_from_the_collection_and_the_first_collection_wins(config):
    two = replace(
        config,
        collections=(
            CollectionSpec(f"{BASE}/collections/sofa-set-price-in-pakistan", "Sofas"),
            CollectionSpec(f"{BASE}/collections/chairs", "Armchairs"),
        ),
    )
    adapter = HabittAdapter(two)
    with make_fetcher(FakeHabitt()) as fetcher:
        urls = list(adapter.discover_product_urls(fetcher))
    assert len(urls) == 4  # the second collection lists the same products: no duplicates
    raw = adapter.parse_product_page(
        read("product_full.html"), f"{BASE}/products/osborne-sofa-hld-24-1"
    )
    assert raw.category_path == ["Sofas"]


def test_nested_category_path_in_config(config):
    adapter = HabittAdapter(
        replace(
            config,
            collections=(CollectionSpec(f"{BASE}/collections/chairs", "Living Room > Armchairs"),),
        )
    )
    with make_fetcher(FakeHabitt()) as fetcher:
        list(adapter.discover_product_urls(fetcher, limit=1))
    assert adapter._category_hints[f"{BASE}/products/osborne-sofa-hld-24-1"] == [
        "Living Room",
        "Armchairs",
    ]


def test_disabled_collections_are_skipped(config):
    adapter = HabittAdapter(
        replace(
            config,
            collections=(CollectionSpec(f"{BASE}/collections/chairs", "Armchairs", enabled=False),),
        )
    )
    site = FakeHabitt()
    with make_fetcher(site) as fetcher:
        assert list(adapter.discover_product_urls(fetcher)) == []
    assert not any(r.startswith("/collections/") for r in site.requests)


def test_a_failing_collection_is_skipped_and_the_next_one_still_runs(config):
    adapter = HabittAdapter(
        replace(
            config,
            collections=(
                CollectionSpec(f"{BASE}/collections/broken", "Sofas"),
                CollectionSpec(f"{BASE}/collections/chairs", "Armchairs"),
            ),
        )
    )
    with make_fetcher(FakeHabitt(broken={"/collections/broken"})) as fetcher:
        assert len(list(adapter.discover_product_urls(fetcher))) == 4


def test_robots_disallow_on_a_collection_stops_discovery(adapter):
    site = FakeHabitt(robots="User-agent: *\nDisallow: /collections/\n")
    with make_fetcher(site) as fetcher, pytest.raises(RobotsDisallowed):
        list(adapter.discover_product_urls(fetcher))


# ---------- product page extraction ----------

URL = f"{BASE}/products/osborne-sofa-hld-24-1"


def test_full_product_page_fields(adapter):
    raw = adapter.parse_product_page(read("product_full.html"), URL)
    assert (raw.source_url, raw.source_product_id, raw.title) == (
        URL,
        "osborne-sofa-hld-24-1",
        "Osborne Sofa",
    )
    assert (raw.price_raw, raw.original_price_raw, raw.currency_raw) == (
        "52260.0",
        "78000.0",
        "PKR",
    )
    assert (raw.availability_raw, raw.brand) == ("instock", "Habitt")
    assert raw.extra["sku"] == "3206000350" and raw.extra["about_section_found"] is True


def test_spec_table_and_description_come_from_the_about_block_only(adapter):
    raw = adapter.parse_product_page(read("product_full.html"), URL)
    assert raw.spec_table["2 Seater Dimensions"] == "48 L × 30 W × 36 H Inches"
    assert raw.spec_table["Upholstery"] == "Black Leatherette"
    assert raw.description.startswith("The Osborne Sofa combines everyday comfort")
    joined = " ".join(raw.spec_table) + raw.description
    for noise in (
        "Call/WhatsApp",
        "Monday to Saturday",
        "Delivery Information",
        "Disclaimer",
        "advance payment",
    ):
        assert noise not in joined  # footer contact lines and delivery text stay out


def test_images_main_first_no_duplicates_no_sizes_no_video_preview(adapter):
    raw = adapter.parse_product_page(read("product_full.html"), URL)
    assert raw.image_urls == [
        "https://habitt.com/cdn/shop/files/20_33516a5d.jpg?v=1759496875",
        "https://habitt.com/cdn/shop/files/1_ff970051.jpg?v=1759496875",
        "https://habitt.com/cdn/shop/files/2_b7080bf0.jpg?v=1759496875",
    ]
    assert not any("width=" in u or "preview_images" in u for u in raw.image_urls)


def test_title_falls_back_to_og_title_without_the_store_suffix(adapter):
    html = (
        '<html><head><meta property="og:title" content="Casper Sofa - Habitt"/><meta property="og:type" content="product"/>'
        '<meta property="product:price:amount" content="100"/></head><body><main id="site-main"></main></body></html>'
    )
    assert adapter.parse_product_page(html, f"{BASE}/products/casper-sofa").title == "Casper Sofa"


def test_visible_price_text_is_the_fallback_when_there_is_no_structured_price(adapter):
    html = (
        '<html><body><main id="site-main"><h1>Plain Chair</h1><p>Original price Rs.78,000</p>'
        "<p>Current price Rs.52,260</p></main></body></html>"
    )
    raw = adapter.parse_product_page(html, f"{BASE}/products/plain-chair")
    assert (raw.price_raw, raw.original_price_raw) == ("52,260", "78,000")


def test_page_without_an_about_block_still_works_and_says_so(adapter):
    raw = adapter.parse_product_page(read("product_jsonld.html"), f"{BASE}/products/lark-jsonld")
    assert raw.extra["about_section_found"] is False and raw.spec_table == {}
    assert raw.extra["structured_sources"] == ["json-ld"] and raw.brand == "Habitt Studio"
    assert "Size: 280 x 160 x 85 cm" in raw.description


def test_extract_fetches_the_canonical_url_not_the_collection_scoped_one(adapter):
    site = FakeHabitt()
    with make_fetcher(site) as fetcher:
        raw = adapter.extract(
            f"{BASE}/collections/prestige-sofas/products/osborne-sofa-hld-24-1?variant=9", fetcher
        )
    assert "/products/osborne-sofa-hld-24-1" in site.requests and raw.source_url == URL


# ---------- end to end: adapter -> clean ----------


def clean_fixture(adapter, ctx, name, handle):
    url = f"{BASE}/products/{handle}"
    adapter._category_hints[url] = ["Sofas"]
    return clean(adapter.parse_product_page(read(name), url), ctx)


def test_full_page_cleans_to_real_dimensions_in_cm_and_flags_the_two_size_variants(adapter, ctx):
    c = clean_fixture(adapter, ctx, "product_full.html", "osborne-sofa-hld-24-1")
    assert (c.title, c.price, c.currency, c.in_stock) == (
        "Osborne Sofa",
        D("52260.00"),
        "PKR",
        True,
    )
    assert c.attributes["original_price"] == "78000.00" and c.category_slug == "sofa"
    # 48 x 30 x 36 inches (the 2-seater, which is also the price shown) -> cm
    assert (c.width_cm, c.depth_cm, c.height_cm) == (D("121.9"), D("76.2"), D("91.4"))
    assert (c.dimension_source, c.dimension_confidence) == ("scraped_spec", "high")
    assert c.review_reasons == ["multiple_dimension_sets"] and c.needs_review


def test_product_without_dimensions_uses_the_category_default_and_is_flagged(adapter, ctx):
    c = clean_fixture(adapter, ctx, "product_no_dims.html", "rubic-sofa")
    assert (c.width_cm, c.depth_cm, c.height_cm) == (D("200.0"), D("90.0"), D("85.0"))
    assert (c.dimension_source, c.dimension_confidence) == ("category_default", "low")
    assert "dimension_from_category_default:width,depth,height" in c.review_reasons


def test_out_of_stock_product_with_one_dimension_set_is_clean(adapter, ctx):
    c = clean_fixture(adapter, ctx, "product_out_of_stock.html", "cloud-sofa")
    assert c.in_stock is False and (c.color, c.material) == ("Cream", "Boucle Fabric")
    assert (c.width_cm, c.depth_cm, c.height_cm) == (D("213.4"), D("91.4"), D("86.4"))
    assert c.dimension_confidence == "high" and c.review_reasons == [] and not c.needs_review


def test_json_ld_page_reads_dimensions_from_the_description_and_ignores_packaging(adapter, ctx):
    c = clean_fixture(adapter, ctx, "product_jsonld.html", "lark-jsonld")
    assert (c.width_cm, c.depth_cm, c.height_cm) == (D("280.0"), D("160.0"), D("85.0"))
    assert (c.dimension_source, c.dimension_confidence, c.brand) == (
        "parsed_text",
        "medium",
        "Habitt Studio",
    )
    assert c.review_reasons == []


# ---------- failures that must stop the run instead of being retried per collection ----------


def test_unreadable_robots_txt_stops_discovery_at_once(config):
    adapter = HabittAdapter(config)  # all 17 collections
    site = FakeHabitt()

    def handler(request):
        site.requests.append(request.url.path)
        return httpx.Response(500)

    with make_fetcher(handler, max_retries=1) as fetcher, pytest.raises(RobotsUnavailable):
        list(adapter.discover_product_urls(fetcher))
    assert (
        site.requests.count("/robots.txt") == 2
    )  # one try plus one retry, then stop: not 17 rounds


def test_network_down_stops_discovery_at_once(config):
    adapter = HabittAdapter(config)
    calls = []

    def handler(request):
        calls.append(request.url.path)
        raise httpx.ConnectError("no network", request=request)

    with (
        make_fetcher(handler, max_retries=1, respect_robots=False) as fetcher,
        pytest.raises(FetchError),
    ):
        list(adapter.discover_product_urls(fetcher))
    assert len(calls) == 2  # not one cycle per collection


def test_an_unreadable_category_page_is_skipped_but_remembered(config):
    """Discovery carries on past a broken category page, but records it: the products behind
    that page were never seen, so the run must not treat them as gone."""
    two = replace(
        config,
        collections=(
            CollectionSpec(f"{BASE}/collections/double-beds", "Beds"),
            CollectionSpec(f"{BASE}/collections/sofa-set-price-in-pakistan", "Sofas"),
        ),
    )
    adapter = HabittAdapter(two)
    site = FakeHabitt(broken={"/collections/double-beds"})
    with make_fetcher(site) as fetcher:
        urls = list(adapter.discover_product_urls(fetcher))
    assert len(urls) == 4  # the sofas were still found
    assert len(adapter.discovery_warnings) == 1
    assert adapter.discovery_warnings[0].startswith("Beds: ")
    assert "double-beds" in adapter.discovery_warnings[0]

    with make_fetcher(FakeHabitt()) as fetcher:  # the next discovery starts with a clean slate
        list(adapter.discover_product_urls(fetcher))
    assert adapter.discovery_warnings == []
