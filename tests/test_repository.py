"""Saving to PostgreSQL: new / updated / unchanged, and the things that must never be overwritten."""

import time
from decimal import Decimal as D

import pytest
from sqlalchemy import func, select, text

from catalogue.db import repository as repo
from catalogue.db.models import Product, ProductImage, ScrapeRun
from catalogue.db.models import RawProduct as RawRow
from catalogue.db.session import session_scope
from catalogue.schema import CleanProduct, RawProduct
from catalogue.seed import run_seed


@pytest.fixture
def world(db, config_dir):
    """Seeded database; returns (engine, store_id, category ids)."""
    with session_scope(db) as s:
        run_seed(s, config_dir)
        store_id = repo.get_store(s, "habitt").id
        cats = repo.category_ids(s)
    return db, store_id, cats


def make_clean(**overrides) -> CleanProduct:
    base = dict(
        store_slug="habitt",
        source_product_id="sofa-1",
        source_url="https://habitt.com/products/sofa-1",
        product_url="https://habitt.com/products/sofa-1",
        title="Sofa One",
        price=D("45999.00"),
        category_slug="sofas",
        placement_type="floor",
        width_cm=D("200.0"),
        depth_cm=D("90.0"),
        height_cm=D("80.0"),
        dimension_source="scraped_spec",
        dimension_confidence="high",
        image_urls=["https://habitt.com/a.jpg", "https://habitt.com/b.jpg"],
    )
    base.update(overrides)
    return CleanProduct(**base)


def save(world, clean, **kw):
    engine, store_id, cats = world
    with session_scope(engine) as s:
        return repo.save_product(s, store_id, clean, cats, kw.pop("max_images", 6), **kw)


def product(world, source_id="sofa-1") -> Product:
    engine, store_id, _ = world
    with session_scope(engine) as s:
        p = s.scalar(select(Product).where(Product.source_product_id == source_id))
        s.expunge(p)
        return p


# ---------------------------------------------------------------- raw records


def test_save_raw_adds_a_row_only_when_the_content_changed(world):
    engine, store_id, _ = world
    raw = RawProduct(
        store_slug="habitt",
        source_url="https://habitt.com/products/x",
        source_product_id="x",
        title="A",
    )
    with session_scope(engine) as s:
        assert repo.save_raw(s, store_id, raw) is True
    with session_scope(engine) as s:
        before = s.scalar(select(RawRow.fetched_at))
        time.sleep(0.01)
        assert repo.save_raw(s, store_id, raw) is False  # identical content
    with session_scope(engine) as s:
        assert s.scalar(select(func.count()).select_from(RawRow)) == 1
        assert s.scalar(select(RawRow.fetched_at)) > before  # but 'fetched_at' was refreshed
        assert repo.save_raw(s, store_id, raw.model_copy(update={"title": "B"})) is True
    with session_scope(engine) as s:
        assert s.scalar(select(func.count()).select_from(RawRow)) == 2


def test_save_raw_without_a_source_id_uses_a_stable_id_from_the_url(world):
    engine, store_id, _ = world
    raw = RawProduct(store_slug="habitt", source_url="https://habitt.com/products/y?utm_source=x")
    with session_scope(engine) as s:
        repo.save_raw(s, store_id, raw)
    with session_scope(engine) as s:
        assert len(s.scalar(select(RawRow.source_product_id))) == 16


def test_raw_payload_round_trips(world):
    engine, store_id, _ = world
    raw = RawProduct(
        store_slug="habitt",
        source_url="https://habitt.com/products/x",
        source_product_id="x",
        spec_table={"Dimensions": "48 L × 30 W × 36 H Inches"},
        extra={"sku": "1"},
    )
    with session_scope(engine) as s:
        repo.save_raw(s, store_id, raw)
    with session_scope(engine) as s:
        assert RawProduct.model_validate(s.scalar(select(RawRow.payload))) == raw


# ---------------------------------------------------------------- new / unchanged / updated


