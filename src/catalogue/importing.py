"""Take a teammate's database dump into our catalogue: their raw records and product links.

Two steps, kept apart on purpose:
  * `restored()` unpacks the dump into a NEW database of its own, as a role that can do nothing
    elsewhere, so a dump can never touch our tables;
  * `merge()` reads their newest raw record of each product and cleans it with OUR rules. Their
    cleaned products are not copied: their sizes and categories came from other rules.

Nothing newer is overwritten. A product page counts as ours when anything we hold from it was read
at the same time or later than theirs. Nothing is fetched from a store and nothing is deleted.
"""

from __future__ import annotations

import re
import secrets
import subprocess
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError
from sqlalchemy import Engine, create_engine, inspect, select, text, update
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from catalogue.adapters.base import StoreConfig, StoreNotAllowed
from catalogue.cleaning import CleaningContext, RecordRejected, clean
from catalogue.db import repository as repo
from catalogue.db.models import Product
from catalogue.db.models import RawProduct as RawProductRow
from catalogue.db.session import session_scope
from catalogue.schema import RawProduct

CONTAINER = "naqshkaar-catalogue-db"
PICTURE_HOSTS = ("cdn.shopify.com",)  # besides the store's own address


class DumpError(ValueError):
    """The dump cannot be used; the message says why and what to do."""


# ------------------------------------------------------------------ step 1: restore it apart


def dump_kind(path: Path) -> str:
    """custom | tar | sql, by what the file holds, not by its name."""
    with path.open("rb") as f:
        head = f.read(512)
    if head.startswith(b"PGDMP"):
        return "custom"
    if head[257:262] == b"ustar":
        return "tar"
    if head.startswith((b"\x1f\x8b", b"PK\x03\x04", b"\x28\xb5\x2f\xfd")):
        raise DumpError(f"{path.name} is compressed: unpack it first")
    if b"\0" in head or not head.strip():
        raise DumpError(
            f"{path.name} is not a PostgreSQL dump. Ask for one made with: "
            "docker exec <container> pg_dump -U <user> -Fc <database> > catalogue.dump"
        )
    return "sql"


# A plain dump is a psql script, and psql scripts can run programs ("\!", "\copy ... program").
# After "\restrict <key>" psql refuses every such command until it reads the same key again.
_RESTRICT = re.compile(rb"^\\(?:un)?restrict [A-Za-z0-9]+\r?\n?$")
# Their role names do not exist here. That changes who owns a table, never what is in it.
_ONLY_OWNERS = re.compile(
    r'ERROR:\s+(?:role ".*" does not exist|must be (?:able to SET ROLE|member of role|owner of) )'
)


def restricted_script(source: Path, target: Path) -> None:
    with source.open("rb") as old, target.open("wb") as new:
        new.write(b"\\restrict " + secrets.token_hex(16).encode() + b"\n")
        for line in old:
            if not _RESTRICT.match(line):  # its own pair would end ours
                new.write(line)


@contextmanager
def restored(
    dump: Path, database_url: str, *, container: str = CONTAINER, keep: bool = False
) -> Iterator[str]:
    """Restore `dump` beside our database and give the address of the copy. The copy and its role
    are ours to make and ours to drop afterwards; `keep` leaves them for a look."""
    kind = dump_kind(dump)
    ours = make_url(database_url)
    name = f"catalogue_import_{datetime.now(UTC):%Y%m%d%H%M%S}_{secrets.token_hex(3)}"
    password = secrets.token_hex(16)
    admin = create_engine(ours.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    f"CREATE ROLE {name} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    f"PASSWORD '{password}'"
                )
            )
        try:
            with admin.connect() as conn:
                conn.execute(text(f"CREATE DATABASE {name} OWNER {name}"))
            _restore(dump, kind, name, container)
            copy: URL = ours.set(database=name, username=name, password=password)
            yield copy.render_as_string(hide_password=False)
        finally:
            if not keep:
                with admin.connect() as conn:
                    conn.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
                    conn.execute(text(f"DROP ROLE IF EXISTS {name}"))
    finally:
        admin.dispose()


