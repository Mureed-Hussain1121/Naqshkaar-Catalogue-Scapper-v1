"""CLI: upload-test, upload-images, scrape with/without images, db-check image counts."""

import pytest
from sqlalchemy import text
from typer.testing import CliRunner

from catalogue import cli
from catalogue.cli import app
from catalogue.db.session import session_scope
from fake_cloudinary import BAD_REQUEST, UNAUTHORIZED, FakeCloudinary, make_service

runner = CliRunner()
SCRAPE = ["scrape", "habitt", "--limit", "10", "--category", "Sofas"]


@pytest.fixture
def fake(monkeypatch):
    f = FakeCloudinary()
    monkeypatch.setattr(cli, "build_image_service", lambda: make_service(f))
    return f


# ---------------------------------------------------------------- upload-test


def test_upload_test_without_credentials_explains_what_to_do(cli_db):
    result = runner.invoke(app, ["upload-test", "https://habitt.com/a.jpg"])
    assert (
        result.exit_code == 2
        and "CLOUDINARY_API_SECRET" in result.output
        and "not configured" in result.output
    )


def test_upload_test_prints_the_urls_to_check(cli_db, fake):
    result = runner.invoke(app, ["upload-test", "https://habitt.com/a.jpg"])
    assert result.exit_code == 0, result.output
    assert "Uploaded OK (800x600px): catalogue/_test/upload-test" in result.output
    assert "c_fill,w_300,h_300,f_auto,q_auto" in result.output and "c_limit,w_800" in result.output
    assert fake.calls[0]["overwrite"] is True  # the test image is replaced each time


@pytest.mark.parametrize(
    "problem,text_", [(UNAUTHORIZED, "refused our credentials"), (BAD_REQUEST, "refused the image")]
)
def test_upload_test_reports_failures(cli_db, fake, problem, text_):
    fake.fail = {"": problem}
    result = runner.invoke(app, ["upload-test", "https://habitt.com/a.jpg"])
    assert result.exit_code == 1 and text_ in result.output


# ---------------------------------------------------------------- scrape


def test_scrape_uploads_images_and_reports_it(cli_db, fake):
    first = runner.invoke(app, SCRAPE)
    assert first.exit_code == 0, first.output
    assert (
        "image(s) uploaded" in first.output
        and "Cloudinary: 7 uploaded, 0 failed, 0 old image(s) deleted." in first.output
    )
    second = runner.invoke(app, SCRAPE)
    assert "Cloudinary: 0 uploaded, 0 failed" in second.output and len(fake.calls) == 7


def test_scrape_without_credentials_warns_but_still_saves(cli_db):
    result = runner.invoke(app, SCRAPE)
    assert (
        result.exit_code == 0
        and "Cloudinary is not configured" in result.output
        and "upload-images" in result.output
    )
    assert "4 new" in result.output and "Cloudinary:" not in result.output


def test_scrape_no_images_flag(cli_db, fake):
    result = runner.invoke(app, [*SCRAPE, "--no-images"])
    assert result.exit_code == 0 and fake.calls == [] and "Cloudinary" not in result.output


def test_scrape_reports_failed_uploads_and_rejected_credentials(cli_db, fake):
    fake.fail = {"": UNAUTHORIZED}
    result = runner.invoke(app, SCRAPE)
    assert result.exit_code == 0 and "image uploads stopped" in result.output


# ---------------------------------------------------------------- upload-images


def test_upload_images_uploads_what_a_no_images_run_left_pending(cli_db, fake):
    runner.invoke(app, [*SCRAPE, "--no-images"])
    result = runner.invoke(app, ["upload-images"])
    assert result.exit_code == 0, result.output
    assert "Before: 0 uploaded, 7 pending, 0 gave up." in result.output
    assert (
        "Uploaded 7, failed 0." in result.output
        and "After: 7 uploaded, 0 pending, 0 gave up." in result.output
    )
    assert "Uploaded 0, failed 0." in runner.invoke(app, ["upload-images"]).output  # safe to repeat


def test_upload_images_limit_and_store_filter(cli_db, fake):
    runner.invoke(app, [*SCRAPE, "--no-images"])
    assert "Uploaded 2, failed 0." in runner.invoke(app, ["upload-images", "--limit", "2"]).output
    assert (
        "Uploaded 0, failed 0." in runner.invoke(app, ["upload-images", "--store", "other"]).output
    )
    assert (
        "Uploaded 5, failed 0." in runner.invoke(app, ["upload-images", "--store", "habitt"]).output
    )


def test_upload_images_lists_failures_and_gives_up_after_three_tries(cli_db, fake):
    runner.invoke(app, [*SCRAPE, "--no-images"])
    fake.fail = {"cloud_1": BAD_REQUEST}
    first = runner.invoke(app, ["upload-images"])
    assert "Uploaded 6, failed 1." in first.output and "cloud_1" in first.output
    runner.invoke(app, ["upload-images"])
    third = runner.invoke(app, ["upload-images"])
    assert (
        "After: 6 uploaded, 0 pending, 1 gave up." in third.output
        and "--include-failed" in third.output
    )
    fake.fail.clear()
    assert "Uploaded 0, failed 0." in runner.invoke(app, ["upload-images"]).output
    retried = runner.invoke(app, ["upload-images", "--include-failed"])
    assert (
        "Uploaded 1, failed 0." in retried.output
        and "After: 7 uploaded, 0 pending, 0 gave up." in retried.output
    )


def test_upload_images_without_credentials(cli_db):
    result = runner.invoke(app, ["upload-images"])
    assert result.exit_code == 2 and "Nothing was uploaded" in result.output


def test_upload_images_with_rejected_credentials_exits_with_1(cli_db, fake):
    runner.invoke(app, [*SCRAPE, "--no-images"])
    fake.fail = {"": UNAUTHORIZED}
    result = runner.invoke(app, ["upload-images"])
    assert result.exit_code == 1 and "refused our credentials" in result.output
    with session_scope() as s:
        assert s.scalar(text("SELECT count(*) FROM product_images WHERE upload_attempts > 0")) == 0


def test_failed_primary_shows_up_in_the_review_list(cli_db, fake):
    fake.fail = {"cloud_1": BAD_REQUEST}
    runner.invoke(app, SCRAPE)
    listing = runner.invoke(app, ["list-needs-review"]).output
    assert "Cloud Sofa" in listing and "image_upload_failed" in listing


# ---------------------------------------------------------------- db-check


def test_db_check_shows_image_counts(cli_db, fake):
    runner.invoke(app, [*SCRAPE, "--no-images"])
    assert "Images: uploaded=0, pending=7, gave_up=0" in runner.invoke(app, ["db-check"]).output
    runner.invoke(app, ["upload-images"])
    assert "Images: uploaded=7, pending=0, gave_up=0" in runner.invoke(app, ["db-check"]).output
