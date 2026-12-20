"""Colours, sizes, sets and size sanity. Real Habitt pages (trimmed) and the cases that went wrong."""

from decimal import Decimal as D

import pytest

from catalogue.adapters.base import StoreNotAllowed
from catalogue.adapters.registry import get_adapter
from catalogue.cleaning import CleaningContext, clean, sanity, sets, variants
from catalogue.schema import RawProduct
from habitt_site import FIXTURES

BILLY = "https://habitt.com/products/billy-2-seater-sofa-1"
HESTIN = "https://habitt.com/products/hestin-single-2-3-seater-sofa"


@pytest.fixture(scope="module")
def ctx(config_dir):
    return CleaningContext.from_config(config_dir, "habitt")


@pytest.fixture(scope="module")
def adapter(config_dir):
    return get_adapter("habitt", config_dir)


def page(adapter, ctx, name, url):
    adapter._category_hints[url] = ["Sofas"]
    raws = adapter.parse_variants((FIXTURES / name).read_text(encoding="utf-8"), url)
    return [clean(r, ctx) for r in raws]


# ---------------------------------------------------------------- real pages


def test_each_colour_is_its_own_product_with_its_own_picture(adapter, ctx):
    found = page(adapter, ctx, "real_billy_2_seater.html", BILLY)
    assert [p.color for p in found] == ["Off White", "Red", "Light Green", "Grey"]
    assert len({p.image_urls[0] for p in found}) == 4  # no colour shows another's photo
    red = found[1]
    assert red.title == "Billy 2 Seater Sofa (Red)" and "c_76476f6f" in red.image_urls[0]
    assert red.image_sizes[red.image_urls[0]] == (1200, 1200)
    assert (red.price, red.in_stock) == (D("33999.00"), True)
    assert red.attributes["original_price"] == "67998.00"
    assert {p.line_id for p in found} == {"habitt:9107689898202"}
    assert len({p.source_product_id for p in found}) == len({p.product_url for p in found}) == 4
    # the page says "28 H" and "Back Height: 34 Inches": a person decides, and that is the only doubt
    assert {tuple(p.review_reasons) for p in found} == {("dimension_part_taller",)}
    assert {p.brand for p in found} == {"Habitt"}


def test_each_size_takes_its_own_size_price_and_stock(adapter, ctx):
    one, two, three = page(adapter, ctx, "real_hestin_sizes.html", HESTIN)
    assert [p.width_cm for p in (one, two, three)] == [D("81.3"), D("121.9"), D("177.8")]
    assert [p.price for p in (one, two, three)] == [D("32450.00"), D("61600.00"), D("80250.00")]
    assert [p.in_stock for p in (one, two, three)] == [False, False, True]
    assert three.title == "Hestin Sofa (3-Seater)" and three.dimension_confidence == "high"


def test_a_size_without_its_own_picture_waits_for_a_person(adapter, ctx):
    one, two, three = page(adapter, ctx, "real_hestin_sizes.html", HESTIN)
    assert not one.needs_review
    for p in (two, three):
        assert "variant_picture_unknown" in p.review_reasons
        assert one.image_urls[0] not in p.image_urls  # the single seater's photo is not theirs


def test_a_page_without_variants_gives_exactly_the_old_record(adapter):
    html = (FIXTURES / "product_full.html").read_text(encoding="utf-8")
    url = "https://habitt.com/products/osborne-sofa-hld-24-1"
    assert adapter.parse_variants(html, url) == [adapter.parse_product_page(html, url)]


# ---------------------------------------------------------------- names and size lines


@pytest.mark.parametrize(
    "title, label, expected",
    [
        ("Billy 2 Seater Sofa", "2 Seater / Red", "Billy 2 Seater Sofa (Red)"),
        (
            "Hestin Sofa (Single, 2 & 3 Seater)",
            "3-Seater (W:70 x D:27 x H:38.5 Inches)",
            "Hestin Sofa (3-Seater)",
        ),
        ("Nova Bed (King/Queen)", "King", "Nova Bed (King)"),
        ("Plain Table", None, "Plain Table"),
        ("Oslo Chair (Outdoor)", "Blue", "Oslo Chair (Outdoor) (Blue)"),
    ],
)
def test_the_name_says_which_one_it_is(title, label, expected):
    assert variants.name(title, label) == expected


