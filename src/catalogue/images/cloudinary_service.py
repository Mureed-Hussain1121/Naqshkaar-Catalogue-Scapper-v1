"""Cloudinary access: upload an image from its source URL, build thumbnail URLs, delete assets.

Error handling (matches how the Cloudinary SDK reports problems):
  * network trouble, rate limiting (429), server errors (5xx)  -> retried with backoff
  * 400 / 404 / 406 (bad or unreachable image, unsupported file) -> ImageUploadError, not retried
  * 401 / 403 (wrong or disabled credentials)                   -> CloudinaryConfigError: the caller
                                                                  must stop uploading altogether
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from catalogue.core.logging import event, get_logger

log = get_logger("cloudinary")

Uploader = Callable[..., dict[str, Any]]
Destroyer = Callable[..., dict[str, Any]]


class ImageUploadError(Exception):
    """This image could not be uploaded (after retries, or because Cloudinary refused it)."""


class CloudinaryConfigError(Exception):
    """Cloudinary rejected our credentials or account. Retrying other images is pointless."""


@dataclass(frozen=True)
class UploadResult:
    public_id: str
    url: str
    width: int | None
    height: int | None


def public_id_for(store_slug: str, source_product_id: str, position: int, url_hash: str) -> str:
    """catalogue/<store>/<product>/<position>-<hash8>

    The hash of the SOURCE url makes every distinct picture a distinct asset, so a changed
    image can never be mistaken for the old one (uploads never overwrite), and repeating an
    upload of the same picture is harmless."""

    def safe(part: str) -> str:
        return re.sub(r"[^A-Za-z0-9_\-]", "_", part).strip("_") or "x"

    return f"catalogue/{safe(store_slug)}/{safe(source_product_id)}/{position}-{url_hash[:8]}"


def transform_url(
    url: str, *, width: int | None = None, height: int | None = None, crop: str = "fill"
) -> str:
    """Add Cloudinary delivery transformations to an uploaded image's URL.

    Thumbnails are produced on the fly by Cloudinary (and cached), so we store only the original.
    f_auto/q_auto pick the best format and quality for each browser."""
    marker = "/image/upload/"
    if marker not in url:
        return url
    parts = []
    if width or height:
        parts.append(f"c_{crop}")
    if width:
        parts.append(f"w_{width}")
    if height:
        parts.append(f"h_{height}")
    parts += ["f_auto", "q_auto"]
    return url.replace(marker, f"{marker}{','.join(parts)}/", 1)


def thumbnail_url(url: str, size: int = 300) -> str:
    """A square thumbnail, cropped to fill, for catalogue grids."""
    return transform_url(url, width=size, height=size, crop="fill")


def medium_url(url: str, width: int = 800) -> str:
    """The whole picture scaled down to `width` (never enlarged), for product detail views."""
    return transform_url(url, width=width, crop="limit")


class CloudinaryService:
    def __init__(
        self,
        *,
        cloud_name: str,
        api_key: str,
        api_secret: str,
        uploader: Uploader | None = None,
        destroyer: Destroyer | None = None,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        timeout: int = 60,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.cloud_name = cloud_name
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.timeout = timeout
        self._sleep = sleep
        if uploader is None or destroyer is None:
            import cloudinary
            import cloudinary.uploader

            cloudinary.config(
                cloud_name=cloud_name, api_key=api_key, api_secret=api_secret, secure=True
            )
            uploader = uploader or cloudinary.uploader.upload
            destroyer = destroyer or cloudinary.uploader.destroy
        self._upload = uploader
        self._destroy = destroyer

    @classmethod
    def from_settings(cls, settings: Any) -> CloudinaryService | None:
        """The service configured in .env, or None when the credentials are not all set."""
        if not (
            settings.cloudinary_cloud_name
            and settings.cloudinary_api_key
            and settings.cloudinary_api_secret
        ):
            return None
        return cls(
            cloud_name=settings.cloudinary_cloud_name,
            api_key=settings.cloudinary_api_key,
            api_secret=settings.cloudinary_api_secret,
        )

    # ------------------------------------------------------------------ upload

    def upload_from_url(
        self, source_url: str, public_id: str, *, overwrite: bool = False
    ) -> UploadResult:
        """Have Cloudinary fetch `source_url` and store it as `public_id`.

        overwrite=False: if that public_id already exists, the existing asset is returned
        unchanged, which makes uploads idempotent."""
        from cloudinary import exceptions as cx

        last_problem = "unknown error"
        for attempt in range(self.max_retries + 1):
            try:
                response = self._upload(
                    source_url,
                    public_id=public_id,
                    overwrite=overwrite,
                    resource_type="image",
                    unique_filename=False,
                    use_filename=False,
                    tags=["naqshkaar-catalogue"],
                    timeout=self.timeout,
                )
            except (cx.AuthorizationRequired, cx.NotAllowed) as exc:
                raise CloudinaryConfigError(
                    f"Cloudinary refused our credentials or account ({exc}). "
                    "Check CLOUDINARY_CLOUD_NAME / CLOUDINARY_API_KEY / CLOUDINARY_API_SECRET in .env."
                ) from exc
            except (cx.BadRequest, cx.NotFound, cx.NotAcceptable, cx.AlreadyExists) as exc:
                raise ImageUploadError(f"Cloudinary refused the image: {exc}") from exc
            except (cx.Error, OSError) as exc:  # network trouble, 429, 5xx, locked: try again
                last_problem = f"{exc.__class__.__name__}: {exc}"
            else:
                return self._result(response, public_id)

            if attempt < self.max_retries:
                pause = self.backoff_base * (2**attempt)
                event(
                    log, "retrying upload", level=30, attempt=attempt + 1, problem=last_problem,
                    wait_seconds=pause,
                )  # fmt: skip
                self._sleep(pause)
        raise ImageUploadError(f"Giving up after {self.max_retries + 1} attempts ({last_problem})")

    @staticmethod
    def _result(response: dict[str, Any], public_id: str) -> UploadResult:
        url = response.get("secure_url")
        if not url:
            raise ImageUploadError(
                f"Unexpected Cloudinary response (no secure_url): {response!r:.200}"
            )
        return UploadResult(
            public_id=response.get("public_id") or public_id,
            url=url,
            width=response.get("width"),
            height=response.get("height"),
        )

    # ------------------------------------------------------------------ delete

    def delete(self, public_id: str) -> bool:
        """Remove an asset (used for pictures that disappeared from a product). True if deleted
        or already gone; False if Cloudinary reported a problem (logged, never raised)."""
        try:
            result = self._destroy(public_id, resource_type="image", invalidate=True)
        except Exception as exc:  # noqa: BLE001 - cleanup must never break a run
            event(log, "could not delete asset", level=30, public_id=public_id, problem=str(exc))
            return False
        return result.get("result") in ("ok", "not found")
