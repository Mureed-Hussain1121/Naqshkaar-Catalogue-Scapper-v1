"""Reading a store through its Storefront API: the same products as from its pages, in bulk, resumable."""

import json
from decimal import Decimal as D

import httpx
import pytest
from sqlalchemy import text

from catalogue.adapters.registry import get_adapter
from catalogue.adapters.storefront import StorefrontAdapter
from catalogue.cleaning import CleaningContext, clean, sets, variants
from catalogue.core.fetcher import FetchError, StoreBlocked
from catalogue.core.known import KnownProducts, MissingSizes
from catalogue.core.runner import run_scrape
from catalogue.db.progress import RunProgress
from catalogue.db.repository import picture_key
from catalogue.db.session import session_scope
from catalogue.seed import run_seed
from habitt_site import FIXTURES as PAGES
from storefront_site import FakeStorefront, make_fetcher, recorded

SOFAS = "sofa-set-price-in-pakistan"
BILLY = "https://habitt.com/products/billy-2-seater-sofa-1"
THROTTLED = {"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]}
TOO_MUCH = {"errors": [{"message": "cost", "extensions": {"code": "MAX_COMPLEXITY_EXCEEDED"}}]}


def api(config_dir, store="habitt", category="Sofas", progress=None):
    return StorefrontAdapter(get_adapter(store, config_dir, category=category), progress)


def read(adapter, site, **kw):
    fetcher = make_fetcher(site)
    ctx = CleaningContext.from_config(adapter.config_dir, adapter.store_slug)
    return [
        clean(r, ctx)
        for url in adapter.discover_product_urls(fetcher, **kw)
        for r in adapter.extract_all(url, fetcher)
    ]


@pytest.fixture
def sofas(config_dir):
    site = FakeStorefront({SOFAS: recorded("habitt_sofas.json")})
    adapter = api(config_dir)
    adapter.config_dir = config_dir
    return site, adapter


# ---------------------------------------------------------------- the same products as from the pages


def test_a_product_is_the_same_from_the_api_and_from_its_page(sofas, config_dir):
    site, adapter = sofas
    from_api = [p for p in read(adapter, site) if p.line_id == "habitt:9107689898202"]
    pages = get_adapter("habitt", config_dir)
    pages._category_hints[BILLY] = ["Sofas"]
    ctx = CleaningContext.from_config(config_dir, "habitt")
    html = (PAGES / "real_billy_2_seater.html").read_text(encoding="utf-8")
    from_page = [clean(r, ctx) for r in pages.parse_variants(html, BILLY)]
    assert len(from_api) == len(from_page) == 4
    for a, b in zip(from_api, from_page, strict=True):
        differ = {"attributes", "image_urls", "image_sizes", "description"}
        assert a.model_dump(exclude=differ) == b.model_dump(exclude=differ)
        assert picture_key(a.image_urls[0]) == picture_key(b.image_urls[0])
        assert a.image_sizes[a.image_urls[0]] == b.image_sizes[b.image_urls[0]]
        assert a.attributes["original_price"] == b.attributes["original_price"]


def test_one_answer_brings_every_product_and_no_page_is_asked_for(sofas):
    site, adapter = sofas
    found = read(adapter, site)
    assert len(site.asked) == 1 and site.asked[0]["first"] == 100
    assert len({p.line_id for p in found}) == 5 and len(found) == 13
    assert all(p.image_sizes for p in found)


def test_the_picture_every_variant_gets_is_not_taken_for_its_own(sofas):
    """The API answers with the product's first picture for a variant that has none."""
    site, adapter = sofas
    hestin = [p for p in read(adapter, site) if p.title.startswith("Hestin")]
    assert len(hestin) == 3
    assert all("variant_picture_unknown" in p.review_reasons for p in hestin)
    billy = [p for p in read(adapter, site) if p.title.startswith("Billy")]
    assert len({p.image_urls[0] for p in billy}) == 4


def test_a_half_seat_is_a_size_of_its_own_and_the_name_says_which(sofas):
    site, adapter = sofas
    small, large = [p for p in read(adapter, site) if p.title.startswith("Noirline")]
    assert (small.title, large.title) == ("Noirline 2.5 Seater Sofa", "Noirline 3 Seater Sofa")
    assert small.width_cm < large.width_cm and not small.needs_review
    assert variants.seats("2.5 Seater") == [D("2.5")] and variants.seats("Two Seater") == [2]


# ---------------------------------------------------------------- Interwood's text


@pytest.fixture
def interwood(config_dir):
    def found(collection, name, category):
        adapter = api(config_dir, "interwood", category)
        adapter.config_dir = config_dir
        return {p.title: p for p in read(adapter, FakeStorefront({collection: recorded(name)}))}

    return found


def size(p):
    return p.width_cm, p.depth_cm, p.height_cm


def test_a_bed_takes_its_own_line_not_the_dressers_or_the_mattress(interwood):
    beds = interwood("beds", "interwood_beds.json", "Beds")
    trysil = beds["Trysil King Size Bed"]
    assert size(trysil) == (D("189.2"), D("210.8"), D("88.9"))
    assert trysil.category_slug == "bed_king" and not trysil.needs_review
    assert size(beds["Oliver 2.0 Single Bed"]) == (D("111.8"), D("203.2"), D("99.1"))
    assert beds["Trysil King Size Bed"].source_product_id == "trysil-king-size-bed-1"
    spec = beds["Valen 2.0 King Size Bed Set"].attributes["spec"]
    assert "Valen 2.0 Dresser Sizes" in spec and "Valen 2.0 Mirror Sizes" in spec
    assert sets.R_PARTS_MISSING in beds["Valen 2.0 King Size Bed Set"].review_reasons
    assert beds["Vault Queen Bed With Storage"].needs_review  # the page's own size is impossible


def test_a_sofa_set_sold_seat_by_seat_is_the_piece_that_is_sold(interwood):
    sofas = interwood("sofas-all", "interwood_sofas.json", "Sofas")
    two = sofas["Romano Sofa Set (2 Seater, Off-White)"]
    assert size(two) == (D("190.5"), D("91.4"), D("76.2")) and two.components is None
    assert not two.needs_review and two.price > 0
    half = sofas["Como Sofa (Sand Beige, 2.5 Seater)"]
    assert size(half) == (D("195.6"), D("81.3"), D("81.3")) and not half.needs_review
    assert sofas["Jasper Modular Sofa (Left-facing)"].needs_review  # three modules, one name


def test_only_the_lines_of_other_pieces_are_left_out():
    spec = {"Bed Size": "a", "Dresser Size": "b", "Recommended Mattress Size": "c", "Material": "d"}
    assert sets.only_its_own(spec, "bed_king") == {"Bed Size": "a", "Material": "d"}
    assert sets.only_its_own(spec, "dresser") == {"Dresser Size": "b", "Material": "d"}
    assert sets.only_its_own({"Dresser Size": "b"}, "bed") == {"Dresser Size": "b"}
    doors = {"2 Door Wardrobe Size": "a", "3 Door Wardrobe Size": "b"}
    assert variants.own_doors(doors, "Linea 2-Door Wardrobe") == {"2 Door Wardrobe Size": "a"}


# ---------------------------------------------------------------- asking politely


def test_a_query_that_costs_too_much_is_asked_again_for_half(sofas):
    site, adapter = sofas
    site.script = [TOO_MUCH]
    assert len(read(adapter, site)) == 13
    assert [a["first"] for a in site.asked] == [100, 50]


def test_being_throttled_counts_as_a_refusal_and_three_end_the_run(sofas):
    site, adapter = sofas
    site.script = [THROTTLED, httpx.Response(429)]
    fetcher = make_fetcher(site)
    assert next(adapter.discover_product_urls(fetcher))
    assert [s for s in fetcher.sleeps if s >= 30] == [30.0, 60.0]
    site.script = [THROTTLED, THROTTLED, THROTTLED]
    with pytest.raises(StoreBlocked, match="refused 3"):
        next(adapter.discover_product_urls(make_fetcher(site)))


def test_any_other_error_is_said_and_never_taken_for_an_empty_store(sofas):
    site, adapter = sofas
    site.script = [{"errors": [{"message": "Field 'x' doesn't exist"}]}]
    with pytest.raises(FetchError, match="refused the query"):
        next(adapter.discover_product_urls(make_fetcher(site)))


def test_a_product_with_many_variants_is_asked_for_alone(sofas):
    site, adapter = sofas
    billy = site.products()["billy-2-seater-sofa-1"]
    one = billy["variants"]["nodes"][0]
    billy["variants"]["nodes"] = [
        {**one, "id": f"gid://shopify/ProductVariant/{n}"} for n in range(1, 41)
    ]
    fetcher = make_fetcher(site)
    assert len(adapter.extract_all(BILLY, fetcher)) == 40
    assert [a["variants"] for a in site.asked] == [30, 250]


# ---------------------------------------------------------------- whole runs


@pytest.fixture
def shop(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
    site = FakeStorefront({SOFAS: recorded("habitt_sofas.json")}, per_page=2)
    ctx = CleaningContext.from_config(config_dir, "habitt")

    def run(adapter=None, **kw):
        adapter = adapter or api(config_dir, progress=RunProgress(db, "habitt", "category:sofas"))
        fetcher = make_fetcher(site, **kw)
        return run_scrape(
            engine=db, adapter=adapter, fetcher=fetcher, ctx=ctx, max_images=6, complete=True
        )

    run.site, run.db, run.ctx, run.config_dir = site, db, ctx, config_dir
    return run


def rows(db, sql="SELECT * FROM products ORDER BY id"):
    with db.connect() as conn:
        return conn.execute(text(sql)).mappings().all()


def test_a_whole_run_and_then_the_next_changes_nothing(shop):
    first = shop()
    assert (first.status, first.stats.urls_found, first.stats.new) == ("success", 5, 13)
    assert len(shop.site.asked) == 3  # two products in each answer here
    again = shop()
    assert (again.stats.unchanged, again.stats.new, again.deactivated) == (13, 0, 0)
    assert rows(shop.db, "SELECT * FROM scrape_progress") == []


def test_products_saved_from_pages_are_updated_not_duplicated_and_keep_their_pictures(shop):
    """The 11 products of 2026-12-19 came from pages."""
    pages = get_adapter("habitt", shop.config_dir)
    pages._category_hints[BILLY] = ["Sofas"]
    html = (PAGES / "real_billy_2_seater.html").read_text(encoding="utf-8")

    class OnePage:
        store_slug, config, discovery_warnings = "habitt", pages.config, []

        def discover_product_urls(self, fetcher, *, limit=None):
            yield BILLY

        def extract_all(self, url, fetcher):
            return pages.parse_variants(html, BILLY)

    run_scrape(engine=shop.db, adapter=OnePage(), fetcher=make_fetcher(shop.site), ctx=shop.ctx,
               max_images=6)  # fmt: skip
    with shop.db.begin() as conn:
        conn.execute(text("UPDATE products SET model_status = 'verified'"))
    before = {r["source_product_id"]: r["id"] for r in rows(shop.db)}
    pictures = rows(shop.db, "SELECT id, source_url, is_primary FROM product_images ORDER BY id")
    shop()
    after = {r["source_product_id"]: r for r in rows(shop.db)}
    assert len(before) == 4 and len(after) == 13
    assert {k: after[k]["id"] for k in before} == before
    assert not any(after[k]["needs_model_refresh"] for k in before)
    kept = rows(shop.db, "SELECT id, source_url, is_primary FROM product_images ORDER BY id")
    assert kept[: len(pictures)] == pictures


def test_a_run_that_was_stopped_goes_on_from_there(shop):
    shop()
    with shop.db.begin() as conn:  # something the store stopped selling long ago
        conn.execute(text(
            "INSERT INTO products (store_id, source_product_id, source_url, title, price, product_url) "
            "VALUES (1, 'old', 'https://habitt.com/products/old', 'Old', 1, 'https://h/old')"))  # fmt: skip
    shop.site.asked.clear()
    stopped = shop(max_requests=3)  # robots.txt and two answers
    assert stopped.status == "failed" and stopped.stats.urls_found == 4
    assert len(rows(shop.db, "SELECT * FROM scrape_progress")) == 1
    shop.site.asked.clear()
    rest = shop()
    assert [a["after"] for a in shop.site.asked] == ["4"]  # nothing is asked for twice
    assert rest.status == "success" and rest.stats.urls_found == 1
    off = [r["source_product_id"] for r in rows(shop.db) if not r["is_active"]]
    assert off == ["old"] and rest.deactivated == 1  # what the first part read is not "gone"
    assert rows(shop.db, "SELECT * FROM scrape_progress") == []


def test_an_old_place_is_dropped(shop):
    shop(max_requests=3)
    with shop.db.begin() as conn:
        conn.execute(text("UPDATE scrape_progress SET started_at = now() - interval '3 days'"))
    shop.site.asked.clear()
    shop()
    assert [a["after"] for a in shop.site.asked] == [None, "2", "4"]


def test_a_collection_the_store_renamed_switches_nothing_off(shop):
    shop()
    shop.site.collections = {"another-name": shop.site.collections[SOFAS]}
    result = shop()
    assert result.status == "suspect" and "no collection" in " ".join(result.notes)
    assert all(r["is_active"] for r in rows(shop.db))


def test_a_colour_that_is_gone_is_switched_off(shop):
    shop()
    billy = shop.site.products()["billy-2-seater-sofa-1"]
    billy["variants"]["nodes"] = [v for v in billy["variants"]["nodes"] if "Red" not in v["title"]]
    shop()
    assert [r["color"] for r in rows(shop.db) if not r["is_active"]] == ["Red"]


def test_known_products_are_asked_for_by_name_in_one_answer(shop):
    shop()
    del shop.site.collections[SOFAS][0]  # the Noma, in three colours
    shop.site.asked.clear()
    adapter = KnownProducts(api(shop.config_dir), shop.db)
    result = shop(adapter)
    assert len(shop.site.asked) == 1 and result.stats.urls_found == 5
    assert adapter.gone == 3 and len([r for r in rows(shop.db) if r["is_active"]]) == 10


# ---------------------------------------------------------------- the fallback for missing sizes


def test_only_products_without_a_size_are_read_from_their_page_and_it_is_kept(shop):
    billy = shop.site.products()["billy-2-seater-sofa-1"]
    whole = billy["descriptionHtml"]
    billy["descriptionHtml"] = "<p>A sofa.</p>"
    shop()
    asked = []

    class Pages:
        store_slug, config = "habitt", get_adapter("habitt", shop.config_dir).config
        discovery_warnings = []

        def extract_all(self, url, fetcher):
            asked.append(url)
            html = (PAGES / "real_billy_2_seater.html").read_text(encoding="utf-8")
            assert "28 H Inches" in html  # and a back of 34: here the page agrees with itself
            html = html.replace("28 H Inches", "34 H Inches")
            return get_adapter("habitt", shop.config_dir).parse_variants(html, url)

    def fallback():
        run_scrape(engine=shop.db, adapter=MissingSizes(Pages(), shop.db),
                   fetcher=make_fetcher(shop.site), ctx=shop.ctx, max_images=6)  # fmt: skip

    def widths():
        found = [r for r in rows(shop.db) if r["source_url"].startswith(BILLY)]
        return {(r["width_cm"], r["dimension_source"], r["needs_review"]) for r in found}

    fallback()
    assert asked == [BILLY] and widths() == {(D("119.4"), "scraped_spec", False)}
    shop()  # the API still has no size: the page's stays
    assert widths() == {(D("119.4"), "scraped_spec", False)}
    fallback()
    assert asked == [BILLY]  # and the page is not read again
    billy["descriptionHtml"] = whole.replace("47 L", "50 L")
    shop()  # a size of the API's own wins again
    assert {w for w, _, _ in widths()} == {D("127.0")}


def test_the_recorded_answers_are_untouched_json():
    for name in ("habitt_sofas.json", "interwood_beds.json", "interwood_sofas.json"):
        assert all(n["id"].startswith("gid://shopify/Product/") for n in recorded(name))
        assert "token" not in json.dumps(recorded(name)).lower()
