"""Database operations for scraped data (SKILL.md section 10).

Rules enforced here:
  * products are matched by (store_id, source_product_id)
  * a product is reported as new / updated / unchanged; an unchanged product only gets a new
    `last_scraped_at` (its `updated_at` is NOT touched)
  * the scraper NEVER overwrites
      - dimensions edited by hand (dimension_source = 'manual'),
      - model3d_url / model_status (owned by the 3D pipeline)
  * `needs_model_refresh` is set when the primary image or the dimensions of a product that
    already has a model change
  * products are never deleted: products that disappeared from the store become is_active = false
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from catalogue.core.urls import stable_id_from_url
from catalogue.db.models import (
    Category,
    Product,
    ProductImage,
    ScrapeRun,
    Store,
)
from catalogue.db.models import RawProduct as RawProductRow
from catalogue.schema import CleanProduct, RawProduct

# Columns the scraper writes. model3d_url, model_status and needs_model_refresh are deliberately
# NOT here (the refresh flag is set separately, see flag_model_refresh).
SCRAPED_FIELDS = (
    "title", "description", "brand", "style", "color", "material",
    "price", "currency", "in_stock",
    "width_cm", "depth_cm", "height_cm", "dimension_source", "dimension_confidence",
    "placement_type", "needs_review", "review_reasons",
    "source_url", "product_url", "attributes", "category_id",
)  # fmt: skip
DIMENSION_FIELDS = ("width_cm", "depth_cm", "height_cm", "dimension_source", "dimension_confidence")
DIMENSION_VALUE_FIELDS = ("width_cm", "depth_cm", "height_cm")

IMAGE_FAILED_REASON = "image_upload_failed"  # set by the image step, not by cleaning
MAX_UPLOAD_ATTEMPTS = 3

MIN_CM = Decimal("0.5")
MAX_CM = Decimal("600")


class StoreNotFound(LookupError):
    """The store is not in the database (run `python -m catalogue.cli seed`)."""


# ---------------------------------------------------------------- lookups


def get_store(session: Session, slug: str) -> Store:
    store = session.scalar(select(Store).where(Store.slug == slug))
    if store is None:
        raise StoreNotFound(
            f"Store '{slug}' is not in the database. Run: python -m catalogue.cli seed"
        )
    return store


def category_ids(session: Session) -> dict[str, int]:
    return {slug: cid for slug, cid in session.execute(select(Category.slug, Category.id)).all()}


def active_count(session: Session, store_id: int) -> int:
    stmt = select(func.count()).select_from(Product)
    return (
        session.scalar(stmt.where(Product.store_id == store_id, Product.is_active.is_(True))) or 0
    )


def is_dimension_reason(reason: str) -> bool:
    """'dimension_from_category_default:width', 'dimensions_missing:...', 'multiple_dimension_sets' ..."""
    return "dimension" in reason.split(":", 1)[0]


# ---------------------------------------------------------------- raw records


def content_hash(raw: RawProduct) -> str:
    payload = json.dumps(raw.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def save_raw(session: Session, store_id: int, raw: RawProduct) -> bool:
    """Store the raw record. A new row is added only when its content changed since the last
    saved version; otherwise just `fetched_at` is refreshed. Returns True if a row was added."""
    source_id = raw.source_product_id or stable_id_from_url(raw.source_url)
    digest = content_hash(raw)
    latest = session.scalar(
        select(RawProductRow)
        .where(RawProductRow.store_id == store_id, RawProductRow.source_product_id == source_id)
        .order_by(RawProductRow.fetched_at.desc(), RawProductRow.id.desc())
        .limit(1)
    )
    if latest is not None and latest.content_hash == digest:
        latest.fetched_at = datetime.now(UTC)
        return False
    session.add(
        RawProductRow(
            store_id=store_id,
            source_product_id=source_id,
            source_url=raw.source_url,
            payload=raw.model_dump(mode="json"),
            content_hash=digest,
        )
    )
    return True


# ---------------------------------------------------------------- products


@dataclass
class UpsertResult:
    action: str  # new | updated | unchanged
    product_id: int
    changed: list[str] = field(default_factory=list)
    dimensions_changed: bool = False


def _same(old: Any, new: Any) -> bool:
    if isinstance(old, Decimal) or isinstance(new, Decimal):
        return old is not None and new is not None and Decimal(str(old)) == Decimal(str(new))
    return old == new


def _values_from_clean(clean: CleanProduct, category_id: int | None) -> dict[str, Any]:
    return {
        "title": clean.title,
        "description": clean.description,
        "brand": clean.brand,
        "style": clean.style,
        "color": clean.color,
        "material": clean.material,
        "price": clean.price,
        "currency": clean.currency,
        "in_stock": clean.in_stock,
        "width_cm": clean.width_cm,
        "depth_cm": clean.depth_cm,
        "height_cm": clean.height_cm,
        "dimension_source": clean.dimension_source,
        "dimension_confidence": clean.dimension_confidence,
        "placement_type": clean.placement_type,
        "needs_review": clean.needs_review,
        "review_reasons": list(clean.review_reasons),
        "source_url": clean.source_url,
        "product_url": clean.product_url,
        "attributes": dict(clean.attributes),
        "category_id": category_id,
    }


def upsert_product(
    session: Session,
    store_id: int,
    clean: CleanProduct,
    category_id_by_slug: dict[str, int],
    *,
    touch_scraped_at: bool = True,
) -> UpsertResult:
    """Insert or update one product. Only changed columns are written."""
    now = datetime.now(UTC)
    values = _values_from_clean(clean, category_id_by_slug.get(clean.category_slug or ""))
    existing = session.scalar(
        select(Product).where(
            Product.store_id == store_id, Product.source_product_id == clean.source_product_id
        )
    )

    if existing is None:
        product = Product(
            store_id=store_id,
            source_product_id=clean.source_product_id,
            last_scraped_at=now if touch_scraped_at else None,
            **values,
        )
        session.add(product)
        session.flush()
        return UpsertResult("new", product.id)

    if IMAGE_FAILED_REASON in (existing.review_reasons or []):
        # Set by the image step, so the cleaning result does not know about it: keep it until
        # the image is uploaded (refresh_image_review_flag removes it).
        values["review_reasons"] = [*values["review_reasons"], IMAGE_FAILED_REASON]
        values["needs_review"] = True

    if existing.dimension_source == "manual":
        # Hand-corrected sizes win. Dimension warnings no longer apply to this product, but
        # every other warning (unmapped category, missing description ...) still does.
        for name in DIMENSION_FIELDS:
            values.pop(name)
        reasons = [r for r in values["review_reasons"] if not is_dimension_reason(r)]
        values["review_reasons"] = reasons
        values["needs_review"] = bool(reasons)

    changed = [name for name, new in values.items() if not _same(getattr(existing, name), new)]
    reactivated = not existing.is_active
    if reactivated:
        changed.append("is_active")

    if not changed:
        if touch_scraped_at:  # keep updated_at as it was: nothing about the product changed
            session.execute(
                update(Product)
                .where(Product.id == existing.id)
                .values(last_scraped_at=now, updated_at=Product.updated_at)
            )
        return UpsertResult("unchanged", existing.id)

    for name in changed:
        if name == "is_active":
            existing.is_active = True
        else:
            setattr(existing, name, values[name])
    if touch_scraped_at:
        existing.last_scraped_at = now
    session.flush()
    return UpsertResult(
        "updated",
        existing.id,
        changed,
        dimensions_changed=any(name in DIMENSION_VALUE_FIELDS for name in changed),
    )


def flag_model_refresh(session: Session, product_id: int) -> bool:
    """Ask the 3D pipeline to rebuild this product's model. Products still waiting for a first
    model (model_status = 'needs_model') have nothing to refresh. Returns True if flagged."""
    result = session.execute(
        update(Product)
        .where(Product.id == product_id, Product.model_status != "needs_model")
        .values(needs_model_refresh=True)
    )
    return bool(result.rowcount)


# ---------------------------------------------------------------- images


@dataclass
class ImageSync:
    added: int = 0
    removed: int = 0
    primary_changed: bool = False
    removed_public_ids: list[str] = field(default_factory=list)  # Cloudinary assets to delete


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def sync_images(session: Session, product_id: int, urls: list[str], max_images: int) -> ImageSync:
    """Make product_images match `urls` (first = primary, at most `max_images`).

    Rows are created with the SOURCE url only; Cloudinary fields stay empty until the upload
    step (Sprint 5) fills them. Images that are no longer listed are removed."""
    desired: list[tuple[str, str]] = []
    seen: set[str] = set()
    for url in urls:
        digest = _url_hash(url)
        if digest in seen:
            continue
        seen.add(digest)
        desired.append((url, digest))
        if len(desired) >= max_images:
            break

    rows = list(session.scalars(select(ProductImage).where(ProductImage.product_id == product_id)))
    existing = {row.source_url_hash: row for row in rows}
    old_primary = next((h for h, row in existing.items() if row.is_primary), None)
    new_primary = desired[0][1] if desired else None
    result = ImageSync(primary_changed=old_primary is not None and old_primary != new_primary)

    for digest, row in list(existing.items()):
        if digest not in seen:
            if row.cloudinary_public_id:
                result.removed_public_ids.append(row.cloudinary_public_id)
            session.delete(row)
            del existing[digest]
            result.removed += 1
    for row in existing.values():  # demote first: only one primary image is allowed per product
        if row.is_primary:
            row.is_primary = False
    session.flush()

    for position, (url, digest) in enumerate(desired):
        row = existing.get(digest)
        if row is None:
            session.add(
                ProductImage(
                    product_id=product_id,
                    source_url=url,
                    source_url_hash=digest,
                    position=position,
                    is_primary=position == 0,
                )
            )
            result.added += 1
        else:
            row.position = position
            row.is_primary = position == 0
    session.flush()
    return result


# ---------------------------------------------------------------- save one product (all steps)


@dataclass
class SaveResult:
    action: str
    product_id: int
    changed: list[str]
    images_added: int = 0
    images_removed: int = 0
    model_refresh_flagged: bool = False
    removed_public_ids: list[str] = field(default_factory=list)


def save_product(
    session: Session,
    store_id: int,
    clean: CleanProduct,
    category_id_by_slug: dict[str, int],
    max_images: int,
    *,
    touch_scraped_at: bool = True,
) -> SaveResult:
    """Upsert the product, sync its images, and flag the model for refresh when needed."""
    upsert = upsert_product(
        session, store_id, clean, category_id_by_slug, touch_scraped_at=touch_scraped_at
    )
    images = sync_images(session, upsert.product_id, clean.image_urls, max_images)
    flagged = False
    if upsert.action != "new" and (upsert.dimensions_changed or images.primary_changed):
        flagged = flag_model_refresh(session, upsert.product_id)

    action, changed = upsert.action, list(upsert.changed)
    if action != "new" and (images.added or images.removed):
        # A different set of pictures IS a change to the product (and to anything that caches it).
        changed.append("images")
        if action == "unchanged":
            action = "updated"
            session.execute(
                update(Product).where(Product.id == upsert.product_id).values(updated_at=func.now())
            )
    return SaveResult(
        action=action,
        product_id=upsert.product_id,
        changed=changed,
        images_added=images.added,
        images_removed=images.removed,
        model_refresh_flagged=flagged,
        removed_public_ids=images.removed_public_ids,
    )


# ---------------------------------------------------------------- image upload state


@dataclass
class PendingImage:
    id: int
    product_id: int
    store_slug: str
    source_product_id: str
    position: int
    source_url: str
    source_url_hash: str


def pending_images(
    session: Session,
    *,
    store_slug: str | None = None,
    product_id: int | None = None,
    max_attempts: int = MAX_UPLOAD_ATTEMPTS,
    include_failed: bool = False,
    limit: int | None = None,
) -> list[PendingImage]:
    """Images of ACTIVE products that are not on Cloudinary yet. Images that already failed
    `max_attempts` times are skipped unless include_failed is set."""
    stmt = (
        select(ProductImage, Product.source_product_id, Store.slug)
        .join(Product, Product.id == ProductImage.product_id)
        .join(Store, Store.id == Product.store_id)
        .where(ProductImage.cloudinary_url.is_(None), Product.is_active.is_(True))
        .order_by(ProductImage.product_id, ProductImage.position)
    )
    if not include_failed:
        stmt = stmt.where(ProductImage.upload_attempts < max_attempts)
    if store_slug:
        stmt = stmt.where(Store.slug == store_slug)
    if product_id is not None:
        stmt = stmt.where(ProductImage.product_id == product_id)
    if limit is not None:
        stmt = stmt.limit(limit)
    return [
        PendingImage(
            img.id,
            img.product_id,
            slug,
            source_id,
            img.position,
            img.source_url,
            img.source_url_hash,
        )
        for img, source_id, slug in session.execute(stmt).all()
    ]


def mark_image_uploaded(
    session: Session,
    image_id: int,
    *,
    public_id: str,
    url: str,
    width: int | None,
    height: int | None,
) -> None:
    image = session.get(ProductImage, image_id)
    if image is None:  # the product was re-synced meanwhile and this image row is gone
        return
    image.cloudinary_public_id, image.cloudinary_url = public_id, url
    image.width_px, image.height_px = width, height
    image.upload_attempts += 1
    image.last_upload_error = None


def mark_image_failed(session: Session, image_id: int, error: str) -> None:
    image = session.get(ProductImage, image_id)
    if image is not None:
        image.upload_attempts += 1
        image.last_upload_error = error[:500]


def refresh_image_review_flag(session: Session, product_id: int) -> bool:
    """Add or remove the `image_upload_failed` warning: it applies while the PRIMARY image has
    been tried and is still not on Cloudinary. Returns True if the product changed."""
    product = session.get(Product, product_id)
    if product is None:
        return False
    primary = session.scalar(
        select(ProductImage).where(
            ProductImage.product_id == product_id, ProductImage.is_primary.is_(True)
        )
    )
    failed = primary is not None and primary.cloudinary_url is None and primary.upload_attempts > 0
    reasons = list(product.review_reasons or [])
    if failed and IMAGE_FAILED_REASON not in reasons:
        product.review_reasons = [*reasons, IMAGE_FAILED_REASON]
        product.needs_review = True
        return True
    if not failed and IMAGE_FAILED_REASON in reasons:
        reasons.remove(IMAGE_FAILED_REASON)
        product.review_reasons = reasons
        product.needs_review = bool(reasons)
        return True
    return False


def image_status_counts(
    session: Session, max_attempts: int = MAX_UPLOAD_ATTEMPTS
) -> dict[str, int]:
    """uploaded / pending (will be tried) / gave_up (failed max_attempts times)."""

    def count(*conditions) -> int:
        return (
            session.scalar(select(func.count()).select_from(ProductImage).where(*conditions)) or 0
        )

    return {
        "uploaded": count(ProductImage.cloudinary_url.is_not(None)),
        "pending": count(
            ProductImage.cloudinary_url.is_(None), ProductImage.upload_attempts < max_attempts
        ),
        "gave_up": count(
            ProductImage.cloudinary_url.is_(None), ProductImage.upload_attempts >= max_attempts
        ),
    }


# ---------------------------------------------------------------- discontinued products


def mark_inactive(session: Session, store_id: int, seen_urls: set[str]) -> int:
    """Products of this store whose URL was not seen in a complete, healthy run become inactive.
    Nothing is ever deleted. An empty `seen_urls` deactivates nothing (safety)."""
    if not seen_urls:
        return 0
    result = session.execute(
        update(Product)
        .where(
            Product.store_id == store_id,
            Product.is_active.is_(True),
            Product.source_url.notin_(seen_urls),
        )
        .values(is_active=False)
    )
    return result.rowcount or 0


# ---------------------------------------------------------------- run log


def start_run(session: Session, store_id: int) -> int:
    run = ScrapeRun(store_id=store_id, status="running")
    session.add(run)
    session.flush()
    return run.id


def finish_run(
    session: Session,
    run_id: int,
    *,
    status: str,
    urls_found: int,
    new: int,
    updated: int,
    unchanged: int,
    failed: int,
    flagged: int,
    notes: str | None,
) -> None:
    session.execute(
        update(ScrapeRun)
        .where(ScrapeRun.id == run_id)
        .values(
            status=status,
            finished_at=datetime.now(UTC),
            urls_found=urls_found,
            products_new=new,
            products_updated=updated,
            products_unchanged=unchanged,
            products_failed=failed,
            products_flagged=flagged,
            notes=(notes or None) and notes[:4000],
        )
    )


# ---------------------------------------------------------------- manual correction and review


def set_dimensions(
    session: Session, product_id: int, width: Decimal, depth: Decimal, height: Decimal
) -> Product:
    """Record sizes checked by hand. The scraper will never overwrite them."""
    values = {}
    for name, value in (("width", width), ("depth", depth), ("height", height)):
        value = Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if not (MIN_CM <= value <= MAX_CM):
            raise ValueError(f"{name} must be between {MIN_CM} and {MAX_CM} cm, got {value}")
        values[name] = value
    product = session.get(Product, product_id)
    if product is None:
        raise LookupError(f"No product with id {product_id}")
    product.width_cm, product.depth_cm, product.height_cm = (
        values["width"],
        values["depth"],
        values["height"],
    )
    product.dimension_source = "manual"
    product.dimension_confidence = "high"
    reasons = [r for r in (product.review_reasons or []) if not is_dimension_reason(r)]
    product.review_reasons = reasons
    product.needs_review = bool(reasons)
    if product.model_status != "needs_model":
        product.needs_model_refresh = True
    session.flush()
    return product


def list_needs_review(
    session: Session, store_slug: str | None = None, limit: int = 20
) -> list[tuple[Product, str]]:
    """Active products waiting for a human look, newest first, with their store slug."""
    stmt = (
        select(Product, Store.slug)
        .join(Store, Store.id == Product.store_id)
        .where(Product.needs_review.is_(True), Product.is_active.is_(True))
        .order_by(Product.id.desc())
        .limit(limit)
    )
    if store_slug:
        stmt = stmt.where(Store.slug == store_slug)
    return [(product, slug) for product, slug in session.execute(stmt).all()]
