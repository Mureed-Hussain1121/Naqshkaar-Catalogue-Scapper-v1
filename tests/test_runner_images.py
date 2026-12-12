"""Image uploads inside a scrape run (fake habitt.com + fake Cloudinary + PostgreSQL)."""

import pytest
from sqlalchemy import func, select

from catalogue.db.models import Product, ProductImage
from catalogue.db.session import session_scope
from catalogue.seed import run_seed
from fake_cloudinary import BAD_REQUEST, UNAUTHORIZED, FakeCloudinary, make_service
from habitt_site import FakeHabitt
from test_runner import OSBORNE, World, modified


@pytest.fixture
def world(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
    return World(db, config_dir)


def images(world):
    with session_scope(world.engine) as s:
        return list(s.scalars(select(ProductImage).order_by(ProductImage.id)))


def test_images_are_uploaded_right_after_each_product_is_saved(world):
    fake = FakeCloudinary()
    result = world.run(image_service=make_service(fake))
    assert (result.status, result.stats.images_uploaded, result.stats.images_failed) == (
        "success",
        7,
        0,
    )
    assert len(fake.calls) == 7 and all(
        i.cloudinary_url and i.upload_attempts == 1 for i in images(world)
    )
    assert any("3 image(s) uploaded" in o.detail for o in world.outcomes)


def test_a_second_run_uploads_nothing_again(world):
    fake = FakeCloudinary()
    service = make_service(fake)
    world.run(image_service=service)
    result = world.run(image_service=service)
    assert (result.stats.unchanged, result.stats.images_uploaded) == (4, 0) and len(fake.calls) == 7


def test_without_cloudinary_images_stay_pending_and_nothing_is_flagged(world):
    result = world.run()
    assert result.stats.images_uploaded == 0
    assert all(i.cloudinary_url is None and i.upload_attempts == 0 for i in images(world))
    assert all(
        not p.review_reasons or "image_upload_failed" not in p.review_reasons
        for p in world.products().values()
    )


def test_images_pending_from_an_earlier_run_are_uploaded_once_cloudinary_is_configured(world):
    world.run()  # no Cloudinary yet
    fake = FakeCloudinary()
    result = world.run(image_service=make_service(fake))
    assert (result.stats.unchanged, result.stats.images_uploaded) == (4, 7)


def test_a_failed_image_never_fails_the_product_or_the_run(world):
    fake = FakeCloudinary(fail={"cloud_1": BAD_REQUEST})
    result = world.run(image_service=make_service(fake))
    st = result.stats
    assert (result.status, st.new, st.images_uploaded, st.images_failed) == ("success", 4, 6, 1)
    assert any("retry later with: upload-images" in n for n in result.notes)
    assert any("FAILED" in o.detail for o in world.outcomes)
    cloud = world.products()["cloud-sofa"]  # its only (primary) image failed
    assert cloud.needs_review and "image_upload_failed" in cloud.review_reasons
    assert "image_upload_failed" not in world.products()["rubic-sofa"].review_reasons


def test_the_next_run_retries_and_clears_the_warning(world):
    fake = FakeCloudinary(fail={"cloud_1": [BAD_REQUEST]})
    service = make_service(fake)
    world.run(image_service=service)
    result = world.run(image_service=service)
    assert (result.stats.unchanged, result.stats.images_uploaded, result.stats.images_failed) == (
        4,
        1,
        0,
    )
    assert "image_upload_failed" not in world.products()["cloud-sofa"].review_reasons


def test_rejected_credentials_stop_uploading_but_not_scraping(world):
    fake = FakeCloudinary(fail={"": UNAUTHORIZED})
    result = world.run(image_service=make_service(fake))
    assert (result.status, result.stats.new, result.stats.images_uploaded) == ("success", 4, 0)
    assert len(fake.calls) == 1  # one try, then uploading stopped for the rest of the run
    assert any("image uploads stopped" in n and "CLOUDINARY_API_SECRET" in n for n in result.notes)
    with session_scope(world.engine) as s:
        assert s.scalar(select(func.count()).select_from(Product)) == 4


def test_a_picture_that_left_the_product_is_deleted_from_cloudinary(world):
    fake = FakeCloudinary()
    service = make_service(fake)
    world.run(image_service=service)
    old = next(
        i.cloudinary_public_id
        for i in images(world)
        if i.source_url.endswith("2_b7080bf0.jpg?v=1759496875")
    )
    swapped = modified("product_full.html", "2_b7080bf0", "brand_new_picture")
    result = world.run(FakeHabitt(overrides={OSBORNE: swapped}), image_service=service)
    assert (result.stats.updated, result.stats.images_uploaded, result.stats.assets_deleted) == (
        1,
        1,
        1,
    )
    assert old in fake.deleted and old not in fake.assets
    assert sum(1 for i in images(world) if i.cloudinary_url) == 7
