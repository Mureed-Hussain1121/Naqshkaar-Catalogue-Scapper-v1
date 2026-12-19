import pytest

from catalogue.cleaning.categories import (
    CategoryMapError,
    CategoryResolver,
    load_category_map,
    normalize_label,
)

LEAVES = {
    "Sofas": "sofa",
    "Dining Chairs": "chair",
    "Beds": "bed",
    "Wall Art": "wall_art",
}


def resolver(explicit=None):
    return CategoryResolver(explicit or {}, LEAVES)


def test_normalize_label():
    assert normalize_label("  Sofas & Couches!! ") == "sofas and couches"


def test_automatic_match_on_our_own_leaf_names():
    r = resolver()
    assert r.resolve(["Home", "Living Room", "Sofas"]) == "sofa"
    assert r.resolve(["dining chairs"]) == "chair"
    assert r.resolve(["Home", "WALL  ART"]) == "wall_art"


def test_explicit_map_full_path_and_leaf_name():
    r = resolver({"Living Room > Couches": "sofa", "Chairs": "chair"})
    assert r.resolve(["Home", "Living Room", "Couches"]) == "sofa"
    assert r.resolve(["Home", "Furniture", "Chairs"]) == "chair"


def test_explicit_map_beats_automatic_match():
    r = resolver({"Beds": "sofa"})  # deliberately odd, to prove priority
    assert r.resolve(["Beds"]) == "sofa"


def test_longest_path_is_tried_first():
    r = resolver({"Kids > Beds": "wall_art", "Beds": "bed"})
    assert r.resolve(["Home", "Kids", "Beds"]) == "wall_art"
    assert r.resolve(["Home", "Bedroom", "Beds"]) == "bed"


def test_falls_back_to_a_parent_segment():
    assert resolver().resolve(["Sofas", "Mystery Sub-category"]) == "sofa"


def test_unmapped_or_empty_paths_give_none():
    r = resolver()
    assert r.resolve(["Home", "Gadgets"]) is None
    assert r.resolve([]) is None
    assert r.resolve(["", "  "]) is None


def test_load_category_map(tmp_path):
    (tmp_path / "category_map").mkdir()
    (tmp_path / "category_map" / "shop.yaml").write_text("map:\n  Couches: sofa\n")
    assert load_category_map(tmp_path, "shop", {"sofa"}) == {"Couches": "sofa"}


def test_load_category_map_missing_file_means_no_explicit_mappings(tmp_path):
    assert load_category_map(tmp_path, "nothing", {"sofa"}) == {}


def test_the_real_habitt_map_only_uses_valid_category_slugs(config_dir):
    from catalogue.seed import flatten_categories

    valid = {c["slug"] for c in flatten_categories(config_dir)}
    mapping = load_category_map(config_dir, "habitt", valid)  # raises if any slug is unknown
    assert (
        mapping["King Size Beds"] == "bed"
        and mapping["TV Stands & Entertainment Units"] == "tv_unit"
    )


def test_load_category_map_rejects_unknown_slug(tmp_path):
    (tmp_path / "category_map").mkdir()
    (tmp_path / "category_map" / "shop.yaml").write_text("map:\n  Couches: sofaz\n")
    with pytest.raises(CategoryMapError, match="sofaz"):
        load_category_map(tmp_path, "shop", {"sofa"})