def test_a_variant_never_takes_another_sizes_line():
    spec = {"2 Seater Dimensions": "48 L x 30 W x 36 H Inches", "Wood": "Beech"}
    assert variants.own_sizes(spec, "Osborne Sofa", "3 Seater") == {"Wood": "Beech"}
    assert variants.own_sizes(spec, "Osborne Sofa", "2 Seater") == spec


# ---------------------------------------------------------------- size sanity


def doubts(ctx, name, slug, w, d, h, label=None):
    size = {"width": D(str(w)), "depth": D(str(d)), "height": D(str(h))}
    ranges = ctx.categories[slug].ranges
    return sanity.check(name=name, label=label, slug=slug, size=size, ranges=ranges)


@pytest.mark.parametrize(
    "name, slug, size, code",
    [
        ("Axis 7 Seater Sofa", "sofa", (76, 76, 69), "dimension_one_module"),  # live in 2026-12
        ("Cove Modular Sofa", "sofa", (90, 90, 70), "dimension_one_module"),
        ("Luna 3 Seater Sofa", "sofa", (121.9, 76.2, 91.4), "dimension_name_mismatch:seats"),
        ("Velora King Size Bed", "bed_king", (152, 213, 110), "dimension_name_mismatch:king"),
        ("Velora Single Bed", "bed_single", (198, 213, 110), "dimension_name_mismatch:single"),
        ("Harold 4-Door Wardrobe", "wardrobe", (90, 55, 200), "dimension_name_mismatch:doors"),
        (
            "Rio 8 Seater Dining Table",
            "dining_table",
            (120, 90, 76),
            "dimension_name_mismatch:seats",
        ),
        ("Harold Wardrobe", "wardrobe", (200, 55, 120), "dimension_axes_swapped:width/height"),
        ("Velora King Bed", "bed_king", (213, 183, 110), "dimension_implausible:depth"),
        ("Cuddler Side Table", "side_table", (18, 18, 22), "dimension_looks_like_inches"),
    ],
)
def test_a_size_that_cannot_be_right_is_caught(ctx, name, slug, size, code):
    assert code in doubts(ctx, name, slug, *size)


@pytest.mark.parametrize(
    "name, slug, size",
    [
        ("Billy 2 Seater Sofa", "sofa", (119.4, 71.1, 71.1)),
        ("Hestin Sofa (Single Seater)", "sofa", (81.3, 68.6, 97.8)),
        ("Billy L-Shape Sofa", "sofa_set_l_corner", (213, 152, 71)),
        ("Velora King Size Bed", "bed_king", (198, 213, 110)),
        ("Harold 2-Door Wardrobe", "wardrobe", (91.4, 55.9, 198)),
        ("Troy Chair", "chair", (50, 55, 92)),
    ],
)
def test_real_sizes_pass(ctx, name, slug, size):
    assert doubts(ctx, name, slug, *size) == []


def test_the_range_boundary_passes_and_one_step_outside_does_not(ctx):
    assert doubts(ctx, "King Bed", "bed_king", 175, 190, 25) == []
    assert "dimension_implausible:height" in doubts(ctx, "King Bed", "bed_king", 175, 190, "24.9")


def raw(**change):
    values = {
        "store_slug": "habitt",
        "source_url": "https://habitt.com/products/x",
        "source_product_id": "x",
        "title": "Axis 7 Seater Sofa",
        "price_raw": "Rs. 52,000",
        "description": "A sofa.",
        "category_path": ["Sofas"],
        "image_urls": ["https://cdn.habitt.test/x.jpg"],
        "spec_table": {"Dimensions": "W 76 x D 76 x H 69 cm"},
    }
    return RawProduct(**{**values, **change})


