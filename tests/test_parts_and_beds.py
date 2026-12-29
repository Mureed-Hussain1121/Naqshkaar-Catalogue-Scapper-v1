"""Patterns learned from the stores' own pages on 2026-12-29. Every text is the page's, word for word; the ones that say too
little, or two different things, must stay held back."""

from decimal import Decimal

import pytest

from catalogue.cleaning import beds, sets
from catalogue.cleaning.dimensions import DimensionResult, parse_dimensions
from catalogue.cleaning.pipeline import CleaningContext, clean
from catalogue.schema import RawProduct


def read(config_dir, title, spec, *, category, label=None, store="habitt"):
    ctx = CleaningContext.from_config(config_dir, store)
    raw = RawProduct(
        store_slug=store, source_url="https://shop.test/products/x", source_product_id="x", title=title, variant_label=label,
        price_raw="Rs. 45,000", image_urls=["https://shop.test/a.jpg"], description="A piece.", spec_table=spec,
    )  # fmt: skip
    return clean(raw, ctx, category_override=category)


def size(product):
    return tuple(str(v) for v in (product.width_cm, product.depth_cm, product.height_cm))


def parts(product):
    return [
        (p["quantity"], p["name"], p["category"], p["width"], p["depth"], p["height"])
        for p in product.components or []
    ]


# ---------------------------------------------------------------------------- "Set Includes"


@pytest.mark.parametrize(
    ("title", "category", "spec", "expected"),
    [
        (
            "Aurra 8-Seater Dining Table Set", "dining_table",
            {"Set Includes": "Dining Table | 8 Upholstered Chairs", "Chair Dimensions": "24 W × 21 D × 34 H inches", "Table Dimensions": "96 W × 48 D × 30 H inches"},
            [(1, "Dining table", "dining_table", "243.8", "121.9", "76.2"), (8, "Upholstered chair", "chair", "61.0", "53.3", "86.4")],
        ),
        (
            "Noor 6-Person Dining Table with Chairs", "dining_table",
            {"Set Includes": "Dining Table | 6 Chairs", "Chair Dimensions": "23 W × 23 L × 30 H inches", "Table Dimensions": "42 W × 90 L × 32 H inches"},
            [(1, "Dining table", "dining_table", "228.6", "106.7", "81.3"), (6, "Chair", "chair", "58.4", "58.4", "76.2")],
        ),
        (
            "Demon Coffee Table with 4 Pouf Stools", "coffee_table",
            {"Set Includes": "1 × Coffee Table & 4 × Pouf Stools", "Stool Dimensions": "19 L × 15 D × 16.5 H Inches", "Coffee Table Dimensions": "39.5 L × 34.5 D × 18 H Inches"},
            [(1, "Coffee table", "coffee_table", "100.3", "87.6", "45.7"), (4, "Pouf stool", "chair", "48.3", "38.1", "41.9")],
        ),
        (
            "Haven Chair & Puff", "armchair",
            {"Set Includes": "1 Chair & 1 Puff", "Puff Dimensions": "29.5 W × 29.5 D × 18 H Inches", "Chair Dimensions": "37 W × 33 D × 32 H Inches"},
            [(1, "Haven Chair", "armchair", "94.0", "83.8", "81.3"), (1, "Puff", "chair", "74.9", "74.9", "45.7")],
        ),
    ],
    ids=["eight chairs", "six chairs", "pouf stools", "chair and puff"],
)  # fmt: skip
def test_a_set_whose_page_lists_and_measures_every_piece(
    config_dir, title, category, spec, expected
):
    product = read(config_dir, title, spec, category=category)
    assert parts(product) == expected and not product.needs_review, product.review_reasons
    assert size(product) == expected[0][3:]  # the largest piece


