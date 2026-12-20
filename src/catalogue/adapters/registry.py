"""Maps a store slug to its adapter class."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from catalogue.adapters.base import BaseAdapter, StoreConfig, StoreNotAllowed
from catalogue.adapters.habitt import HabittAdapter
from catalogue.adapters.interwood import InterwoodAdapter

ADAPTERS: dict[str, type] = {
    "habitt": HabittAdapter,
    "interwood": InterwoodAdapter,
}


def available_stores() -> list[str]:
    return sorted(ADAPTERS)


def store_of_url(url: str, config_dir: Path) -> StoreConfig:
    """The store a page belongs to, when a person read its terms and they allow reading it."""
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    for path in sorted((config_dir / "stores").glob("*.yaml")):
        config = StoreConfig.load(config_dir, path.stem)
        if host and (urlsplit(config.base_url).hostname or "").removeprefix("www.") == host:
            config.require_permission()
            return config
    raise StoreNotAllowed(f"{host or url}: no store in config/stores has this address")


def get_adapter(slug: str, config_dir: Path, *, category: str | None = None) -> BaseAdapter:
    """Build the adapter for `slug`; `category` keeps only collections of that category."""
    if slug not in ADAPTERS and not (config_dir / "stores" / f"{slug}.yaml").exists():
        raise KeyError(f"Unknown store '{slug}'. Available: {', '.join(available_stores())}")
    config = StoreConfig.load(config_dir, slug)
    config.require_permission()  # before anything else: no request to a store that forbids it
    if slug not in ADAPTERS:
        raise KeyError(f"No adapter for '{slug}' yet. Available: {', '.join(available_stores())}")
    if category:
        config = config.only_category(category)
    return ADAPTERS[slug](config)
