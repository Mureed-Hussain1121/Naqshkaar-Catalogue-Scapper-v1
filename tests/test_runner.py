"""run_scrape / reclean_store against PostgreSQL, with a fake habitt.com."""

import re
import time
from decimal import Decimal as D

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from catalogue.adapters.registry import get_adapter
from catalogue.cleaning import CategoryInfo, CleaningContext
from catalogue.core.runner import RunStats, judge_run, reclean_store, run_scrape
from catalogue.db import repository as repo
from catalogue.db.models import Product, ProductImage, ScrapeRun
from catalogue.db.models import RawProduct as RawRow
from catalogue.db.session import session_scope
from catalogue.seed import run_seed
from habitt_site import FakeHabitt, make_fetcher, read

OSBORNE = "/products/osborne-sofa-hld-24-1"


class World:
    def __init__(self, engine, config_dir):
        self.engine = engine
        self.config_dir = config_dir
        self.adapter = get_adapter("habitt", config_dir, category="Sofas")
        self.ctx = CleaningContext.from_config(config_dir, "habitt")
        self.outcomes = []

    def run(self, site=None, **kw):
        site = site or FakeHabitt()
        self.site = site
        kw.setdefault("complete", False)
        with make_fetcher(site) as fetcher:
            return run_scrape(
                engine=self.engine,
                adapter=self.adapter,
                fetcher=fetcher,
                ctx=self.ctx,
                max_images=6,
                progress=self.outcomes.append,
                **kw,
            )

    def products(self):
        with session_scope(self.engine) as s:
            rows = s.scalars(select(Product).order_by(Product.id)).all()
            s.expunge_all()
            return {p.source_product_id: p for p in rows}

    def count(self, model):
        with session_scope(self.engine) as s:
            return s.scalar(select(func.count()).select_from(model))


