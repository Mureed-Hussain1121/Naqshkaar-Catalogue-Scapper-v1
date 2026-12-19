"""Contract v1: the pinned files, the other two copies, and what the scraper puts into it."""

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal as D

import pytest
from jsonschema import Draft202012Validator

from catalogue.config import PROJECT_ROOT
from catalogue.contract import CONTRACT_DIR, blocking_reasons, facts
from catalogue.db.models import Product, ProductImage
from catalogue.seed import flatten_categories

PINNED = {
    "schema.json": "3a4971a69cbf1422c80e48272548c8c67282602b59a584caf777aa31023b56ad",
    "examples.json": "97038c99af1faa52da7ec94bdf8b08a143b31a153543ed95aabf231164b34611",
}
COPIES = {
    "dashboard": PROJECT_ROOT.parent
    / "NaqshKaar-3D-pipeline-v1/naqshkaar-dashboard/contract/catalogue-product/v1",
    "app": PROJECT_ROOT.parent / "Naqshkaar-FYP/contracts/catalogue-product/v1",
}
SCHEMA = json.loads((CONTRACT_DIR / "schema.json").read_text(encoding="utf-8"))
EXAMPLES = json.loads((CONTRACT_DIR / "examples.json").read_text(encoding="utf-8"))
VALID = Draft202012Validator(SCHEMA)


def lf(path):
    return path.read_bytes().replace(b"\r\n", b"\n")


@pytest.mark.parametrize("name", PINNED)
def test_the_contract_is_the_pinned_version(name):
    assert hashlib.sha256(lf(CONTRACT_DIR / name)).hexdigest() == PINNED[name]
    assert f"{PINNED[name]}  {name}" in lf(CONTRACT_DIR / "SHA256SUMS").decode()


@pytest.mark.parametrize("where", COPIES)
def test_the_copies_have_not_drifted(where):
    if not COPIES[where].is_dir():
        pytest.skip("that repository is not next to this one")
    for name in ("schema.json", "examples.json", "SHA256SUMS"):
        assert lf(COPIES[where] / name) == lf(CONTRACT_DIR / name), f"{where}: {name} differs"


def test_the_examples_say_what_the_schema_means():
    Draft202012Validator.check_schema(SCHEMA)
    for row in EXAMPLES["valid"]:
        VALID.validate(row)
    for case in EXAMPLES["invalid"]:
        assert not VALID.is_valid({**EXAMPLES["valid"][0], **case["change"]}), case["why"]


def test_every_published_category_is_one_of_the_apps(config_dir):
    apps = set(SCHEMA["properties"]["category"]["enum"])
    for leaf in (c for c in flatten_categories(config_dir) if c["is_leaf"]):
        assert (leaf["slug"] in apps) == leaf["published"], leaf["slug"]


def product(**change) -> Product:
    picture = ProductImage(
        source_url="https://x/1.jpg", is_primary=True, width_px=1200, height_px=1200
    )
    values = {
        "source_product_id": "billy~1",
        "line_id": "habitt:9",
        "variant_label": "Red",
        "title": "Billy Sofa (Red)",
        "product_url": "https://habitt.com/products/billy?variant=1",
        "price": D("33999.00"),
        "currency": "PKR",
        "in_stock": True,
        "is_active": True,
        "width_cm": D("119.4"),
        "depth_cm": D("71.1"),
        "height_cm": D("71.1"),
        "dimension_source": "scraped_spec",
        "dimension_confidence": "high",
        "review_reasons": [],
        "last_scraped_at": datetime(2026, 12, 19, 8, 30, tzinfo=UTC),
        "images": [picture],
    }
    return Product(**{**values, **change})


def test_a_scraped_product_fits_the_contract_once_the_dashboard_adds_its_files():
    row = facts(product(), "Habitt", "sofa")
    row["model_path"] = "models/sofa/x.glb"
    row["thumbnail_path"] = "thumbnails/sofa/x.webp"
    row["model_format"] = "glb"
    VALID.validate(row)
    assert (row["price"], row["width"]) == ("33999.00", "119.4")  # decimal text, never a float


def test_a_clean_product_has_nothing_in_the_way():
    assert blocking_reasons(product(), category_published=True, minimum_picture_px=1000) == []
    undescribed = product(review_reasons=["missing_description"])
    assert blocking_reasons(undescribed, category_published=True) == []


@pytest.mark.parametrize(
    "change, code",
    [
        ({"in_stock": False}, "out_of_stock"),
        ({"is_active": False}, "no_longer_listed"),
        ({"price": None}, "no_price"),
        ({"currency": "USD"}, "not_pkr"),
        ({"width_cm": None}, "size_incomplete"),
        ({"dimension_source": "category_default"}, "size_not_trusted"),
        ({"dimension_confidence": "low"}, "size_not_trusted"),
        ({"review_reasons": ["set_parts_missing"]}, "set_parts_missing"),
        ({"review_reasons": ["category_conflict:chair"]}, "category_conflict:chair"),
        ({"images": []}, "no_picture"),
    ],
)
def test_what_stops_a_product(change, code):
    assert code in blocking_reasons(product(**change), category_published=True)


def test_a_light_the_app_has_no_category_for_is_never_published():
    assert blocking_reasons(product(), category_published=False) == ["category_not_in_app"]


def test_a_small_picture_stops_a_product_at_the_boundary():
    def why(px):
        picture = ProductImage(
            source_url="https://x/1.jpg", is_primary=True, width_px=px, height_px=1500
        )
        return blocking_reasons(
            product(images=[picture]), category_published=True, minimum_picture_px=1000
        )

    assert why(1000) == [] and why(999) == ["picture_too_small"]
