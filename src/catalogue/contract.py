"""The published-product contract (contract/catalogue-product/v1), seen from the scraper.

The scraper owns the facts; the 3D dashboard adds the model, the thumbnail and the row in Supabase.
This module says which facts a saved product has in the contract's own words, and why a product may
not be published yet.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from catalogue.cleaning.validate import MISSING_DESCRIPTION
from catalogue.config import PROJECT_ROOT
from catalogue.db.models import Product
from catalogue.db.repository import price_day
from catalogue.pictures import best

CONTRACT_DIR = PROJECT_ROOT / "contract" / "catalogue-product" / "v1"

#: The only review reason that does not stop a product: no description is a gap, not a doubt.
HARMLESS_REASONS = frozenset({MISSING_DESCRIPTION})


def _text(value: Decimal | None, places: str) -> str | None:
    return None if value is None else format(value.quantize(Decimal(places)), "f")


def facts(product: Product, store_name: str, category_slug: str | None) -> dict[str, Any]:
    """Every contract field the scraper knows; the model and thumbnail paths are not its job."""
    seen = price_day(product)  # not the day of the last run: the store may say another price since
    checked = datetime.fromisoformat(seen) if seen else product.updated_at
    return {
        "source_product_id": product.source_product_id,
        "line_id": product.line_id or f"handle:{product.source_product_id}",
        "variant_label": product.variant_label,
        "name": product.title[:200],
        "category": category_slug,
        "description": product.description,
        "brand": product.brand,
        "retailer": store_name,
        "product_url": product.product_url,
        "price": _text(product.price, "0.01"),
        "currency": product.currency,
        "price_checked_at": checked.astimezone(UTC).isoformat() if checked else None,
        "in_stock": product.in_stock,
        "is_active": product.is_active,
        "width": _text(product.width_cm, "0.1"),
        "depth": _text(product.depth_cm, "0.1"),
        "height": _text(product.height_cm, "0.1"),
        "dimension_unit": "cm",
        "dimension_source": product.dimension_source,
        "dimension_confidence": product.dimension_confidence,
        "color": product.color,
        "material": product.material,
        "components": product.components,
    }


def blocking_reasons(
    product: Product,
    *,
    category_published: bool,
    minimum_picture_px: int = 0,
    shared_pictures: frozenset[str] = frozenset(),
) -> list[str]:
    """Why this product may not be modelled and published now. Empty: it may. `minimum_picture_px` is for
    the best real picture, not for the first one; `shared_pictures` also show another colour or size."""
    reasons = [r for r in product.review_reasons or [] if r not in HARMLESS_REASONS]
    if not product.is_active:
        reasons.append("no_longer_listed")
    if product.in_stock is False:
        reasons.append("out_of_stock")
    if not category_published:
        reasons.append("category_not_in_app")
    if product.price is None or product.price <= 0:
        reasons.append("no_price")
    if product.currency != "PKR":
        reasons.append("not_pkr")
    if None in (product.width_cm, product.depth_cm, product.height_cm):
        reasons.append("size_incomplete")
    elif product.dimension_source == "category_default" or product.dimension_confidence == "low":
        if not any("dimension" in r for r in reasons):
            reasons.append("size_not_trusted")
    if not any(i.is_primary for i in product.images):
        reasons.append("no_picture")
    elif minimum_picture_px:
        why = best(product.images, minimum_picture_px, shared=shared_pictures)[1]
        if why:
            reasons.append(why)
    return reasons
