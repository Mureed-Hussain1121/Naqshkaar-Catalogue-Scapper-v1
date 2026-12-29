"""CLI: real scrape, reclean, set-dimensions and list-needs-review (PostgreSQL test database)."""

from sqlalchemy import text
from typer.testing import CliRunner

from catalogue.cli import app
from catalogue.db.session import session_scope

runner = CliRunner()


FIRST_RUN = ["scrape", "habitt", "--limit", "10", "--category", "Sofas"]


def test_a_real_run_needs_limit_or_all_and_not_both(cli_db):
    assert runner.invoke(app, ["scrape", "habitt"]).exit_code == 2
    both = runner.invoke(app, ["scrape", "habitt", "--limit", "5", "--all"])
    assert both.exit_code == 2 and "not both" in both.output


def test_scrape_before_seed_explains_what_to_do(cli_unseeded):
    result = runner.invoke(app, FIRST_RUN)
    assert result.exit_code == 2 and "seed" in result.output


def test_first_and_second_run(cli_db):
    first = runner.invoke(app, FIRST_RUN)
    assert first.exit_code == 0, first.output
    assert first.output.count("[NEW") == 4 and "Osborne Sofa" in first.output
    assert (
        "Run #1 SUCCESS: 4 product(s) found: 4 new, 0 updated, 0 unchanged, 0 rejected, 0 errors; 2 need review."
        in first.output
    )
    second = runner.invoke(app, FIRST_RUN)
    assert second.exit_code == 0 and second.output.count("[unchanged]") == 4
    assert "Run #2 SUCCESS: 4 product(s) found: 0 new, 0 updated, 4 unchanged" in second.output


def test_a_run_that_finds_nothing_exits_with_code_3(cli_db):
    assert runner.invoke(app, FIRST_RUN).exit_code == 0
    cli_db.empty_collections = True
    result = runner.invoke(app, FIRST_RUN)
    assert (
        result.exit_code == 3
        and "SUSPECT" in result.output
        and "no products found" in result.output
    )


def test_a_blocked_run_exits_with_code_1_and_is_logged(cli_db):
    cli_db.robots = "User-agent: *\nDisallow: /collections/\n"
    result = runner.invoke(app, FIRST_RUN)
    assert result.exit_code == 1 and "FAILED" in result.output and "robots.txt" in result.output
    with session_scope() as s:
        assert s.scalar(text("SELECT status FROM scrape_runs")) == "failed"


def test_review_list_then_fix_a_size_by_hand(cli_db):
    runner.invoke(app, FIRST_RUN)
    listing = runner.invoke(app, ["list-needs-review"])
    assert listing.exit_code == 0
    assert (
        "#1 [habitt] Osborne Sofa" in listing.output and "#2 [habitt] Rubic Sofa" in listing.output
    )
    assert (
        "multiple_dimension_sets" in listing.output
        and "https://habitt.com/products/rubic-sofa" in listing.output
    )

    fixed = runner.invoke(app, ["set-dimensions", "1", "-w", "125", "-d", "78", "-H", "92"])
    assert fixed.exit_code == 0 and "125.0 x 78.0 x 92.0 cm, source=manual" in fixed.output
    runner.invoke(app, ["set-dimensions", "2", "--width", "200", "--depth", "90", "--height", "85"])
    assert "Nothing needs review." in runner.invoke(app, ["list-needs-review"]).output

    runner.invoke(app, FIRST_RUN)  # scraping again must not undo the hand-set sizes
    with session_scope() as s:
        assert s.scalar(text("SELECT width_cm FROM products WHERE id=1")) == 125
        assert s.scalar(text("SELECT count(*) FROM products WHERE needs_review")) == 0


def test_list_needs_review_filters_by_store_and_limit(cli_db):
    runner.invoke(app, FIRST_RUN)
    assert "1 shown" in runner.invoke(app, ["list-needs-review", "--limit", "1"]).output
    assert (
        "Nothing needs review."
        in runner.invoke(app, ["list-needs-review", "--store", "other"]).output
    )


def test_set_dimensions_errors(cli_db):
    runner.invoke(app, FIRST_RUN)
    assert (
        "No product with id 99"
        in runner.invoke(app, ["set-dimensions", "99", "-w", "1", "-d", "1", "-H", "1"]).output
    )
    bad = runner.invoke(app, ["set-dimensions", "1", "-w", "2000", "-d", "90", "-H", "80"])
    assert bad.exit_code == 2 and "between" in bad.output
    with session_scope() as s:  # nothing was written
        assert s.scalar(text("SELECT dimension_source FROM products WHERE id=1")) == "scraped_spec"


def test_set_dimensions_mentions_a_flagged_3d_refresh(cli_db):
    runner.invoke(app, FIRST_RUN)
    with session_scope() as s:
        s.execute(text("UPDATE products SET model_status='generated' WHERE id=1"))
    assert (
        "flagged for a refresh"
        in runner.invoke(app, ["set-dimensions", "1", "-w", "125", "-d", "78", "-H", "92"]).output
    )


def test_reclean_command(cli_db):
    runner.invoke(app, FIRST_RUN)
    result = runner.invoke(app, ["reclean", "habitt"])
    assert (
        result.exit_code == 0
        and "Re-cleaned 4 record(s): 0 updated, 4 unchanged, 0 rejected, 0 errors; 2 need review."
        in result.output
    )
    unknown = runner.invoke(app, ["reclean", "nope"])
    assert unknown.exit_code == 2 and "not in the database" in unknown.output


def test_a_real_run_never_reuses_cached_pages_unless_asked_but_a_dry_run_does(cli_db, monkeypatch):
    from catalogue import cli
    from habitt_site import make_fetcher

    asked = []

    def build(delay=None, cache=None, **options):
        asked.append(cache)
        return make_fetcher(cli_db, **options)

    monkeypatch.setattr(cli, "build_fetcher", build)
    base = ["scrape", "habitt", "--limit", "1", "--category", "Sofas"]
    for extra in (["--dry-run"], [], ["--cache"], ["--dry-run", "--no-cache"]):
        result = runner.invoke(app, base + extra)
        assert result.exit_code == 0, result.output
    assert asked == [True, False, True, False]
