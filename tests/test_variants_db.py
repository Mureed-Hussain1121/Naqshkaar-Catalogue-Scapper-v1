"""Variants, pictures and the category migration against a real PostgreSQL test database."""

import json
from decimal import Decimal as D

import httpx
import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from catalogue import targets
from catalogue.adapters.registry import get_adapter
from catalogue.cleaning import CleaningContext
from catalogue.core.dryrun import dry_run
from catalogue.core.known import KnownProducts, ListedPages, read_page_list
from catalogue.core.runner import reclean_store, run_scrape
from catalogue.db.repository import StoreNotFound
from catalogue.db.session import session_scope
from catalogue.seed import run_seed
from conftest import _alembic_config, _ensure_database
from habitt_site import FIXTURES, make_fetcher

BILLY = "/products/billy-2-seater-sofa-1"
LISTING = f'<main id="site-main"><a href="{BILLY}">Billy</a></main>'


class OneSofa:
    """Habitt with one collection page that lists one real product."""

    def __init__(self, product_html):
        self.product_html = product_html
        self.status = 200
        self.requests = []

    def __call__(self, request):
        self.requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /cart\n")
        if request.url.path == BILLY:
            return httpx.Response(self.status, text=self.product_html)
        page = request.url.params.get("page")
        return httpx.Response(200, text="<main></main>" if page else LISTING)


