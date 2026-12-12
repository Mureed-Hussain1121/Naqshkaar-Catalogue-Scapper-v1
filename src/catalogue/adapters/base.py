"""Adapter contract and per-store configuration (SKILL.md section 6).

An adapter only FINDS and EXTRACTS. It never cleans, converts units or touches the database.
It returns RawProduct values exactly as seen on the page.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

import yaml

from catalogue.core.fetcher import Fetcher
from catalogue.schema import RawProduct


class StoreConfigError(ValueError):
    """config/stores/<slug>.yaml is missing or invalid."""


@dataclass(frozen=True)
class CollectionSpec:
    url: str
    category: str  # name (or "Parent > Child" path) of OUR category for products found here
    enabled: bool = True


@dataclass(frozen=True)
class StoreConfig:
    slug: str
    name: str
    base_url: str
    delay_seconds: float = 2.0
    default_brand: str | None = None
    title_suffix: str | None = None
    max_pages: int = 30
    collections: tuple[CollectionSpec, ...] = field(default_factory=tuple)

    def only_category(self, name: str) -> StoreConfig:
        """A copy that keeps only the collections whose category matches `name` (any case)."""
        wanted = name.strip().casefold()
        kept = tuple(c for c in self.collections if c.category.strip().casefold() == wanted)
        return replace(self, collections=kept)

    @classmethod
    def load(cls, config_dir: Path, slug: str) -> StoreConfig:
        path = config_dir / "stores" / f"{slug}.yaml"
        if not path.exists():
            raise StoreConfigError(f"No store configuration: {path}")
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for key in ("slug", "name", "base_url"):
            if not data.get(key):
                raise StoreConfigError(f"{path.name}: missing '{key}'")
        collections = []
        for item in data.get("collections") or []:
            if not item.get("url") or not item.get("category"):
                raise StoreConfigError(f"{path.name}: each collection needs 'url' and 'category'")
            collections.append(
                CollectionSpec(
                    str(item["url"]), str(item["category"]), bool(item.get("enabled", True))
                )
            )
        return cls(
            slug=data["slug"],
            name=data["name"],
            base_url=str(data["base_url"]).rstrip("/"),
            delay_seconds=float(data.get("delay_seconds", 2.0)),
            default_brand=data.get("default_brand"),
            title_suffix=data.get("title_suffix"),
            max_pages=int(data.get("max_pages", 30)),
            collections=tuple(collections),
        )


class BaseAdapter(Protocol):
    store_slug: str
    config: StoreConfig
    discovery_warnings: list[str]
    """Category pages that could not be read during the last discovery.

    Discovery is allowed to skip a broken category page and carry on, but the run is then NOT a
    complete picture of the store: the runner must not mark the products it did not see as gone.
    Adapters append one human-readable line per skipped page and clear the list when discovery
    starts.
    """

    def discover_product_urls(self, fetcher: Fetcher, *, limit: int | None = None) -> Iterator[str]:
        """Yield product page URLs (stops after `limit` URLs when given)."""
        ...

    def extract(self, url: str, fetcher: Fetcher) -> RawProduct:
        """Fetch one product page and return what it says, uncleaned."""
        ...
