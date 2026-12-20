"""Application settings, read from environment variables and the local .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# src/catalogue/config.py -> project root is two levels above the package folder.
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Database
    database_url: str = "postgresql+psycopg://catalogue:change-me@127.0.0.1:5433/catalogue"
    test_database_url: str | None = None

    # Scraper behaviour
    user_agent: str = "Naqshkaar-Catalogue-Bot/1.0 (student project; obeys robots.txt)"
    default_delay_seconds: float = 3.0
    max_images_per_product: int = 20  # every picture is judged for the 3D model
    http_cache_enabled: bool = False
    http_cache_dir: Path = PROJECT_ROOT / ".cache" / "http"

    # How Shopify stores are read: auto (the store's API when its config has one) | api | pages
    scrape_source: str = "auto"
    # One run per store at a time, and the pause between runs (core/gate.py). Shared by every copy of this project.
    gate_dir: Path = Path.home() / ".naqshkaar-catalogue"

    # Location of the yaml configuration (stores, categories, defaults)
    config_dir: Path = PROJECT_ROOT / "config"


@lru_cache
def get_settings() -> Settings:
    return Settings()