def test_new_product_is_stored_with_defaults_and_its_category(world):
    result = save(world, make_clean(needs_review=True, review_reasons=["missing_description"]))
    p = product(world)
    assert (result.action, p.title, p.price, p.currency) == (
        "new",
        "Sofa One",
        D("45999.00"),
        "PKR",
    )
    assert (p.width_cm, p.dimension_source, p.placement_type) == (
        D("200.0"),
        "scraped_spec",
        "floor",
    )
    assert p.category_id == world[2]["sofas"] and p.is_active and p.last_scraped_at is not None
    assert (p.model_status, p.model3d_url, p.needs_model_refresh) == ("needs_model", None, False)
    assert p.review_reasons == ["missing_description"] and p.needs_review


def test_unchanged_product_only_gets_a_new_last_scraped_at(world):
    save(world, make_clean())
    first = product(world)
    time.sleep(0.01)
    result = save(world, make_clean())
    again = product(world)
    assert result.action == "unchanged" and result.changed == []
    assert again.last_scraped_at > first.last_scraped_at
    assert again.updated_at == first.updated_at  # nothing about the product changed


def test_changed_product_lists_exactly_what_changed(world):
    save(world, make_clean())
    first = product(world)
    time.sleep(0.01)
    result = save(world, make_clean(price=D("39999.00"), title="Sofa One (new name)"))
    p = product(world)
    assert result.action == "updated" and sorted(result.changed) == ["price", "title"]
    assert (p.price, p.title) == (D("39999.00"), "Sofa One (new name)")
    assert p.updated_at > first.updated_at


def test_decimal_values_are_compared_by_value(world):
    save(world, make_clean(price=D("45999")))
    assert save(world, make_clean(price=D("45999.00"))).action == "unchanged"


def test_same_source_id_in_another_store_is_a_different_product(world):
    engine, store_id, cats = world
    save(world, make_clean())
    with session_scope(engine) as s:
        other = s.scalar(
            text(
                "INSERT INTO stores (slug, name, base_url) VALUES ('other','Other','https://o.test') RETURNING id"
            )
        )
        assert repo.save_product(s, other, make_clean(), cats, 6).action == "new"
    with session_scope(engine) as s:
        assert s.scalar(select(func.count()).select_from(Product)) == 2


def test_a_category_change_is_an_update(world):
    save(world, make_clean())
    assert save(world, make_clean(category_slug="armchairs")).changed == ["category_id"]
    assert save(world, make_clean(category_slug=None)).changed == ["category_id"]
    assert product(world).category_id is None


def test_a_vanished_then_returning_product_is_reactivated(world):
    engine, store_id, _ = world
    save(world, make_clean())
    with session_scope(engine) as s:
        assert repo.mark_inactive(s, store_id, {"https://habitt.com/products/other"}) == 1
    assert product(world).is_active is False
    result = save(world, make_clean())
    assert (
        result.action == "updated" and result.changed == ["is_active"] and product(world).is_active
    )


# ---------------------------------------------------------------- protected data


def test_manual_dimensions_are_never_overwritten_and_their_warnings_disappear(world):
    engine, _, _ = world
    save(
        world,
        make_clean(
            dimension_source="category_default",
            dimension_confidence="low",
            needs_review=True,
            review_reasons=["dimension_from_category_default:width,depth,height"],
        ),
    )
    pid = product(world).id
    with session_scope(engine) as s:
        repo.set_dimensions(s, pid, D("210"), D("95"), D("82"))
    again = make_clean(
        width_cm=D("1"),
        dimension_source="category_default",
        dimension_confidence="low",
        needs_review=True,
        review_reasons=["dimension_from_category_default:width,depth,height"],
    )
    assert save(world, again).action == "unchanged"
    p = product(world)
    assert (p.width_cm, p.depth_cm, p.height_cm) == (D("210.0"), D("95.0"), D("82.0"))
    assert (p.dimension_source, p.dimension_confidence, p.needs_review, p.review_reasons) == (
        "manual",
        "high",
        False,
        [],
    )