@pytest.fixture
def world(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
    return World(db, config_dir)


def modified(page: str, old: str, new: str) -> str:
    html = read(page)
    assert old in html
    return html.replace(old, new)


# ---------------------------------------------------------------- first run, second run


def test_first_run_saves_everything(world):
    result = world.run()
    st = result.stats
    assert (result.status, st.urls_found, st.new, st.updated, st.unchanged) == (
        "success",
        4,
        4,
        0,
        0,
    )
    assert (st.rejected, st.errors, st.flagged, st.raw_added, st.images_added) == (0, 0, 2, 4, 7)
    products = world.products()
    assert set(products) == {"osborne-sofa-hld-24-1", "rubic-sofa", "cloud-sofa", "lark-jsonld"}
    osborne = products["osborne-sofa-hld-24-1"]
    assert (osborne.price, osborne.width_cm, osborne.dimension_source, osborne.model_status) == (
        D("52260.00"),
        D("121.9"),
        "scraped_spec",
        "needs_model",
    )
    assert products["rubic-sofa"].dimension_source == "category_default"
    assert (world.count(RawRow), world.count(ProductImage)) == (4, 7)
    assert all(o.kind == "new" for o in world.outcomes)


def test_the_run_is_logged(world):
    result = world.run()
    with session_scope(world.engine) as s:
        run = s.get(ScrapeRun, result.run_id)
        assert (
            run.status,
            run.urls_found,
            run.products_new,
            run.products_updated,
            run.products_unchanged,
            run.products_failed,
            run.products_flagged,
        ) == ("success", 4, 4, 0, 0, 0, 2)
        assert run.finished_at is not None and run.started_at <= run.finished_at


def test_second_identical_run_changes_nothing(world):
    world.run()
    before = world.products()
    raw_rows, image_rows = world.count(RawRow), world.count(ProductImage)
    time.sleep(0.01)
    result = world.run()
    after = world.products()
    assert (result.stats.new, result.stats.updated, result.stats.unchanged) == (0, 0, 4)
    assert (world.count(RawRow), world.count(ProductImage)) == (
        raw_rows,
        image_rows,
    )  # no duplicates
    for key, product in after.items():
        assert product.updated_at == before[key].updated_at
        assert product.last_scraped_at > before[key].last_scraped_at
    assert world.count(Product) == 4 and world.count(ScrapeRun) == 2


# ---------------------------------------------------------------- changes


def test_a_price_change_updates_only_that_product(world):
    world.run()
    page = modified(
        "product_full.html",
        'product:price:amount" content="52260.0"',
        'product:price:amount" content="49999.0"',
    )
    result = world.run(FakeHabitt(overrides={OSBORNE: page}))
    assert (result.stats.updated, result.stats.unchanged, result.stats.raw_added) == (1, 3, 1)
    assert world.products()["osborne-sofa-hld-24-1"].price == D("49999.00")
    assert any(o.kind == "updated" and "price" in o.detail for o in world.outcomes)


def test_protected_data_survives_a_changed_page(world):
    world.run()
    pid = world.products()["osborne-sofa-hld-24-1"].id
    with session_scope(world.engine) as s:
        repo.set_dimensions(s, pid, D("125"), D("78"), D("92"))
        s.execute(
            text("UPDATE products SET model_status='generated', model3d_url='https://cdn/o.glb'")
        )
    new_main = modified("product_full.html", "20_33516a5d", "brand_new_main")
    world.run(FakeHabitt(overrides={OSBORNE: new_main}))
    p = world.products()["osborne-sofa-hld-24-1"]
    assert (p.width_cm, p.dimension_source, p.needs_review) == (
        D("125.0"),
        "manual",
        False,
    )  # hand-set size kept
    assert (p.model_status, p.model3d_url) == ("generated", "https://cdn/o.glb")
    assert p.needs_model_refresh is True  # the main image changed, so the 3D model must be rebuilt


def test_a_changed_primary_image_does_not_flag_products_still_waiting_for_a_model(world):
    world.run()
    new_main = modified("product_full.html", "20_33516a5d", "brand_new_main")
    result = world.run(FakeHabitt(overrides={OSBORNE: new_main}))
    assert result.stats.model_refresh_flagged == 0
    assert world.products()["osborne-sofa-hld-24-1"].needs_model_refresh is False


# ---------------------------------------------------------------- vanished products


def test_a_complete_healthy_run_deactivates_products_that_are_gone(world):
    world.run(complete=True)
    result = world.run(FakeHabitt(hide={"cloud-sofa"}), complete=True)
    assert (result.status, result.deactivated) == ("success", 1)
    products = world.products()
    assert products["cloud-sofa"].is_active is False and products["rubic-sofa"].is_active
    assert any("marked inactive" in n for n in result.notes)
    assert world.count(Product) == 4  # nothing is ever deleted


def test_a_returning_product_is_reactivated(world):
    world.run(complete=True)
    world.run(FakeHabitt(hide={"cloud-sofa"}), complete=True)
    result = world.run(complete=True)
    assert result.stats.updated == 1 and world.products()["cloud-sofa"].is_active


def test_an_incomplete_run_never_deactivates(world):
    world.run()
    result = world.run(FakeHabitt(hide={"cloud-sofa"}), complete=False)
    assert result.deactivated == 0 and all(p.is_active for p in world.products().values())


def test_a_run_that_finds_nothing_is_suspect_and_deactivates_nothing(world):
    world.run(complete=True)
    result = world.run(FakeHabitt(empty_collections=True), complete=True)
    assert result.status == "suspect" and result.stats.urls_found == 0 and result.deactivated == 0
    assert all(p.is_active for p in world.products().values())
    assert any("no products found" in n for n in result.notes)
    with session_scope(world.engine) as s:
        assert s.get(ScrapeRun, result.run_id).status == "suspect"


def test_a_run_with_many_failing_pages_is_suspect_and_deactivates_nothing(world):
    world.run(complete=True)
    broken = {"/products/osborne-sofa-hld-24-1", "/products/rubic-sofa", "/products/cloud-sofa"}
    result = world.run(FakeHabitt(broken=broken, hide=set()), complete=True)
    assert result.status == "suspect" and (result.stats.errors, result.stats.unchanged) == (3, 1)
    assert result.deactivated == 0 and all(p.is_active for p in world.products().values())


def test_a_product_that_is_listed_but_fails_to_load_is_not_deactivated(world):
    world.run(complete=True)
    result = world.run(
        FakeHabitt(broken={"/products/cloud-sofa"}), complete=True
    )  # 1 of 4 fails: healthy
    assert result.status == "success" and result.stats.errors == 1 and result.deactivated == 0
    assert world.products()["cloud-sofa"].is_active


def test_a_sudden_drop_in_the_product_count_is_suspect(world):
    world.run(complete=True)
    result = world.run(FakeHabitt(hide={"rubic-sofa", "cloud-sofa", "lark-jsonld"}), complete=True)
    assert result.status == "suspect" and result.deactivated == 0
    assert any("only 1 products" in n for n in result.notes)


# ---------------------------------------------------------------- failures


def test_unreadable_robots_txt_fails_the_run_and_logs_it(world):
    result = world.run(FakeHabitt(robots="User-agent: *\nDisallow: /collections/\n"), complete=True)
    assert (result.status, result.stats.urls_found, result.deactivated) == ("failed", 0, 0)
    assert any("robots.txt" in n for n in result.notes)
    with session_scope(world.engine) as s:
        run = s.get(ScrapeRun, result.run_id)
        assert run.status == "failed" and "robots.txt" in run.notes and run.finished_at is not None


def test_rejected_records_are_counted_and_keep_their_raw_data(world):
    broken = re.sub(
        r'<meta property="product:price:amount"[^>]*/>', "", read("product_no_dims.html")
    )
    broken = broken.replace("<p>Current price Rs.74,600</p>", "")
    result = world.run(FakeHabitt(overrides={"/products/rubic-sofa": broken}))
    assert (result.stats.rejected, result.stats.new) == (1, 3)
    assert "rubic-sofa" not in world.products()
    assert world.count(RawRow) == 4  # the raw record is saved even though the product is rejected
    assert any("rejected: missing_price" in n for n in result.notes)
    assert any(o.kind == "rejected" and "missing_price" in o.detail for o in world.outcomes)


def test_a_database_error_on_one_product_does_not_stop_the_run(world, monkeypatch):
    real = repo.save_product

    def flaky(session, store_id, clean, *args, **kwargs):
        if clean.source_product_id == "rubic-sofa":
            raise OperationalError("INSERT", {}, Exception("disk full"))
        return real(session, store_id, clean, *args, **kwargs)

    monkeypatch.setattr(repo, "save_product", flaky)
    result = world.run()
    assert (result.stats.new, result.stats.errors, result.status) == (3, 1, "success")
    assert "rubic-sofa" not in world.products() and "database error" in " ".join(
        o.detail for o in world.outcomes
    )


def test_an_unexpected_adapter_error_is_counted_not_fatal(world, monkeypatch):
    real = world.adapter.extract

    def explode(url, fetcher):
        if "cloud-sofa" in url:
            raise RuntimeError("selector blew up")
        return real(url, fetcher)

    monkeypatch.setattr(world.adapter, "extract", explode)
    result = world.run()
    assert (result.stats.new, result.stats.errors) == (3, 1)
    assert any("selector blew up" in o.detail for o in world.outcomes)


def test_a_store_that_was_never_seeded_gives_a_clear_error(db, config_dir):
    w = World(db, config_dir)
    with pytest.raises(repo.StoreNotFound, match="seed"):
        w.run()


def test_limit_is_respected(world):
    result = world.run(limit=2)
    assert (result.stats.urls_found, result.stats.new) == (2, 2)


# ---------------------------------------------------------------- judge_run (pure)


@pytest.mark.parametrize(
    "stats_kw,kw,status",
    [
        (dict(urls_found=10), {}, "success"),
        (dict(urls_found=0), {}, "suspect"),
        (dict(urls_found=10, rejected=2, errors=1), {}, "success"),  # exactly 30% is still fine
        (dict(urls_found=10, rejected=3, errors=1), {}, "suspect"),
        (dict(urls_found=4), dict(active_before=10, complete=True), "suspect"),
        (
            dict(urls_found=4),
            dict(active_before=10, complete=False),
            "success",
        ),  # partial runs may be small
        (dict(urls_found=5), dict(active_before=10, complete=True), "success"),
        (dict(urls_found=0), dict(discovery_error="robots"), "failed"),
    ],
)
def test_judge_run(stats_kw, kw, status):
    kw.setdefault("active_before", 0)
    kw.setdefault("complete", False)
    kw.setdefault("discovery_error", None)
    assert judge_run(RunStats(**stats_kw), **kw)[0] == status


# ---------------------------------------------------------------- reclean


def test_reclean_applies_new_rules_without_fetching_anything(world):
    world.run()
    before = world.products()
    requests_before = len(world.site.requests)
    sofas = world.ctx.categories["sofas"]
    world.ctx.categories["sofas"] = CategoryInfo(
        sofas.slug,
        sofas.name,
        sofas.placement_type,
        {"width": D(220), "depth": D(95), "height": D(88)},
    )
    time.sleep(0.01)
    stats = reclean_store(engine=world.engine, store_slug="habitt", ctx=world.ctx, max_images=6)
    after = world.products()
    assert len(world.site.requests) == requests_before  # no network at all
    assert stats.processed == 4 and stats.updated == 1 and stats.unchanged == 3
    assert (after["rubic-sofa"].width_cm, after["rubic-sofa"].depth_cm) == (D("220.0"), D("95.0"))
    assert all(
        after[k].last_scraped_at == before[k].last_scraped_at for k in after
    )  # a reclean is not a visit
    assert world.count(RawRow) == 4


def test_reclean_respects_manual_dimensions(world):
    world.run()
    with session_scope(world.engine) as s:
        repo.set_dimensions(s, world.products()["rubic-sofa"].id, D(190), D(85), D(84))
    sofas = world.ctx.categories["sofas"]
    world.ctx.categories["sofas"] = CategoryInfo(
        sofas.slug,
        sofas.name,
        sofas.placement_type,
        {"width": D(220), "depth": D(95), "height": D(88)},
    )
    stats = reclean_store(engine=world.engine, store_slug="habitt", ctx=world.ctx, max_images=6)
    p = world.products()["rubic-sofa"]
    assert (p.width_cm, p.dimension_source) == (D("190.0"), "manual") and stats.updated == 0


def test_reclean_uses_the_latest_raw_version_of_each_product(world):
    world.run()
    page = modified(
        "product_full.html",
        'product:price:amount" content="52260.0"',
        'product:price:amount" content="49999.0"',
    )
    world.run(FakeHabitt(overrides={OSBORNE: page}))
    assert world.count(RawRow) == 5
    with session_scope(world.engine) as s:
        s.execute(
            text("UPDATE products SET price=1 WHERE source_product_id='osborne-sofa-hld-24-1'")
        )
    stats = reclean_store(engine=world.engine, store_slug="habitt", ctx=world.ctx, max_images=6)
    assert stats.processed == 4 and world.products()["osborne-sofa-hld-24-1"].price == D("49999.00")


def test_a_complete_run_with_an_unreadable_category_page_deactivates_nothing(world, monkeypatch):
    """cloud-sofa really is missing from the listing, which on its own deactivates it (see
    test_a_complete_healthy_run_deactivates_products_that_are_gone). But a category page could
    not be read, so the run never saw part of the store and must not conclude anything is gone."""
    world.run(complete=True)
    real = world.adapter.discover_product_urls

    def discover(fetcher, *, limit=None):
        yield from real(fetcher, limit=limit)
        world.adapter.discovery_warnings.append(
            "Beds: https://habitt.com/collections/double-beds failed (HTTP 500 for ...); "
            "its products were not seen"
        )

    monkeypatch.setattr(world.adapter, "discover_product_urls", discover)
    result = world.run(FakeHabitt(hide={"cloud-sofa"}), complete=True)
    assert result.deactivated == 0 and world.products()["cloud-sofa"].is_active
    assert result.status == "suspect"  # exit code 3: a person should look at the broken page
    assert any("double-beds" in n for n in result.notes)
    assert any("could not be read" in n for n in result.notes)


def test_an_unexpected_error_while_saving_is_counted_not_fatal(world, monkeypatch):
    real = repo.save_product

    def broken(session, store_id, clean, *args, **kwargs):
        if clean.source_product_id == "rubic-sofa":
            raise ValueError("a value the database layer did not expect")
        return real(session, store_id, clean, *args, **kwargs)

    monkeypatch.setattr(repo, "save_product", broken)
    result = world.run()
    assert (result.stats.new, result.stats.errors, result.status) == (3, 1, "success")
    assert "rubic-sofa" not in world.products()
    assert any("ValueError" in o.detail for o in world.outcomes)


def test_a_run_interrupted_midway_is_closed_as_failed_not_left_running(world):
    """Ctrl+C (or any crash) must not leave a run row saying 'running' for ever."""

    class Interrupting(list):
        def append(self, outcome):
            raise KeyboardInterrupt

    world.outcomes = Interrupting()
    with pytest.raises(KeyboardInterrupt):
        world.run()
    with session_scope(world.engine) as s:
        run = s.scalars(select(ScrapeRun).order_by(ScrapeRun.id.desc())).first()
        assert run.status == "failed" and run.finished_at is not None
        assert run.notes.startswith("run aborted: KeyboardInterrupt")


def test_judge_run_treats_an_unreadable_category_page_as_suspect():
    stats = RunStats(urls_found=10, new=10)
    status, notes = judge_run(
        stats, active_before=10, complete=True, discovery_error=None,
        discovery_warnings=["Beds: ... failed"],
    )
    assert status == "suspect" and notes[0] == "Beds: ... failed"
    assert judge_run(stats, active_before=10, complete=True, discovery_error=None)[0] == "success"
