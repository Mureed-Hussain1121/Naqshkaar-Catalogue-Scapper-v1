"""Map a store's category breadcrumb to OUR category tree (SKILL.md section 8.4)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml


class CategoryMapError(ValueError):
    """The category map file is invalid."""


def normalize_label(value: str) -> str:
    """'Sofas & Couches' -> 'sofas and couches' (case, '&' and punctuation do not matter)."""
    text = value.casefold().replace("&", " and ")
    return re.sub(r"[^\w]+", " ", text).strip()


def _normalize_path(parts: list[str]) -> str:
    return " > ".join(p for p in (normalize_label(x) for x in parts) if p)


class CategoryResolver:
    """Resolves a breadcrumb like ['Home', 'Living Room', 'Sofas & Couches'] to a category slug.

    1. the store's explicit map (config/category_map/<store>.yaml) is tried first;
    2. otherwise a segment equal to the name of one of OUR leaf categories matches automatically.
    Within each, the longest path suffix is tried first, then single segments from deepest to
    shallowest.
    """

    def __init__(self, explicit_map: dict[str, str], leaf_names: dict[str, str]):
        self._explicit = {
            _normalize_path(key.split(">")): slug for key, slug in explicit_map.items()
        }
        self._implicit = {normalize_label(name): slug for name, slug in leaf_names.items()}

    @staticmethod
    def _candidates(path: list[str]) -> list[str]:
        parts = [p for p in path if p and normalize_label(p)]
        keys = [_normalize_path(parts[-n:]) for n in range(len(parts), 0, -1)]  # long -> short
        keys += [normalize_label(p) for p in reversed(parts[:-1])]  # remaining single segments
        return keys

    def resolve(self, path: list[str]) -> str | None:
        keys = self._candidates(path)
        for key in keys:
            if key in self._explicit:
                return self._explicit[key]
        for key in keys:
            if key in self._implicit:
                return self._implicit[key]
        return None


def load_category_map(config_dir: Path, store_slug: str, valid_slugs: set[str]) -> dict[str, str]:
    """Read config/category_map/<store>.yaml. A missing file means 'no explicit mappings'."""
    path = config_dir / "category_map" / f"{store_slug}.yaml"
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    mapping = data.get("map") or {}
    if not isinstance(mapping, dict):
        raise CategoryMapError(f"{path.name}: 'map' must be a mapping of store category -> slug")
    for store_category, slug in mapping.items():
        if slug not in valid_slugs:
            raise CategoryMapError(
                f"{path.name}: '{store_category}' maps to unknown category slug '{slug}'"
            )
    return {str(k): str(v) for k, v in mapping.items()}