@pytest.mark.parametrize(
    ("title", "category", "spec"),
    [
        # no size for the poufs
        ("Bernard Center Table with 2 Poufs", "coffee_table", {"Set Includes": "1 × Center Table & 2 × Poufs", "Center Table Dimensions": "39 L × 39 W × 16.8 H Inches"}),
        # how many chairs is not said: "8-Person" is what it seats
        ("Edward 8-Person Dining Table", "dining_table", {"Chair Dimensions": "21 L × 19 W × 43 H inches", "Table Dimensions": "96.3 L × 48.1 W × 31.5 H inches"}),
        # the two side tables have no size
        ("Harold Bedroom Set", "bed_double", {"Set Includes": "Queen-Size Bed, 2 Side Tables, Dresser with Mirror & 2-Door Wardrobe", "Mirror Diameter": "29.5 Inches",
                                              "Dresser Dimensions": "41 W × 18 D × 29.5 H Inches", "Wardrobe Dimensions": "36 W × 18 D × 72 H Inches", "Queen Bed Dimensions": "68.1 W × 82.3 D × 42 H Inches"}),
        # one size for a bench and stools together
        ("Savior Dining Table with 2 Stools & Bench", "dining_table", {"Dimensions": "43 L × 24 D × 30 H inches", "Set Includes": "Dining Table | Bench | 2 Stools"}),
        # "2 Tables", and only the small one can be read whole
        ("Clara Nest of Tables Set (2 Pieces)", "side_table", {"Set Includes": "2 Tables", "Large Table Dimensions": "15.5 × 15.5 Diameter × 15 H Inches", "Small Table Dimensions": "14.5 W × 9 D × 18 H Inches"}),
    ],
    ids=["poufs without a size", "chairs not counted", "bedroom set", "bench and stools", "half a nest"],
)  # fmt: skip
def test_a_set_that_says_too_little_stays_held(config_dir, title, category, spec):
    product = read(config_dir, title, spec, category=category)
    assert product.components is None and "set_parts_missing" in product.review_reasons


# ---------------------------------------------------------------------------- nests of tables


def test_a_nest_of_tables_with_a_size_for_each(config_dir):
    product = read(config_dir, "Nerra Nest of Tables Set (3 Pieces)", {
        "Set Includes": "3 Tables", "Large Table Dimensions": "18 W × 18 D × 18 H Inches", "Small Table Dimensions": "14 W × 14 D × 14 H Inches",
        "Medium Table Dimensions": "16 W × 16 D × 16 H Inches"}, category="side_table")  # fmt: skip
    assert [p[1] for p in parts(product)] == ["Large table", "Medium table", "Small table"]
    assert size(product) == ("45.7", "45.7", "45.7") and not product.needs_review


def test_round_tables_and_a_name_inside_the_value(config_dir):
    kent = read(config_dir, "Kent R Series Nest of Table Set", {
        "Set Includes": "2 Tables", "Large Table Dimensions": "17 Inches Diameter × 25 H (Inches)", "Small Table Dimensions": "16 Inches Diameter × 23 H (Inches)"},
        category="side_table")  # fmt: skip
    assert [p[1:4] for p in parts(kent)] == [
        ("Large table", "side_table", "43.2"),
        ("Small table", "side_table", "40.6"),
    ]
    hampton = read(config_dir, "Hampton Nest of Tables", {"Sizes": "Table 1: 22 Dia | 20 H (Inches)", "Sizes (2)": "Table 2: 16 Dia | 18 H (Inches)"},
                   category="side_table", store="interwood")  # fmt: skip
    assert [p[1] for p in parts(hampton)] == ["Table 1", "Table 2"] and not hampton.needs_review


@pytest.mark.parametrize(
    "spec",
    [
        {"Large Table Dimensions": "18 W × 18 D × 18 H Inches", "Small Table Dimensions": "14 W × 14 D × 14 H Inches"},  # three were promised
        {"Large Table Size": "20 W | 16 D | 24 H", "Small Table Size": "18W | 16 D | 22 H", "Medium Table Size": "19 W | 16 D | 23 H"},  # no unit
        {"Large Table Dimensions": "18 W × 18 D × 18 H Inches", "Middle one": "x", "Tray Dimensions": "10 W × 10 D × 2 H Inches", "Small Table Dimensions": "14 W × 14 D × 14 H Inches"},
    ],
    ids=["one is missing", "no unit", "a line for something else"],
)  # fmt: skip
def test_a_nest_that_is_not_whole_stays_held(config_dir, spec):
    assert sets.nest_parts("Nerra Nest of Tables Set (3 Pieces)", "side_table", spec) == []
    assert read(
        config_dir, "Nerra Nest of Tables Set (3 Pieces)", spec, category="side_table"
    ).needs_review


