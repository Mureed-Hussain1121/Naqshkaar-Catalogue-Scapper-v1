"""Seed configuration validation: pure tests, no database needed."""

from pathlib import Path

import pytest

from catalogue.seed import (
    SeedConfigError,
    flatten_categories,
    load_defaults,
    load_stores,
)


def write(tmp: Path, name: str, text: str) -> None:
    path = tmp / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


GOOD_CATS = """
categories:
  - name: Living Room
    slug: living-room
    children:
      - {name: Sofas, slug: sofas, placement_type: floor}
"""


def test_real_config_is_valid(config_dir):
    cats = flatten_categories(config_dir)
    leaves = [c for c in cats if c["is_leaf"]]
    assert len(leaves) >= 15
    defaults = load_defaults(config_dir, cats)
    assert {c["slug"] for c in leaves} == set(defaults)  # every leaf has a fallback size
    assert load_stores(config_dir)[0]["slug"] == "habitt"


def test_parents_come_before_children(config_dir):
    cats = flatten_categories(config_dir)
    seen = set()
    for c in cats:
        if c["parent_slug"]:
            assert c["parent_slug"] in seen
        seen.add(c["slug"])


def test_leaf_needs_valid_placement_type(tmp_path):
    write(tmp_path, "categories.yaml", GOOD_CATS.replace("floor", "ceilng"))
    with pytest.raises(SeedConfigError, match="placement_type"):
        flatten_categories(tmp_path)


def test_parent_must_not_have_placement_type(tmp_path):
    write(
        tmp_path,
        "categories.yaml",
        """
categories:
  - name: Living Room
    slug: living-room
    placement_type: floor
    children:
      - {name: Sofas, slug: sofas, placement_type: floor}
""",
    )
    with pytest.raises(SeedConfigError, match="only leaf"):
        flatten_categories(tmp_path)


def test_duplicate_category_slug_rejected(tmp_path):
    write(
        tmp_path,
        "categories.yaml",
        GOOD_CATS + "  - {name: Other, slug: sofas, placement_type: floor}\n",
    )
    with pytest.raises(SeedConfigError, match="Duplicate"):
        flatten_categories(tmp_path)


def test_default_for_unknown_or_missing_category(tmp_path):
    write(tmp_path, "categories.yaml", GOOD_CATS)
    cats = flatten_categories(tmp_path)

    write(tmp_path, "category_defaults.yaml", "defaults: {}\n")
    with pytest.raises(SeedConfigError, match="no default size"):
        load_defaults(tmp_path, cats)

    write(
        tmp_path,
        "category_defaults.yaml",
        "defaults:\n  ghost: {width_cm: 1, depth_cm: 1, height_cm: 1}\n",
    )
    with pytest.raises(SeedConfigError, match="not a leaf"):
        load_defaults(tmp_path, cats)


def test_default_dimensions_must_be_positive(tmp_path):
    write(tmp_path, "categories.yaml", GOOD_CATS)
    cats = flatten_categories(tmp_path)
    write(
        tmp_path,
        "category_defaults.yaml",
        "defaults:\n  sofas: {width_cm: 0, depth_cm: 90, height_cm: 85}\n",
    )
    with pytest.raises(SeedConfigError, match="> 0"):
        load_defaults(tmp_path, cats)


def test_store_requires_fields_and_unique_slug(tmp_path):
    write(tmp_path, "stores/a.yaml", "slug: a\nname: A\n")
    with pytest.raises(SeedConfigError, match="base_url"):
        load_stores(tmp_path)
    write(tmp_path, "stores/a.yaml", "slug: a\nname: A\nbase_url: https://a.test\n")
    write(tmp_path, "stores/b.yaml", "slug: a\nname: B\nbase_url: https://b.test\n")
    with pytest.raises(SeedConfigError, match="Duplicate"):
        load_stores(tmp_path)