@pytest.fixture
def scrape(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
    adapter = get_adapter("habitt", config_dir, category="Sofas")
    ctx = CleaningContext.from_config(config_dir, "habitt")
    site = OneSofa((FIXTURES / "real_billy_2_seater.html").read_text(encoding="utf-8"))

    def run():
        return run_scrape(
            engine=db,
            adapter=adapter,
            fetcher=make_fetcher(site),
            ctx=ctx,
            max_images=6,
            complete=True,
        )

    run.site, run.db = site, db
    return run


def rows(db, sql="SELECT * FROM products ORDER BY id"):
    with db.connect() as conn:
        return conn.execute(text(sql)).mappings().all()


def test_one_page_becomes_four_products_and_running_again_changes_nothing(scrape):
    first = scrape()
    assert (first.stats.urls_found, first.stats.products, first.stats.new) == (1, 4, 4)
    assert scrape.site.requests.count(BILLY) == 1  # one request however many colours
    again = scrape()
    assert (again.status, again.stats.unchanged, again.stats.new) == ("success", 4, 0)
    assert len(rows(scrape.db)) == 4 and again.deactivated == 0
    sizes = rows(scrape.db, "SELECT width_px, height_px FROM product_images")
    assert {(r["width_px"], r["height_px"]) for r in sizes} == {(1200, 1200), (3360, 3360)}


def test_a_colour_the_store_drops_is_switched_off_and_the_others_stay(scrape):
    scrape()
    html = scrape.site.product_html
    start, end = html.index('{"id": 47193560383706'), html.index('{"id": 47193560416474')
    scrape.site.product_html = html[:start] + html[end:]  # without the red one
    scrape()
    assert [r["color"] for r in rows(scrape.db) if not r["is_active"]] == ["Red"]
    assert len(rows(scrape.db)) == 4  # never deleted


def test_the_row_from_before_variants_becomes_the_first_variant_and_keeps_its_model(scrape):
    scrape()
    with scrape.db.begin() as conn:  # as version 1 left it: one row, named by the handle
        conn.execute(text("DELETE FROM product_images"))
        conn.execute(text("DELETE FROM products WHERE id > 1"))
        conn.execute(
            text(
                "UPDATE products SET source_product_id = 'billy-2-seater-sofa-1', "
                "source_url = :u, model_status = 'verified', model3d_url = 'https://m/1.glb'"
            ),
            {"u": f"https://habitt.com{BILLY}"},
        )
    scrape()
    kept = rows(scrape.db)[0]
    assert kept["id"] == 1
    assert kept["source_product_id"] == "billy-2-seater-sofa-1~47193513033946"
    assert (kept["model_status"], kept["model3d_url"]) == ("verified", "https://m/1.glb")
    assert len(rows(scrape.db)) == 4


def test_three_refusals_end_the_run_as_failed_and_switch_nothing_off(scrape):
    scrape()
    scrape.site.status = 429
    result = scrape()
    assert result.status == "failed" and "refused 3 request" in result.notes[0]
    assert scrape.site.requests.count(BILLY) == 1 + 3
    assert all(r["is_active"] for r in rows(scrape.db))


def test_targets_take_two_colours_of_one_sofa_and_say_what_is_short(scrape, config_dir):
    html = scrape.site.product_html
    assert "28 H Inches" in html  # and a back of 34: here the page agrees with itself
    scrape.site.product_html = html.replace("28 H Inches", "34 H Inches")
    scrape()
    with session_scope(scrape.db) as s:
        sofas = targets.pick(s, config_dir)[0]
        assert [t.picture_px for t in sofas.picked] == [3360, 1200] and sofas.spare == 2
        assert "2 of 10 (8 short)" in targets.render([sofas])
        assert [line.split()[0] for line in targets.id_lines([sofas]).splitlines()] == [
            str(t.product.id) for t in sofas.picked
        ]
    with scrape.db.begin() as conn:
        conn.execute(text("UPDATE products SET in_stock = false"))
    with session_scope(scrape.db) as s:
        sofas = targets.pick(s, config_dir)[0]
        assert not sofas.picked and sofas.held_back["out_of_stock"] == 4


def known(scrape, config_dir):
    adapter = KnownProducts(get_adapter("habitt", config_dir), scrape.db)
    ctx = CleaningContext.from_config(config_dir, "habitt")
    fetcher = make_fetcher(scrape.site)
    return adapter, run_scrape(
        engine=scrape.db, adapter=adapter, fetcher=fetcher, ctx=ctx, max_images=6
    )


def test_the_weekly_run_visits_only_known_pages_and_brings_price_and_stock(scrape, config_dir):
    scrape()
    with scrape.db.begin() as conn:
        conn.execute(text("UPDATE products SET model_status = 'verified'"))
    scrape.site.requests.clear()
    html = scrape.site.product_html
    scrape.site.product_html = html.replace('"price": 3399900', '"price": 3599900', 1).replace(
        '"available": true', '"available": false'
    )
    _, result = known(scrape, config_dir)
    assert scrape.site.requests == ["/robots.txt", BILLY]  # no category page
    assert (result.stats.urls_found, result.stats.updated) == (1, 4)
    after = rows(scrape.db)
    assert {r["in_stock"] for r in after} == {False}
    assert {r["category_id"] for r in after} == {after[0]["category_id"]} != {None}
    assert not any(r["needs_model_refresh"] for r in after)  # price and stock need no new model


def test_a_page_the_store_removed_switches_its_products_off(scrape, config_dir):
    scrape()
    scrape.site.status = 404
    adapter, result = known(scrape, config_dir)
    assert adapter.gone == 4 and result.stats.errors == 1
    assert len(rows(scrape.db)) == 4 and not any(r["is_active"] for r in rows(scrape.db))


def without_red(html):
    start, end = html.index('{"id": 47193560383706'), html.index('{"id": 47193560416474')
    return html[:start] + html[end:]


def test_the_weekly_run_switches_off_a_colour_the_page_no_longer_has(scrape, config_dir):
    scrape()
    scrape.site.product_html = without_red(scrape.site.product_html)
    adapter, _ = known(scrape, config_dir)
    assert [r["color"] for r in rows(scrape.db) if not r["is_active"]] == ["Red"]
    assert adapter.gone == 1


def test_a_page_that_fails_once_in_a_full_run_switches_nothing_off(scrape, monkeypatch):
    scrape()
    for limit, value in (("FAILURE_RATE_LIMIT", 2), ("DROP_RATIO_LIMIT", 0)):
        monkeypatch.setattr(f"catalogue.core.runner.{limit}", value)  # as in a store of 200 pages
    scrape.site.status = 410
    result = scrape()
    assert result.status == "success" and result.stats.errors == 1
    assert all(r["is_active"] for r in rows(scrape.db))


def test_a_page_whose_choices_cannot_be_read_changes_nothing(scrape, config_dir):
    scrape()
    scrape.site.product_html = scrape.site.product_html.replace('"variants"', '"choices"')
    _, result = known(scrape, config_dir)
    assert result.stats.errors == 1 and len(rows(scrape.db)) == 4
    assert all(r["is_active"] for r in rows(scrape.db))


def test_an_unreadable_robots_txt_ends_the_weekly_run(scrape, config_dir):
    scrape()
    with scrape.db.begin() as conn:  # a second page, so that going on would show
        conn.execute(text("UPDATE products SET source_url = 'https://habitt.com/products/b' "
                          "WHERE id = 1"))  # fmt: skip
    asked = []

    def refuses(request):
        asked.append(request.url.path)
        return httpx.Response(503)

    adapter = KnownProducts(get_adapter("habitt", config_dir), scrape.db)
    ctx = CleaningContext.from_config(config_dir, "habitt")
    fetcher = make_fetcher(refuses)
    result = run_scrape(engine=scrape.db, adapter=adapter, fetcher=fetcher, ctx=ctx, max_images=6)
    assert result.status == "failed" and result.stats.urls_found == 1
    assert set(asked) == {"/robots.txt"}


def test_a_dry_run_of_the_weekly_visit_changes_nothing(scrape, config_dir):
    scrape()
    scrape.site.status = 404
    adapter = KnownProducts(get_adapter("habitt", config_dir), scrape.db)
    ctx = CleaningContext.from_config(config_dir, "habitt")
    assert [i.status for i in dry_run(adapter, make_fetcher(scrape.site), ctx)] == ["error"]
    assert all(r["is_active"] for r in rows(scrape.db))


def test_the_last_colour_left_keeps_its_row_and_its_model(scrape, config_dir):
    scrape()
    with scrape.db.begin() as conn:
        conn.execute(text("UPDATE products SET model_status = 'verified'"))
    html = scrape.site.product_html
    data = json.loads(html[html.index('{"product"') :].split("</script>", 1)[0])
    red = next(v for v in data["product"]["variants"] if v["id"] == 47193560383706)
    data["product"]["variants"] = [red]
    start = html.index('{"product"')
    end = html.index("</script>", start)
    scrape.site.product_html = html[:start] + json.dumps(data) + html[end:]
    known(scrape, config_dir)
    after = rows(scrape.db)
    assert len(after) == 4
    (left,) = [r for r in after if r["is_active"]]
    assert left["color"] == "Red" and left["model_status"] == "verified"


def test_reclean_does_not_bring_back_the_row_from_before_the_split(scrape, config_dir):
    scrape()
    with scrape.db.begin() as conn:  # the raw record version 1 left behind
        conn.execute(
            text(
                "INSERT INTO raw_products (store_id, source_product_id, source_url, payload, "
                "content_hash) SELECT store_id, 'billy-2-seater-sofa-1', :u, jsonb_set(jsonb_set("
                "payload, '{source_product_id}', '\"billy-2-seater-sofa-1\"'), '{source_url}', "
                "to_jsonb(CAST(:u AS text))), 'old' FROM raw_products ORDER BY id LIMIT 1"
            ),
            {"u": f"https://habitt.com{BILLY}"},
        )
    ctx = CleaningContext.from_config(config_dir, "habitt")
    reclean_store(engine=scrape.db, store_slug="habitt", ctx=ctx, max_images=6)
    assert len(rows(scrape.db)) == 4


def test_a_database_that_misses_a_category_is_refused_before_anything_is_written(
    scrape, config_dir
):
    scrape()
    with scrape.db.begin() as conn:
        conn.execute(text("UPDATE categories SET slug = 'old_bed' WHERE slug = 'bed_king'"))
    with pytest.raises(StoreNotFound, match="bed_king.*seed"):
        scrape()
    ctx = CleaningContext.from_config(config_dir, "habitt")
    with pytest.raises(StoreNotFound, match="seed"):
        reclean_store(engine=scrape.db, store_slug="habitt", ctx=ctx, max_images=6)


def test_a_list_of_pages_reads_exactly_those_and_files_them_under_the_given_category(
    scrape, config_dir
):
    listed = read_page_list(
        f"# to replace\nhttps://habitt.com{BILLY}?variant=1 sofas\n\n",
        "https://habitt.com",
        {"Sofas", "Beds"},
    )
    adapter = ListedPages(get_adapter("habitt", config_dir), scrape.db, listed)
    ctx = CleaningContext.from_config(config_dir, "habitt")
    fetcher = make_fetcher(scrape.site)
    run_scrape(engine=scrape.db, adapter=adapter, fetcher=fetcher, ctx=ctx, max_images=6)
    assert scrape.site.requests == ["/robots.txt", BILLY]
    assert len(rows(scrape.db)) == 4 and {r["category_id"] for r in rows(scrape.db)} != {None}


@pytest.mark.parametrize(
    "line",
    [
        "https://elsewhere.com/products/a Sofas",
        "https://habitt.com.evil.test/products/a Sofas",
        "https://habitt.com/cart Sofas",
        "https://habitt.com/products/a Boats",
        "https://habitt.com/products/a",
        "",
    ],
)
def test_a_list_with_anything_but_the_stores_product_pages_is_refused(line):
    with pytest.raises(ValueError):
        read_page_list(line, "https://habitt.com", {"Sofas"})


def test_a_quota_stops_before_the_next_category_page(scrape, config_dir):
    adapter = get_adapter("habitt", config_dir)
    adapter.take = {"Sofas": 1}
    found = list(adapter.discover_product_urls(make_fetcher(scrape.site)))
    assert found == [f"https://habitt.com{BILLY}"]
    assert scrape.site.requests == ["/robots.txt", "/collections/sofa-set-price-in-pakistan"]


OLD_ROWS = (
    "INSERT INTO stores (slug, name, base_url) VALUES ('habitt', 'Habitt', 'https://h')",
    "INSERT INTO categories (name, slug, placement_type) VALUES "
    "('Coffee Tables', 'coffee-tables', 'floor'), ('Office Chairs', 'office-chairs', 'floor')",
    "INSERT INTO products (store_id, source_product_id, source_url, title, category_id, price, "
    "product_url, review_reasons) VALUES (1, 'nora', 'https://h/nora', 'Nora', 1, 100, "
    "'https://h/nora', ARRAY['category_conflict:office-chairs', 'missing_description'])",
)
ONE_ROW = (
    "SELECT c.slug, p.review_reasons, p.price FROM products p "
    "JOIN categories c ON c.id = p.category_id"
)


def test_the_category_migration_converts_old_rows_and_back(test_url):
    url = make_url(test_url)
    own = url.set(database=f"{url.database.removesuffix('_test')}_migration_test")
    own_url = own.render_as_string(hide_password=False)
    _ensure_database(own_url)
    engine = create_engine(own_url)
    cfg = _alembic_config(own_url)

    def row():
        with engine.connect() as conn:
            return conn.execute(text(ONE_ROW)).one()

    try:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
        command.upgrade(cfg, "0004")
        with engine.begin() as conn:
            for statement in OLD_ROWS:
                conn.execute(text(statement))
        command.upgrade(cfg, "head")
        assert row() == (
            "coffee_table",
            ["category_conflict:study_chair", "missing_description"],
            D("100"),
        )
        command.downgrade(cfg, "0004")
        assert row()[0] == "coffee-tables" and row()[1][0] == "category_conflict:office-chairs"
        with engine.begin() as conn:  # somebody ran the new `seed` before this migration
            conn.execute(text("INSERT INTO categories (name, slug, placement_type) "
                              "VALUES ('Coffee Tables', 'coffee_table', 'floor')"))  # fmt: skip
        command.upgrade(cfg, "head")  # and forward again
        assert row()[0] == "coffee_table"
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM categories")).scalar() == 2
    finally:
        engine.dispose()
