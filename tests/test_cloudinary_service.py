import pytest
from cloudinary import exceptions as cx

from catalogue.config import Settings
from catalogue.images.cloudinary_service import (
    CloudinaryConfigError,
    CloudinaryService,
    ImageUploadError,
    medium_url,
    public_id_for,
    thumbnail_url,
    transform_url,
)
from fake_cloudinary import FakeCloudinary, make_service

URL = "https://habitt.com/cdn/shop/files/x.jpg?v=1"
HASH = "abcdef1234567890" * 4


# ---------- public ids and URLs ----------


def test_public_id_is_deterministic_and_unique_per_picture():
    a = public_id_for("habitt", "osborne-sofa", 0, HASH)
    assert (
        a
        == "catalogue/habitt/osborne-sofa/0-abcdef12"
        == public_id_for("habitt", "osborne-sofa", 0, HASH)
    )
    assert a != public_id_for(
        "habitt", "osborne-sofa", 0, "1" * 64
    )  # a different picture at the same position
    assert public_id_for("habitt", "osborne-sofa", 1, HASH) != a


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("osborne sofa/24?x#y", "osborne_sofa_24_x_y"),
        ("a%20b", "a_20b"),
        ("../../etc", "etc"),
        ("***", "x"),
    ],
)
def test_public_id_parts_are_made_safe(raw, expected):
    assert public_id_for("habitt", raw, 0, HASH) == f"catalogue/habitt/{expected}/0-abcdef12"


CLD = "https://res.cloudinary.com/demo/image/upload/v1699/catalogue/habitt/x/0-abcdef12.jpg"


def test_thumbnail_and_medium_urls():
    assert thumbnail_url(CLD) == CLD.replace(
        "/upload/", "/upload/c_fill,w_300,h_300,f_auto,q_auto/"
    )
    assert thumbnail_url(CLD, 120) == CLD.replace(
        "/upload/", "/upload/c_fill,w_120,h_120,f_auto,q_auto/"
    )
    assert medium_url(CLD) == CLD.replace("/upload/", "/upload/c_limit,w_800,f_auto,q_auto/")
    assert transform_url(CLD) == CLD.replace("/upload/", "/upload/f_auto,q_auto/")


def test_transform_leaves_foreign_urls_alone():
    assert (
        thumbnail_url("https://habitt.com/cdn/shop/files/x.jpg")
        == "https://habitt.com/cdn/shop/files/x.jpg"
    )


# ---------- upload ----------


def test_upload_returns_the_result_and_sends_safe_options():
    fake = FakeCloudinary()
    result = make_service(fake).upload_from_url(URL, "catalogue/habitt/x/0-abcdef12")
    assert (result.public_id, result.width, result.height) == (
        "catalogue/habitt/x/0-abcdef12",
        800,
        600,
    )
    assert (
        result.url
        == "https://res.cloudinary.com/demo/image/upload/v1/catalogue/habitt/x/0-abcdef12.jpg"
    )
    (call,) = fake.calls
    assert call["url"] == URL and call["public_id"] == "catalogue/habitt/x/0-abcdef12"
    assert (
        call["overwrite"] is False
        and call["unique_filename"] is False
        and call["resource_type"] == "image"
    )


def test_uploading_the_same_public_id_twice_returns_the_same_asset():
    fake = FakeCloudinary()
    service = make_service(fake)
    first = service.upload_from_url(URL, "catalogue/a/b/0-aaaaaaaa")
    second = service.upload_from_url("https://other.test/different.jpg", "catalogue/a/b/0-aaaaaaaa")
    assert first == second and len(fake.assets) == 1


@pytest.mark.parametrize(
    "problem",
    [
        cx.RateLimited("Rate limit"),
        cx.GeneralError("boom"),
        cx.Error("Socket error: timeout"),
        cx.Locked("busy"),
        TimeoutError("slow"),
    ],
)
def test_temporary_problems_are_retried_with_backoff(problem):
    sleeps = []
    fake = FakeCloudinary(fail={"x.jpg": [problem, problem]})
    result = make_service(fake, sleep=sleeps.append).upload_from_url(
        URL, "catalogue/a/b/0-aaaaaaaa"
    )
    assert result.url and sleeps == [1.0, 2.0] and len(fake.calls) == 3


def test_gives_up_after_the_retries_are_used_up():
    fake = FakeCloudinary(fail={"x.jpg": cx.GeneralError("down")})
    with pytest.raises(ImageUploadError, match="Giving up after 4 attempts"):
        make_service(fake).upload_from_url(URL, "catalogue/a/b/0-aaaaaaaa")
    assert len(fake.calls) == 4


@pytest.mark.parametrize(
    "problem",
    [
        cx.BadRequest("Invalid image"),
        cx.NotFound("no"),
        cx.NotAcceptable("x"),
        cx.AlreadyExists("dup"),
    ],
)
def test_permanent_refusals_are_not_retried(problem):
    fake = FakeCloudinary(fail={"x.jpg": problem})
    with pytest.raises(ImageUploadError, match="refused the image"):
        make_service(fake).upload_from_url(URL, "catalogue/a/b/0-aaaaaaaa")
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    "problem", [cx.AuthorizationRequired("Invalid api_key"), cx.NotAllowed("disabled")]
)
def test_credential_problems_raise_a_config_error_at_once(problem):
    fake = FakeCloudinary(fail={"x.jpg": problem})
    with pytest.raises(CloudinaryConfigError, match="CLOUDINARY_API_SECRET"):
        make_service(fake).upload_from_url(URL, "catalogue/a/b/0-aaaaaaaa")
    assert len(fake.calls) == 1


def test_a_response_without_a_url_is_an_error():
    service = make_service(FakeCloudinary())
    service._upload = lambda url, **o: {"public_id": "x"}
    with pytest.raises(ImageUploadError, match="no secure_url"):
        service.upload_from_url(URL, "catalogue/a/b/0-aaaaaaaa")


# ---------- delete ----------


def test_delete_reports_success_and_never_raises():
    fake = FakeCloudinary()
    service = make_service(fake)
    service.upload_from_url(URL, "catalogue/a/b/0-aaaaaaaa")
    assert service.delete("catalogue/a/b/0-aaaaaaaa") is True
    assert service.delete("catalogue/a/b/0-aaaaaaaa") is True  # already gone counts as success

    def broken(public_id, **options):
        raise cx.GeneralError("down")

    service._destroy = broken
    assert service.delete("x") is False


# ---------- configuration ----------


def test_from_settings_needs_all_three_values():
    assert CloudinaryService.from_settings(Settings(_env_file=None)) is None
    partial = Settings(_env_file=None, cloudinary_cloud_name="demo", cloudinary_api_key="k")
    assert CloudinaryService.from_settings(partial) is None
    full = Settings(
        _env_file=None,
        cloudinary_cloud_name="demo",
        cloudinary_api_key="k",
        cloudinary_api_secret="s",
    )
    assert isinstance(CloudinaryService.from_settings(full), CloudinaryService)
