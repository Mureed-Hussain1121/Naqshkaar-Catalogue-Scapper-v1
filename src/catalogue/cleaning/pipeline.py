"""clean(): RawProduct -> CleanProduct, using the rules in SKILL.md section 8.

Pure function: no database, no network. Everything it needs comes in through CleaningContext.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from catalogue.cleaning import beds, sanity, sets, validate, variants
from catalogue.cleaning.categories import (
    CategoryResolver,
    TitleCategoryMatcher,
    load_category_map,
    refine_category,
)
from catalogue.cleaning.dimensions import DimensionResult, resolve_dimensions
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
    refine: dict[str, tuple[str, ...]] = field(default_factory=dict)  # slug -> words that mean it
    published: bool = True  # False: the app has no such category
    ranges: sanity.Ranges | None = None  # plausible sizes in cm (config/size_ranges.yaml)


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
        ranges = sanity.load_ranges(config_dir, {c["slug"] for c in flat if c["is_leaf"]})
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
                refine=dict(c.get("refine") or {}),
                published=bool(c.get("published", True)),
                ranges=ranges.get(c["slug"]),
            )
        leaves = {c["name"]: c["slug"] for c in flat if c["is_leaf"]}
        mapping = load_category_map(config_dir, store_slug, set(categories))
        return cls(store_slug, categories, CategoryResolver(mapping, leaves))


def _spec_value(spec: dict[str, str], names: tuple[str, ...]) -> str | None:
    for key, value in spec.items():
        if key.strip().casefold() in names and value:
            return value
    return None


def _doubt_parts(
    dims: DimensionResult, parts: list[dict[str, Any]], label: str | None, slug: str | None, ctx: CleaningContext
) -> None:  # fmt: skip
    """A set is as good as its parts: each one's size must make sense for what it is."""
    main = sets.main_of(parts, slug)
    for part in parts:
        info = ctx.categories.get(part["category"])
        doubts = sanity.check(
            name=part["name"],
            label=label if part is main else None,
            slug=part["category"],
            size={axis: Decimal(part[axis]) for axis in ("width", "depth", "height")},
            ranges=info.ranges if info else None,
        )
        if doubts:
            dims.reasons.extend(d for d in doubts if d not in dims.reasons)
            dims.confidence = "low"


def clean(
    raw: RawProduct, ctx: CleaningContext, *, category_override: str | None = None
) -> CleanProduct:
    """Clean one raw record. Raises RecordRejected (hard failure) or returns a CleanProduct
    whose `review_reasons` list every soft problem found.

    `category_override` is a category a PERSON chose for this product (`set-category`). It replaces
    the one found from the store, and is used for everything that depends on the category:
    placement type, default sizes and the conflict check (which is skipped: a person decided)."""
    reasons: list[str] = []

    base_title = clean_title(raw.title)
    label = cap(clean_title(raw.variant_label), 120)
    title = clean_title(variants.name(base_title, label))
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
    if slug and not category_override and slug in ctx.categories:
        # the store's own words: "L Shape" makes a sofa a corner sofa, "King" a bed a king bed
        slug = refine_category(ctx.categories[slug].refine, slug, label, base_title)
    info = ctx.categories.get(slug) if slug else None
    if info is None:
        reasons.append(validate.UNMAPPED_CATEGORY)
    elif category_override is None:
        suggested = ctx.title_matcher.conflict(title, info.slug)
        if suggested:
            reasons.append(f"{validate.CATEGORY_CONFLICT}:{suggested}")
    if raw.picture_unsure:
        reasons.append(validate.VARIANT_PICTURE_UNKNOWN)

    # ---- text fields ----
    spec = {
        k: v
        for k, v in ((clean_title(k), clean_text(v)) for k, v in raw.spec_table.items())
        if k and v
    }
    if description is None:
        reasons.append(validate.MISSING_DESCRIPTION)

    # ---- dimensions ----
    parts = None
    dims = None
    slug_now = info.slug if info else None
    several = sets.is_set(title) or bool(sets.nest_parts(title or "", slug_now, spec))
    if several and not sets.sold_alone(label, spec):
        own = variants.own_sizes(spec, None, label) if variants.size_words(label) else spec
        parts, biggest = sets.components(title or "", slug_now, own, whole=spec, label=label)
        if parts and beds.disagrees(label, sets.main_of(parts, slug_now)):
            parts = None  # the choice's own name gives the bed another size than the page
        if parts and biggest:
            dims = DimensionResult(
                biggest["width"], biggest["depth"], biggest["height"], "scraped_spec", "high"
            )
            _doubt_parts(dims, parts, label, slug_now, ctx)
        else:
            reasons.append(sets.R_PARTS_MISSING)
    elif sets.comes_with_chairs(spec, slug_now):
        parts, biggest = sets.components(title or "", slug_now, {}, whole=spec, label=label)
        if parts and biggest:
            dims = DimensionResult(
                biggest["width"], biggest["depth"], biggest["height"], "scraped_spec", "high"
            )
            _doubt_parts(dims, parts, label, slug_now, ctx)
        else:
            reasons.append(sets.R_PARTS_MISSING)
    if dims is None:
        own = sets.only_its_own(sets.the_whole(sets.named_piece(label, spec)), slug_now)
        own = (
            variants.own_sizes(own, base_title, label) if label else variants.own_doors(own, title)
        )
        dims = resolve_dimensions(
            spec_table=own,
            # another size's line was taken out of the table; the description still has it
            description=description if spec.items() <= own.items() else None,
            title=title,
            default=info.default_dims if info else None,
            placement_type=info.placement_type if info else None,
            lies_lengthwise=bool(info and info.slug.startswith("bed")),
        )
        if slug_now and slug_now.startswith("bed"):
            beds.turn_to_its_mattress(dims, spec, label)
        if (
            raw.extra.get("sizes_differ")
            and dims.source != "category_default"
            and variants.size_not_named(own, label)
        ):
            dims.reasons.append(sanity.R_NOT_NAMED)
            dims.confidence = "low"
    if dims.source != "category_default" and not parts:
        size = {"width": dims.width_cm, "depth": dims.depth_cm, "height": dims.height_cm}
        doubts = sanity.check(
            name=base_title,
            label=label,
            slug=info.slug if info else None,
            size={a: v for a, v in size.items() if v is not None},
            ranges=info.ranges if info else None,
        )
        if sanity.part_taller(own, dims.height_cm):
            doubts.append(sanity.R_PART_TALLER)
        if doubts:
            dims.reasons.extend(doubts)
            dims.confidence = "low"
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
        color=cap(
            clean_title(
                variants.colour(raw.variant_options) or _spec_value(spec, _SPEC_KEYS["color"])
            ),
            100,
        ),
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
        line_id=cap(raw.line_id, 200),
        variant_label=label,
        components=parts,
        image_urls=images,
        image_sizes=raw.image_sizes,
        attributes=attributes,
    )
