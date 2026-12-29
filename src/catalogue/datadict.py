"""The data dictionary (docs/data_dictionary.md), generated from the real table definitions.

The structure (columns, types, defaults, keys) comes from SQLAlchemy, so it cannot drift from the
database. The human descriptions live in DESCRIPTIONS below; a test fails if a column has no
description or the committed document is out of date (`python -m catalogue.cli data-dictionary`).

3D column: what the future 3D pipeline does with a column. `R` reads it, `W` writes it.
"""

from __future__ import annotations

from sqlalchemy import Column, Table
from sqlalchemy.dialects import postgresql

from catalogue.db.models import (
    DIMENSION_CONFIDENCES,
    DIMENSION_SOURCES,
    MODEL_STATUSES,
    PLACEMENT_TYPES,
    RUN_STATUSES,
    Base,
)

# table -> purpose
TABLES: dict[str, str] = {
    "stores": "The retailers we scrape.",
    "categories": "OUR category tree: rooms at the top, the things a user places in a room as leaves.",
    "store_category_map": "Optional explicit mapping from a store's own category names to ours (also kept in config/category_map).",
    "category_defaults": "Typical size per leaf category, used only when a product has no dimensions.",
    "raw_products": "Exactly what an adapter extracted from a page, before any cleaning. A new row is added only when the content changed, so cleaning can be re-run (`reclean`) without fetching pages.",
    "products": "The catalogue: one clean row per product, with its link to the retailer, its size in cm, and the slots the 3D pipeline fills.",
    "product_images": "Links to a product's pictures on the store's site, in order. Nothing is downloaded here; the 3D studio fetches the ones it needs.",
    "scrape_runs": "One row per scrape run: what was found, what changed and whether the run could be trusted.",
    "scrape_progress": "Where an unfinished run stopped, so the next one goes on from there. Empty when nothing is unfinished.",
}

