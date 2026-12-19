"""Maps a store slug to its adapter class."""

from __future__ import annotations

from pathlib import Path

from catalogue.adapters.base import BaseAdapter, StoreConfig
from catalogue.adapters.habitt import HabittAdapter

ADAPTERS: dict[str, type] = {
    "habitt": HabittAdapter,
}


def available_stores() -> list[str]:
    return sorted(ADAPTERS)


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