def _restore(dump: Path, kind: str, name: str, container: str) -> None:
    inside = ["docker", "exec", "-i", container]
    if kind == "sql":
        command = [*inside, "psql", "-X", "-q", "-U", name, "-d", name]
    else:
        command = [*inside, "pg_restore", "-U", name, "-d", name, "--no-owner", "--no-acl"]
        command += ["--exit-on-error", f"--format={kind[0]}"]
    with tempfile.TemporaryDirectory() as folder:
        source = dump
        if kind == "sql":
            source = Path(folder) / "restricted.sql"
            restricted_script(dump, source)
        try:
            with source.open("rb") as f:
                done = subprocess.run(command, stdin=f, capture_output=True, check=False)
        except FileNotFoundError as exc:
            raise DumpError(
                "docker was not found: the dump is restored inside its container"
            ) from exc
    said = [line for line in done.stderr.decode("utf-8", "replace").splitlines() if line.strip()]
    errors = [x for x in said if "ERROR:" in x and not _ONLY_OWNERS.search(x)]
    if kind == "sql":
        errors += [x for x in said if "backslash commands are restricted" in x]
    if errors or done.returncode:
        raise DumpError(f"the dump could not be restored: {(errors or said or ['no message'])[0]}")


# ------------------------------------------------------------------ step 2: merge what is newer


@dataclass
class MergeResult:
    counts: Counter[str] = field(default_factory=Counter)
    links: dict[str, list[str]] = field(default_factory=dict)  # store -> lines for `--pages`
    notes: list[str] = field(default_factory=list)


def _page(url: str) -> str:
    return url.split("?", 1)[0].rstrip("/")