def test_a_doubtful_size_is_kept_as_it_was_flagged_and_never_trusted(ctx):
    p = clean(raw(), ctx)
    assert (p.width_cm, p.depth_cm, p.height_cm) == (D("76.0"), D("76.0"), D("69.0"))
    assert p.needs_review and p.dimension_confidence == "low"
    assert "dimension_one_module" in p.review_reasons


# ---------------------------------------------------------------- kinds


@pytest.mark.parametrize(
    "title, label, collection, slug",
    [
        ("Billy L-Shape Sofa", None, "Sofas", "sofa_set_l_corner"),
        ("Noma Sofa Cum Bed", None, "Sofas", "sofa_cum_bed"),
        ("Velora Bed", "King / Walnut", "Beds", "bed_king"),
        ("Velora Queen Size Bed", None, "Beds", "bed_double"),
        ("Velora Bed (King, Queen & Single)", None, "Beds", "bed"),  # names several: not guessed
        ("Troy Sofa", None, "Sofas", "sofa"),
    ],
)
def test_the_stores_own_words_pick_the_kind(ctx, title, label, collection, slug):
    product = clean(raw(title=title, variant_label=label, category_path=[collection]), ctx)
    assert product.category_slug == slug


# ---------------------------------------------------------------- sets

BED_SET = {
    "King Bed Dimensions": "78 W x 84 D x 43 H Inches",
    "Side Table Dimensions": "18 W x 16 D x 20 H Inches",
}
SHANE = "Shane King Size Bed & 2 Side Tables"


def test_a_set_becomes_its_parts_with_their_own_sizes(ctx):
    p = clean(raw(title=SHANE, category_path=["Beds"], spec_table=BED_SET), ctx)
    assert p.components is not None
    bed, table = p.components
    assert (bed["category"], bed["quantity"], bed["width"]) == ("bed_king", 1, "198.1")
    assert (table["category"], table["quantity"], table["width"]) == ("nightstand", 2, "45.7")
    assert (p.width_cm, p.depth_cm) == (D("198.1"), D("213.4")) and not p.needs_review


@pytest.mark.parametrize(
    "title, spec",
    [
        (SHANE, {"Dimensions": "78 W x 84 D x 43 H Inches"}),
        (SHANE, {"King Bed Dimensions": "78 W x 84 D x 43 H Inches"}),
        ("Shane Bed Set", BED_SET),  # what is in it is not said
        ("Shane Bed with Side Tables", BED_SET),  # how many is not said
    ],
)
def test_a_set_with_anything_missing_is_flagged_never_guessed(ctx, title, spec):
    p = clean(raw(title=title, category_path=["Beds"], spec_table=spec), ctx)
    assert p.components is None and sets.R_PARTS_MISSING in p.review_reasons


def test_a_sofa_bundle_counts_its_pieces(ctx):
    spec = {
        "2 Seater Dimensions": "48 L x 30 W x 36 H Inches",
        "3 Seater Dimensions": "66 L x 30 W x 36 H Inches",
    }
    p = clean(raw(title="Harry Sofa Set (3+2 Seater) Bundle", spec_table=spec), ctx)
    assert p.components is not None
    assert [(c["name"], c["quantity"], c["width"]) for c in p.components] == [
        ("3 seater sofa", 1, "167.6"),
        ("2 seater sofa", 1, "121.9"),
    ]


SEATS = "66 L x 30 W x 36 H Inches"


def test_a_size_never_takes_another_sizes_line_from_the_description(ctx):
    about = f"A sofa. 3 Seater Dimensions: {SEATS}"
    spec = {"3 Seater Dimensions": SEATS}
    p = clean(
        raw(title="Hestin Sofa", variant_label="2 Seater", spec_table=spec, description=about), ctx
    )
    assert p.dimension_source == "category_default" and p.needs_review


