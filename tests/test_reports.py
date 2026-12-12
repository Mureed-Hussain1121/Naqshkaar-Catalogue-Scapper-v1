"""Quality report numbers against a hand-built catalogue (PostgreSQL test database)."""

import time
from datetime import datetime
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from catalogue import reports
from catalogue.db import repository as repo
from catalogue.db.session import session_scope
from catalogue.schema import CleanProduct
from catalogue.seed import run_seed


@pytest.fixture
def world(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
        store_id = repo.get_store(s, "habitt").id
        cats = repo.category_ids(s)
    return db, store_id, cats


def add(
    world,
    sid,
    title,
    category,
    price,
    *,
    conf="high",
    source="scraped_spec",
    urls=("https://h/a.jpg",),
    reasons=(),
    dims=(200, 90, 80),
):
    engine, store_id, cats = world
    w, d, h = dims if dims else (None, None, None)
    clean = CleanProduct(
        store_slug="habitt", source_product_id=sid, source_url=f"https://habitt.com/products/{sid}",
        product_url=f"https://habitt.com/products/{sid}", title=title, price=D(str(price)), category_slug=category,
        width_cm=w, depth_cm=d, height_cm=h, dimension_source=source if dims else None,
        dimension_confidence=conf if dims else None, image_urls=list(urls), needs_review=bool(reasons),
        review_reasons=list(reasons),
    )  # fmt: skip
    with session_scope(engine) as s:
        return repo.save_product(s, store_id, clean, cats, 6).product_id


@pytest.fixture
def catalogue(world):
    """6 sofas (one with an absurd price), 2 beds, 1 unmapped, 1 cheap rug, 1 inactive product."""
    engine, store_id, _ = world
    sofas = [
        add(world, "s1", "Sofa 1", "sofas", 50000),
        add(world, "s2", "Sofa 2", "sofas", 52000, conf="medium", source="parsed_text"),
        add(
            world,
            "s3",
            "Sofa 3",
            "sofas",
            48000,
            conf="low",
            source="category_default",
            reasons=["dimension_from_category_default:width,depth,height"],
        ),
        add(world, "s4", "Sofa 4", "sofas", 55000),
        add(world, "s5", "Sofa 5", "sofas", 51000, urls=()),
        add(world, "s6", "Sofa 6 (typo in price)", "sofas", 2500000),
    ]
    add(world, "b1", "Bed 1", "beds", 90000)
    add(
        world,
        "b2",
        "Bed 2",
        "beds",
        95000,
        dims=None,
        reasons=["dimensions_missing:width,depth,height"],
    )
    add(
        world,
        "u1",
        "Mystery item",
        None,
        1500,
        reasons=["unmapped_category", "missing_description"],
    )
    add(world, "r1", "Cheap rug", "rugs", 50)
    gone = add(world, "x1", "Discontinued", "sofas", 40000)
    with session_scope(engine) as s:
        s.execute(text("UPDATE products SET is_active=false WHERE id=:i"), {"i": gone})
        # s1's main picture is on Cloudinary, s2's is not; one product is waiting for a model refresh
        s.execute(
            text(
                "UPDATE product_images SET cloudinary_url='https://res.cloudinary.com/x.jpg' WHERE product_id=:i"
            ),
            {"i": sofas[0]},
        )
        s.execute(
            text(
                "UPDATE products SET model_status='generated', needs_model_refresh=true WHERE id=:i"
            ),
            {"i": sofas[0]},
        )
    return world


def collect(world, store=None):
    with session_scope(world[0]) as s:
        return reports.collect_quality(s, store)


def test_overview_counts(catalogue):
    o = collect(catalogue).overview
    assert (o["active"], o["inactive"], o["needs_review"], o["unmapped"]) == (10, 1, 3, 1)


def test_categories_with_price_statistics(catalogue):
    rows = {r["category"]: r for r in collect(catalogue).categories}
    sofas = rows["Sofas"]
    assert (sofas["products"], sofas["price_min"], sofas["price_max"]) == (
        6,
        D("48000.00"),
        D("2500000.00"),
    )
    assert float(sofas["price_median"]) == 51500.0
    assert rows["(unmapped)"]["products"] == 1 and rows["Beds"]["products"] == 2
    assert "Discontinued" not in str(rows)  # inactive products are not counted
    assert sum(r["products"] for r in rows.values()) == 10


def test_suspicious_prices_flag_outliers_and_absurdly_low_prices(catalogue):
    flagged = {r["title"]: r for r in collect(catalogue).suspicious_prices}
    assert set(flagged) == {"Sofa 6 (typo in price)", "Cheap rug"}
    assert (
        flagged["Sofa 6 (typo in price)"]["category"] == "Sofas"
        and float(flagged["Sofa 6 (typo in price)"]["median"]) == 51500.0
    )


def test_small_categories_are_not_judged_against_a_median(catalogue):
    # beds: two very different prices would look odd, but there are fewer than 5 products
    assert "Bed 2" not in {r["title"] for r in collect(catalogue).suspicious_prices}


def test_dimension_confidence_and_source_distribution(catalogue):
    r = collect(catalogue)
    assert {x["level"]: x["products"] for x in r.confidence} == {
        "high": 7,
        "medium": 1,
        "low": 1,
        "none": 1,
    }
    assert [x["level"] for x in r.confidence] == [
        "high",
        "medium",
        "low",
        "none",
    ]  # fixed, readable order
    assert {x["source"]: x["products"] for x in r.sources}["category_default"] == 1
    sofas = next(x for x in r.confidence_by_category if x["category"] == "Sofas")
    assert (sofas["products"], sofas["medium"], sofas["low"]) == (6, 1, 1)
    beds = next(x for x in r.confidence_by_category if x["category"] == "Beds")
    assert (beds["high"], beds["none"]) == (1, 1)


def test_image_coverage(catalogue):
    i = collect(catalogue).images
    assert (i["products"], i["without_images"], i["with_primary"], i["primary_uploaded"]) == (
        10,
        1,
        9,
        1,
    )
    assert float(i["avg_images"]) == pytest.approx(
        0.9
    )  # nine products have one picture, one has none


def test_review_reasons_are_counted_without_their_details(catalogue):
    assert {r["reason"]: r["products"] for r in collect(catalogue).reasons} == {
        "dimension_from_category_default": 1,
        "dimensions_missing": 1,
        "missing_description": 1,
        "unmapped_category": 1,
    }


def test_model_queue(catalogue):
    models = {m["status"]: m for m in collect(catalogue).models}
    assert models["generated"]["refresh_requested"] == 1 and models["needs_model"]["products"] == 9


def test_runs_and_the_changes_made_by_the_latest_one(catalogue):
    engine, store_id, cats = catalogue
    with session_scope(engine) as s:
        run_id = repo.start_run(s, store_id)
    time.sleep(0.02)
    add(catalogue, "n1", "Brand new sofa", "sofas", 60000)  # appears during the latest run
    add(catalogue, "s1", "Sofa 1 renamed", "sofas", 50000)  # changes during the latest run
    with session_scope(engine) as s:
        repo.finish_run(
            s,
            run_id,
            status="suspect",
            urls_found=7,
            new=1,
            updated=1,
            unchanged=5,
            failed=0,
            flagged=2,
            notes="found only 7 products",
        )
    r = collect(catalogue)
    assert r.runs[0]["id"] == run_id and (
        r.runs[0]["status"],
        r.runs[0]["urls_found"],
        r.runs[0]["new"],
    ) == ("suspect", 7, 1)
    (change,) = r.latest_run_changes
    assert (
        change["store"],
        change["run_id"],
        change["new_products"],
        change["updated_products"],
    ) == ("habitt", run_id, 1, 1)


def test_store_filter(catalogue):
    assert collect(catalogue, "habitt").overview["active"] == 10
    other = collect(catalogue, "nonexistent")
    assert other.overview["active"] == 0 and other.categories == []


# ---------------------------------------------------------------- Markdown


def test_markdown_contains_every_section_and_the_key_numbers(catalogue):
    md = reports.render_markdown(collect(catalogue), datetime(2026, 12, 3, 10, 30))
    for heading in (
        "# Catalogue quality report",
        "## 1. Overview",
        "## 2. Products and prices by category",
        "## 3. Dimensions",
        "## 4. Images",
        "## 5. Review queue",
        "## 6. 3D pipeline queue",
        "## 7. Latest runs",
    ):
        assert heading in md
    assert "Generated 2026-12-03 10:30 for all stores" in md
    assert "| Sofas | 6 | 48,000 | 51,500 | 2,500,000 |" in md
    assert "Sofa 6 (typo in price)" in md and "Cheap rug" in md
    assert "| Active | 10 | 100% |" in md and "| Need review | 3 | 30% |" in md
    assert "| unmapped_category | 1 |" in md


def test_markdown_for_an_empty_catalogue_explains_what_to_do(world):
    md = reports.render_markdown(collect(world), datetime(2026, 12, 3))
    assert "No active products yet" in md and "scrape habitt" in md and "## 2." not in md


def test_helpers():
    assert reports._pct(1, 3) == "33%" and reports._pct(0, 0) == "-"
    assert reports._money(None) == "-" and reports._money(D("1234567.5")) == "1,234,568"
    assert reports._table(["a"], []) == "_none_\n"