# ---------------------------------------------------------------------------- sofas


def test_two_and_a_half_seats_and_a_choice_that_names_both(config_dir):
    product = read(config_dir, "Flamingo Sofa (3+2.5 Seater) Bundle", {
        "Set Includes": "1 × 2.5 Seater Sofa & 1 × 3 Seater Sofa", "3 Seater Dimensions": "69 W × 32 D × 35 H Inches", "2.5 Seater Dimensions": "58 W × 32 D × 35 H Inches"},
        category="sofa")  # fmt: skip
    assert [p[1:4] for p in parts(product)] == [
        ("3 seater sofa", "sofa", "175.3"),
        ("2.5 seater sofa", "sofa", "147.3"),
    ]
    billy = read(config_dir, "Billy 3+2 Seater Sofa Bundle", {
        "2 Seater Dimensions": "47 L × 28 W × 28 Seat H × 34 Overall H Inches", "3 Seater Dimensions": "69 L × 28 W × 28 Seat H × 34 Overall H Inches"},
        category="sofa", label="3+2 Seater / Grey")  # fmt: skip
    assert [p[3:] for p in parts(billy)] == [
        ("175.3", "71.1", "86.4"),
        ("119.4", "71.1", "86.4"),
    ] and not billy.needs_review


def test_length_and_depth_said_twice_are_one_side(config_dir):
    """Interwood's Cooper: one line says 28.5 L, the other 28.5 D."""
    product = read(config_dir, "Cooper Sofa", {"1 Seater Size": "32 W | 28.5 L | 30 H (Inches)", "1 Seater Size (2)": "32 W | 28.5 D | 30H (inches)"},
                   category="sofa", label="Ivory Velvet / 1 Seater", store="interwood")  # fmt: skip
    assert size(product) == ("81.3", "72.4", "76.2") and not product.needs_review
    two = parse_dimensions("78 L × 108 W × 36 D Inches")
    assert two.reasons == [
        "dimension_axes_ambiguous"
    ]  # three different sides called length, width and depth


# ---------------------------------------------------------------------------- one thing among several


def test_a_chair_does_not_get_the_puffs_size(config_dir):
    spec = {
        "Puff Dimensions": "26.5 W × 17 D × 15 H Inches",
        "Chair Dimensions": "22.5 W × 20 D × 36 H Inches",
    }
    chair = read(config_dir, "Clara Accent Chair or Puff", spec, category="armchair", label="Chair")
    puff = read(config_dir, "Clara Accent Chair or Puff", spec, category="armchair", label="Puff")
    assert size(chair) == ("57.2", "50.8", "91.4") and not chair.needs_review
    assert (
        size(puff) == ("67.3", "43.2", "38.1")
        and "multiple_dimension_sets" not in puff.review_reasons
    )


def test_the_line_for_the_whole_desk_is_the_desks(config_dir):
    spec = {
        "Side Rack Size": "63 W | 19 D | 26 H (inches)",
        "Manager Desk Top Size": "65 W | 30 D (inches)",
        "Manager Desk with Side Rack Size": "72 W | 69 D | 30 H (inches)",
    }
    product = read(
        config_dir,
        "Aston 2.0 Manager Desk with Side Rack (Left)",
        spec,
        category="desk",
        store="interwood",
    )
    assert (
        size(product) == ("182.9", "175.3", "76.2")
        and "multiple_dimension_sets" not in product.review_reasons
    )
    assert (
        product.needs_review
    )  # larger than desks are: a person looks at it, now with the right numbers
    two = {
        "Desk Size": "53 W | 24 D | 30 H (Inches)",
        "Side Rack Size": "47 W | 16 D | 27.4 H (Inches)",
    }
    assert sets.the_whole(two) == two  # nobody says how large both together are