def test_one_line_for_several_sizes_waits_for_a_person(ctx):
    spec = {"Dimensions": SEATS}
    several = raw(title="Hestin Sofa", variant_label="2 Seater", spec_table=spec)
    several.extra["sizes_differ"] = True
    p = clean(several, ctx)
    assert p.needs_review and p.dimension_confidence == "low"
    assert "dimension_size_not_named" in p.review_reasons
    colours = raw(title="Hestin 2 Seater Sofa", variant_label="Red", spec_table=spec)
    assert not clean(colours, ctx).needs_review
    named = raw(
        title="Hestin Sofa", variant_label="3 Seater", spec_table={"3 Seater Dimensions": SEATS}
    )
    named.extra["sizes_differ"] = True
    assert not clean(named, ctx).needs_review


def test_the_adapter_says_when_the_choices_differ_in_size(adapter):
    for name, url, differ in (
        ("real_billy_2_seater.html", BILLY, False),
        ("real_hestin_sizes.html", HESTIN, True),
    ):
        raws = adapter.parse_variants((FIXTURES / name).read_text(encoding="utf-8"), url)
        assert {bool(r.extra.get("sizes_differ")) for r in raws} == {differ}


def test_a_set_in_two_sizes_takes_its_own_bed(ctx):
    spec = {
        "King Bed Dimensions": "78 W x 84 D x 43 H Inches",
        "Queen Bed Dimensions": "66 W x 84 D x 43 H Inches",
        "Side Table Dimensions": "18 W x 16 D x 20 H Inches",
    }
    title = "Shane Bed & 2 Side Tables"
    widths = [
        clean(raw(title=title, variant_label=v, category_path=["Beds"], spec_table=spec), ctx)
        for v in ("King", "Queen")
    ]
    assert [p.width_cm for p in widths] == [D("198.1"), D("167.6")]


def test_the_parts_of_a_set_must_make_sense_too(ctx):
    spec = BED_SET | {"King Bed Dimensions": "40 W x 84 D x 43 H Inches"}
    p = clean(raw(title=SHANE, category_path=["Beds"], spec_table=spec), ctx)
    assert p.needs_review and p.dimension_confidence == "low"


@pytest.mark.parametrize(
    "title",
    [
        "Dining Table with 6 Cushioned Chairs",
        "Dresser with Mirror & Stool",
        "Nora Table & Five Chairs",
        "Nora Table with 10 Dining Chairs",
    ],
)
def test_a_part_after_a_mirror_or_an_adjective_still_makes_a_set(title):
    assert sets.is_set(title)


@pytest.mark.parametrize(
    "more, is_set",
    [
        ({"Chair Dimensions": "22 D x 20 W x 28 H inches"}, True),
        ({"Chairs": "Not Included"}, False),
        ({}, False),
    ],
)
def test_a_dining_table_whose_page_gives_the_chairs_size_is_a_set_under_any_name(ctx, more, is_set):
    spec = {"Table Dimensions": "42 D x 77.5 W x 31 H inches", **more}
    title = "Nerra 6-Person Dining Table"
    p = clean(raw(title=title, category_path=["Dining Tables"], spec_table=spec), ctx)
    assert p.category_slug == "dining_table" and p.width_cm == D("196.9")
    assert (sets.R_PARTS_MISSING in p.review_reasons) is is_set


def test_a_sofa_set_with_a_table_needs_the_tables_size_too(ctx):
    spec = {
        "1 Seater Dimensions": "34 L x 30 W x 36 H Inches",
        "2 Seater Dimensions": "48 L x 30 W x 36 H Inches",
        "3 Seater Dimensions": SEATS,
    }
    title = "Harry 3+2+1 Seater Sofa Set & Coffee Table"
    p = clean(raw(title=title, spec_table=spec), ctx)
    assert p.components is None and sets.R_PARTS_MISSING in p.review_reasons
    spec["Coffee Table Dimensions"] = "40 L x 24 W x 16 H Inches"
    p = clean(raw(title=title, spec_table=spec), ctx)
    assert p.components is not None and [c["category"] for c in p.components] == [
        "sofa", "sofa", "sofa", "coffee_table",
    ]  # fmt: skip


