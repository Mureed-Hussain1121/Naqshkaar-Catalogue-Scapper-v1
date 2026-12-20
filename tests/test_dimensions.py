"""Dimension parsing: every format and unit in SKILL.md section 8.2, plus the traps."""

from decimal import Decimal as D

import pytest

from catalogue.cleaning import dimensions as dm
from catalogue.cleaning.dimensions import parse_dimensions, resolve_dimensions

SOFA = {"width": D(200), "depth": D(90), "height": D(85)}  # category default used in some tests


def axes(text, **kw):
    """{axis: cm as float} parsed from text."""
    return {a: float(v.cm) for a, v in parse_dimensions(text, **kw).axes.items()}


def near(actual, expected, tol=0.1):
    assert set(actual) == set(expected), f"axes differ: {actual} vs {expected}"
    for axis, value in expected.items():
        assert actual[axis] == pytest.approx(value, abs=tol), f"{axis}: {actual[axis]} != {value}"


# ---------- formats ----------

STANDARD = {"width": 200, "depth": 90, "height": 80}


@pytest.mark.parametrize(
    "text",
    [
        "200 x 90 x 80 cm",
        "200*90*80 cm",
        "200X90X80cm",
        "200 × 90 × 80 cm",
        "200 by 90 by 80 cm",
        "200cm x 90cm x 80cm",
        "Elena 3 Seater Sofa 200x90x80cm",  # inside a title
        "L200 x W90 x H80 cm",
        "L 200 cm x W 90 cm x H 80 cm",
        "W: 200cm D: 90cm H: 80cm",
        "Width 200 cm, Depth 90 cm, Height 80 cm",
        "Length: 200 cm Width: 90 cm Height: 80 cm",  # Length + Width -> width, depth
        "Width: 200cm | Depth: 90cm | Height: 80cm",
        "Dimensions: W 200 x D 90 x H 80 cm",
        "200cm (W) x 90cm (D) x 80cm (H)",
        "200cm W x 90cm D x 80cm H",
        "H 80 x W 200 x D 90 cm",  # labelled order is irrelevant
        "(H x W x D): 80 x 200 x 90 cm",  # order hint BEFORE the numbers
        "200 x 90 x 80 cm (W x D x H)",  # order hint AFTER the numbers
        "Size (L x W x H): 200 x 90 x 80 cm",
        "Dimensions (cm): 200 x 90 x 80",  # unit given in the label
        "2000 x 900 x 800 mm",
        "2.0 m x 0.9 m x 0.8 m",
        "2,000 x 900 x 800 mm",  # thousands separator
    ],
)
def test_standard_formats(text):
    near(axes(text), STANDARD)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("78.7 x 35.4 x 31.5 in", {"width": 199.9, "depth": 89.9, "height": 80.0}),
        ('78" x 35" x 31"', {"width": 198.1, "depth": 88.9, "height": 78.7}),
        ("78 inches x 35 inches x 31 inches", {"width": 198.1, "depth": 88.9, "height": 78.7}),
        ("6ft x 3ft x 2.5ft", {"width": 182.9, "depth": 91.4, "height": 76.2}),
        ("6 feet x 3 feet", {"width": 182.9, "depth": 91.4}),
        ("1.2 m x 0.6 m x 0.75 m", {"width": 120, "depth": 60, "height": 75}),
        (
            "120 centimetres x 60 centimetres x 75 centimetres",
            {"width": 120, "depth": 60, "height": 75},
        ),
        ("1200 millimeters x 600 millimeters", {"width": 120, "depth": 60}),
        ("Sizes in inches: 78 x 35 x 31", {"width": 198.1, "depth": 88.9, "height": 78.7}),
    ],
)
def test_units_are_converted_to_cm(text, expected):
    near(axes(text), expected)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Dimensions: 200 x 90 cm", {"width": 200, "depth": 90}),
        ("King Size Bed (6 x 6.5 ft)", {"width": 182.9, "depth": 198.1}),
        ("Height: 80 cm", {"height": 80}),
        ("H: 80cm", {"height": 80}),
        ("80 cm high, 200 cm wide", {"width": 200, "height": 80}),
        ("Diameter: 60 cm, Height: 45 cm", {"width": 60, "depth": 60, "height": 45}),
        ("Ø60 x H45 cm", {"width": 60, "depth": 60, "height": 45}),
        ("Table: 120 x 80 cm, Height 75 cm", {"width": 120, "depth": 80, "height": 75}),
        ("Weight: 25 kg, H 80 cm", {"height": 80}),
    ],
)
def test_partial_and_special_shapes(text, expected):
    near(axes(text), expected)