# ---------------------------------------------------------------------------- beds and their mattress

JACK = {
    "Available Sizes": "King & Queen", "King Dimensions": "85.2 W × 73.2 D × 30 H inches", "Queen Dimensions": "78 W × 60 D × 30 H inches",
    "Recommended Mattress Size": "78 L × 72 W inches",
}  # fmt: skip


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("King Size (78 x 72 Inches)", ("185.9", "216.4", "76.2")),
        ("Queen Size (78 x 60 Inches)", ("152.4", "198.1", "76.2")),
    ],
)
def test_a_bed_is_turned_when_its_mattress_fits_only_the_other_way(config_dir, label, expected):
    category = "bed_king" if "King" in label else "bed_double"
    product = read(
        config_dir, "Jack King/Queen Size Floor Bed", JACK, category=category, label=label
    )
    assert size(product) == expected and not product.needs_review, product.review_reasons


def bed_of(width, depth):
    return DimensionResult(Decimal(width), Decimal(depth), Decimal(100), "scraped_spec", "high")


@pytest.mark.parametrize(
    ("spec", "width", "depth"),
    [
        ({}, "216.4", "185.9"),  # no mattress on the page
        (
            {"Recommended Mattress Size": "78 L × 72 W inches"},
            "239.8",
            "208.0",
        ),  # it lies in it both ways
        ({"Mattress Size": "78 L | 72 W | 8 H"}, "216.4", "185.9"),  # no unit
        ({"Mattress Size": "78 L × 72 W inches"}, "190.0", "150.0"),  # it lies in it no way
        (
            {"King Mattress": "78 L × 72 W inches", "Mattress": "78 L × 60 W inches"},
            "216.4",
            "185.9",
        ),  # two different ones
    ],
    ids=["no mattress", "both ways", "no unit", "no way", "two mattresses"],
)
def test_a_bed_is_not_turned_without_proof(spec, width, depth):
    bed = bed_of(width, depth)
    assert not beds.turn_to_its_mattress(bed, spec, None)
    assert (str(bed.width_cm), str(bed.depth_cm)) == (width, depth)


def test_the_mattress_exactly_as_long_as_the_bed_still_lies_in_it():
    bed = bed_of("198.1", "152.4")
    assert (
        beds.turn_to_its_mattress(bed, {}, "Queen Size (78 x 60 Inches)")
        and str(bed.width_cm) == "152.4"
    )
    short = bed_of("195.5", "152.4")  # 2.6 cm shorter than the mattress, either way
    assert not beds.turn_to_its_mattress(short, {}, "Queen Size (78 x 60 Inches)")


def test_a_bed_set_whose_choice_names_only_the_bed(config_dir):
    """The only choice on the page is "KING SIZE BED (W:76 ...)" and costs as much as the set: it is the set."""
    spec = {
        "Size": "King Size",
        "Bed Dimensions": "76 W × 82 D × 44 H inches",
        "Side Table Dimensions": "22 W × 16 D × 20 H inches",
    }
    haven = read(
        config_dir,
        "Haven King Size Bed & 2 Side Tables",
        spec,
        category="bed_king",
        label="KING SIZE BED (W:76 x D:82 x H:44 Inches)",
    )
    assert [p[:2] for p in parts(haven)] == [
        (1, "Haven King Size Bed"),
        (2, "Side table"),
    ] and not haven.needs_review
    spec = {
        "Bed Dimensions": "120.6 W × 81 D × 66.6 H inches",
        "Side Table Dimensions": "22.6 W × 14 D × 36 H inches",
    }
    elan = read(
        config_dir,
        "Elan King Size Bed & 2 Side Tables",
        spec,
        category="bed_king",
        label="KING SIZE BED (W:75 x D:80 x H:55.5 Inches)",
    )
    assert (
        elan.components is None and "set_parts_missing" in elan.review_reasons
    )  # the page gives the bed two sizes
