"""clean(): RawProduct -> CleanProduct, using the rules in SKILL.md section 8.

Pure function: no database, no network. Everything it needs comes in through CleaningContext.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from catalogue.cleaning import validate
from catalogue.cleaning.categories import (
    CategoryResolver,
    TitleCategoryMatcher,
    load_category_map,
)
from catalogue.cleaning.dimensions import resolve_dimensions
from catalogue.cleaning.price import detect_currency, extract_amounts
from catalogue.cleaning.text import (
    cap,
    clean_text,
    clean_title,
    normalize_urls,
    parse_availability,
)
from catalogue.schema import CleanProduct, RawProduct
from catalogue.seed import flatten_categories, load_defaults

_DESCRIPTION_MAX = 5000
_SPEC_KEYS = {
    "color": ("color", "colour", "finish"),
    "material": ("material", "fabric", "upholstery", "frame material"),
    "style": ("style", "design style"),
}


@dataclass(frozen=True)
class CategoryInfo:
    slug: str
    name: str
    placement_type: str | None
    default_dims: dict[str, Decimal] | None  # width/depth/height in cm
    keywords: tuple[str, ...] = ()  # title words for this category (config/categories.yaml)


@dataclass
class CleaningContext:
    store_slug: str
    categories: dict[str, CategoryInfo]
    resolver: CategoryResolver
    default_currency: str = "PKR"
    title_matcher: TitleCategoryMatcher = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.title_matcher = TitleCategoryMatcher(
            {slug: info.keywords for slug, info in self.categories.items()}
        )

    @classmethod
    def from_config(cls, config_dir: Path, store_slug: str) -> CleaningContext:
        """Build the context from config/categories.yaml, category_defaults.yaml and
        config/category_map/<store>.yaml. Needs no database."""
        flat = flatten_categories(config_dir)
        defaults = load_defaults(config_dir, flat)
        categories = {}
        for c in flat:
            dims = defaults.get(c["slug"])
            categories[c["slug"]] = CategoryInfo(
                slug=c["slug"],
                name=c["name"],
                placement_type=c["placement_type"],
                default_dims=(
                    {
                        "width": Decimal(str(dims["width_cm"])),
                        "depth": Decimal(str(dims["depth_cm"])),
                        "height": Decimal(str(dims["height_cm"])),
                    }
                    if dims
                    else None
                ),
                keywords=tuple(c.get("keywords") or ()),
            )
        leaves = {c["name"]: c["slug"] for c in flat if c["is_leaf"]}
        mapping = load_category_map(config_dir, store_slug, set(categories))
        return cls(store_slug, categories, CategoryResolver(mapping, leaves))


def _spec_value(spec: dict[str, str], names: tuple[str, ...]) -> str | None:
    for key, value in spec.items():
        if key.strip().casefold() in names and value:
            return value
    return None


def clean(
    raw: RawProduct, ctx: CleaningContext, *, category_override: str | None = None
) -> CleanProduct:
    """Clean one raw record. Raises RecordRejected (hard failure) or returns a CleanProduct
    whose `review_reasons` list every soft problem found.

    `category_override` is a category a PERSON chose for this product (`set-category`). It replaces
    the one found from the store, and is used for everything that depends on the category:
    placement type, default sizes and the conflict check (which is skipped: a person decided)."""
    reasons: list[str] = []

    title = clean_title(raw.title)
    description = clean_text(raw.description, max_len=_DESCRIPTION_MAX)
    brand = cap(clean_title(raw.brand), 100)

    # ---- price and currency ----
    amounts = extract_amounts(raw.price_raw)
    price = min(amounts) if amounts else None
    if len(amounts) > 1:
        reasons.append(validate.MULTIPLE_PRICES)
    currency = detect_currency(raw.currency_raw, raw.price_raw, default=ctx.default_currency)
    attributes: dict[str, Any] = {}
    original = extract_amounts(raw.original_price_raw)
    if price is not None and original and max(original) > price:
        attributes["original_price"] = str(max(original))

    # ---- images and URL ----
    images = normalize_urls(raw.image_urls, base=raw.source_url)
    product_url = raw.source_url if normalize_urls([raw.source_url]) else None

    # ---- hard failures stop here ----
    failures = validate.hard_failures(
        title=title,
        price=price,
        product_url=product_url,
        image_urls=images,
        source_product_id=(raw.source_product_id or "").strip() or None,
    )
    if failures:
        raise validate.RecordRejected(failures, raw.source_url)

    # ---- category ----
    path = [p for p in (clean_title(x) for x in raw.category_path) if p]
    slug = category_override or ctx.resolver.resolve(path)
    info = ctx.categories.get(slug) if slug else None
    if info is None:
        reasons.append(validate.UNMAPPED_CATEGORY)
    elif category_override is None:
        suggested = ctx.title_matcher.conflict(title, info.slug)
        if suggested:
            reasons.append(f"{validate.CATEGORY_CONFLICT}:{suggested}")

    # ---- text fields ----
    spec = {
        k: v
        for k, v in ((clean_title(k), clean_text(v)) for k, v in raw.spec_table.items())
        if k and v
    }
    if description is None:
        reasons.append(validate.MISSING_DESCRIPTION)

    # ---- dimensions ----
    dims = resolve_dimensions(
        spec_table=spec,
        description=description,
        title=title,
        default=info.default_dims if info else None,
        placement_type=info.placement_type if info else None,
    )
    for reason in dims.reasons:
        if reason not in reasons:
            reasons.append(reason)

    if spec:
        attributes["spec"] = spec
    if raw.extra:
        attributes["extra"] = raw.extra

    return CleanProduct(
        store_slug=raw.store_slug,
        source_product_id=(raw.source_product_id or "").strip(),
        source_url=raw.source_url,
        product_url=product_url or raw.source_url,
        title=title or "",
        description=description,
        brand=brand,
        category_slug=info.slug if info else None,
        style=cap(clean_title(_spec_value(spec, _SPEC_KEYS["style"])), 100),
        color=cap(clean_title(_spec_value(spec, _SPEC_KEYS["color"])), 100),
        material=cap(clean_title(_spec_value(spec, _SPEC_KEYS["material"])), 100),
        price=price if price is not None else Decimal(0),
        currency=currency,
        in_stock=parse_availability(raw.availability_raw),
        width_cm=dims.width_cm,
        depth_cm=dims.depth_cm,
        height_cm=dims.height_cm,
        dimension_source=dims.source,
        dimension_confidence=dims.confidence,
        placement_type=info.placement_type if info else None,
        needs_review=bool(reasons),
        review_reasons=reasons,
        image_urls=images,
        attributes=attributes,
    )