# table -> column -> (3D access, description)
DESCRIPTIONS: dict[str, dict[str, tuple[str, str]]] = {
    "stores": {
        "id": ("", "Internal id."),
        "slug": ("", "Short unique name used in config files and commands, e.g. `habitt`."),
        "name": ("", "Display name of the retailer."),
        "base_url": ("", "The store's web address."),
        "created_at": ("", "When the store was added."),
    },
    "scrape_progress": {
        "store_id": ("", "The store being read."),
        "scope": (
            "",
            "What the run reads: `all`, or `category:<name>`. A run continues only its own kind.",
        ),
        "state": (
            "",
            "The collections already read, the place in the current one, and the product pages seen.",
        ),
        "started_at": (
            "",
            "When the unfinished run began. After two days it is dropped and a run starts again.",
        ),
        "updated_at": ("", "When the place was last written down."),
    },
    "categories": {
        "id": ("R", "Internal id."),
        "name": ("R", "Display name, e.g. `Sofas`."),
        "slug": ("R", "Short unique name, e.g. `sofa`. Used in config files."),
        "parent_id": (
            "R",
            "The room this category belongs to (`Living Room` for `Sofas`); empty for rooms.",
        ),
        "placement_type": (
            "R",
            "Where the item goes in a room. Leaves only; rooms have none. See allowed values below.",
        ),
    },
    "store_category_map": {
        "id": ("", "Internal id."),
        "store_id": ("", "The store the name belongs to."),
        "store_category_path": ("", "The store's category name or breadcrumb path."),
        "category_id": ("", "Our category it maps to."),
    },
    "category_defaults": {
        "category_id": ("", "The leaf category."),
        "width_cm": (
            "",
            "Typical width (left to right) in cm. APPROXIMATE and editable in config/category_defaults.yaml.",
        ),
        "depth_cm": ("", "Typical depth (front to back) in cm."),
        "height_cm": ("", "Typical height in cm."),
    },
    "raw_products": {
        "id": ("", "Internal id."),
        "store_id": ("", "The store."),
        "source_product_id": ("", "The store's own product id (for Habitt: the URL handle)."),
        "source_url": ("", "Page the record was read from."),
        "payload": (
            "",
            "The extracted record as JSON: title, price text, description HTML, spec list, image links ...",
        ),
        "content_hash": ("", "SHA-256 of the payload; used to detect that a page changed."),
        "fetched_at": ("", "When this version was last seen."),
    },
    "products": {
        "id": ("R", "THE product id. The 3D pipeline identifies products by it."),
        "store_id": ("", "The store."),
        "source_product_id": (
            "",
            "The store's own product id; together with the store it is unique.",
        ),
        "source_url": ("", "Page the product was scraped from (the canonical URL)."),
        "title": ("R", "Cleaned product name."),
        "description": ("", "Cleaned plain-text description."),
        "brand": ("", "Brand if known, otherwise the store's default."),
        "category_id": (
            "R",
            "Our category. Empty when the store's category could not be mapped (the product is then flagged `unmapped_category`).",
        ),
        "category_source": (
            "",
            "`scraped`: the category comes from the store collection the product was found in. `manual`: chosen with `set-category`; scraping never changes it and uses it for placement and default sizes.",
        ),
        "style": ("", "Style if the store's spec list names one."),
        "color": ("", "Colour if the store's spec list names one."),
        "material": ("", "Material if the store's spec list names one."),
        "price": (
            "",
            "Current selling price. A price before a discount is kept in `attributes.original_price`.",
        ),
        "currency": ("", "ISO currency code (PKR by default)."),
        "in_stock": ("", "True / false when the store says so, empty when unknown."),
        "width_cm": ("R", "Width (left to right) in centimetres. Scale the 3D model to this."),
        "depth_cm": ("R", "Depth (front to back) in centimetres."),
        "height_cm": ("R", "Height in centimetres."),
        "dimension_source": ("R", "Where the three sizes came from. See allowed values below."),
        "dimension_confidence": ("R", "How far to trust the sizes. See allowed values below."),
        "placement_type": ("R", "Where the item goes in a room, taken from its category."),
        "needs_review": ("", "True while at least one `review_reasons` entry exists."),
        "review_reasons": ("", "Why a person should look at this product. Codes are listed below."),
        "line_id": (
            "R",
            "Groups the colours and sizes of one product: `<store>:<the store's product id>`.",
        ),
        "variant_label": (
            "R",
            "The colour and size as the store words them, e.g. `2 Seater / Red`; empty without variants.",
        ),
        "components": (
            "R",
            "For a set: its parts as JSON, each with its own size in cm as text (contract v1). The product's own size is then its largest part's.",
        ),
        "product_url": ("R", "The retailer's page: the destination of the Buy button."),
        "attributes": (
            "",
            "Extra store-specific data as JSON: `spec` (the cleaned spec list), `original_price`, `extra`, `held` and `refused` "
            "(changes that wait for a person, or that a person said no to), `price_seen` (the day our price was last seen, "
            "when the store says another one since).",
        ),
        "is_active": (
            "R",
            "False when the store no longer lists the product. Rows are never deleted.",
        ),
        "model3d_url": (
            "W",
            "Link to the generated 3D model (GLB). Written ONLY by the 3D pipeline; the scraper never touches it.",
        ),
        "model_status": (
            "R W",
            "Progress of the 3D model. New products start as `needs_model`. Written ONLY by the 3D pipeline.",
        ),
        "needs_model_refresh": (
            "R W",
            "Set by the scraper when the main image or the size of a product that already has a model changed. The 3D pipeline rebuilds the model and sets it back to false.",
        ),
        "first_seen_at": ("", "When the product first appeared."),
        "last_scraped_at": ("", "When a scrape last visited its page."),
        "updated_at": (
            "",
            "When anything about the product (including its pictures) last changed.",
        ),
    },
    "product_images": {
        "id": ("", "Internal id."),
        "product_id": ("R", "The product."),
        "source_url": ("R", "The picture's address on the store's site."),
        "source_url_hash": ("", "SHA-256 of `source_url`; identifies the picture."),
        "position": ("R", "Order of the pictures, starting at 0."),
        "is_primary": ("R", "True for the main picture (position 0). Exactly one per product."),
        "width_px": ("R", "Width at the store's full resolution, when the store says."),
        "height_px": ("R", "Height at the store's full resolution, when the store says."),
        "ai_mark": (
            "R",
            "`named`: the file name says an AI made it. `probable`: its exact size does (1254 x 1254 ...). Never chosen by itself.",
        ),
        "created_at": ("", "When the row was created."),
    },
    "scrape_runs": {
        "id": ("", "Run number."),
        "store_id": ("", "The store scraped."),
        "started_at": ("", "When the run began."),
        "finished_at": ("", "When it ended; empty while running (or if the process was killed)."),
        "status": ("", "How the run ended. See allowed values below."),
        "urls_found": ("", "Product pages found by discovery."),
        "products_new": ("", "Products added."),
        "products_updated": ("", "Products that changed (including their pictures)."),
        "products_unchanged": ("", "Products that did not change."),
        "products_failed": ("", "Products rejected or failed to load."),
        "products_flagged": ("", "Products saved with `needs_review = true`."),
        "notes": ("", "Warnings of the run, e.g. why it was marked suspect."),
    },
}