def test_two_unlabelled_numbers_depend_on_placement():
    near(axes("60 x 90 cm"), {"width": 60, "depth": 90})  # floor item: W x D
    near(axes("60 x 90 cm", placement_type="wall"), {"width": 60, "height": 90})  # mirror: W x H


# ---------- things that must NOT be read as dimensions ----------


@pytest.mark.parametrize(
    "text",
    [
        "Seat Height: 45 cm",
        "Leg height: 15 cm",
        "Armrest height 60 cm",
        "Package dimensions: 210 x 95 x 30 cm",
        "Packaging: W 210, D 95, H 30 cm",
        "Carton size 210x95x30",
        "Contains 2 x 3 cushions",
        "3D model of the sofa",
        "5 cm high density foam",
        "Sofa 3+2+1 seater",
        "Weight: 25 kg",
        "N/A",
        "",
        "   ",
        None,
    ],
)
def test_not_a_dimension(text):
    assert axes(text) == {}


def test_packaging_is_ignored_but_product_size_in_same_text_is_kept():
    near(axes("Packaging: W 210, D 95, H 30 cm; Product: W 200, D 90, H 80 cm"), STANDARD)
    near(axes("Packing size 210x95x30, product size 200x90x80 cm"), STANDARD)
    near(axes("Product 200 x 90 x 80 cm. Shipping box 210 x 95 x 30 cm."), STANDARD)


def test_seat_height_ignored_overall_height_kept():
    near(axes("Seat height 45 cm, Overall height 90 cm"), {"height": 90})


# ---------- flags raised by the parser ----------


def test_range_takes_the_lower_value_and_flags_it():
    parsed = parse_dimensions("Height: 100-110 cm")
    assert float(parsed.axes["height"].cm) == 100 and dm.R_RANGE_VALUE in parsed.reasons


def test_several_size_variants_use_the_first_and_flag():
    parsed = parse_dimensions("Single 100x200 cm, Double 150x200 cm")
    assert {a: float(v.cm) for a, v in parsed.axes.items()} == {"width": 100, "depth": 200}
    assert dm.R_MULTIPLE_SETS in parsed.reasons


def test_labelled_value_overrides_positional_and_conflict_is_flagged():
    parsed = parse_dimensions("200 x 90 x 80 cm, Height: 95 cm")
    assert float(parsed.axes["height"].cm) == 95 and dm.R_CONFLICT in parsed.reasons


def test_missing_unit_is_marked_as_assumed():
    parsed = parse_dimensions("200 x 90 x 80")
    assert all(v.assumed for v in parsed.axes.values())
    assert not any(v.assumed for v in parse_dimensions("200 x 90 x 80 cm").axes.values())
    assert not any(
        v.assumed for v in parse_dimensions("Dimensions (cm): 200 x 90 x 80").axes.values()
    )


def test_in_stock_is_not_mistaken_for_inches():
    parsed = parse_dimensions("200 x 90 x 80 in stock now")
    assert float(parsed.axes["width"].cm) == 200 and parsed.axes["width"].assumed


# ---------- unit guessing for unit-less numbers ----------


def test_unitless_numbers_that_fit_inches_are_converted():
    axes_, reasons = dm.apply_unit_guess(parse_dimensions("78 x 35 x 31").axes, SOFA)
    assert [round(float(v.cm)) for v in axes_.values()] == [198, 89, 79]
    assert reasons == [dm.R_UNIT_GUESSED_INCHES]


def test_unitless_numbers_that_fit_mm_are_converted():
    axes_, reasons = dm.apply_unit_guess(parse_dimensions("2000 x 900 x 850").axes, SOFA)
    assert [round(float(v.cm)) for v in axes_.values()] == [200, 90, 85]
    assert reasons == [dm.R_UNIT_GUESSED_MM]


