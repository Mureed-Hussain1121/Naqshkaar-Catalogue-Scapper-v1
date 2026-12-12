import pytest
from typer.testing import CliRunner

from catalogue.cli import app
from catalogue.config import get_settings

runner = CliRunner()


@pytest.fixture
def cli_env(db, test_url, monkeypatch):
    """Point the CLI at the (empty, migrated) test database."""
    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_seed_command(cli_env):
    result = runner.invoke(app, ["seed"])
    assert result.exit_code == 0, result.output
    assert "Seed OK" in result.output
    again = runner.invoke(app, ["seed"])
    assert again.exit_code == 0


def test_db_check_command(cli_env):
    runner.invoke(app, ["seed"])
    result = runner.invoke(app, ["db-check"])
    assert result.exit_code == 0, result.output
    assert "pg_trgm extension: installed" in result.output
    assert "Migration revision: 0002" in result.output
    assert "stores=1" in result.output


def test_db_check_reports_connection_problem(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://nobody:nope@127.0.0.1:1/none")
    get_settings.cache_clear()
    try:
        result = runner.invoke(app, ["db-check"])
        assert result.exit_code == 1
        assert "Cannot connect" in result.output
    finally:
        get_settings.cache_clear()
