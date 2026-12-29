"""Shared fixtures.

Database tests run against a SEPARATE database named `<your db>_test` (created automatically),
so they never touch your real catalogue data. If PostgreSQL is not reachable, the database
tests are skipped with a clear message instead of failing.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from catalogue.config import PROJECT_ROOT, get_settings
from catalogue.db.models import Base


def _test_url() -> str:
    settings = get_settings()
    if settings.test_database_url:
        return settings.test_database_url
    url = make_url(settings.database_url)
    return url.set(database=f"{url.database}_test").render_as_string(hide_password=False)


def _ensure_database(url_str: str) -> None:
    url = make_url(url_str)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database}
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    finally:
        admin.dispose()


def _alembic_config(url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.attributes["database_url"] = url
    return cfg


@pytest.fixture(autouse=True)
def _away_from_real_runs(tmp_path, monkeypatch):
    """Tests take no real store's gate. The CLI tests below speak to a store made of pages."""
    monkeypatch.setenv("GATE_DIR", str(tmp_path / "gate"))
    monkeypatch.setenv("SCRAPE_SOURCE", "pages")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def test_url() -> str:
    return _test_url()


@pytest.fixture(scope="session")
def engine(test_url):
    """Engine on a freshly migrated test database (schema rebuilt once per test session)."""
    try:
        _ensure_database(test_url)
        eng = create_engine(test_url)
        with eng.connect() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
            conn.commit()
    except OperationalError as exc:
        pytest.skip(
            "PostgreSQL is not reachable, skipping database tests. "
            f"Start it with `docker compose up -d`. ({str(exc).splitlines()[0]})"
        )
    command.upgrade(_alembic_config(test_url), "head")
    yield eng
    eng.dispose()


@pytest.fixture(autouse=False)
def db(engine):
    """Empty tables before each test that uses the database."""
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    return engine


@pytest.fixture(scope="session")
def config_dir() -> Path:
    return get_settings().config_dir


@pytest.fixture
def forbidden_config(tmp_path, config_dir) -> Path:
    """The real configuration, but with a store whose terms forbid collecting (Interwood's did)."""
    copy = tmp_path / "config"
    shutil.copytree(config_dir, copy)
    path = copy / "stores" / "interwood.yaml"
    text_ = path.read_text(encoding="utf-8")
    assert "automated_collection: allowed" in text_
    path.write_text(
        text_.replace("automated_collection: allowed", "automated_collection: forbidden"),
        encoding="utf-8",
    )
    return copy


@pytest.fixture
def cli_unseeded(db, test_url, monkeypatch):
    """CLI pointed at the empty, migrated test database; habitt.com is the fake site."""
    from catalogue import cli
    from habitt_site import FakeHabitt, make_fetcher

    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()
    site = FakeHabitt()
    monkeypatch.setattr(
        cli,
        "build_fetcher",
        lambda delay=None, cache=None, **options: make_fetcher(site, **options),
    )
    yield site
    get_settings.cache_clear()


@pytest.fixture
def cli_db(cli_unseeded):
    from typer.testing import CliRunner

    from catalogue.cli import app

    assert CliRunner().invoke(app, ["seed"]).exit_code == 0
    return cli_unseeded
