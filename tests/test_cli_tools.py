"""CLI commands that need no database: clean-check and robots-check."""

import json
from pathlib import Path

import httpx
from typer.testing import CliRunner

from catalogue import cli
from catalogue.cli import app
from catalogue.core.fetcher import Fetcher

runner = CliRunner()
SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "raw_product_sample.json"


def test_clean_check_on_the_sample_file():
    result = runner.invoke(app, ["clean-check", str(SAMPLE)])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["price"] == "45999.00" and data["title"] == "Example 3 Seater Sofa - Grey"
    assert data["category_slug"] == "sofas"
    assert [data["width_cm"], data["depth_cm"], data["height_cm"]] == ["200.0", "90.0", "80.0"]
    assert data["image_urls"] == [
        "https://cdn.example.test/sofa-1.jpg",
        "https://habitt.com/images/sofa-2.jpg",
    ]
    assert data["attributes"]["original_price"] == "59999.00"
    assert data["needs_review"] is True  # two prices were present in one field


def test_clean_check_reports_rejection(tmp_path):
    bad = json.loads(SAMPLE.read_text())
    bad.pop("price_raw")
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad))
    result = runner.invoke(app, ["clean-check", str(path)])
    assert (
        result.exit_code == 1 and "REJECTED" in result.output and "missing_price" in result.output
    )


def test_clean_check_reports_unreadable_input(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{ not json")
    assert runner.invoke(app, ["clean-check", str(path)]).exit_code == 2
    path.write_text(json.dumps({"source_url": "https://x.test", "unknown_field": 1}))
    assert runner.invoke(app, ["clean-check", str(path)]).exit_code == 2


def fake_fetcher(handler):
    def build(delay=None):
        return Fetcher(
            user_agent="Test-Bot/1.0", delay_seconds=0, transport=httpx.MockTransport(handler)
        )

    return build


def test_robots_check_command(monkeypatch):
    body = "User-agent: *\\nCrawl-delay: 4\\nSitemap: https://shop.test/sitemap.xml\\n".replace(
        "\\n", "\n"
    )
    monkeypatch.setattr(
        cli, "build_fetcher", fake_fetcher(lambda r: httpx.Response(200, text=body))
    )
    result = runner.invoke(app, ["robots-check", "https://shop.test/"])
    assert result.exit_code == 0, result.output
    assert "Allowed to fetch https://shop.test/: yes" in result.output
    assert "Crawl-delay: 4.0" in result.output and "https://shop.test/sitemap.xml" in result.output


def test_robots_check_reports_failure(monkeypatch):
    monkeypatch.setattr(cli, "build_fetcher", fake_fetcher(lambda r: httpx.Response(500)))
    result = runner.invoke(app, ["robots-check", "https://shop.test/"])
    assert result.exit_code == 1 and "Could not check robots.txt" in result.output