ENUMS: list[tuple[str, tuple[str, ...], dict[str, str]]] = [
    (
        "placement_type",
        PLACEMENT_TYPES,
        {
            "floor": "Stands on the floor (sofa, bed, rug).",
            "wall": "Hangs on a wall (mirror, wall light).",
            "ceiling": "Hangs from the ceiling (ceiling light).",
            "surface": "Sits on another object (not used by any category yet).",
        },
    ),
    (
        "dimension_source",
        DIMENSION_SOURCES,
        {
            "scraped_spec": "Read from the store's structured spec list.",
            "parsed_text": "Read from the description or title text.",
            "category_default": "At least one value estimated from `category_defaults`.",
            "manual": "Entered by a person with `set-dimensions`; the scraper never overwrites it.",
        },
    ),
    (
        "dimension_confidence",
        DIMENSION_CONFIDENCES,
        {
            "high": "All three sizes from the spec list, with a clear unit.",
            "medium": "All three sizes from free text, or from the spec list with a guessed unit.",
            "low": "Some value estimated from a default, only some axes found, or a value that looks wrong.",
        },
    ),
    (
        "model_status",
        MODEL_STATUSES,
        {
            "needs_model": "No 3D model yet (the starting state of every new product).",
            "placeholder": "A simple box built from the dimensions.",
            "generated": "Model generated automatically from the pictures.",
            "verified": "Model checked by a person.",
            "failed": "Generation failed; to be retried.",
        },
    ),
    (
        "scrape_runs.status",
        RUN_STATUSES,
        {
            "running": "In progress (or the process was killed before it finished).",
            "success": "Finished and looks healthy.",
            "stopped": "A person ended it (`stop`). What it had read is saved; the same command goes on from there within two days.",
            "suspect": "Finished but looks wrong (nothing found, many failures, or a sudden drop); nothing was marked inactive.",
            "failed": "Stopped early, e.g. robots.txt forbids the pages or the network is down.",
        },
    ),
]

# code -> meaning. Codes that carry details are written `code:detail` (e.g. `dimension_out_of_range:width`).
REVIEW_REASONS: dict[str, str] = {
    "unmapped_category": "The store's category is not in our category map, so the product has no category (and no default size).",
    "category_conflict": 'The title names a different category from the one the store collection gave (e.g. `category_conflict:armchair` for "Arlo Chair" in Sofas). The category is NOT changed; fix it with `set-category`, which clears this reason.',
    "variant_picture_unknown": "The store ties no picture to this colour or size. The pictures kept are those no other variant claims; a person must pick the right one in the dashboard.",
    "set_parts_missing": "The name says it is a set, and at least one part has no size of its own on the page; or a dining table's page also measures its chairs. A set is never measured as one box and never guessed.",
    "change_held": "The store changed something so much that it cannot be right: the price by more than 60 % or below Rs 500, the name into another product's, or all pictures (detail: `price`, `name`, `pictures`). The old value stays, both are in `attributes.held`, and a person decides with `accept-change` or `refuse-change`.",
    "dimension_implausible": "A size is outside what a product of this category can be, see `config/size_ranges.yaml` (detail: the axes). Never auto-corrected.",
    "dimension_name_mismatch": "The size contradicts the name (detail: `seats`, `doors`, `corner` or a bed size such as `king`).",
    "dimension_axes_swapped": "The size would make sense with two axes exchanged (detail: which). Never exchanged automatically.",
    "dimension_looks_like_inches": "The size only makes sense when read as inches.",
    "dimension_size_not_named": "Several sizes are sold and no size line says it is this one's: the size may be another's.",
    "dimension_without_mirror": "A dresser sold with a mirror, and the height is the dresser's alone. Its picture shows both.",
    "dimension_part_taller": "The page gives a back, headboard or overall height above the height of the whole piece.",
    "dimension_one_module": "One seat's size on a sofa for several people: probably one module of a modular sofa.",
    "missing_description": "The page has no description.",
    "multiple_prices_in_field": "The price field held several amounts (a range, or sale plus original); the lowest was used.",
    "dimension_from_category_default": "Some or all sizes are estimates from `category_defaults` (detail: the axes).",
    "dimensions_missing": "A size is missing and there is no default to use (detail: the axes).",
    "dimension_out_of_range": "A size is outside 0.5 to 600 cm or far from the category's usual size (detail: the axes). Never auto-corrected.",
    "dimension_unit_assumed_cm": "The text gave no unit, so centimetres were assumed.",
    "dimension_unit_guessed_inches": "No unit was given; inches fitted the category's usual size best, so they were converted.",
    "dimension_unit_guessed_mm": "No unit was given; millimetres fitted best, so they were converted.",
    "dimension_range_value": "A range such as 100-110 cm was given; the lower value was used.",
    "multiple_dimension_sets": "The page lists several size sets (e.g. 2-seater and 3-seater); the first was used.",
    "dimension_conflict": "A labelled size contradicts an unlabelled one in the same text; the labelled one was used.",
    "dimension_axes_ambiguous": "Length, width and depth were all given, so the width/depth assignment is uncertain.",
}

