import csv
from decimal import Decimal as D

import pytest

from catalogue import sampling
from catalogue.db import repository as repo
from catalogue.db.session import session_scope
from catalogue.schema import CleanProduct
from catalogue.seed import run_seed

# ---------------------------------------------------------------- pure functions


@pytest.mark.parametrize(
    "value,expected",
    [
        ("y", True),
        ("Y", True),
        (" yes ", True),
        ("1", True),
        ("TRUE", True),
        ("x", True),
        ("correct", True),
        ("n", False),
        ("No", False),
        ("0", False),
        ("false", False),
        ("wrong", False),
        ("", None),
        (None, None),
        ("maybe", None),
        ("?", None),
        ("  ", None),
    ],
)
def test_parse_answer(value, expected):
    assert sampling.parse_answer(value) is expected


def test_wilson_interval_matches_known_values():
    low, high = sampling.wilson_interval(18, 20)
    assert (round(low, 3), round(high, 3)) == (0.699, 0.972)
    low, high = sampling.wilson_interval(20, 20)
    assert round(low, 3) == 0.839 and high == 1.0
    low, high = sampling.wilson_interval(0, 20)
    assert low == 0.0 and round(high, 3) == 0.161
    assert sampling.wilson_interval(0, 0) is None
    low, high = sampling.wilson_interval(5, 10)
    assert low < 0.5 < high and high - low > 0.5  # a sample of 10 says little: the interval is wide


# ---------------------------------------------------------------- the sample