def test_manual_dimensions_keep_other_warnings_alive(world):
    engine, _, _ = world
    save(world, make_clean())
    with session_scope(engine) as s:
        repo.set_dimensions(s, product(world).id, D("210"), D("95"), D("82"))
    save(
        world,
        make_clean(
            needs_review=True, review_reasons=["unmapped_category", "dimension_unit_assumed_cm"]
        ),
    )
    p = product(world)
    assert (
        p.review_reasons == ["unmapped_category"]
        and p.needs_review
        and p.dimension_source == "manual"
    )


def test_model_fields_are_never_touched_by_the_scraper(world):
    engine, _, _ = world
    save(world, make_clean())
    with session_scope(engine) as s:
        s.execute(
            text("UPDATE products SET model_status='verified', model3d_url='https://cdn/m.glb'")
        )
    save(world, make_clean(title="Renamed", price=D("1.00")))
    p = product(world)
    assert (p.model_status, p.model3d_url) == (
        "verified",
        "https://cdn/m.glb",
    ) and p.title == "Renamed"


@pytest.mark.parametrize(
    "status,expected",
    [
        ("needs_model", False),
        ("placeholder", True),
        ("generated", True),
        ("verified", True),
        ("failed", True),
    ],
)
def test_flag_model_refresh_only_when_a_model_exists_or_failed(world, status, expected):
    engine, _, _ = world
    save(world, make_clean())
    pid = product(world).id
    with session_scope(engine) as s:
        s.execute(text("UPDATE products SET model_status=:m"), {"m": status})
        assert repo.flag_model_refresh(s, pid) is expected
    assert product(world).needs_model_refresh is expected


def test_dimension_change_flags_a_refresh_only_for_products_that_have_a_model(world):
    engine, _, _ = world
    save(world, make_clean())
    assert (
        save(world, make_clean(width_cm=D("205.0"))).model_refresh_flagged is False
    )  # no model yet
    with session_scope(engine) as s:
        s.execute(text("UPDATE products SET model_status='generated'"))
    result = save(world, make_clean(width_cm=D("210.0")))
    assert result.model_refresh_flagged and product(world).needs_model_refresh


def test_primary_image_change_flags_a_refresh_but_other_image_changes_do_not(world):
    engine, _, _ = world
    save(world, make_clean())
    with session_scope(engine) as s:
        s.execute(text("UPDATE products SET model_status='generated'"))
    other = save(
        world, make_clean(image_urls=["https://habitt.com/a.jpg", "https://habitt.com/c.jpg"])
    )
    assert other.images_added == 1 and other.images_removed == 1 and not other.model_refresh_flagged
    swapped = save(
        world,
        make_clean(image_urls=["https://habitt.com/new-main.jpg", "https://habitt.com/c.jpg"]),
    )
    assert swapped.model_refresh_flagged and product(world).needs_model_refresh


def test_a_new_product_is_never_flagged_for_refresh(world):
    assert save(world, make_clean()).model_refresh_flagged is False


def test_reclean_mode_leaves_last_scraped_at_alone(world):
    save(world, make_clean())
    first = product(world).last_scraped_at
    time.sleep(0.01)
    save(world, make_clean(price=D("1.00")), touch_scraped_at=False)
    assert product(world).last_scraped_at == first


# ---------------------------------------------------------------- images


def images(world):
    engine, _, _ = world
    with session_scope(engine) as s:
        return [
            (i.source_url, i.position, i.is_primary)
            for i in s.scalars(select(ProductImage).order_by(ProductImage.position))
        ]


def test_images_are_stored_in_order_with_the_first_as_primary(world):
    save(world, make_clean(image_urls=["https://x/1.jpg", "https://x/2.jpg", "https://x/3.jpg"]))
    assert images(world) == [
        ("https://x/1.jpg", 0, True),
        ("https://x/2.jpg", 1, False),
        ("https://x/3.jpg", 2, False),
    ]


def test_image_sync_is_idempotent(world):
    save(world, make_clean())
    result = save(world, make_clean())
    assert (result.images_added, result.images_removed) == (0, 0) and len(images(world)) == 2