# codes that REJECT a record (it is not saved as a product; the raw record is kept)
REJECTION_REASONS: dict[str, str] = {
    "missing_source_product_id": "The adapter produced no product id.",
    "missing_title": "No title.",
    "missing_price": "No readable price.",
    "invalid_price": "The price is zero or negative.",
    "missing_product_url": "No valid product link.",
    "missing_image": "No usable image link.",
}


def _type(column: Column) -> str:
    return column.type.compile(dialect=postgresql.dialect())


def _default(column: Column) -> str:
    default = column.server_default
    if default is None:
        return ""
    arg = getattr(default, "arg", default)
    return f"`{str(arg).strip()}`"


def _key(column: Column) -> str:
    parts = []
    if column.primary_key:
        parts.append("PK")
    for fk in column.foreign_keys:
        parts.append(f"FK to {fk.column.table.name}.{fk.column.name}")
    if column.unique:
        parts.append("unique")
    return ", ".join(parts)


def tables() -> list[Table]:
    return [t for t in Base.metadata.sorted_tables if t.name in TABLES]


def render() -> str:
    out = [
        "# Data dictionary",
        "",
        "Generated by `python -m catalogue.cli data-dictionary` from the real table definitions: do not edit by hand.",
        "",
        "**3D pipeline column:** `R` = the 3D pipeline reads it, `W` = it writes it, empty = not its business.",
        "The scraper never writes `model3d_url` or `model_status`, and never overwrites sizes marked `manual`.",
        "",
        "## Contract with the 3D pipeline",
        "",
        "A product is ready for the pipeline when `is_active` is true and it has a primary image row.",
        "The pipeline should pick products with `model_status = 'needs_model'` (first model) or `needs_model_refresh = true` "
        "(the picture or size changed), scale the model to `width_cm`, `depth_cm`, `height_cm`, put it on the floor, wall or "
        "ceiling according to `placement_type`, and then write `model3d_url`, `model_status` and set `needs_model_refresh` "
        "back to false. Treat sizes with `dimension_confidence = 'low'` as approximate.",
        "",
    ]
    for table in tables():
        out += [f"## `{table.name}`", "", TABLES[table.name], "",
                "| Column | Type | Null | Default | Key | 3D | Description |", "|---|---|---|---|---|---|---|"]  # fmt: skip
        described = DESCRIPTIONS[table.name]
        for column in table.columns:
            access, description = described[column.name]
            out.append(
                f"| `{column.name}` | {_type(column)} | {'yes' if column.nullable else 'no'} | {_default(column)} "
                f"| {_key(column)} | {access} | {description} |"
            )
        out.append("")

    out += ["## Allowed values", ""]
    for name, values, meanings in ENUMS:
        out += [f"### `{name}`", "", "| Value | Meaning |", "|---|---|"]
        out += [f"| `{v}` | {meanings[v]} |" for v in values]
        out.append("")

    out += ["## Review reasons (`products.review_reasons`)", "",
            "Codes may carry a detail after a colon, e.g. `dimension_from_category_default:width,depth`.", "",
            "| Code | Meaning |", "|---|---|"]  # fmt: skip
    out += [f"| `{code}` | {meaning} |" for code, meaning in REVIEW_REASONS.items()]
    out += ["", "## Rejection reasons", "",
            "A record with one of these is NOT saved as a product (its raw record is kept and the run counts it as rejected).", "",
            "| Code | Meaning |", "|---|---|"]  # fmt: skip
    out += [f"| `{code}` | {meaning} |" for code, meaning in REJECTION_REASONS.items()]
    return "\n".join(out) + "\n"
