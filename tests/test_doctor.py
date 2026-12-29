"""`doctor`: is everything ready for a run? Without --ask nothing is asked of a store."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from typer.testing import CliRunner

from catalogue import cli
from catalogue.adapters.base import StoreConfig
from catalogue.config import PROJECT_ROOT, get_settings
from catalogue.core import doctor
from catalogue.core.gate import HostGate
from storefront_site import FakeStorefront, make_fetcher
from test_storefront import shop  # noqa: F401 - a fixture

NOW = datetime(2026, 12, 29, 9, tzinfo=UTC)


def config(config_dir, slug="habitt"):
    return StoreConfig.load(config_dir, slug)


@pytest.mark.parametrize(
    ("today", "answered", "state", "words"),
    [
        (date(2027, 8, 1), None, "ok", "until 2027-10-01"),
        (date(2027, 8, 1), "2026-10", "ok", "answers with 2026-10"),
        (date(2027, 8, 2), None, "warn", "ends in 60 days"),
        (date(2027, 10, 1), None, "fail", "ended on 2027-10-01"),
        (date(2027, 1, 1), "2027-01", "fail", "answers with 2027-01"),
    ],
)
def test_the_api_version(config_dir, today, answered, state, words):
    found = doctor.api_version(config(config_dir), answered, today)
    assert found.state == state and words in found.text and (state == "ok" or found.todo)


def look(engine, config_dir, tmp_path, **kw):
    kw.setdefault("now", NOW)
    found = doctor.examine(
        engine=engine,
        stores=[config(config_dir)],
        gate_dir=tmp_path,
        folder=tmp_path,
        head=kw.pop("head", "0008"),
        **kw,
    )
    return {f.code: f for f in found}


def test_a_store_that_was_never_read_then_read_then_forgotten(shop, tmp_path):
    assert look(shop.db, shop.config_dir, tmp_path)["last_run"].text == "It was never read."
    shop()
    now = datetime.now(UTC)
    assert look(shop.db, shop.config_dir, tmp_path, now=now)["last_run"].state == "ok"
    old = look(shop.db, shop.config_dir, tmp_path, now=now + timedelta(days=11))["last_run"]
    assert old.state == "warn" and "11 days ago" in old.text and "scrape habitt --all" in old.todo
    with shop.db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO scrape_runs (store_id, status, notes) VALUES (1, 'failed', 'the store said no')"
            )
        )
    assert "the store said no" in look(shop.db, shop.config_dir, tmp_path, now=now)["last_run"].text


def test_the_lock_and_the_pause_a_store_asked_for(db, config_dir, tmp_path):
    gate = HostGate(tmp_path, "habitt.com")
    assert gate.acquire()
    assert look(db, config_dir, tmp_path)["lock"].text == "A run is asking this store now."
    gate.remember(not_before=NOW.timestamp() + 3600, api_version=202610)
    gate.release()
    found = look(db, config_dir, tmp_path)
    assert (
        "left alone until" in found["lock"].text
        and "answers with 2026-10" in found["api_version"].text
    )


def test_a_database_that_is_off_or_behind(config_dir, tmp_path, db):
    off = create_engine(
        "postgresql+psycopg://x:y@127.0.0.1:1/none", connect_args={"connect_timeout": 2}
    )
    found = look(off, config_dir, tmp_path)
    assert (
        found["database"].state == "fail"
        and "y@" not in found["database"].text
        and "last_run" not in found
    )
    assert look(db, config_dir, tmp_path, head="0099")["migrations"].todo == "alembic upgrade head"


def test_asking_the_store_reads_its_rules_and_the_version_it_answers_with(db, config_dir, tmp_path):
    import httpx

    site = FakeStorefront({})
    site.script = [
        httpx.Response(
            200,
            json={"data": {"shop": {"name": "Habitt"}}},
            headers={"X-Shopify-API-Version": "2027-01"},
        )
    ]

    class Shop(FakeStorefront):
        def __call__(self, request):
            if request.method == "POST":
                return site.script.pop(0)
            return super().__call__(request)

    fake = Shop({})
    with make_fetcher(fake, gate_dir=tmp_path) as fetcher:
        found = look(db, config_dir, tmp_path, fetcher=fetcher)
    assert (
        found["robots"].state == "ok"
        and found["api_version"].state == "fail"
        and "2027-01" in found["api_version"].text
    )
    fake.robots = "User-agent: *\nDisallow: /\n"
    with make_fetcher(fake, gate_dir=tmp_path) as fetcher:
        assert look(db, config_dir, tmp_path, fetcher=fetcher)["robots"].state == "fail"


def test_the_command_asks_no_store_and_says_it_twice_plain_and_as_json(shop, test_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()

    def nobody(*a, **k):
        fetcher = make_fetcher(FakeStorefront({}))
        fetcher._request = lambda *a, **k: pytest.fail("a store was asked")
        return fetcher

    monkeypatch.setattr(cli, "build_fetcher", nobody)
    plain = CliRunner().invoke(cli.app, ["doctor", "--store", "habitt"])
    assert plain.exit_code == 0, plain.output
    assert (
        "The tables are up to date" in plain.output and "habitt: It was never read." in plain.output
    )
    machine = json.loads(CliRunner().invoke(cli.app, ["doctor", "--json"]).stdout)
    assert machine["ready"] and {f["store"] for f in machine["findings"]} == {
        None,
        "habitt",
        "interwood",
    }
    assert (PROJECT_ROOT / "alembic.ini").exists()