def test_images_are_capped_and_deduplicated(world):
    save(
        world,
        make_clean(
            image_urls=["https://x/1.jpg", "https://x/1.jpg", "https://x/2.jpg", "https://x/3.jpg"]
        ),
        max_images=2,
    )
    assert [i[0] for i in images(world)] == ["https://x/1.jpg", "https://x/2.jpg"]


def test_reordering_images_moves_the_primary_without_breaking_the_unique_rule(world):
    save(world, make_clean(image_urls=["https://x/1.jpg", "https://x/2.jpg"]))
    save(world, make_clean(image_urls=["https://x/2.jpg", "https://x/1.jpg"]))
    assert images(world) == [
        ("https://x/2.jpg", 0, True),
        ("https://x/1.jpg", 1, False),
    ]


def test_a_picture_that_stays_keeps_its_row_across_a_resync(world):
    """Re-scraping must not churn rows: a URL that is still listed keeps its id, so anything the
    3D studio recorded against that picture still points at the same picture."""
    engine, _, _ = world
    save(world, make_clean(image_urls=["https://habitt.com/a.jpg", "https://habitt.com/b.jpg"]))
    with session_scope(engine) as s:
        before = {
            i.source_url: i.id for i in s.scalars(select(ProductImage))
        }
    result = save(
        world,
        make_clean(
            image_urls=[
                "https://habitt.com/a.jpg",
                "https://habitt.com/c.jpg",
            ]
        ),
    )
    with session_scope(engine) as s:
        after = {i.source_url: i.id for i in s.scalars(select(ProductImage))}
    assert after["https://habitt.com/a.jpg"] == before["https://habitt.com/a.jpg"]
    assert "https://habitt.com/b.jpg" not in after
    assert (result.images_added, result.images_removed) == (1, 1)


# ---------------------------------------------------------------- inactive products


def test_mark_inactive_only_touches_unseen_active_products_of_that_store(world):
    engine, store_id, cats = world
    for n in (1, 2, 3):
        save(
            world,
            make_clean(
                source_product_id=f"p{n}",
                source_url=f"https://habitt.com/products/p{n}",
                product_url=f"https://habitt.com/products/p{n}",
            ),
        )
    with session_scope(engine) as s:
        other = s.scalar(
            text(
                "INSERT INTO stores (slug, name, base_url) VALUES ('o','O','https://o.test') RETURNING id"
            )
        )
        repo.save_product(s, other, make_clean(source_url="https://o.test/p"), cats, 6)
    with session_scope(engine) as s:
        assert repo.mark_inactive(s, store_id, {"https://habitt.com/products/p1"}) == 2
        assert (
            repo.mark_inactive(s, store_id, {"https://habitt.com/products/p1"}) == 0
        )  # already inactive
    with session_scope(engine) as s:
        states = dict(s.execute(select(Product.source_product_id, Product.is_active)).all())
    assert states == {"p1": True, "p2": False, "p3": False, "sofa-1": True}


def test_mark_inactive_with_nothing_seen_deactivates_nothing(world):
    engine, store_id, _ = world
    save(world, make_clean())
    with session_scope(engine) as s:
        assert repo.mark_inactive(s, store_id, set()) == 0
    assert product(world).is_active


# ---------------------------------------------------------------- run log


def test_run_log_lifecycle(world):
    engine, store_id, _ = world
    with session_scope(engine) as s:
        run_id = repo.start_run(s, store_id)
    with session_scope(engine) as s:
        run = s.get(ScrapeRun, run_id)
        assert (run.status, run.finished_at, run.urls_found) == ("running", None, 0)
        repo.finish_run(
            s,
            run_id,
            status="suspect",
            urls_found=10,
            new=1,
            updated=2,
            unchanged=3,
            failed=4,
            flagged=5,
            notes="x" * 5000,
        )
    with session_scope(engine) as s:
        run = s.get(ScrapeRun, run_id)
        assert (
            run.status,
            run.urls_found,
            run.products_new,
            run.products_updated,
            run.products_unchanged,
            run.products_failed,
            run.products_flagged,
        ) == ("suspect", 10, 1, 2, 3, 4, 5)
        assert run.finished_at is not None and len(run.notes) == 4000


