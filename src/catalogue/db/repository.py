"""Database operations for scraped data (SKILL.md section 10).

Rules enforced here:
  * products are matched by (store_id, source_product_id)
  * a product is reported as new / updated / unchanged; an unchanged product only gets a new
    `last_scraped_at` (its `updated_at` is NOT touched)
  * the scraper NEVER overwrites
      - dimensions edited by hand (dimension_source = 'manual'),
      - a category chosen by hand (category_source = 'manual'),
      - model3d_url / model_status (owned by the 3D pipeline)
  * `needs_model_refresh` is set when the primary image or the dimensions of a product that
    already has a model change
  * products are never deleted: products that disappeared from the store become is_active = false
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import ColumnElement, Numeric, func, select, update
from sqlalchemy.orm import Session

from catalogue.cleaning.validate import CATEGORY_CONFLICT, UNMAPPED_CATEGORY
from catalogue.core.urls import stable_id_from_url
from catalogue.db import strange
from catalogue.db.models import (
    OWN_STORE,
    Category,
    Product,
    ProductImage,
    ScrapeRun,
    Store,
)
from catalogue.db.models import RawProduct as RawProductRow
from catalogue.pictures import ai_mark
from catalogue.schema import CleanProduct, RawProduct

# Columns the scraper writes. model3d_url, model_status and needs_model_refresh are deliberately
# NOT here (the refresh flag is set separately, see flag_model_refresh).
SCRAPED_FIELDS = (
    "title", "description", "brand", "style", "color", "material",
    "price", "currency", "in_stock",
    "width_cm", "depth_cm", "height_cm", "dimension_source", "dimension_confidence",
    "placement_type", "needs_review", "review_reasons",
    "source_url", "product_url", "attributes", "category_id",
    "line_id", "variant_label", "components",
)  # fmt: skip
DIMENSION_FIELDS = ("width_cm", "depth_cm", "height_cm", "dimension_source", "dimension_confidence")
DIMENSION_VALUE_FIELDS = ("width_cm", "depth_cm", "height_cm")

MIN_CM = Decimal("0.5")
MAX_CM = Decimal("600")


class StoreNotFound(LookupError):
    """The store is not in the database (run `python -m catalogue.cli seed`)."""


# ---------------------------------------------------------------- lookups


def get_store(session: Session, slug: str) -> Store:
    if slug == OWN_STORE:
        raise StoreNotFound(
            "Products added by hand are the dashboard's: the scraper leaves them alone"
        )
    store = session.scalar(select(Store).where(Store.slug == slug))
    if store is None:
        raise StoreNotFound(
            f"Store '{slug}' is not in the database. Run: python -m catalogue.cli seed"
        )
    return store


class SeedOutdated(StoreNotFound):
    """The configuration has categories the database does not."""


def category_ids(session: Session, *, needed: Iterable[str] = ()) -> dict[str, int]:
    """Category slug -> id. Every `needed` slug must be there: saving a product under a missing one
    would silently empty its category."""
    ids = {slug: cid for slug, cid in session.execute(select(Category.slug, Category.id)).all()}
    missing = sorted(set(needed) - set(ids))
    if missing:
        raise SeedOutdated(
            f"The database does not have these categories yet: {', '.join(missing)}. "
            "Run: python -m catalogue.cli seed"
        )
    return ids


def active_count(session: Session, store_id: int) -> int:
    stmt = select(func.count()).select_from(Product)
    return (
        session.scalar(stmt.where(Product.store_id == store_id, Product.is_active.is_(True))) or 0
    )


def is_category_reason(reason: str) -> bool:
    """'unmapped_category' or 'category_conflict:armchair'."""
    return reason.split(":", 1)[0] in (UNMAPPED_CATEGORY, CATEGORY_CONFLICT)


def manual_category_slug(
    session: Session, store_id: int, source_product_id: str | None
) -> str | None:
    """The category a person chose for this product, if any. Cleaning uses it in place of the
    store's, so placement and default sizes follow the person's choice."""
    if not source_product_id:
        return None
    return session.scalar(
        select(Category.slug)
        .join(Product, Product.category_id == Category.id)
        .where(
            Product.store_id == store_id,
            Product.source_product_id == source_product_id,
            Product.category_source == "manual",
        )
    )


def is_dimension_reason(reason: str) -> bool:
    """'dimension_from_category_default:width', 'dimensions_missing:...', 'multiple_dimension_sets' ..."""
    return "dimension" in reason.split(":", 1)[0]


# ---------------------------------------------------------------- raw records


def content_hash(raw: RawProduct) -> str:
    payload = json.dumps(raw.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def save_raw(
    session: Session, store_id: int, raw: RawProduct, *, fetched_at: datetime | None = None
) -> bool:
    """Store the raw record. A new row is added only when its content changed since the last
    saved version; otherwise just `fetched_at` is refreshed. Returns True if a row was added.
    `fetched_at`: when it was read, if not now (a record from a teammate's dump)."""
    fetched_at = fetched_at or datetime.now(UTC)
    source_id = raw.source_product_id or stable_id_from_url(raw.source_url)
    digest = content_hash(raw)
    latest = session.scalar(
        select(RawProductRow)
        .where(RawProductRow.store_id == store_id, RawProductRow.source_product_id == source_id)
        .order_by(RawProductRow.fetched_at.desc(), RawProductRow.id.desc())
        .limit(1)
    )
    if latest is not None and latest.content_hash == digest:
        latest.fetched_at = fetched_at
        return False
    session.add(
        RawProductRow(
            store_id=store_id,
            source_product_id=source_id,
            source_url=raw.source_url,
            payload=raw.model_dump(mode="json"),
            content_hash=digest,
            fetched_at=fetched_at,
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
    another_product: bool = False  # its page has another product's name: nothing was taken over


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
        "line_id": clean.line_id,
        "variant_label": clean.variant_label,
        "components": clean.components,
    }


def adopt_single_row(
    session: Session, store_id: int, handle: str | None, source_product_id: str
) -> None:
    """Before variants were split, a product with several was ONE row, named by its handle, holding
    the first variant. That row becomes the first variant's row, so its id, its 3D model and any
    size or category a person set are kept instead of being left behind on a dead row."""
    if not handle or handle == source_product_id:
        return
    taken = select(Product.id).where(
        Product.store_id == store_id, Product.source_product_id == source_product_id
    )
    if session.scalar(taken) is None:
        session.execute(
            update(Product)
            .where(Product.store_id == store_id, Product.source_product_id == handle)
            .values(source_product_id=source_product_id, updated_at=Product.updated_at)
        )


def _rows_of_page(store_id: int, page: str) -> ColumnElement[bool]:
    return (Product.store_id == store_id) & (func.split_part(Product.source_url, "?", 1) == page)


def has_choices(session: Session, store_id: int, handle: str) -> bool:
    """Do we sell this product as separate colours or sizes (`<handle>~<variant id>`)?"""
    found = select(Product.id).where(
        Product.store_id == store_id,
        Product.is_active.is_(True),
        Product.source_product_id.startswith(f"{handle}~", autoescape=True),
    )
    return session.scalar(found.limit(1)) is not None


def keep_choice_row(session: Session, store_id: int, raw: RawProduct) -> None:
    """When only one colour or size is left the page reads as a plain product again. It is still the
    row we have, with its 3D model and hand-set size, so the record keeps that row's id and link."""
    variant_id, handle = raw.extra.get("only_variant"), raw.source_product_id
    if not variant_id or not handle:
        return
    known = select(Product.id).where(
        Product.store_id == store_id, Product.source_product_id == f"{handle}~{variant_id}"
    )
    if session.scalar(known) is not None:
        raw.source_product_id = f"{handle}~{variant_id}"
        raw.source_url = f"{raw.source_url}?variant={variant_id}"


def split_handles(session: Session, store_id: int) -> set[str]:
    """Handles that were one row once and are now one row per colour and size."""
    ids = set(
        session.scalars(select(Product.source_product_id).where(Product.store_id == store_id))
    )
    return {i.split("~", 1)[0] for i in ids if "~" in i} - ids


def switch_off_page(
    session: Session, store_id: int, page: str, *, keep: Collection[str] = ()
) -> int:
    """Products of one product page that the store no longer sells, but those in `keep`."""
    result = session.execute(
        update(Product)
        .where(
            _rows_of_page(store_id, page),
            Product.is_active.is_(True),
            Product.source_url.notin_(keep),
        )
        .values(is_active=False)
    )
    return result.rowcount or 0


def _keep_page_size(existing: Product, values: dict[str, Any]) -> None:
    """The API's text has no size for some products whose page does (`scrape --missing-sizes`). A
    category's typical size never replaces one that was read from the store's page."""
    extra = (existing.attributes or {}).get("extra") or {}
    if not extra.get("page_read"):
        return
    new_extra = {**(values["attributes"].get("extra") or {}), "page_read": True}
    values["attributes"] = {**values["attributes"], "extra": new_extra}
    if (
        existing.dimension_source in ("scraped_spec", "parsed_text")
        and values.get("dimension_source") == "category_default"
    ):
        for name in DIMENSION_FIELDS:
            values[name] = getattr(existing, name)
        kept = [r for r in existing.review_reasons if is_dimension_reason(r)]
        others = [r for r in values["review_reasons"] if not is_dimension_reason(r)]
        values["review_reasons"] = others + kept
        values["needs_review"] = bool(values["review_reasons"])


#: What makes a product the thing it is. When a page has the name of another product, none of this is ours.
OF_ONE_THING = (*DIMENSION_FIELDS, "price", "description", "category_id", "category_source", "placement_type",
                "brand", "style", "color", "material", "components")  # fmt: skip


def price_day(product: Product) -> str | None:
    """The day our price was last seen on the store's page (ISO). Later than that the store said something else."""
    attributes = product.attributes or {}
    held = (attributes.get("held") or {}).get("price") or {}
    seen = held.get("old_seen") or attributes.get("price_seen")
    return seen or (product.last_scraped_at.isoformat() if product.last_scraped_at else None)


def _another_thing(existing: Product, values: dict[str, Any]) -> dict[str, Any]:
    """The page sells something else now. Ours stays as it was, and what the page says is returned, for the day a person
    says that it is right."""
    new = {
        name: format(values[name], "f") if isinstance(values[name], Decimal) else values[name]
        for name in OF_ONE_THING
        if name in values and not _same(getattr(existing, name), values[name])
    }
    for name in OF_ONE_THING:
        if name in values:
            values[name] = getattr(existing, name)
    return new


def _hold_strange(
    existing: Product, values: dict[str, Any], now: datetime, *, known_only: bool
) -> bool:
    """A price or a name that cannot be the same product's keeps waiting (db/strange.py). `known_only`: the store was not
    asked (`reclean`), so nothing new is held, and what is held stays so. True: the page has another product's name, and
    nothing of it is taken over."""
    before = existing.attributes or {}
    attributes = dict(values["attributes"])
    held, refused = before.get("held") or {}, dict(before.get("refused") or {})
    now_held = (
        {"pictures": held["pictures"]} if "pictures" in held else {}
    )  # save_product looks at the pictures
    day, old_price_stays, another = price_day(existing), False, False

    def wait(what: str, old: Any, said: Any, **more: Any) -> None:
        kept: dict[str, Any] = {"held": held}  # all of it: the day it was first seen is in there
        strange.hold(kept, what, old, said, now, **more)
        now_held[what] = kept["held"][what]

    def waits(what: str, old: Any, new: Any, said: Any, is_strange: Callable[[Any, Any], bool]) -> bool | None:  # fmt: skip
        """None: nothing strange. False: refused once, and the store still says it. True: a person has to look."""
        if what in refused:
            if refused[what] == said:
                return False
            refused.pop(
                what
            )  # the store says something else now: from here on it is asked about again
        known = (held.get(what) or {}).get("new") == said
        return True if (known or not known_only) and is_strange(old, new) else None

    title, new_title = existing.title, values["title"]
    named = waits("name", title, new_title, new_title, strange.name)
    if named is not None:
        another = old_price_stays = True
        kept_reasons = [r for r in existing.review_reasons or [] if not strange.is_held_reason(r)]
        page = {"values": _another_thing(existing, values), "attributes": attributes, "reasons": values["review_reasons"]}  # fmt: skip
        values["title"], values["review_reasons"] = title, kept_reasons
        attributes = {k: v for k, v in before.items() if k not in ("held", "refused", "price_seen")}
        if named:
            wait("name", title, new_title, page=page)
    else:
        old, new = existing.price, values["price"]
        said = format(new, "f") if new is not None else None
        found = waits("price", old, new, said, strange.price)
        if found is not None:
            old_price_stays, values["price"] = True, old
            if found:
                wait("price", format(old, "f"), said, first={"old_seen": day} if day else {})
    if now_held:
        attributes["held"] = now_held
    if refused:
        attributes["refused"] = refused
    if old_price_stays and day:
        attributes["price_seen"] = day  # a price is only as good as the day it was seen
    values["attributes"] = attributes
    _with_held_reasons(values)
    return another


def _with_held_reasons(values: dict[str, Any]) -> None:
    others = [r for r in values["review_reasons"] if not strange.is_held_reason(r)]
    values["review_reasons"] = others + strange.reasons(values["attributes"])
    values["needs_review"] = bool(values["review_reasons"])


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

    if existing.dimension_source == "manual":
        # Hand-corrected sizes win. Dimension warnings no longer apply to this product, but
        # every other warning (unmapped category, missing description ...) still does.
        for name in DIMENSION_FIELDS:
            values.pop(name)
        reasons = [r for r in values["review_reasons"] if not is_dimension_reason(r)]
        values["review_reasons"] = reasons
        values["needs_review"] = bool(reasons)

    _keep_page_size(existing, values)
    another = _hold_strange(existing, values, now, known_only=not touch_scraped_at)

    if existing.category_source == "manual":
        # Normally cleaning already used the person's category (manual_category_slug). This keeps
        # it even if a caller cleaned without that override.
        values.pop("category_id")
        values.pop("placement_type")
        reasons = [r for r in values["review_reasons"] if not is_category_reason(r)]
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
        return UpsertResult("unchanged", existing.id, another_product=another)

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
        another_product=another,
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


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


_CDN = re.compile(r"/(?:cdn/shop|s/files/(?:\d+/)+)/?((?:files|products)/[^?#]+)")


def picture_key(url: str) -> str:
    """One picture, one key: a Shopify store serves the same file at its own address
    (habitt.com/cdn/shop/files/a.jpg?v=1) and at the CDN's (cdn.shopify.com/s/files/1/2/3/files/a.jpg?v=1)."""
    parts = urlsplit(url)
    found = _CDN.search(parts.path)
    return f"{found.group(1)}?{parts.query}" if found else url


def sync_images(
    session: Session,
    product_id: int,
    urls: list[str],
    max_images: int,
    sizes: dict[str, tuple[int, int]] | None = None,
) -> ImageSync:
    """Make product_images match `urls` (first = primary, at most `max_images`).

    Rows record the SOURCE url of each picture; nothing is downloaded here. Images that are no
    longer listed are removed. A picture we have keeps the address it was first found at."""
    rows = list(session.scalars(select(ProductImage).where(ProductImage.product_id == product_id)))
    address = {picture_key(row.source_url): row.source_url for row in rows}
    sizes = {address.get(picture_key(u), u): size for u, size in (sizes or {}).items()}
    urls = [address.get(picture_key(u), u) for u in urls]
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

    existing = {row.source_url_hash: row for row in rows}
    old_primary = next((h for h, row in existing.items() if row.is_primary), None)
    new_primary = desired[0][1] if desired else None
    result = ImageSync(primary_changed=old_primary is not None and old_primary != new_primary)

    for digest, row in list(existing.items()):
        if digest not in seen:
            session.delete(row)
            del existing[digest]
            result.removed += 1
    for row in existing.values():  # demote first: only one primary image is allowed per product
        if row.is_primary:
            row.is_primary = False
    session.flush()

    for position, (url, digest) in enumerate(desired):
        row = existing.get(digest)
        width, height = (sizes or {}).get(url, (None, None))
        if row is None:
            session.add(
                ProductImage(
                    product_id=product_id,
                    source_url=url,
                    source_url_hash=digest,
                    position=position,
                    is_primary=position == 0,
                    width_px=width,
                    height_px=height,
                    ai_mark=ai_mark(url, width, height),
                )
            )
            result.added += 1
        else:
            if width and height:
                row.width_px, row.height_px = width, height
            row.ai_mark = ai_mark(url, row.width_px, row.height_px)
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
    held: list[str] = field(default_factory=list)  # changes that wait for a person (db/strange.py)


def _pictures_wait(
    session: Session,
    upsert: UpsertResult,
    urls: list[str],
    sizes: dict[str, tuple[int, int]] | None,
    *,
    known_only: bool,
) -> bool:
    """All pictures are other ones, or the page has another product's name: the old stay until a person has looked
    (db/strange.py)."""
    if upsert.action == "new":
        return False
    product = session.get(Product, upsert.product_id)
    assert product is not None
    have = {
        picture_key(u)
        for u in session.scalars(
            select(ProductImage.source_url).where(ProductImage.product_id == product.id)
        )
    }
    attributes = dict(product.attributes or {})
    held = dict(attributes.get("held") or {})
    other = strange.pictures(have, {picture_key(u) for u in urls})
    said_before = strange.was_refused(attributes, "pictures", urls)
    if not said_before and "pictures" in (attributes.get("refused") or {}):
        attributes["refused"] = {k: v for k, v in attributes["refused"].items() if k != "pictures"}
        if not attributes["refused"]:
            attributes.pop("refused")
    waits = other and (said_before or not known_only or "pictures" in held)
    known_sizes = {u: list(sizes[u]) for u in urls if sizes and u in sizes}
    if waits and not said_before:
        strange.hold(attributes, "pictures", len(have), urls, datetime.now(UTC), sizes=known_sizes)  # fmt: skip
    elif (
        upsert.another_product and "name" in held
    ):  # some of them are the same: they go with the name
        page = {**held["name"].get("page", {}), "pictures": urls, "sizes": known_sizes}
        attributes["held"] = {**held, "name": {**held["name"], "page": page}}
        waits = True
    elif "pictures" in held:
        held.pop("pictures")
        attributes["held"] = held
        if not held:
            attributes.pop("held")
    if attributes != (product.attributes or {}):
        values = {"attributes": attributes, "review_reasons": list(product.review_reasons or [])}
        _with_held_reasons(values)
        for name, value in values.items():
            setattr(product, name, value)
        session.flush()
        if "review_reasons" not in upsert.changed:
            upsert.changed.append("review_reasons")
            upsert.action = "updated"
    return waits or upsert.another_product


def decide_change(
    session: Session, product_id: int, *, accept: bool, what: str | None = None
) -> tuple[Product, list[str]]:
    """What a person says about held changes: take them over, or keep what we had. A refused value is not asked about
    again while the store says the same."""
    product = _ours_to_change(session, product_id)
    attributes = dict(product.attributes or {})
    held = dict(attributes.get("held") or {})
    chosen = [w for w in strange.WHAT if w in held and what in (None, w)]
    if not chosen:
        raise ValueError(
            f"Product {product_id} has no held change" + (f" of its {what}" if what else "")
        )
    for one in chosen:
        waiting = held.pop(one)
        new = waiting["new"]
        if not accept:
            attributes["refused"] = {**(attributes.get("refused") or {}), one: new}
        elif one == "price":
            product.price = Decimal(new)
            attributes.pop("price_seen", None)
        elif one == "name":
            page = waiting.get("page") or {}
            attributes = {**(page.get("attributes") or {}), **{k: attributes[k] for k in ("refused",) if k in attributes}}  # fmt: skip
            _is_that_thing(session, product, new, page)
        else:
            _take_pictures(session, product, new, waiting.get("sizes"))
    attributes["held"] = held
    if not held:
        attributes.pop("held")
    values: dict[str, Any] = {
        "attributes": attributes,
        "review_reasons": list(product.review_reasons or []),
    }
    _with_held_reasons(values)
    for name, value in values.items():
        setattr(product, name, value)
    session.flush()
    return product, chosen


def _is_that_thing(session: Session, product: Product, title: str, page: dict[str, Any]) -> None:
    """The page's new product is right: its name, and with it everything else the page says about it."""
    product.title = title
    for name, value in (page.get("values") or {}).items():
        if name in DIMENSION_FIELDS and product.dimension_source == "manual":
            continue  # a size that a person measured is only changed by a person
        numeric = isinstance(Product.__table__.c[name].type, Numeric) and value is not None
        setattr(product, name, Decimal(value) if numeric else value)
    if "reasons" in page:
        product.review_reasons = list(page["reasons"])
    if page.get("pictures"):
        _take_pictures(session, product, page["pictures"], page.get("sizes"))
    flag_model_refresh(session, product.id)


def _take_pictures(
    session: Session, product: Product, urls: list[str], sizes: dict[str, Any] | None
) -> None:
    known = {url: (int(size[0]), int(size[1])) for url, size in (sizes or {}).items()}
    if sync_images(session, product.id, urls, len(urls), known).primary_changed:
        flag_model_refresh(session, product.id)


def _ours_to_change(session: Session, product_id: int) -> Product:
    """A product the scraper may touch. One that a person added belongs to the dashboard."""
    product = session.get(Product, product_id)
    if product is None:
        raise LookupError(f"No product with id {product_id}")
    if session.scalar(select(Store.slug).where(Store.id == product.store_id)) == OWN_STORE:
        raise ValueError(f"Product {product_id} was added by hand: change it in the dashboard")
    return product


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
    if _pictures_wait(
        session,
        upsert,
        clean.image_urls[:max_images],
        clean.image_sizes,
        known_only=not touch_scraped_at,
    ):
        images = ImageSync()
    else:
        images = sync_images(
            session, upsert.product_id, clean.image_urls, max_images, clean.image_sizes
        )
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
        held=_held_now(session, upsert.product_id),
    )


def _held_now(session: Session, product_id: int) -> list[str]:
    product = session.get(Product, product_id)
    held = (product.attributes or {}).get("held") if product is not None else None
    return [w for w in strange.WHAT if w in (held or {})]


# ---------------------------------------------------------------- discontinued products


def mark_inactive(
    session: Session,
    store_id: int,
    seen_urls: set[str],
    *,
    unread_pages: Collection[str] = (),
    continues: bool = False,
) -> int:
    """Products of this store whose URL was not seen in a complete, healthy run become inactive.
    Nothing is ever deleted. An empty `seen_urls` deactivates nothing (safety), and so does a page
    that could not be read: it says nothing about its colours and sizes. `continues`: an earlier run was cut off after
    it had read everything, so this one had nothing left to see (its pages are in `unread_pages`)."""
    if not seen_urls and not (continues and unread_pages):
        return 0
    result = session.execute(
        update(Product)
        .where(
            Product.store_id == store_id,
            Product.is_active.is_(True),
            Product.source_url.notin_(seen_urls),
            func.split_part(Product.source_url, "?", 1).notin_(unread_pages),
        )
        .values(is_active=False)
    )
    return result.rowcount or 0


# ---------------------------------------------------------------- run log


def start_run(session: Session, store_id: int) -> int:
    """One run per store at a time (core/gate.py), so a run that still says "running" was cut off: the computer was
    switched off, or the program was ended."""
    session.execute(
        update(ScrapeRun)
        .where(ScrapeRun.store_id == store_id, ScrapeRun.status == "running")
        .values(
            status="failed",
            finished_at=datetime.now(UTC),
            notes="the program ended in the middle of the run",
        )
    )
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
    product = _ours_to_change(session, product_id)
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


def leaf_category_slugs(session: Session) -> list[str]:
    """Categories a product can be filed under: those with no children."""
    parent_ids = select(Category.parent_id).where(Category.parent_id.is_not(None))
    return list(
        session.scalars(
            select(Category.slug).where(Category.id.not_in(parent_ids)).order_by(Category.slug)
        )
    )


def set_category(session: Session, product_id: int, slug: str) -> Product:
    """File a product under the category a person chose. Scraping never changes it afterwards."""
    leaves = leaf_category_slugs(session)
    if slug not in leaves:
        raise ValueError(
            f"'{slug}' is not a category a product can be filed under. Choose one of: "
            + ", ".join(leaves)
        )
    product = _ours_to_change(session, product_id)
    category = session.scalar(select(Category).where(Category.slug == slug))
    assert category is not None
    product.category_id = category.id
    product.placement_type = category.placement_type
    product.category_source = "manual"
    reasons = [r for r in (product.review_reasons or []) if not is_category_reason(r)]
    product.review_reasons = reasons
    product.needs_review = bool(reasons)
    session.flush()
    return product


def list_needs_review(
    session: Session, store_slug: str | None = None, limit: int = 20
) -> list[tuple[Product, str]]:
    """Active products waiting for a human look, newest first, with their store slug."""
    stmt = (
        select(Product, Store.slug)
        .join(Store, Store.id == Product.store_id)
        .where(Product.needs_review.is_(True), Product.is_active.is_(True), Store.slug != OWN_STORE)
        .order_by(Product.id.desc())
        .limit(limit)
    )
    if store_slug:
        stmt = stmt.where(Store.slug == store_slug)
    return [(product, slug) for product, slug in session.execute(stmt).all()]
