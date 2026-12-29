"""A category chosen by a person (set-category) survives every later scrape and reclean, and drives
placement and default sizes. PostgreSQL test database, fake habitt.com."""

from decimal import Decimal as D

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from catalogue.adapters.registry import get_adapter
from catalogue.cleaning import CleaningContext
from catalogue.cli import app
from catalogue.core.runner import reclean_store, run_scrape
from catalogue.db import repository as repo
from catalogue.db.models import Category, Product
from catalogue.db.session import session_scope
from catalogue.seed import run_seed
from habitt_site import FakeHabitt, make_fetcher, read

RUBIC = "/products/rubic-sofa"  # a fixture page with NO dimensions, so sizes come from defaults


def chair_site() -> FakeHabitt:
    """habitt.com, but 'Rubic Sofa' is called 'Rubic Chair' while still listed under Sofas."""
    return FakeHabitt(
        overrides={RUBIC: read("product_no_dims.html").replace("Rubic Sofa", "Rubic Chair")}
    )


@pytest.fixture
def world(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
    ctx = CleaningContext.from_config(config_dir, "habitt")
    adapter = get_adapter("habitt", config_dir, category="Sofas")

    def scrape(site=None):
        with make_fetcher(site or chair_site()) as fetcher:
            return run_scrape(engine=db, adapter=adapter, fetcher=fetcher, ctx=ctx, max_images=6)

    def rubic() -> tuple[Product, str]:
        with session_scope(db) as s:
            p = s.scalar(select(Product).where(Product.source_product_id == "rubic-sofa"))
            slug = s.scalar(select(Category.slug).where(Category.id == p.category_id))
            s.expunge(p)
            return p, slug

    return db, ctx, scrape, rubic


def size(p: Product) -> tuple:
    return (p.width_cm, p.depth_cm, p.height_cm, p.dimension_source)


def test_the_whole_journey_flag_then_fix_then_the_fix_survives(world):
    engine, ctx, scrape, rubic = world

    scrape()
    p, slug = rubic()
    assert slug == "sofa" and p.category_source == "scraped"
    assert "category_conflict:armchair" in p.review_reasons
    assert size(p) == (D("200.0"), D("90.0"), D("85.0"), "category_default")  # a sofa's defaults

    with session_scope(engine) as s:
        repo.set_category(s, p.id, "armchair")
    p, slug = rubic()
    assert (slug, p.category_source, p.placement_type) == ("armchair", "manual", "floor")
    assert not any(r.startswith("category_conflict") for r in p.review_reasons)

    scrape()  # the store still lists it under Sofas
    p, slug = rubic()
    assert (slug, p.category_source) == ("armchair", "manual")
    assert size(p) == (D("80.0"), D("85.0"), D("85.0"), "category_default")  # an armchair's now
    assert not any(r.startswith("category_conflict") for r in p.review_reasons)
    assert any(r.startswith("dimension_from_category_default") for r in p.review_reasons)

    reclean_store(engine=engine, store_slug="habitt", ctx=ctx, max_images=6)
    p, slug = rubic()
    assert (slug, p.category_source, p.width_cm) == ("armchair", "manual", D("80.0"))


def test_set_category_only_accepts_categories_a_product_can_be_filed_under(world):
    engine, _, scrape, rubic = world
    scrape()
    p, _ = rubic()
    with session_scope(engine) as s:
        with pytest.raises(ValueError, match="not a category a product can be filed under"):
            repo.set_category(s, p.id, "living-room")  # a room, not a leaf
        with pytest.raises(ValueError, match="armchair"):  # the message lists the valid ones
            repo.set_category(s, p.id, "chairs")
        with pytest.raises(LookupError):
            repo.set_category(s, 999999, "armchair")


def test_set_category_keeps_the_review_reasons_that_are_not_about_the_category(world):
    engine, _, scrape, rubic = world
    scrape()
    p, _ = rubic()
    with session_scope(engine) as s:
        repo.set_category(s, p.id, "armchair")
    p, _ = rubic()
    assert p.needs_review and any(
        r.startswith("dimension_from_category_default") for r in p.review_reasons
    )


def test_the_cli_files_the_product_and_recomputes_its_size_at_once(cli_db, monkeypatch):
    from catalogue import cli

    site = chair_site()
    monkeypatch.setattr(
        cli,
        "build_fetcher",
        lambda delay=None, cache=None, **options: make_fetcher(site, **options),
    )
    runner = CliRunner()
    assert (
        runner.invoke(app, ["scrape", "habitt", "--limit", "10", "--category", "Sofas"]).exit_code
        == 0
    )
    listed = runner.invoke(app, ["list-needs-review"])
    assert (
        "category_conflict:armchair" in listed.output
        and "set-category <id> <slug>" in listed.output
    )
    rubic_id = next(
        line.split()[0].lstrip("#") for line in listed.output.splitlines() if "Rubic Chair" in line
    )

    result = runner.invoke(app, ["set-category", rubic_id, "armchair"])
    assert result.exit_code == 0, result.output
    assert "category armchair (manual)" in result.output
    assert "80.0 x 85.0 x 85.0 cm (category_default)" in result.output  # recomputed immediately

    bad = runner.invoke(app, ["set-category", rubic_id, "lounge"])
    assert bad.exit_code == 2 and "not a category a product can be filed under" in bad.output