def test_get_store_explains_how_to_fix_a_missing_store(db):
    with session_scope(db) as s, pytest.raises(repo.StoreNotFound, match="seed"):
        repo.get_store(s, "habitt")


# ---------------------------------------------------------------- manual dimensions and review list


@pytest.mark.parametrize("w,d,h", [(0, 90, 80), (200, -1, 80), (200, 90, 601), (200, 90, 0.4)])
def test_set_dimensions_rejects_impossible_values(world, w, d, h):
    engine, _, _ = world
    save(world, make_clean())
    with session_scope(engine) as s, pytest.raises(ValueError, match="between"):
        repo.set_dimensions(s, product(world).id, D(str(w)), D(str(d)), D(str(h)))


def test_set_dimensions_unknown_product(world):
    with session_scope(world[0]) as s, pytest.raises(LookupError):
        repo.set_dimensions(s, 999, D(1), D(1), D(1))


def test_set_dimensions_effects(world):
    engine, _, _ = world
    save(
        world,
        make_clean(
            needs_review=True, review_reasons=["dimension_unit_assumed_cm", "unmapped_category"]
        ),
    )
    with session_scope(engine) as s:
        s.execute(text("UPDATE products SET model_status='generated'"))
        p = repo.set_dimensions(s, product(world).id, D("210.04"), D("95"), D("82"))
        assert (p.width_cm, p.dimension_source, p.dimension_confidence) == (
            D("210.0"),
            "manual",
            "high",
        )
        assert (
            p.review_reasons == ["unmapped_category"] and p.needs_review and p.needs_model_refresh
        )


def test_set_dimensions_does_not_flag_refresh_when_there_is_no_model_yet(world):
    engine, _, _ = world
    save(world, make_clean())
    with session_scope(engine) as s:
        assert (
            repo.set_dimensions(s, product(world).id, D(200), D(90), D(80)).needs_model_refresh
            is False
        )


def test_list_needs_review(world):
    engine, store_id, cats = world
    for n, flagged in ((1, True), (2, True), (3, False)):
        save(
            world,
            make_clean(
                source_product_id=f"p{n}",
                source_url=f"https://habitt.com/products/p{n}",
                product_url=f"https://habitt.com/products/p{n}",
                needs_review=flagged,
                review_reasons=["x"] if flagged else [],
            ),
        )
    with session_scope(engine) as s:
        s.execute(text("UPDATE products SET is_active=false WHERE source_product_id='p1'"))
    with session_scope(engine) as s:
        rows = repo.list_needs_review(s)
        assert [(p.source_product_id, slug) for p, slug in rows] == [("p2", "habitt")]
        assert repo.list_needs_review(s, "nonexistent") == []


@pytest.mark.parametrize(
    "reason,expected",
    [
        ("dimension_from_category_default:width,depth", True),
        ("dimensions_missing:width", True),
        ("multiple_dimension_sets", True),
        ("dimension_unit_assumed_cm", True),
        ("unmapped_category", False),
        ("missing_description", False),
        ("multiple_prices_in_field", False),
    ],
)
def test_is_dimension_reason(reason, expected):
    assert repo.is_dimension_reason(reason) is expected


def test_a_change_in_the_pictures_alone_counts_as_an_update(world):
    save(world, make_clean())
    first = product(world)
    time.sleep(0.01)
    result = save(
        world, make_clean(image_urls=["https://habitt.com/a.jpg", "https://habitt.com/new.jpg"])
    )
    assert (result.action, result.changed) == ("updated", ["images"])
    assert product(world).updated_at > first.updated_at
    assert (
        save(
            world, make_clean(image_urls=["https://habitt.com/a.jpg", "https://habitt.com/new.jpg"])
        ).action
        == "unchanged"
    )
