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


class StoreNotAllowed(Exception):
    """We may not collect from this store: its terms of service forbid it, or nobody read them."""


@dataclass(frozen=True)
class StoreTerms:
    """What a person found in the store's terms of service (config/stores/<slug>.yaml)."""

    automated_collection: str  # allowed | not_mentioned | forbidden
    checked: str  # the date they were read
    note: str = ""


@dataclass(frozen=True)
class StorefrontApi:
    """How to ask a Shopify store's Storefront API (`api` in config/stores/<slug>.yaml)."""

    version: str  # e.g. 2026-10; each is supported for a year
    delay_seconds: float = 10.0
    page_size: int = 100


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
    terms: StoreTerms | None = None
    api: StorefrontApi | None = None
    collections: tuple[CollectionSpec, ...] = field(default_factory=tuple)

    def only_category(self, name: str) -> StoreConfig:
        """A copy that keeps only the collections whose category matches `name` (any case)."""
        wanted = name.strip().casefold()
        kept = tuple(c for c in self.collections if c.category.strip().casefold() == wanted)
        return replace(self, collections=kept)

    def require_permission(self) -> None:
        """Refuse to start unless a person read the store's terms and they do not forbid it."""
        if self.terms is None:
            raise StoreNotAllowed(
                f"{self.name}: read its terms of service first and record them under `terms` in "
                f"config/stores/{self.slug}.yaml"
            )
        if self.terms.automated_collection == "forbidden":
            raise StoreNotAllowed(
                f"{self.name}: its terms of service forbid automated collection "
                f"(read {self.terms.checked}). {self.terms.note}".strip()
            )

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
        terms = None
        if data.get("terms"):
            t = data["terms"]
            verdict = str(t.get("automated_collection") or "")
            if verdict not in ("allowed", "not_mentioned", "forbidden") or not t.get("checked"):
                raise StoreConfigError(
                    f"{path.name}: terms need 'checked' (a date) and 'automated_collection' "
                    "(allowed, not_mentioned or forbidden)"
                )
            terms = StoreTerms(
                verdict, str(t["checked"]), " ".join(str(t.get("note") or "").split())
            )
        api = None
        if data.get("api"):
            api = StorefrontApi(**{k: v for k, v in data["api"].items()})
            if api.delay_seconds < 3 or not 1 <= api.page_size <= 250:
                raise StoreConfigError(
                    f"{path.name}: api needs delay_seconds >= 3, page_size 1 to 250"
                )
        return cls(
            slug=data["slug"],
            name=data["name"],
            base_url=str(data["base_url"]).rstrip("/"),
            delay_seconds=float(data.get("delay_seconds", 2.0)),
            default_brand=data.get("default_brand"),
            title_suffix=data.get("title_suffix"),
            max_pages=int(data.get("max_pages", 30)),
            terms=terms,
            api=api,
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

    def extract_all(self, url: str, fetcher: Fetcher) -> list[RawProduct]:
        """The same page as one record per colour and size (one record when there are none)."""
        ...