def test_unitless_numbers_that_look_like_cm_stay_cm():
    axes_, reasons = dm.apply_unit_guess(parse_dimensions("200 x 90 x 80").axes, SOFA)
    assert [float(v.cm) for v in axes_.values()] == [200, 90, 80]
    assert reasons == [dm.R_UNIT_ASSUMED]


def test_mm_guess_without_a_category_default():
    axes_, reasons = dm.apply_unit_guess(parse_dimensions("2000 x 900 x 850").axes, None)
    assert float(axes_["width"].cm) == 200 and reasons == [dm.R_UNIT_GUESSED_MM]


def test_explicit_units_are_never_guessed_away():
    axes_, reasons = dm.apply_unit_guess(parse_dimensions("2000 x 900 x 850 cm").axes, SOFA)
    assert float(axes_["width"].cm) == 2000 and reasons == []


# ---------- resolve_dimensions: sources, fallbacks, confidence ----------


def resolve(**kw):
    kw.setdefault("spec_table", {})
    kw.setdefault("description", None)
    kw.setdefault("title", None)
    kw.setdefault("default", SOFA)
    return resolve_dimensions(**kw)


def test_all_three_axes_from_spec_table_is_high_confidence():
    r = resolve(spec_table={"Dimensions": "200 x 90 x 80 cm"})
    assert (r.width_cm, r.depth_cm, r.height_cm) == (D("200.0"), D("90.0"), D("80.0"))
    assert (r.source, r.confidence, r.reasons) == ("scraped_spec", "high", [])


def test_separate_width_depth_height_rows_in_spec_table():
    r = resolve(
        spec_table={"Width": "200 cm", "Depth": "90 cm", "Height": "80 cm", "Colour": "Grey"}
    )
    assert (r.source, r.confidence) == ("scraped_spec", "high") and r.height_cm == D("80.0")


def test_seat_height_row_in_spec_table_is_not_the_overall_height():
    r = resolve(spec_table={"Dimensions": "200 x 90 cm", "Seat Height": "45 cm"})
    assert r.height_cm == D("85.0") and r.source == "category_default"  # height from default


def test_packaging_rows_in_spec_table_are_skipped():
    r = resolve(
        spec_table={
            "Packaging Dimensions": "210 x 95 x 30 cm",
            "Product Dimensions": "200 x 90 x 80 cm",
        }
    )
    assert (r.width_cm, r.height_cm) == (D("200.0"), D("80.0")) and r.confidence == "high"


def test_dimensions_from_description_are_medium():
    r = resolve(description="A lovely sofa. Size: 200 x 90 x 80 cm.")
    assert (r.source, r.confidence, r.height_cm) == ("parsed_text", "medium", D("80.0"))


def test_dimensions_from_title_are_medium():
    r = resolve(title="Elena Sofa 200x90x80cm")
    assert (r.source, r.confidence) == ("parsed_text", "medium")


def test_spec_table_wins_over_description():
    r = resolve(
        spec_table={"Dimensions": "200 x 90 x 80 cm"}, description="Size 300 x 100 x 100 cm"
    )
    assert r.width_cm == D("200.0")


def test_axes_are_filled_from_description_when_spec_is_partial_then_confidence_is_medium():
    r = resolve(spec_table={"Height": "80 cm"}, description="Width 200 cm, Depth 90 cm")
    assert (r.width_cm, r.depth_cm, r.height_cm) == (D("200.0"), D("90.0"), D("80.0"))
    assert (r.source, r.confidence) == ("parsed_text", "medium")


def test_missing_axes_use_category_default_with_low_confidence_and_a_reason():
    r = resolve(spec_table={"Height": "80 cm"})
    assert (r.width_cm, r.depth_cm, r.height_cm) == (D("200.0"), D("90.0"), D("80.0"))
    assert (r.source, r.confidence) == ("category_default", "low")
    assert f"{dm.R_FROM_DEFAULT}:width,depth" in r.reasons


def test_nothing_found_uses_full_default():
    r = resolve(description="Comfortable sofa", title="Elena sofa")
    assert (r.width_cm, r.depth_cm, r.height_cm) == (D("200.0"), D("90.0"), D("85.0"))
    assert (r.source, r.confidence) == ("category_default", "low")
    assert f"{dm.R_FROM_DEFAULT}:width,depth,height" in r.reasons


