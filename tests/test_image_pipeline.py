"""Uploading pending images and recording the outcome (PostgreSQL test database)."""

from decimal import Decimal as D

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from catalogue.db import repository as repo
from catalogue.db.models import Product, ProductImage
from catalogue.db.session import session_scope
from catalogue.images import pipeline
from catalogue.schema import CleanProduct
from catalogue.seed import run_seed
from fake_cloudinary import BAD_REQUEST, UNAUTHORIZED, FakeCloudinary, make_service

URLS = ["https://habitt.com/a.jpg", "https://habitt.com/b.jpg", "https://habitt.com/c.jpg"]


@pytest.fixture
def world(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
        store_id = repo.get_store(s, "habitt").id
        cats = repo.category_ids(s)
    return db, store_id, cats


def make_clean(source_id="sofa-1", urls=URLS, **extra) -> CleanProduct:
    return CleanProduct(
        store_slug="habitt", source_product_id=source_id, source_url=f"https://habitt.com/products/{source_id}",
        product_url=f"https://habitt.com/products/{source_id}", title=f"Sofa {source_id}", price=D("45999.00"),
        category_slug="sofas", image_urls=list(urls), **extra,
    )  # fmt: skip


def add(world, clean=None, **kw):
    engine, store_id, cats = world
    with session_scope(engine) as s:
        return repo.save_product(s, store_id, clean or make_clean(**kw), cats, 6)


def rows(world):
    with session_scope(world[0]) as s:
        return list(
            s.scalars(select(ProductImage).order_by(ProductImage.product_id, ProductImage.position))
        )


def product(world, pid=1):
    with session_scope(world[0]) as s:
        p = s.get(Product, pid)
        s.expunge(p)
        return p


# ---------------------------------------------------------------- what is pending


def test_pending_lists_unuploaded_images_of_active_products_in_order(world):
    engine, store_id, _ = world
    add(world)
    add(world, source_id="sofa-2")
    with session_scope(engine) as s:
        s.execute(
            text("UPDATE product_images SET cloudinary_url='x' WHERE product_id=1 AND position=0")
        )
        pending = repo.pending_images(s)
    assert [(i.product_id, i.position) for i in pending] == [(1, 1), (1, 2), (2, 0), (2, 1), (2, 2)]
    assert pending[0].store_slug == "habitt" and pending[0].source_product_id == "sofa-1"


def test_pending_ignores_inactive_products_and_honours_filters(world):
    engine, store_id, _ = world
    add(world)
    add(world, source_id="sofa-2")
    with session_scope(engine) as s:
        s.execute(text("UPDATE products SET is_active=false WHERE id=1"))
    with session_scope(engine) as s:
        assert {i.product_id for i in repo.pending_images(s)} == {2}
        assert repo.pending_images(s, product_id=1) == []
        assert len(repo.pending_images(s, limit=2)) == 2
        assert repo.pending_images(s, store_slug="other") == []


def test_pending_skips_images_that_failed_too_often_unless_asked(world):
    engine, _, _ = world
    add(world, urls=URLS[:1])
    with session_scope(engine) as s:
        s.execute(text("UPDATE product_images SET upload_attempts=3"))
        assert repo.pending_images(s) == []
        assert len(repo.pending_images(s, include_failed=True)) == 1
        assert repo.image_status_counts(s) == {"uploaded": 0, "pending": 0, "gave_up": 1}


# ---------------------------------------------------------------- uploading


def test_upload_records_everything_and_a_second_pass_does_nothing(world):
    engine, _, _ = world
    add(world)
    fake = FakeCloudinary()
    service = make_service(fake)
    stats = pipeline.upload_for_product(engine, service, 1)
    assert (stats.uploaded, stats.failed, stats.aborted) == (3, 0, None)
    first = rows(world)[0]
    assert first.cloudinary_public_id.startswith("catalogue/habitt/sofa-1/0-")
    assert first.cloudinary_url.startswith("https://res.cloudinary.com/demo/image/upload/")
    assert (first.width_px, first.height_px, first.upload_attempts, first.last_upload_error) == (
        800,
        600,
        1,
        None,
    )
    again = pipeline.upload_for_product(engine, service, 1)
    assert (again.uploaded, again.failed) == (0, 0) and len(
        fake.calls
    ) == 3  # nothing was uploaded twice


def test_upload_pending_covers_every_product(world):
    engine, _, _ = world
    add(world)
    add(world, source_id="sofa-2")
    stats = pipeline.upload_pending(engine, make_service(FakeCloudinary()))
    assert stats.uploaded == 6
    with session_scope(engine) as s:
        assert repo.image_status_counts(s) == {"uploaded": 6, "pending": 0, "gave_up": 0}


def test_a_failed_image_is_remembered_and_does_not_stop_the_others(world):
    engine, _, _ = world
    add(world)
    fake = FakeCloudinary(fail={"b.jpg": BAD_REQUEST})
    stats = pipeline.upload_for_product(engine, make_service(fake), 1)
    assert (stats.uploaded, stats.failed) == (2, 1) and "b.jpg" in stats.errors[0]
    a, b, c = rows(world)
    assert a.cloudinary_url and c.cloudinary_url and b.cloudinary_url is None
    assert (b.upload_attempts, "Invalid image" in b.last_upload_error) == (1, True)


def test_failed_primary_flags_the_product_and_a_later_success_clears_it(world):
    engine, _, _ = world
    add(world)
    problem = [BAD_REQUEST]
    service = make_service(FakeCloudinary(fail={"a.jpg": problem}))
    pipeline.upload_for_product(engine, service, 1)
    p = product(world)
    assert p.needs_review and p.review_reasons == ["image_upload_failed"]
    pipeline.upload_for_product(engine, service, 1)  # the problem has cleared: a.jpg uploads now
    p = product(world)
    assert (p.needs_review, p.review_reasons) == (False, [])


def test_a_failed_secondary_image_does_not_flag_the_product(world):
    engine, _, _ = world
    add(world)
    pipeline.upload_for_product(
        engine, make_service(FakeCloudinary(fail={"c.jpg": BAD_REQUEST})), 1
    )
    assert product(world).review_reasons == [] and not product(world).needs_review


def test_clearing_the_image_warning_keeps_other_warnings(world):
    engine, _, _ = world
    add(world, needs_review=True, review_reasons=["unmapped_category"])
    service = make_service(FakeCloudinary(fail={"a.jpg": [BAD_REQUEST]}))
    pipeline.upload_for_product(engine, service, 1)
    assert product(world).review_reasons == ["unmapped_category", "image_upload_failed"]
    pipeline.upload_for_product(engine, service, 1)
    p = product(world)
    assert (p.review_reasons, p.needs_review) == (["unmapped_category"], True)


def test_an_image_is_given_up_after_three_attempts_until_asked_again(world):
    engine, _, _ = world
    add(world, urls=URLS[:1])
    fake = FakeCloudinary(fail={"a.jpg": BAD_REQUEST})
    service = make_service(fake)
    for _ in range(5):
        pipeline.upload_pending(engine, service)
    assert len(fake.calls) == 3 and rows(world)[0].upload_attempts == 3
    fake.fail.clear()
    assert pipeline.upload_pending(engine, service).uploaded == 0  # still skipped
    assert pipeline.upload_pending(engine, service, include_failed=True).uploaded == 1
    assert product(world).review_reasons == []


def test_rejected_credentials_stop_everything_and_record_nothing(world):
    engine, _, _ = world
    add(world)
    fake = FakeCloudinary(fail={"": UNAUTHORIZED})
    stats = pipeline.upload_pending(engine, make_service(fake))
    assert stats.aborted and "CLOUDINARY_API_SECRET" in stats.aborted
    assert (stats.uploaded, stats.failed, len(fake.calls)) == (
        0,
        0,
        1,
    )  # stopped at the first image
    assert all(r.upload_attempts == 0 for r in rows(world)) and product(world).review_reasons == []


def test_a_database_error_while_recording_is_counted_and_the_run_continues(world, monkeypatch):
    engine, _, _ = world
    add(world, urls=URLS[:2])
    real = repo.mark_image_uploaded
    calls = []

    def flaky(session, image_id, **kw):
        calls.append(image_id)
        if len(calls) == 1:
            raise OperationalError("UPDATE", {}, Exception("disk full"))
        return real(session, image_id, **kw)

    monkeypatch.setattr(repo, "mark_image_uploaded", flaky)
    fake = FakeCloudinary()
    stats = pipeline.upload_pending(engine, make_service(fake))
    assert (stats.uploaded, stats.failed) == (1, 1) and "database error" in stats.errors[0]
    # the next attempt finds the SAME asset again (deterministic id + no overwrite): nothing is duplicated
    monkeypatch.setattr(repo, "mark_image_uploaded", real)
    assert (
        pipeline.upload_pending(engine, make_service(fake)).uploaded == 1 and len(fake.assets) == 2
    )


# ---------------------------------------------------------------- warning survives re-scrapes


def test_the_image_warning_does_not_flap_between_scrapes(world):
    engine, _, _ = world
    add(world)
    service = make_service(FakeCloudinary(fail={"a.jpg": [BAD_REQUEST]}))
    pipeline.upload_for_product(engine, service, 1)
    assert product(world).review_reasons == ["image_upload_failed"]
    assert add(world).action == "unchanged"  # re-scraping the same page keeps the warning
    assert product(world).review_reasons == ["image_upload_failed"]
    pipeline.upload_for_product(engine, service, 1)
    assert add(world).action == "unchanged" and product(world).review_reasons == []


# ---------------------------------------------------------------- orphaned assets


def test_images_that_leave_a_product_are_reported_for_deletion(world):
    engine, store_id, cats = world
    add(world)
    fake = FakeCloudinary()
    service = make_service(fake)
    pipeline.upload_for_product(engine, service, 1)
    old_ids = {r.cloudinary_public_id for r in rows(world)}
    with session_scope(engine) as s:
        saved = repo.save_product(
            s, store_id, make_clean(urls=URLS[:2] + ["https://habitt.com/new.jpg"]), cats, 6
        )
    assert saved.images_removed == 1 and len(saved.removed_public_ids) == 1
    assert saved.removed_public_ids[0] in old_ids
    assert pipeline.delete_assets(service, saved.removed_public_ids) == 1
    assert saved.removed_public_ids[0] in fake.deleted
