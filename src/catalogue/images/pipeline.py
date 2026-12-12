"""Upload pending product images to Cloudinary and record the outcome in `product_images`.

Every image is its own small transaction, so a crash or one bad image never loses the others.
An image is "pending" while it has no Cloudinary URL; after `MAX_UPLOAD_ATTEMPTS` failed tries
it is left alone until someone asks for `upload-images --include-failed`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from catalogue.core.logging import event, get_logger
from catalogue.db import repository as repo
from catalogue.db.session import session_scope
from catalogue.images.cloudinary_service import (
    CloudinaryConfigError,
    CloudinaryService,
    ImageUploadError,
    public_id_for,
)

log = get_logger("images")


@dataclass
class UploadStats:
    uploaded: int = 0
    failed: int = 0
    aborted: str | None = None  # set when Cloudinary rejected the credentials: uploading stopped
    errors: list[str] = field(default_factory=list)

    def add(self, other: UploadStats) -> None:
        self.uploaded += other.uploaded
        self.failed += other.failed
        self.aborted = self.aborted or other.aborted
        self.errors += other.errors


def upload_images(
    engine: Engine, service: CloudinaryService, images: list[repo.PendingImage]
) -> UploadStats:
    stats = UploadStats()
    touched: set[int] = set()
    for image in images:
        public_id = public_id_for(
            image.store_slug, image.source_product_id, image.position, image.source_url_hash
        )
        try:
            result = service.upload_from_url(image.source_url, public_id)
        except CloudinaryConfigError as exc:
            stats.aborted = str(exc)
            break
        except ImageUploadError as exc:
            outcome = (False, str(exc))
        else:
            outcome = (True, result)

        try:
            with session_scope(engine) as session:
                if outcome[0]:
                    result = outcome[1]
                    repo.mark_image_uploaded(
                        session, image.id, public_id=result.public_id, url=result.url,
                        width=result.width, height=result.height,
                    )  # fmt: skip
                else:
                    repo.mark_image_failed(session, image.id, outcome[1])
        except SQLAlchemyError as exc:
            # The picture may be on Cloudinary but not recorded: harmless, because the public id
            # is deterministic, so the next attempt returns the same asset.
            stats.failed += 1
            stats.errors.append(f"{image.source_url}: database error {str(exc).splitlines()[0]}")
            continue

        touched.add(image.product_id)
        if outcome[0]:
            stats.uploaded += 1
        else:
            stats.failed += 1
            stats.errors.append(f"{image.source_url}: {outcome[1]}")
            event(log, "image upload failed", level=30, url=image.source_url, problem=outcome[1])

    for product_id in touched:
        try:
            with session_scope(engine) as session:
                repo.refresh_image_review_flag(session, product_id)
        except SQLAlchemyError as exc:
            event(
                log,
                "could not update review flag",
                level=30,
                product_id=product_id,
                problem=str(exc),
            )
    return stats


def upload_for_product(engine: Engine, service: CloudinaryService, product_id: int) -> UploadStats:
    """Upload whatever is still pending for one product (used right after it is saved)."""
    with session_scope(engine) as session:
        pending = repo.pending_images(session, product_id=product_id)
    return upload_images(engine, service, pending)


def upload_pending(
    engine: Engine,
    service: CloudinaryService,
    *,
    store_slug: str | None = None,
    limit: int | None = None,
    include_failed: bool = False,
) -> UploadStats:
    """Upload every pending image (the `upload-images` command)."""
    with session_scope(engine) as session:
        pending = repo.pending_images(
            session, store_slug=store_slug, include_failed=include_failed, limit=limit
        )
    return upload_images(engine, service, pending)


def delete_assets(service: CloudinaryService, public_ids: list[str]) -> int:
    """Delete Cloudinary assets of pictures that are no longer part of a product."""
    return sum(1 for public_id in public_ids if service.delete(public_id))
