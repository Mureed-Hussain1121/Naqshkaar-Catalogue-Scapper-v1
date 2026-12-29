"""The data dictionary cannot drift away from the code."""

import inspect

from catalogue import datadict
from catalogue.cleaning import dimensions, sanity, sets, validate
from catalogue.config import PROJECT_ROOT
from catalogue.db import strange
from catalogue.db.models import Base


def test_every_table_and_column_is_described_and_nothing_stale_remains():
    real = {
        t.name: {c.name for c in t.columns}
        for t in Base.metadata.sorted_tables
        if t.name != "alembic_version"
    }
    assert set(datadict.TABLES) == set(real) == set(datadict.DESCRIPTIONS)
    for table, columns in real.items():
        assert set(datadict.DESCRIPTIONS[table]) == columns, (
            f"{table}: described columns differ from the real ones"
        )


def test_3d_access_markers_are_valid_and_the_scraper_owned_columns_are_not_3d_writable():
    allowed = {"", "R", "W", "R W"}
    for table, columns in datadict.DESCRIPTIONS.items():
        for column, (access, description) in columns.items():
            assert access in allowed and description.strip(), f"{table}.{column}"
    writable = {
        (t, c)
        for t, cols in datadict.DESCRIPTIONS.items()
        for c, (a, _) in cols.items()
        if "W" in a
    }
    assert writable == {
        ("products", "model3d_url"),
        ("products", "model_status"),
        ("products", "needs_model_refresh"),
    }


def test_every_allowed_value_is_explained():
    for name, values, meanings in datadict.ENUMS:
        assert set(meanings) == set(values), name


def test_every_review_reason_code_in_the_code_is_documented():
    codes = {
        v
        for module in (dimensions, sanity, sets, strange, validate)
        for n, v in vars(module).items()
        if n.startswith("R_")
        or n
        in (
            "UNMAPPED_CATEGORY",
            "CATEGORY_CONFLICT",
            "MISSING_DESCRIPTION",
            "MULTIPLE_PRICES",
            "VARIANT_PICTURE_UNKNOWN",
        )
    }
    codes = {c for c in codes if isinstance(c, str)}
    assert len(codes) >= 12
    assert codes <= set(datadict.REVIEW_REASONS), codes - set(datadict.REVIEW_REASONS)
    assert set(datadict.REVIEW_REASONS) <= codes, "a documented reason no longer exists in the code"


def test_every_rejection_code_is_documented():
    produced = set(
        validate.hard_failures(
            title=None, price=None, product_url=None, image_urls=[], source_product_id=None
        )
    )
    produced |= set(
        validate.hard_failures(
            title="t", price=0, product_url="u", image_urls=["i"], source_product_id="s"
        )
    )
    assert produced == set(datadict.REJECTION_REASONS)


def test_the_committed_document_is_up_to_date():
    committed = (PROJECT_ROOT / "docs" / "data_dictionary.md").read_text(encoding="utf-8")
    assert committed == datadict.render(), "run: python -m catalogue.cli data-dictionary"


def test_the_document_explains_the_3d_contract_and_lists_every_table():
    md = datadict.render()
    assert "## Contract with the 3D pipeline" in md and "model3d_url" in md
    for table in datadict.TABLES:
        assert f"## `{table}`" in md
    assert "| `model3d_url` | TEXT | yes |  |  | W |" in md
    assert inspect.getdoc(datadict).startswith("The data dictionary")
