"""CLI: report quality, sample-check, sample-score, data-dictionary."""

import csv

from typer.testing import CliRunner

from catalogue.cli import app
from catalogue.config import PROJECT_ROOT

runner = CliRunner()
SCRAPE = ["scrape", "habitt", "--limit", "10", "--category", "Sofas"]


def test_report_quality_prints_and_saves(cli_db, tmp_path):
    runner.invoke(app, SCRAPE)
    out = tmp_path / "q.md"
    result = runner.invoke(app, ["report", "quality", "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert "# Catalogue quality report" in result.output and "| Sofas | 3 |" in result.output
    assert "| L-Shaped Sofas | 1 |" in result.output  # "Cloud" is an L-shape: its own category
    assert "Saved to" in result.output and out.read_text(encoding="utf-8").startswith(
        "# Catalogue quality report"
    )
    assert "| Active | 4 | 100% |" in out.read_text(encoding="utf-8")


def test_report_quality_no_save_and_store_filter(cli_db, tmp_path):
    runner.invoke(app, SCRAPE)
    out = tmp_path / "never.md"
    result = runner.invoke(
        app, ["report", "quality", "--no-save", "--output", str(out), "--store", "other"]
    )
    assert result.exit_code == 0 and "No active products yet" in result.output and not out.exists()


def test_report_quality_on_an_empty_database(cli_db, tmp_path):
    result = runner.invoke(app, ["report", "quality", "--output", str(tmp_path / "e.md")])
    assert result.exit_code == 0 and "No active products yet" in result.output


def test_sample_check_then_score_end_to_end(cli_db, tmp_path):
    runner.invoke(app, SCRAPE)
    path = tmp_path / "sample.csv"
    made = runner.invoke(app, ["sample-check", "--n", "3", "--seed", "7", "--output", str(path)])
    assert made.exit_code == 0, made.output
    assert (
        "3 product(s) written" in made.output
        and "sample-score" in made.output
        and "within about 2 cm" in made.output
    )
    rows = list(csv.DictReader(path.read_text(encoding="utf-8-sig").splitlines()))
    assert len(rows) == 3
    for row, answer in zip(rows, "yyn", strict=True):
        row["dimensions_correct"], row["price_correct"] = answer, "y"
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    out = tmp_path / "score.md"
    scored = runner.invoke(app, ["sample-score", str(path), "--output", str(out)])
    assert scored.exit_code == 0, scored.output
    assert (
        "| Dimensions | 3 | 2/3 = 67% |" in scored.output
        and "| Price | 3 | 3/3 = 100% |" in scored.output
    )
    assert out.exists()


def test_sample_check_is_repeatable_with_a_seed(cli_db, tmp_path):
    runner.invoke(app, SCRAPE)
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    runner.invoke(app, ["sample-check", "--n", "2", "--seed", "5", "--output", str(a)])
    runner.invoke(app, ["sample-check", "--n", "2", "--seed", "5", "--output", str(b)])
    assert a.read_text(encoding="utf-8-sig") == b.read_text(encoding="utf-8-sig")


def test_sample_check_without_products(cli_db, tmp_path):
    result = runner.invoke(app, ["sample-check", "--output", str(tmp_path / "x.csv")])
    assert result.exit_code == 1 and "No active products" in result.output


def test_sample_score_explains_unusable_files(cli_db, tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n")
    result = runner.invoke(app, ["sample-score", str(bad)])
    assert result.exit_code == 2 and "does not look like a sample-check file" in result.output
    assert runner.invoke(app, ["sample-score", str(tmp_path / "missing.csv")]).exit_code == 2


def test_data_dictionary_command(tmp_path):
    out = tmp_path / "dd.md"
    assert runner.invoke(app, ["data-dictionary", "--output", str(out)]).exit_code == 0
    assert "## `products`" in out.read_text(encoding="utf-8")
    assert runner.invoke(app, ["data-dictionary", "--check", "--output", str(out)]).exit_code == 0
    out.write_text("old")
    stale = runner.invoke(app, ["data-dictionary", "--check", "--output", str(out)])
    assert stale.exit_code == 1 and "out of date" in stale.output
    assert runner.invoke(app, ["data-dictionary", "--check"]).exit_code == 0  # the committed file
    assert (PROJECT_ROOT / "docs" / "data_dictionary.md").exists()
