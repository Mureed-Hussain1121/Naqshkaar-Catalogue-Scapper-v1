"""Hard-fail rules (record rejected) versus soft flags (record saved, needs review).

SKILL.md section 8.6:
  hard fail: no title, no price, no product URL, no usable image (plus no source id)
  soft flag: low-confidence dimensions, out-of-range values, unmapped category, no description
"""

from __future__ import annotations

from decimal import Decimal

# Reason codes (stored in products.review_reasons)
UNMAPPED_CATEGORY = "unmapped_category"
CATEGORY_CONFLICT = "category_conflict"  # followed by ":<slug the title points to>"
MISSING_DESCRIPTION = "missing_description"
VARIANT_PICTURE_UNKNOWN = "variant_picture_unknown"  # no picture is tied to this colour or size
MULTIPLE_PRICES = "multiple_prices_in_field"


class RecordRejected(Exception):
    """The record cannot be saved. `reasons` lists every hard failure found."""

    def __init__(self, reasons: list[str], source_url: str | None = None):
        super().__init__(f"Record rejected ({', '.join(reasons)}): {source_url or 'unknown url'}")
        self.reasons = reasons
        self.source_url = source_url


def hard_failures(
    *,
    title: str | None,
    price: Decimal | None,
    product_url: str | None,
    image_urls: list[str],
    source_product_id: str | None,
) -> list[str]:
    failures = []
    if not source_product_id:
        failures.append("missing_source_product_id")
    if not title:
        failures.append("missing_title")
    if price is None:
        failures.append("missing_price")
    elif price <= 0:
        failures.append("invalid_price")
    if not product_url:
        failures.append("missing_product_url")
    if not image_urls:
        failures.append("missing_image")
    return failures
