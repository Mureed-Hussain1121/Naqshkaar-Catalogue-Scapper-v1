"""Is everything ready for a run? Plain words, one line per question. Nothing is asked of a store unless `ask` is given: then
its robots.txt is read and one small question goes to its API, with the pauses every run keeps."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from catalogue.adapters.base import StoreConfig, StoreNotAllowed
from catalogue.core.fetcher import Fetcher, FetchError
from catalogue.core.gate import HostGate

OLD_RUN_DAYS = 10  # prices are read once a week
WARN_BEFORE_DAYS = 60
LEAST_DISK_GB = 2.0


@dataclass
class Finding:
    code: str
    state: str  # ok | warn | fail
    text: str
    store: str | None = None
    todo: str = ""

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


def ends(version: str) -> date | None:
    """Shopify keeps a version of its API for at least twelve months: 2026-10 is served until 2027-10-01."""
    found = re.fullmatch(r"(20\d\d)-(\d\d)", version)
    if not found or not 1 <= int(found.group(2)) <= 12:
        return None
    return date(int(found.group(1)) + 1, int(found.group(2)), 1)


def api_version(config: StoreConfig, answered: str | None, today: date) -> Finding:
    if config.api is None:
        return Finding("api_version", "ok", "It is read page by page: no API version.", config.slug)
    ours, last = config.api.version, ends(config.api.version)
    if last is None:
        return Finding("api_version", "fail", f"'{ours}' is no version of the API.", config.slug,
                       f"Write one like 2026-10 in config/stores/{config.slug}.yaml")  # fmt: skip
    change = f"Change `version` in config/stores/{config.slug}.yaml to a newer one and try a run with --limit 5"
    if answered and answered != ours:
        return Finding("api_version", "fail", f"We ask for {ours}, but the store answers with {answered}: ours is over.", config.slug, change)  # fmt: skip
    left = (last - today).days
    if left <= 0:
        return Finding(
            "api_version", "fail", f"Version {ours} ended on {last}.", config.slug, change
        )
    if left <= WARN_BEFORE_DAYS:
        return Finding("api_version", "warn", f"Version {ours} ends in {left} days ({last}).", config.slug, change)  # fmt: skip
    said = f"The store answers with {answered}. " if answered else ""
    return Finding(
        "api_version", "ok", f"{said}Version {ours} is served until {last}.", config.slug
    )


def _database(engine: Engine, wanted: str) -> list[Finding]:
    try:
        with engine.connect() as conn:
            version = conn.execute(text("SHOW server_version")).scalar_one()
            there = conn.execute(text("SELECT to_regclass('public.alembic_version') IS NOT NULL")).scalar_one()  # fmt: skip
            now = (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                if there
                else None
            )
    except SQLAlchemyError as exc:
        why = str(exc).splitlines()[0][:200]
        return [Finding("database", "fail", f"The database does not answer: {why}", None,
                        "Start Docker Desktop, then: docker compose up -d")]  # fmt: skip
    found = [Finding("database", "ok", f"PostgreSQL {version} answers.")]
    if now == wanted:
        found.append(Finding("migrations", "ok", f"The tables are up to date ({now})."))
    else:
        found.append(Finding("migrations", "fail", f"The tables are at {now or 'nothing'}, the program needs {wanted}.", None, "alembic upgrade head"))  # fmt: skip
    return found


def _last_run(engine: Engine, config: StoreConfig, now: datetime) -> Finding:
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT r.started_at, r.status, r.notes FROM scrape_runs r JOIN stores s ON s.id = r.store_id "
                     "WHERE s.slug = :s AND r.status <> 'running' ORDER BY r.id DESC LIMIT 1"), {"s": config.slug},
            ).first()  # fmt: skip
            good = conn.execute(
                text("SELECT max(r.started_at) FROM scrape_runs r JOIN stores s ON s.id = r.store_id "
                     "WHERE s.slug = :s AND r.status = 'success'"), {"s": config.slug},
            ).scalar()  # fmt: skip
    except SQLAlchemyError:
        return Finding("last_run", "warn", "The list of runs could not be read.", config.slug)
    run = f"python -m catalogue.cli scrape {config.slug} --all"
    if row is None:
        return Finding("last_run", "warn", "It was never read.", config.slug, run)
    if good is None or (now - good).days > OLD_RUN_DAYS:
        when = f"{(now - good).days} days ago" if good else "never"
        return Finding("last_run", "warn", f"The last good run was {when}: prices may be old.", config.slug, run)  # fmt: skip
    if row.status in ("failed", "suspect"):
        return Finding("last_run", "warn", f"The latest run ended as '{row.status}': {(row.notes or '')[:200]}", config.slug, run)  # fmt: skip
    return Finding("last_run", "ok", f"The last good run was on {good:%Y-%m-%d}.", config.slug)


def _terms(config: StoreConfig) -> Finding:
    try:
        config.require_permission()  # what every run asks first
    except StoreNotAllowed as exc:
        return Finding(
            "terms",
            "fail",
            str(exc)[:300],
            config.slug,
            "Read the store's terms and write them down",
        )
    assert config.terms is not None
    what = (
        "allows it" if config.terms.automated_collection == "allowed" else "says nothing against it"
    )
    return Finding(
        "terms",
        "ok",
        f"The store {what} (read by a person on {config.terms.checked}).",
        config.slug,
    )


def _gate(config: StoreConfig, folder: Path, now: datetime) -> tuple[Finding, dict[str, float]]:
    host = config.base_url.split("//", 1)[-1].strip("/")
    gate = HostGate(folder, host)
    if not gate.acquire():
        return Finding("lock", "warn", "A run is asking this store now.", config.slug, "Wait until it has finished"), {}  # fmt: skip
    state = dict(gate.state)
    gate.release()
    until = state.get("not_before", 0.0)
    if until > now.timestamp():
        when = datetime.fromtimestamp(until).strftime("%Y-%m-%d %H:%M")
        return Finding("lock", "warn", f"The store wants to be left alone until {when}.", config.slug, "Wait until then"), state  # fmt: skip
    return Finding("lock", "ok", "No run is going on and the store asked for no pause.", config.slug), state  # fmt: skip


def _robots(config: StoreConfig, fetcher: Fetcher) -> tuple[Finding, str | None]:
    """The store itself is asked: robots.txt, and its name through the API."""
    first = next((c.url for c in config.collections if c.enabled), config.base_url)
    path = f"{config.base_url}/api/{config.api.version}/graphql.json" if config.api else first
    try:
        info = fetcher.robots_info(path)
        if not info["allowed"]:
            return Finding("robots", "fail", "Its robots.txt does not allow what we read.", config.slug, "Do not run it; ask the store"), None  # fmt: skip
        answered = None
        if config.api:
            fetcher.post_json(path, {"query": "{ shop { name } }"})
            gate = fetcher._gates.get(config.base_url.split("//", 1)[-1].strip("/"))
            number = int((gate.state if gate else {}).get("api_version", 0))
            answered = f"{number // 100}-{number % 100:02d}" if number else None
    except FetchError as exc:
        return Finding("robots", "fail", f"The store could not be asked: {exc}", config.slug), None
    pause = f", with {info['crawl_delay']:g} s between requests" if info["crawl_delay"] else ""
    return Finding("robots", "ok", f"Its robots.txt allows what we read{pause}.", config.slug), answered  # fmt: skip


def examine(
    *,
    engine: Engine,
    stores: list[StoreConfig],
    gate_dir: Path,
    folder: Path,
    head: str,
    fetcher: Fetcher | None = None,
    now: datetime | None = None,
) -> list[Finding]:
    now = now or datetime.now(UTC)
    out = _database(engine, head)
    free = shutil.disk_usage(folder).free / 1024**3
    out.append(Finding("disk", "ok" if free >= LEAST_DISK_GB else "warn", f"{free:.0f} GB are free on the disk.", None, "" if free >= LEAST_DISK_GB else "Free some space"))  # fmt: skip
    works = out[0].state == "ok"
    for config in stores:
        out.append(_terms(config))
        lock, state = _gate(config, gate_dir, now)
        out.append(lock)
        seen, asked = int(state.get("api_version", 0)), int(state.get("api_asked", 0))
        # an answer from before the version was changed says nothing about the new one. (Before December 2026 it was not
        # written down what was asked for: then only an answer with our own version counts.)
        ours = (
            int(config.api.version.replace("-", ""))
            if config.api and ends(config.api.version)
            else 0
        )
        answered = f"{seen // 100}-{seen % 100:02d}" if seen and (asked or seen) == ours else None
        if fetcher is not None and lock.state == "ok" and out[-2].state == "ok":
            robots, fresh = _robots(config, fetcher)
            out.append(robots)
            answered = fresh or answered
        elif fetcher is None:
            out.append(
                Finding(
                    "robots",
                    "ok",
                    "Every run reads its robots.txt first and obeys it (`--ask` reads it now).",
                    config.slug,
                )
            )
        out.append(api_version(config, answered, now.date()))
        if works:
            out.append(_last_run(engine, config, now))
    return out


def as_lines(found: list[Finding]) -> str:
    return json.dumps({"ready": all(f.state != "fail" for f in found), "findings": [f.as_json() for f in found]}, indent=2, ensure_ascii=False)  # fmt: skip
