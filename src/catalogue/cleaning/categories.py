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


def refine_category(
    refine: dict[str, tuple[str, ...]], slug: str, label: str | None, title: str | None
) -> str:
    """The kind of `slug` that the variant's label names, else the title ("L Shape", "King").
    A title that names several ("King, Queen & Single Bed") names none: the general category stays."""
    for text in (label, title):
        words = normalize_label(text or "")
        hits = [
            target
            for target, names in refine.items()
            if any(
                re.search(rf"(?<!\w){re.escape(normalize_label(n))}(?!\w)", words) for n in names
            )
        ]
        if len(hits) == 1:
            return hits[0]
    return slug


class TitleCategoryMatcher:
    """Does a product's title contradict the category it was filed under?

    A product's category comes from the collection it was found in, which is right almost always.
    But stores also list other things in a collection (Habitt shows "Arlo Chair" and "Nora Coffee
    Table" in its Sofas grid). This compares the TITLE with each category's keywords
    (config/categories.yaml) and reports a conflict only when the title names some other category
    AND none of the filed one's keywords. It never changes the category: a person decides.
    """

    def __init__(self, keywords_by_slug: dict[str, tuple[str, ...]]):
        # Dict order = config order, which breaks ties between equally long keywords.
        self._patterns: dict[str, list[tuple[int, re.Pattern[str]]]] = {}
        for slug, keywords in keywords_by_slug.items():
            compiled = []
            for keyword in keywords:
                words = normalize_label(keyword)
                if words:
                    pattern = re.compile(rf"(?<!\w){re.escape(words)}(?:e?s)?(?!\w)")
                    compiled.append((len(words), pattern))
            if compiled:
                self._patterns[slug] = compiled

    def _best_match(self, title: str, slug: str) -> int:
        """Length of the longest keyword of `slug` found in the title, 0 if none."""
        return max(
            (n for n, pattern in self._patterns.get(slug, []) if pattern.search(title)), default=0
        )

    def conflict(self, title: str | None, filed_slug: str | None) -> str | None:
        """The category the title points to instead of `filed_slug`, or None if there is no
        conflict (or nothing to judge by)."""
        if not title or not filed_slug or filed_slug not in self._patterns:
            return None
        text = normalize_label(title)
        if self._best_match(text, filed_slug):
            return None  # the title names the filed category (perhaps others too): fine
        scores = {slug: self._best_match(text, slug) for slug in self._patterns}
        best = max(scores.values(), default=0)
        if not best:
            return None  # the title names no category at all ("Arlo"): nothing to judge by
        return next(slug for slug, score in scores.items() if score == best)
