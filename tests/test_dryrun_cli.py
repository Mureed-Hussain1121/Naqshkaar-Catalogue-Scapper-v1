import json

import httpx
import pytest
from typer.testing import CliRunner

from catalogue import cli
from catalogue.adapters.registry import get_adapter
from catalogue.cleaning import CleaningContext
from catalogue.cli import app
from catalogue.config import get_settings
from catalogue.core.dryrun import dry_run, summarize
from habitt_site import FakeHabitt, make_fetcher

runner = CliRunner()


@pytest.fixture
def setup(config_dir):
    adapter = get_adapter("habitt", config_dir, category="Sofas")
    return adapter, CleaningContext.from_config(config_dir, "habitt")


def test_dry_run_processes_every_product_and_classifies_it(setup):
    adapter, ctx = setup
    with make_fetcher(FakeHabitt()) as fetcher:
        items = list(dry_run(adapter, fetcher, ctx, limit=10))
    assert [i.status for i in items] == ["review", "review", "ok", "ok"]
    summary = summarize(items)
    assert (summary["total"], summary["ok"], summary["needs_review"]) == (4, 2, 2)
    assert summary["reasons"] == {
        "multiple_dimension_sets": 1,
        "dimension_from_category_default": 1,
    }


def test_dry_run_respects_the_limit(setup):
    adapter, ctx = setup
    with make_fetcher(FakeHabitt()) as fetcher:
        assert len(list(dry_run(adapter, fetcher, ctx, limit=2))) == 2


def test_dry_run_reports_a_broken_product_page_and_continues(setup):
    adapter, ctx = setup
    with make_fetcher(FakeHabitt(broken={"/products/rubic-sofa"})) as fetcher:
        items = list(dry_run(adapter, fetcher, ctx, limit=10))
    assert [i.status for i in items] == ["review", "error", "ok", "ok"]
    assert "404" in items[1].error


def test_dry_run_reports_rejected_records_with_reasons(setup, config_dir):
    adapter, ctx = setup

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        if request.url.path.startswith("/collections/"):
            page = (
                '<a href="/products/empty-page">x</a>'
                if "page" not in request.url.query.decode()
                else ""
            )
            return httpx.Response(200, text=f"<html><body>{page}</body></html>")
        return httpx.Response(
            200,
            text="<html><body><main id='site-main'><h1>Nothing useful</h1></main></body></html>",
        )

    with make_fetcher(handler) as fetcher:
        items = list(dry_run(adapter, fetcher, ctx, limit=5))
    assert (
        items[0].status == "rejected"
        and "missing_price" in items[0].rejected
        and "missing_image" in items[0].rejected
    )
    assert summarize(items)["reasons"]["REJECTED:missing_price"] == 1


def test_dry_run_reports_robots_block_as_a_discovery_error(setup):
    adapter, ctx = setup
    with make_fetcher(FakeHabitt(robots="User-agent: *\nDisallow: /collections/\n")) as fetcher:
        items = list(dry_run(adapter, fetcher, ctx))
    assert len(items) == 1 and items[0].status == "error" and "robots.txt" in items[0].error


# ---------- CLI ----------


@pytest.fixture
def fake_site(monkeypatch):
    site = FakeHabitt()
    monkeypatch.setattr(
        cli,
        "build_fetcher",
        lambda delay=None, cache=None, **options: make_fetcher(site, **options),
    )
    return site


def test_scrape_dry_run_prints_one_line_per_product_and_a_summary(fake_site):
    result = runner.invoke(app, ["scrape", "habitt", "--dry-run", "--limit", "4"])
    assert result.exit_code == 0, result.output
    assert (
        "Osborne Sofa" in result.output
        and "121.9x76.2x91.4 cm (scraped_spec/high)" in result.output
    )
    assert "REVIEW" in result.output and "OK" in result.output and "sofa" in result.output
    assert "Done: 4 product(s): 2 ok, 2 need review, 0 rejected, 0 errors." in result.output


def test_scrape_json_output_is_valid_json(fake_site):
    result = runner.invoke(app, ["scrape", "habitt", "--dry-run", "--limit", "2", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert [p["source_product_id"] for p in data] == ["osborne-sofa-hld-24-1", "rubic-sofa"]
    assert data[0]["price"] == "52260.00"


def test_scrape_category_filter(fake_site):
    result = runner.invoke(app, ["scrape", "habitt", "--dry-run", "--category", "Nonexistent"])
    assert result.exit_code == 2 and "No collections" in result.output


def test_a_real_run_needs_an_explicit_limit_or_all(fake_site):
    result = runner.invoke(app, ["scrape", "habitt"])
    assert result.exit_code == 2 and "--limit" in result.output and "--all" in result.output


def test_scrape_unknown_store(fake_site):
    result = runner.invoke(app, ["scrape", "nope", "--dry-run"])
    assert result.exit_code == 2 and "Unknown store" in result.output


def test_save_fixture_writes_the_page_as_downloaded(fake_site, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    result = runner.invoke(
        app, ["save-fixture", "https://habitt.com/products/cloud-sofa", "real_cloud sofa!"]
    )
    assert result.exit_code == 0, result.output
    saved = tmp_path / "tests" / "fixtures" / "habitt" / "real_cloudsofa.html"
    assert saved.exists() and b"Cloud Sofa" in saved.read_bytes()


def test_save_fixture_reports_download_problems(fake_site, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    result = runner.invoke(app, ["save-fixture", "https://habitt.com/products/missing", "x"])
    assert result.exit_code == 1 and "Could not download" in result.output


def test_save_fixture_asks_nothing_of_a_store_whose_terms_forbid_it(
    fake_site, monkeypatch, tmp_path, forbidden_config
):
    monkeypatch.setenv("CONFIG_DIR", str(forbidden_config))
    get_settings.cache_clear()
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(cli, "build_fetcher", lambda *a, **k: pytest.fail("a request was made"))
    for page, why in (
        ("https://interwood.pk/products/x", "forbid"),
        ("https://www.interwood.pk/products/x", "forbid"),
        ("https://elsewhere.com/products/x", "no store"),
    ):
        result = runner.invoke(app, ["save-fixture", page, "x"])
        assert result.exit_code == 2 and why in result.output


def test_a_dry_run_keeps_to_the_request_limit_too(fake_site, monkeypatch):
    seen = {}
    build = cli.build_fetcher

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return build(*args, **kwargs)

    monkeypatch.setattr(cli, "build_fetcher", spy)
    runner.invoke(app, ["scrape", "habitt", "--dry-run", "--no-cache", "--max-requests", "5"])
    assert seen["max_requests"] == 5


def test_dry_run_with_no_network_reports_one_clear_error_quickly(setup):
    adapter, ctx = setup
    calls = []

    def handler(request):
        calls.append(request.url.path)
        raise httpx.ConnectError("no network", request=request)

    with make_fetcher(handler, max_retries=1) as fetcher:
        items = list(dry_run(adapter, fetcher, ctx))
    assert len(items) == 1 and items[0].status == "error" and "robots.txt" in items[0].error
    assert len(calls) == 2