def test_a_dresser_with_a_mirror_needs_the_height_with_the_mirror(ctx):
    """Live in 2026-12: 30 dressers, each pictured with its mirror, measured without it."""
    info = ctx.categories["dresser"]

    def doubts(name, height):
        size = {"width": D(122), "depth": D(46), "height": D(height)}
        return sanity.check(name=name, label=None, slug="dresser", size=size, ranges=info.ranges)

    assert doubts("Nysa Dresser with Mirror", 76) == ["dimension_without_mirror"]
    assert doubts("Bella Dresser With Mirror", 99) == ["dimension_without_mirror"]
    assert doubts("Gul Bahar Dresser with Mirror", 100) == []
    assert doubts("Alpen Dresser", 76) == []


def test_a_back_higher_than_the_whole_is_a_contradiction(ctx):
    spec = {"Dimensions": "47 L x 28 W x 28 H Inches", "Back Height": "34 Inches"}
    assert sanity.part_taller(spec, D("71.1"))  # 28 inches, live in 2026-12: the Billy sofa
    assert not sanity.part_taller(spec, D("86.4"))  # equal is fine
    assert not sanity.part_taller({"Back Height": "34", "Seat Height": "40 in"}, D("71.1"))
    assert not sanity.part_taller(spec, None)
    sofa = RawProduct(
        store_slug="habitt", source_url="https://habitt.com/products/billy", title="Billy 2 Seater Sofa",
        source_product_id="billy", price_raw="Rs. 33,999", category_path=["Sofas"], spec_table=spec,
        image_urls=["https://habitt.com/a.jpg"],
    )  # fmt: skip
    assert "dimension_part_taller" in clean(sofa, ctx).review_reasons


@pytest.mark.parametrize("line", ["Bed Side Table Dimensions", "Side Table Dimensions"])
def test_bed_side_tables_do_not_take_the_beds_line(ctx, line):
    spec = {"King Bed Dimensions": BED_SET["King Bed Dimensions"]}
    spec[line] = BED_SET["Side Table Dimensions"]
    title = "Shane King Bed & 2 Bed Side Tables"
    p = clean(raw(title=title, category_path=["Beds"], spec_table=spec), ctx)
    assert p.components is not None and p.components[1]["width"] == "45.7"
    assert p.width_cm == D("198.1") and not p.needs_review


def test_a_colour_without_any_picture_of_its_own_is_kept_and_flagged(adapter, ctx):
    html = (FIXTURES / "real_billy_2_seater.html").read_text(encoding="utf-8")
    data = adapter.product_json(html)
    data["media"] = [m for m in data["media"] if "c_76476f6f" not in str(m.get("src"))]
    for v in data["variants"][1:2]:
        v["featured_image"] = None
    claimed = {adapter._picture_url((v.get("featured_image") or {}).get("src"), BILLY)
               for v in data["variants"]}  # fmt: skip
    data["media"] = [
        m for m in data["media"] if adapter._picture_url(m.get("src"), BILLY) in claimed
    ]
    adapter._category_hints[BILLY] = ["Sofas"]
    import json

    page_html = f'<main id="site-main"><h1>Billy</h1></main><script type="application/json">{json.dumps(data)}</script>'
    red = clean(adapter.parse_variants(page_html, BILLY)[1], ctx)
    assert red.image_urls and "variant_picture_unknown" in red.review_reasons


@pytest.mark.parametrize(
    "title", ["Dressing Table with Mirror", "Max Wardrobe with 3 Doors", "Sunset Sofa"]
)
def test_one_piece_of_furniture_is_not_a_set(title):
    assert not sets.is_set(title)


# ---------------------------------------------------------------- permission


def test_a_store_whose_terms_forbid_it_is_refused_before_any_request(forbidden_config):
    with pytest.raises(StoreNotAllowed, match="forbid automated collection"):
        get_adapter("interwood", forbidden_config)


def test_a_store_whose_terms_nobody_read_is_refused(tmp_path):
    (tmp_path / "stores").mkdir()
    (tmp_path / "stores" / "habitt.yaml").write_text(
        "slug: habitt\nname: H\nbase_url: https://h.test\n"
    )
    with pytest.raises(StoreNotAllowed, match="read its terms"):
        get_adapter("habitt", tmp_path)
