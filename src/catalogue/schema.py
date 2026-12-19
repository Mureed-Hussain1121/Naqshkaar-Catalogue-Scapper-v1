"""Canonical product models shared by every adapter and by the cleaning pipeline.

RawProduct   = what an adapter extracted from a page (strings, as found; nothing cleaned).
CleanProduct = the normalised, validated record that is saved to the database.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RawProduct(BaseModel):
    """Extracted values exactly as they appear on the page. Adapters never clean anything."""

    model_config = ConfigDict(extra="forbid")

    store_slug: str
    source_url: str
    source_product_id: str | None = None
    title: str | None = None
    price_raw: str | None = None  # current selling price as shown, e.g. "Rs. 45,999"
    original_price_raw: str | None = None  # crossed-out price on sale items
    currency_raw: str | None = None
    description: str | None = None  # may contain HTML
    brand: str | None = None
    category_path: list[str] = Field(default_factory=list)  # breadcrumb, e.g. ["Home", "Sofas"]
    image_urls: list[str] = Field(default_factory=list)
    spec_table: dict[str, str] = Field(default_factory=dict)  # "Dimensions" -> "200 x 90 x 80 cm"
    availability_raw: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    # Set when the store sells this product in several colours or sizes: one RawProduct per variant.
    line_id: str | None = None  # "<store>:<the store's product id>", shared by all its variants
    variant_label: str | None = None  # as the store words it, e.g. "2 Seater / Red"
    variant_options: dict[str, str] = Field(default_factory=dict)  # {"Colors": "Red"}
    picture_unsure: bool = False  # no picture is tied to this variant: a person must look
    image_sizes: dict[str, tuple[int, int]] = Field(default_factory=dict)  # url -> full size in px


class CleanProduct(BaseModel):
    """Normalised product, ready for the `products` table (see SKILL.md section 7)."""

    store_slug: str
    source_product_id: str
    source_url: str
    product_url: str

    title: str
    description: str | None = None
    brand: str | None = None
    category_slug: str | None = (
        None  # slug of OUR category; None if the store's category is unmapped
    )
    style: str | None = None
    color: str | None = None
    material: str | None = None

    price: Decimal
    currency: str = "PKR"
    in_stock: bool | None = None

    width_cm: Decimal | None = None
    depth_cm: Decimal | None = None
    height_cm: Decimal | None = None
    dimension_source: str | None = None  # scraped_spec | parsed_text | category_default
    dimension_confidence: str | None = None  # high | medium | low
    placement_type: str | None = None  # floor | wall | ceiling | surface (from our category)

    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)

    line_id: str | None = None
    variant_label: str | None = None
    components: list[dict[str, Any]] | None = None  # parts of a set, sizes in cm as text

    image_urls: list[str] = Field(default_factory=list)
    image_sizes: dict[str, tuple[int, int]] = Field(default_factory=dict)
    attributes: dict[str, Any] = Field(default_factory=dict)  # JSON-serialisable extras