def _time(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def merge(
    source: Engine,
    target: Engine,
    config_dir: Path,
    *,
    max_images: int,
    dry_run: bool = False,
) -> MergeResult:
    result = MergeResult()
    records, links = _read(source)
    for slug in sorted({*records, *links}):
        try:
            config = StoreConfig.load(config_dir, slug)
            config.require_permission()
        except (StoreNotAllowed, ValueError, LookupError) as exc:
            result.counts["other_store"] += len(records.get(slug, []))
            result.notes.append(f"{slug}: left out. {exc}")
            continue
        _merge_store(
            config,
            CleaningContext.from_config(config_dir, slug),
            records.get(slug, []),
            links.get(slug, {}),
            target,
            result,
            max_images=max_images,
            dry_run=dry_run,
        )
    return result


def _read(source: Engine) -> tuple[dict[str, list[Any]], dict[str, dict[str, str | None]]]:
    """Their newest raw record of each product, and every product link, by store."""
    tables = set(inspect(source).get_table_names())
    if not {"stores", "raw_products"} <= tables:
        raise DumpError("the dump has no `stores` and `raw_products` tables: not our catalogue")
    records: dict[str, list[Any]] = {}
    links: dict[str, dict[str, str | None]] = {}
    with source.connect() as conn:
        for row in conn.execute(
            text(
                "SELECT DISTINCT ON (s.slug, r.source_product_id) s.slug, r.source_product_id, "
                "r.source_url, r.payload, r.fetched_at FROM raw_products r "
                "JOIN stores s ON s.id = r.store_id "
                "ORDER BY s.slug, r.source_product_id, r.fetched_at DESC, r.id DESC"
            )
        ):
            records.setdefault(row.slug, []).append(row)
        if {"products", "categories"} <= tables:
            for row in conn.execute(
                text(
                    "SELECT s.slug, p.source_url, c.slug AS category FROM products p "
                    "JOIN stores s ON s.id = p.store_id "
                    "LEFT JOIN categories c ON c.id = p.category_id ORDER BY p.id"
                )
            ):
                links.setdefault(row.slug, {}).setdefault(_page(row.source_url), row.category)
    return records, links


def _merge_store(
    config: StoreConfig,
    ctx: CleaningContext,
    records: list[Any],
    links: dict[str, str | None],
    target: Engine,
    result: MergeResult,
    *,
    max_images: int,
    dry_run: bool,
) -> None:
    now = datetime.now(UTC)
    counts = result.counts
    with session_scope(target) as session:
        store_id = repo.get_store(session, config.slug).id
        categories = repo.category_ids(session, needed=ctx.categories)
        ours = _read_by_us(session, store_id, now)
        split = repo.split_handles(session, store_id)
    read: set[str] = set(ours)
    wanted = dict(links)
    for row in records:
        counts["records"] += 1
        raw = _usable(row, config)
        if raw is None:
            counts["unusable"] += 1
            wanted.setdefault(_page(row.source_url), None)
            continue
        page = _page(raw.source_url)
        fetched = min(_time(row.fetched_at) or now, now)  # a fast clock must not outrank us later
        if page in ours and ours[page] >= fetched:
            counts["ours_is_newer"] += 1
            continue
        if raw.source_product_id in split:
            counts["ours_is_newer"] += 1  # theirs is from before colours and sizes were split
            continue
        read.add(page)
        if dry_run:
            counts["would_import"] += 1
            continue
        with session_scope(target) as session:
            counts[_save(session, store_id, raw, fetched, ctx, categories, max_images)] += 1
    lines = [_link_line(page, config, ctx, wanted[page]) for page in sorted(set(wanted) - read)]
    if found := [x for x in lines if x]:
        result.links[config.slug] = found


def _read_by_us(session: Session, store_id: int, now: datetime) -> dict[str, datetime]:
    """When we last read each product page. A product of unknown age counts as read now."""
    ours: dict[str, datetime] = {}
    for query in (
        select(Product.source_url, Product.last_scraped_at).where(Product.store_id == store_id),
        select(RawProductRow.source_url, RawProductRow.fetched_at).where(
            RawProductRow.store_id == store_id
        ),
    ):
        for url, when in session.execute(query):
            page = _page(url)
            ours[page] = max(ours.get(page, when or now), when or now)
    return ours


def _usable(row: Any, config: StoreConfig) -> RawProduct | None:
    """Their record, if it has our shape and speaks only of this store."""
    try:
        raw = RawProduct.model_validate(row.payload)
    except ValidationError:
        return None
    raw.source_product_id = raw.source_product_id or row.source_product_id
    if raw.store_slug != config.slug or raw.source_product_id != row.source_product_id:
        return None
    if not _is_product_page(raw.source_url, config):
        return None
    hosts = {urlsplit(config.base_url).hostname, *PICTURE_HOSTS}
    for url in raw.image_urls:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in hosts:
            return None
    return raw


def _is_product_page(url: str, config: StoreConfig) -> bool:
    base = f"{config.base_url.rstrip('/')}/products/"
    return url.startswith(base) and re.fullmatch(r"[^\s/#]+", url[len(base) :]) is not None


def _save(
    session: Session,
    store_id: int,
    raw: RawProduct,
    fetched: datetime,
    ctx: CleaningContext,
    categories: dict[str, int],
    max_images: int,
) -> str:
    """As a run saves a product, but dated when THEY read it, so our next run still renews it."""
    repo.keep_choice_row(session, store_id, raw)
    if raw.extra.get("first_variant") and raw.source_product_id:
        repo.adopt_single_row(session, store_id, raw.extra.get("handle"), raw.source_product_id)
    repo.save_raw(session, store_id, raw, fetched_at=fetched)
    override = repo.manual_category_slug(session, store_id, raw.source_product_id)
    try:
        product = clean(raw, ctx, category_override=override)
    except RecordRejected:
        return "rejected"
    saved = repo.save_product(session, store_id, product, categories, max_images)
    session.execute(
        update(Product)
        .where(Product.id == saved.product_id)
        .values(last_scraped_at=fetched, updated_at=Product.updated_at)
    )
    return saved.action


def _link_line(
    page: str, config: StoreConfig, ctx: CleaningContext, category: str | None
) -> str | None:
    """A line for `scrape <store> --pages`, which wants the store's own category name. Without one a
    person fills it in: the line stays a comment."""
    if not _is_product_page(page, config):
        return None
    for spec in config.collections if category else ():
        slug = ctx.resolver.resolve([spec.category])
        if slug and (slug == category or category in ctx.categories[slug].refine):
            return f"{page} {spec.category}"
    return f"# {page} <category>"