def test_no_dimensions_and_no_default_leaves_everything_empty_but_flagged():
    r = resolve(default=None)
    assert (r.width_cm, r.depth_cm, r.height_cm, r.source, r.confidence) == (None,) * 5
    assert f"{dm.R_MISSING}:width,depth,height" in r.reasons


def test_partial_without_default_is_low_and_flagged():
    r = resolve(spec_table={"Height": "80 cm"}, default=None)
    assert (r.height_cm, r.width_cm, r.confidence) == (D("80.0"), None, "low")
    assert f"{dm.R_MISSING}:width,depth" in r.reasons


def test_unit_guess_lowers_confidence_by_one_level():
    r = resolve(spec_table={"Dimensions": "78 x 35 x 31"})  # inches without a unit
    assert r.width_cm == D("198.1") and dm.R_UNIT_GUESSED_INCHES in r.reasons
    assert r.confidence == "medium"  # spec would be high; guess lowers it


def test_assumed_cm_lowers_confidence_by_one_level():
    r = resolve(spec_table={"Dimensions": "200 x 90 x 80"})
    assert (r.confidence, r.reasons) == ("medium", [dm.R_UNIT_ASSUMED])


def test_out_of_range_value_is_flagged_not_changed_and_is_low_confidence():
    r = resolve(spec_table={"Dimensions": "900 x 90 x 80 cm"})
    assert r.width_cm == D("900.0")  # never silently "fixed"
    assert f"{dm.R_OUT_OF_RANGE}:width" in r.reasons and r.confidence == "low"


def test_value_far_below_the_category_default_is_flagged():
    r = resolve(spec_table={"Dimensions": "20 x 90 x 80 cm"})  # a 20 cm wide sofa
    assert f"{dm.R_OUT_OF_RANGE}:width" in r.reasons


def test_global_limits_apply_without_a_default():
    r = resolve(spec_table={"Dimensions": "900 x 90 x 80 cm"}, default=None)
    assert f"{dm.R_OUT_OF_RANGE}:width" in r.reasons


def test_wall_item_pair_uses_width_and_height():
    mirror = {"width": D(60), "depth": D(3), "height": D(90)}
    r = resolve(spec_table={"Size": "60 x 90 cm"}, default=mirror, placement_type="wall")
    assert (r.width_cm, r.depth_cm, r.height_cm) == (D("60.0"), D("3.0"), D("90.0"))
    assert r.source == "category_default"  # the depth came from the default, so the source says so


def test_results_are_rounded_to_one_decimal():
    r = resolve(spec_table={"Dimensions": "78.74 x 35.43 x 31.5 in"})
    assert r.width_cm == D("200.0") and r.depth_cm == D("90.0")


def test_a_beds_length_runs_away_from_the_wall_and_a_sofas_along_it():
    text = "43.2 W × 79.2 L × 34.8 H inches"
    assert axes(text, lies_lengthwise=True) == pytest.approx(
        {"width": 109.728, "depth": 201.168, "height": 88.392}
    )
    assert axes(text)["width"] == pytest.approx(201.168)
    stated = axes("78 L x 72 W x 81 D x 40 H inches", lies_lengthwise=True)
    assert stated["depth"] == pytest.approx(81 * 2.54)  # a stated depth is the depth


def test_the_seats_height_is_not_the_sofas_and_overall_is_only_a_word():
    for text in (
        "47 L × 28 W × 28 Seat H × 34 Overall H Inches",
        "47 L × 28 W × 28 inches Seat Height × 34 inches Overall Height",
        "47 L × 28 W × 34 H × 18.5 Seat H Inches",
    ):
        assert axes(text) == pytest.approx({"width": 119.38, "depth": 71.12, "height": 86.36})
    assert axes("18.5 Seat H Inches") == {}


def test_a_remark_in_brackets_and_dia_after_the_number_are_read():
    assert axes("120 L × 62 W (Day Bed) × 31 H Inches") == pytest.approx(
        {"width": 304.8, "depth": 157.48, "height": 78.74}
    )
    assert axes("47 Dia × 19 H Inches") == pytest.approx(
        {"width": 119.38, "depth": 119.38, "height": 48.26}
    )
