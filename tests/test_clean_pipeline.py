"""clean(): RawProduct -> CleanProduct, using the real config files (no database, no network)."""

import json
from decimal import Decimal as D

import pytest

from catalogue.cleaning import CleaningContext, RecordRejected, clean
from catalogue.schema import RawProduct


@pytest.fixture(scope="module")
def ctx(config_dir):
    return CleaningContext.from_config(config_dir, "habitt")


def raw(**overrides) -> RawProduct:
    base = dict(
        store_slug="habitt",
        source_url="https://habitt.test/products/elena-sofa",
        source_product_id="EL-100",
        title="Elena 3 Seater Sofa",
        price_raw="Rs. 45,999",
        description="<p>A comfortable sofa.</p>",
        category_path=["Home", "Living Room", "Sofas"],
        image_urls=["https://cdn.habitt.test/elena-1.jpg"],
        spec_table={"Dimensions": "200 x 90 x 80 cm", "Color": "Grey", "Material": "Fabric"},
        availability_raw="https://schema.org/InStock",
    )
    base.update(overrides)
    return RawProduct(**base)


def test_happy_path_is_fully_clean_with_no_review_flags(ctx):
    c = clean(raw(), ctx)
    assert c.title == "Elena 3 Seater Sofa" and c.description == "A comfortable sofa."
    assert (c.price, c.currency, c.in_stock) == (D("45999.00"), "PKR", True)
    assert c.category_slug == "sofas" and c.placement_type == "floor"
    assert (c.width_cm, c.depth_cm, c.height_cm) == (D("200.0"), D("90.0"), D("80.0"))
    assert (c.dimension_source, c.dimension_confidence) == ("scraped_spec", "high")
    assert (c.color, c.material) == ("Grey", "Fabric")
    assert c.needs_review is False and c.review_reasons == []
    assert c.product_url == "https://habitt.test/products/elena-sofa"


@pytest.mark.parametrize(
    "overrides,expected_reason",
    [
        ({"title": None}, "missing_title"),
        ({"title": "   <b> </b> "}, "missing_title"),
        ({"price_raw": None}, "missing_price"),
        ({"price_raw": "Call for price"}, "missing_price"),
        ({"price_raw": "Rs. 0"}, "invalid_price"),
        ({"image_urls": []}, "missing_image"),
        ({"image_urls": ["data:image/png;base64,AAA", "ftp://x/y.jpg"]}, "missing_image"),
        ({"source_url": "not a url"}, "missing_product_url"),
        ({"source_product_id": None}, "missing_source_product_id"),
        ({"source_product_id": "  "}, "missing_source_product_id"),
    ],
)
def test_hard_failures_reject_the_record(ctx, overrides, expected_reason):
    with pytest.raises(RecordRejected) as exc:
        clean(raw(**overrides), ctx)
    assert expected_reason in exc.value.reasons
    assert exc.value.source_url == overrides.get(
        "source_url", "https://habitt.test/products/elena-sofa"
    )


def test_all_hard_failures_are_reported_together(ctx):
    with pytest.raises(RecordRejected) as exc:
        clean(RawProduct(store_slug="habitt", source_url="https://x.test/p"), ctx)
    assert set(exc.value.reasons) == {
        "missing_source_product_id",
        "missing_title",
        "missing_price",
        "missing_image",
    }


def test_unmapped_category_is_kept_and_flagged(ctx):
    c = clean(raw(category_path=["Home", "Gadgets"]), ctx)
    assert c.category_slug is None and c.placement_type is None
    assert "unmapped_category" in c.review_reasons and c.needs_review
    assert c.width_cm == D("200.0")  # explicit dimensions still used


def test_unmapped_category_without_dimensions_has_nothing_to_fall_back_on(ctx):
    c = clean(raw(category_path=[], spec_table={}), ctx)
    assert c.width_cm is None and c.dimension_source is None
    assert any(r.startswith("dimensions_missing") for r in c.review_reasons)


def test_missing_description_is_a_soft_flag(ctx):
    c = clean(raw(description=None), ctx)
    assert c.description is None and "missing_description" in c.review_reasons


def test_no_dimensions_falls_back_to_category_default_and_is_flagged(ctx):
    c = clean(raw(spec_table={}), ctx)
    assert (c.width_cm, c.depth_cm, c.height_cm) == (D("200.0"), D("90.0"), D("85.0"))
    assert (c.dimension_source, c.dimension_confidence) == ("category_default", "low")
    assert (
        c.needs_review and "dimension_from_category_default:width,depth,height" in c.review_reasons
    )


