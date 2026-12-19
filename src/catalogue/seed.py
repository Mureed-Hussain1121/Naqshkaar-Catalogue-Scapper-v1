"""Idempotent seed: stores, our category tree and the fallback dimensions.

Running the seed repeatedly never creates duplicates: rows are matched by slug and updated.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from catalogue.db.models import (
    PLACEMENT_TYPES,
    Category,
    CategoryDefault,
    Product,
    ProductImage,
    ScrapeRun,
    Store,
)
from catalogue.db.models import RawProduct as RawProductRow


class SeedConfigError(ValueError):
    """The yaml configuration is invalid."""


@dataclass
class SeedSummary:
    stores: int = 0
    categories: int = 0
    leaf_categories: int = 0
    defaults: int = 0


def _load_yaml(path: Path) -> Any:
    if not path.exists():
        raise SeedConfigError(f"Missing configuration file: {path}")
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


# ---------- parsing and validation (no database needed) ----------


def load_stores(config_dir: Path) -> list[dict[str, Any]]:
    stores = []
    for path in sorted((config_dir / "stores").glob("*.yaml")):
        data = _load_yaml(path) or {}
        for key in ("slug", "name", "base_url"):
            if not data.get(key):
                raise SeedConfigError(f"{path.name}: missing '{key}'")
        stores.append(data)
    slugs = [s["slug"] for s in stores]
    if len(slugs) != len(set(slugs)):
        raise SeedConfigError("Duplicate store slug in config/stores")
    return stores


def flatten_categories(config_dir: Path) -> list[dict[str, Any]]:
    """Return categories as a flat list, parents before children, with validated fields."""
    data = _load_yaml(config_dir / "categories.yaml") or {}
    flat: list[dict[str, Any]] = []
    seen: set[str] = set()

    def walk(nodes: list[dict[str, Any]], parent_slug: str | None) -> None:
        for node in nodes:
            slug, name = node.get("slug"), node.get("name")
            if not slug or not name:
                raise SeedConfigError(f"Category needs 'name' and 'slug': {node}")
            if slug in seen:
                raise SeedConfigError(f"Duplicate category slug: {slug}")
            seen.add(slug)
            children = node.get("children") or []
            placement = node.get("placement_type")
            if children and placement:
                raise SeedConfigError(f"'{slug}': only leaf categories have a placement_type")
            if not children and placement not in PLACEMENT_TYPES:
                raise SeedConfigError(
                    f"'{slug}': leaf category needs placement_type in {PLACEMENT_TYPES}"
                )
            keywords = node.get("keywords") or []
            if keywords and children:
                raise SeedConfigError(f"'{slug}': only leaf categories have keywords")
            if not isinstance(keywords, list) or not all(
                isinstance(k, str) and k.strip() for k in keywords
            ):
                raise SeedConfigError(f"'{slug}': keywords must be a list of words")
            refine = node.get("refine") or {}
            published = node.get("published", True)
            if children and ("refine" in node or "published" in node):
                raise SeedConfigError(f"'{slug}': only leaf categories have refine or published")
            if not isinstance(published, bool):
                raise SeedConfigError(f"'{slug}': published must be true or false")
            flat.append(
                {
                    "slug": slug,
                    "name": name,
                    "parent_slug": parent_slug,
                    "placement_type": placement,
                    "is_leaf": not children,
                    "keywords": tuple(k.strip() for k in keywords),
                    "published": published,
                    "refine": {str(k): tuple(str(x) for x in v) for k, v in refine.items()},
                }
            )
            walk(children, slug)

    walk(data.get("categories") or [], None)
    if not flat:
        raise SeedConfigError("categories.yaml contains no categories")
    leaves = {c["slug"] for c in flat if c["is_leaf"]}
    for c in flat:
        for target in set(c["refine"]) - leaves:
            raise SeedConfigError(f"'{c['slug']}': refine names an unknown category '{target}'")
    return flat


def load_defaults(
    config_dir: Path, categories: list[dict[str, Any]]
) -> dict[str, dict[str, float]]:
    data = _load_yaml(config_dir / "category_defaults.yaml") or {}
    defaults = data.get("defaults") or {}
    leaves = {c["slug"] for c in categories if c["is_leaf"]}
    for slug, dims in defaults.items():
        if slug not in leaves:
            raise SeedConfigError(f"category_defaults: '{slug}' is not a leaf category")
        for axis in ("width_cm", "depth_cm", "height_cm"):
            value = dims.get(axis)
            if not isinstance(value, int | float) or value <= 0:
                raise SeedConfigError(f"category_defaults: '{slug}.{axis}' must be a number > 0")
    missing = sorted(leaves - set(defaults))
    if missing:
        raise SeedConfigError(f"category_defaults: no default size for: {', '.join(missing)}")
    return defaults


# ---------- database writes ----------


def run_seed(session: Session, config_dir: Path) -> SeedSummary:
    stores = load_stores(config_dir)
    categories = flatten_categories(config_dir)
    defaults = load_defaults(config_dir, categories)

    # a store whose terms forbid collecting keeps its file (the reason is in it) but no database row
    stores = [
        s for s in stores if (s.get("terms") or {}).get("automated_collection") != "forbidden"
    ]
    for s in stores:
        stmt = insert(Store).values(slug=s["slug"], name=s["name"], base_url=s["base_url"])
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=[Store.slug],
                set_={"name": stmt.excluded.name, "base_url": stmt.excluded.base_url},
            )
        )

    ids: dict[str, int] = {}
    for c in categories:  # parents come before children
        stmt = insert(Category).values(
            slug=c["slug"],
            name=c["name"],
            parent_id=ids.get(c["parent_slug"]) if c["parent_slug"] else None,
            placement_type=c["placement_type"],
        )
        row_id = session.execute(
            stmt.on_conflict_do_update(
                index_elements=[Category.slug],
                set_={
                    "name": stmt.excluded.name,
                    "parent_id": stmt.excluded.parent_id,
                    "placement_type": stmt.excluded.placement_type,
                },
            ).returning(Category.id)
        ).scalar_one()
        ids[c["slug"]] = row_id

    for slug, dims in defaults.items():
        stmt = insert(CategoryDefault).values(
            category_id=ids[slug],
            width_cm=dims["width_cm"],
            depth_cm=dims["depth_cm"],
            height_cm=dims["height_cm"],
        )
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=[CategoryDefault.category_id],
                set_={
                    "width_cm": stmt.excluded.width_cm,
                    "depth_cm": stmt.excluded.depth_cm,
                    "height_cm": stmt.excluded.height_cm,
                },
            )
        )

    return SeedSummary(
        stores=len(stores),
        categories=len(categories),
        leaf_categories=sum(1 for c in categories if c["is_leaf"]),
        defaults=len(defaults),
    )


def count_rows(session: Session) -> dict[str, int]:
    from sqlalchemy import func

    tables = {
        "stores": Store,
        "categories": Category,
        "category_defaults": CategoryDefault,
        "products": Product,
        "product_images": ProductImage,
        "raw_products": RawProductRow,
        "scrape_runs": ScrapeRun,
    }
    return {
        name: session.scalar(select(func.count()).select_from(model)) or 0
        for name, model in tables.items()
    }
