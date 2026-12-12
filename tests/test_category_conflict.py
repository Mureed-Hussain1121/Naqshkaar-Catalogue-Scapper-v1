"""A title that names another category than the collection it was found in (no database).

Habitt lists other things in a collection: "Arlo Chair" and "Nora Coffee Table" appear in its
Sofas grid. The collection still decides the category; a contradicting title only raises a flag.
"""

from decimal import Decimal as D

import pytest

from catalogue.cleaning import CleaningContext, clean
from catalogue.cleaning.categories import TitleCategoryMatcher
from catalogue.cleaning.validate import CATEGORY_CONFLICT
from catalogue.schema import RawProduct
from catalogue.seed import SeedConfigError, flatten_categories


@pytest.fixture(scope="module")
def ctx(config_dir):
    return CleaningContext.from_config(config_dir, "habitt")


@pytest.mark.parametrize(
    "title, filed, expected",
    [
        ("Arlo Chair", "sofas", "armchairs"),  # seen on Habitt, in the Sofas grid
        ("Nora Coffee Table", "sofas", "coffee-tables"),  # seen on Habitt, in the Sofas grid
        ("Oval Mirror", "dressers", "mirrors"),  # Habitt's dressers collection also holds mirrors
        ("ARLO CHAIRS", "sofas", "armchairs"),  # case and a plural do not matter
        ("Noma Sofa Cum Bed", "sofas", None),  # names the filed category (and another): fine
        ("Shane King Size Bed & 2 Side Tables", "beds", None),
        ("Zen Chair", "office-chairs", None),  # a family word is never a conflict in its family
        ("Max Table", "desks", None),
        ("Arlo", "sofas", None),  # names no category at all: nothing to judge by
        ("Chairman Desk", "desks", None),  # whole words only
        ("Bedside Table", "side-tables", None),  # accepted miss: 'table' is shared by the family
    ],
)
def test_titles_against_the_real_category_config(ctx, title, filed, expected):
    assert ctx.title_matcher.conflict(title, filed) == expected


def test_the_most_specific_keyword_wins_and_ties_follow_the_config_order():
    m = TitleCategoryMatcher(
        {"armchairs": ("chair",), "office-chairs": ("office chair", "chair"), "sofas": ("sofa",)}
    )
    assert m.conflict("Executive Office Chair", "sofas") == "office-chairs"
    assert m.conflict("Plain Chair", "sofas") == "armchairs"


def test_a_category_without_keywords_is_never_flagged():
    m = TitleCategoryMatcher({"armchairs": ("chair",), "sofas": ()})
    assert m.conflict("Arlo Chair", "sofas") is None
    assert m.conflict(None, "armchairs") is None and m.conflict("Arlo Chair", None) is None


def arlo(**overrides) -> RawProduct:
    base = dict(
        store_slug="habitt",
        source_url="https://habitt.test/products/arlo-chair",
        source_product_id="arlo-chair",
        title="Arlo Chair",
        price_raw="Rs. 52,000",
        description="A comfortable chair.",
        category_path=["Sofas"],  # where Habitt listed it
        image_urls=["https://cdn.habitt.test/arlo.jpg"],
        spec_table={"Dimensions": "W 82 x D 61 x H 85 cm"},
    )
    base.update(overrides)
    return RawProduct(**base)


def test_cleaning_flags_the_conflict_but_never_refiles_the_product(ctx):
    product = clean(arlo(), ctx)
    assert product.category_slug == "sofas"
    assert f"{CATEGORY_CONFLICT}:armchairs" in product.review_reasons and product.needs_review


def test_a_category_chosen_by_a_person_replaces_the_collections_and_is_not_questioned(ctx):
    product = clean(arlo(), ctx, category_override="armchairs")
    assert (product.category_slug, product.placement_type) == ("armchairs", "floor")
    assert not any(r.startswith(CATEGORY_CONFLICT) for r in product.review_reasons)


def test_default_sizes_follow_the_category_a_person_chose(ctx):
    no_size = arlo(spec_table={})
    as_filed = clean(no_size, ctx)
    chosen = clean(no_size, ctx, category_override="armchairs")
    assert as_filed.dimension_source == chosen.dimension_source == "category_default"
    assert (as_filed.width_cm, as_filed.depth_cm) == (D("200.0"), D("90.0"))  # a sofa's
    assert (chosen.width_cm, chosen.depth_cm) == (D("80.0"), D("85.0"))  # an armchair's


# ---------------------------------------------------------------- configuration


def _write(tmp_path, body: str) -> None:
    (tmp_path / "categories.yaml").write_text(body, encoding="utf-8")


def test_keywords_are_read_for_leaf_categories(tmp_path):
    _write(tmp_path, """
categories:
  - name: Living Room
    slug: living-room
    children:
      - {name: Sofas, slug: sofas, placement_type: floor, keywords: [sofa, " couch "]}
""")  # fmt: skip
    leaf = next(c for c in flatten_categories(tmp_path) if c["slug"] == "sofas")
    assert leaf["keywords"] == ("sofa", "couch")


@pytest.mark.parametrize(
    "body, message",
    [
        ("""
categories:
  - name: Living Room
    slug: living-room
    keywords: [room]
    children:
      - {name: Sofas, slug: sofas, placement_type: floor}
""", "only leaf categories have keywords"),
        ("""
categories:
  - name: Living Room
    slug: living-room
    children:
      - {name: Sofas, slug: sofas, placement_type: floor, keywords: sofa}
""", "list of words"),
    ],
)  # fmt: skip
def test_bad_keywords_are_refused(tmp_path, body, message):
    _write(tmp_path, body)
    with pytest.raises(SeedConfigError, match=message):
        flatten_categories(tmp_path)