def test_dimensions_found_in_description_when_spec_is_empty(ctx):
    c = clean(
        raw(spec_table={}, description="Size: 210 x 95 x 82 cm. Packaging: 220 x 100 x 40 cm"), ctx
    )
    assert (c.width_cm, c.depth_cm, c.height_cm) == (D("210.0"), D("95.0"), D("82.0"))
    assert (c.dimension_source, c.dimension_confidence) == ("parsed_text", "medium")


def test_sale_price_keeps_current_price_and_stores_original_in_attributes(ctx):
    c = clean(raw(price_raw="Rs. 45,999", original_price_raw="Rs. 59,999"), ctx)
    assert c.price == D("45999.00") and c.attributes["original_price"] == "59999.00"
    assert "multiple_prices_in_field" not in c.review_reasons


def test_original_price_not_higher_than_price_is_ignored(ctx):
    c = clean(raw(price_raw="Rs. 45,999", original_price_raw="Rs. 45,999"), ctx)
    assert "original_price" not in c.attributes


def test_two_prices_in_one_field_use_the_lowest_and_flag_it(ctx):
    c = clean(raw(price_raw="Rs. 59,999 Rs. 45,999"), ctx)
    assert c.price == D("45999.00") and "multiple_prices_in_field" in c.review_reasons


def test_currency_from_field_or_symbol(ctx):
    assert clean(raw(price_raw="45999", currency_raw="USD"), ctx).currency == "USD"
    assert clean(raw(price_raw="$ 45"), ctx).currency == "USD"
    assert clean(raw(price_raw="45999"), ctx).currency == "PKR"


def test_images_are_made_absolute_deduplicated_and_filtered(ctx):
    c = clean(
        raw(
            image_urls=[
                "//cdn.test/a.jpg",
                "/b.jpg",
                "data:image/gif;base64,AA",
                "https://habitt.test/b.jpg",
                "https://cdn.test/a.jpg",
            ]
        ),
        ctx,
    )
    assert c.image_urls == ["https://cdn.test/a.jpg", "https://habitt.test/b.jpg"]


def test_stock_unknown_stays_none(ctx):
    assert clean(raw(availability_raw=None), ctx).in_stock is None
    assert clean(raw(availability_raw="OutOfStock"), ctx).in_stock is False


def test_text_fields_are_cleaned_and_limited(ctx):
    c = clean(
        raw(
            title="  Elena \n <b>Sofa</b> ",
            brand="  Habitt  ",
            description="<ul><li>One</li><li>Two</li></ul>",
        ),
        ctx,
    )
    assert (c.title, c.brand) == ("Elena Sofa", "Habitt") and c.description == "One\n\nTwo"
    assert len(clean(raw(title="word " * 200), ctx).title) <= 250
    assert len(clean(raw(brand="b" * 300), ctx).brand) <= 100


def test_attributes_keep_the_cleaned_spec_table_and_are_json_serialisable(ctx):
    c = clean(
        raw(
            spec_table={"Dimensions": "200 x 90 x 80 cm", "Warranty": "<b>1 year</b>"},
            extra={"sku_variant": "grey"},
            original_price_raw="Rs. 59,999",
        ),
        ctx,
    )
    assert c.attributes["spec"]["Warranty"] == "1 year" and c.attributes["extra"] == {
        "sku_variant": "grey"
    }
    json.dumps(c.attributes)  # must not raise
    json.loads(c.model_dump_json())


def test_explicit_category_map_is_used(tmp_path, config_dir):
    import shutil

    cfg = tmp_path / "config"
    shutil.copytree(config_dir, cfg)
    (cfg / "category_map" / "habitt.yaml").write_text("map:\n  Couches & Settees: sofas\n")
    custom = CleaningContext.from_config(cfg, "habitt")
    assert clean(raw(category_path=["Home", "Couches & Settees"]), custom).category_slug == "sofas"


def test_wall_category_uses_width_by_height_for_two_numbers(ctx):
    c = clean(raw(category_path=["Decor", "Mirrors"], spec_table={"Size": "60 x 90 cm"}), ctx)
    assert (c.placement_type, c.width_cm, c.height_cm) == ("wall", D("60.0"), D("90.0"))
    assert c.depth_cm == D("3.0") and c.dimension_source == "category_default"


def test_clean_is_pure_and_repeatable(ctx):
    r = raw()
    assert clean(r, ctx) == clean(r, ctx)


def test_context_builds_from_real_config(ctx):
    leaves = [c for c in ctx.categories.values() if c.default_dims]
    assert len(leaves) == 20 and ctx.categories["sofas"].default_dims["width"] == D("200")