@pytest.fixture
def world(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
        store_id = repo.get_store(s, "habitt").id
        cats = repo.category_ids(s)
    for n in range(1, 11):
        clean = CleanProduct(
            store_slug="habitt", source_product_id=f"p{n}", source_url=f"https://habitt.com/products/p{n}",
            product_url=f"https://habitt.com/products/p{n}", title=f"Sofa número {n}" if n == 1 else f"Sofa {n}",
            price=D("45999") + n, category_slug="sofas", width_cm=D("200"), depth_cm=D("90"), height_cm=D("80"),
            dimension_source="scraped_spec", dimension_confidence="high" if n <= 6 else "low",
            image_urls=[f"https://habitt.com/{n}.jpg"],
        )  # fmt: skip
        with session_scope(db) as s:
            repo.save_product(s, store_id, clean, cats, 6)
    return db


def pick(engine, n, **kw):
    with session_scope(engine) as s:
        return sampling.pick_sample(s, n, **kw)


def test_sample_is_random_repeatable_and_sorted(world):
    a, b = pick(world, 4, seed=1), pick(world, 4, seed=1)
    assert [r["product_id"] for r in a] == [r["product_id"] for r in b]
    assert [r["product_id"] for r in a] == sorted(r["product_id"] for r in a) and len(a) == 4
    assert [r["product_id"] for r in a] != [r["product_id"] for r in pick(world, 4, seed=2)]


def test_sample_never_exceeds_what_exists_and_skips_inactive(world):
    from sqlalchemy import text

    with session_scope(world) as s:
        s.execute(text("UPDATE products SET is_active=false WHERE id IN (1, 2)"))
    rows = pick(world, 50, seed=0)
    assert len(rows) == 8 and not {1, 2} & {r["product_id"] for r in rows}
    assert pick(world, 5, store="nonexistent") == []


def test_sample_rows_carry_what_a_person_needs_to_check(world):
    row = pick(world, 10, seed=0)[0]
    assert (
        row["store"] == "habitt"
        and row["category"] == "Sofas"
        and row["product_url"].startswith("https://habitt.com/products/")
    )
    assert (row["our_width_cm"], row["dimension_source"], row["our_currency"]) == (
        D("200.0"),
        "scraped_spec",
        "PKR",
    )
    assert row["image_url"].startswith(
        "https://habitt.com/"
    )  # the source link until Cloudinary has it


def test_csv_has_empty_columns_to_fill_in_and_survives_excel(world, tmp_path):
    path = tmp_path / "sample.csv"
    sampling.write_sample_csv(pick(world, 3, seed=0), path)
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")  # UTF-8 BOM: Excel reads accents correctly
    rows = list(csv.DictReader(path.read_text(encoding="utf-8-sig").splitlines()))
    assert list(rows[0]) == sampling.COLUMNS and len(rows) == 3
    assert all(r[c] == "" for r in rows for c in sampling.HUMAN_COLUMNS)
    assert all(r["product_url"] and r["our_width_cm"] == "200.0" for r in rows)


def test_unicode_titles_are_preserved(world, tmp_path):
    path = tmp_path / "s.csv"
    sampling.write_sample_csv(pick(world, 10, seed=0), path)
    assert "Sofa número 1" in path.read_text(encoding="utf-8-sig")


# ---------------------------------------------------------------- scoring


def filled(world, tmp_path, answers):
    """Write a sample of 10 and fill the judged columns from `answers` {column: [10 values]}."""
    path = tmp_path / "filled.csv"
    sampling.write_sample_csv(pick(world, 10, seed=0), path)
    rows = list(csv.DictReader(path.read_text(encoding="utf-8-sig").splitlines()))
    for column, values in answers.items():
        for row, value in zip(rows, values, strict=True):
            row[column] = value
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=sampling.COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_scoring_counts_each_field(world, tmp_path):
    path = filled(
        world,
        tmp_path,
        {
            "dimensions_correct": ["y"] * 8 + ["n"] * 2,
            "price_correct": ["yes"] * 10,
            "category_correct": ["y"] * 9 + ["n"],
            "image_correct": ["y"] * 5 + [""] * 5,  # only half answered
        },
    )
    score = sampling.score_csv(path)
    f = score.fields
    assert (f["dimensions_correct"].answered, f["dimensions_correct"].correct) == (10, 8)
    assert (f["price_correct"].accuracy, f["category_correct"].accuracy) == (1.0, 0.9)
    assert (f["image_correct"].answered, f["image_correct"].correct) == (5, 5)
    assert any("not counted" in n for n in score.notes)


def test_dimension_accuracy_is_broken_down_by_confidence_label(world, tmp_path):
    # ids 1-6 were saved as 'high', 7-10 as 'low'; sample = all 10 in id order
    answers = {"dimensions_correct": ["y"] * 6 + ["y", "n", "n", "n"]}
    score = sampling.score_csv(filled(world, tmp_path, answers))
    by = score.dimensions_by_confidence
    assert (by["high"].answered, by["high"].correct) == (6, 6)
    assert (by["low"].answered, by["low"].correct) == (4, 1)


def test_markdown_result_names_the_interval_and_the_tolerance(world, tmp_path):
    md = sampling.render_score(
        sampling.score_csv(
            filled(
                world,
                tmp_path,
                {"dimensions_correct": ["y"] * 9 + ["n"], "price_correct": ["y"] * 10},
            )
        )
    )
    assert "| Dimensions | 10 | 9/10 = 90% |" in md and "| Price | 10 | 10/10 = 100% |" in md
    assert "95% interval" in md and "within about 2 cm" in md and "high confidence" in md
    assert "| Category | 0 | - | - |" in md  # an unanswered field is shown, not hidden


def test_excel_files_saved_with_semicolons_or_tabs_are_read(world, tmp_path):
    for delimiter in (";", "\t"):
        path = tmp_path / f"d{ord(delimiter)}.csv"
        sampling.write_sample_csv(pick(world, 3, seed=0), path)
        rows = list(csv.DictReader(path.read_text(encoding="utf-8-sig").splitlines()))
        with path.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.DictWriter(fh, fieldnames=sampling.COLUMNS, delimiter=delimiter)
            writer.writeheader()
            for row in rows:
                row["price_correct"] = "y"
                writer.writerow(row)
        assert sampling.score_csv(path).fields["price_correct"].correct == 3


def test_scoring_errors_are_explained(world, tmp_path):
    with pytest.raises(sampling.SampleError, match="not found"):
        sampling.score_csv(tmp_path / "missing.csv")
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n")
    with pytest.raises(sampling.SampleError, match="does not look like"):
        sampling.score_csv(bad)
    empty = tmp_path / "empty.csv"
    sampling.write_sample_csv(pick(world, 3, seed=0), empty)
    with pytest.raises(sampling.SampleError, match="No answers"):
        sampling.score_csv(empty)
