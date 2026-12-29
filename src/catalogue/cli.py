"""Command line interface. Run with:  python -m catalogue.cli --help"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import typer
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from catalogue import datadict, reports, sampling
from catalogue import targets as target_list
from catalogue.adapters.base import StoreConfig, StoreConfigError, StoreNotAllowed
from catalogue.adapters.registry import available_stores, get_adapter, store_of_url
from catalogue.adapters.storefront import StorefrontAdapter
from catalogue.cleaning import CleaningContext, RecordRejected, clean
from catalogue.config import PROJECT_ROOT, get_settings
from catalogue.core.doctor import as_lines, examine
from catalogue.core.dryrun import DryRunItem, dry_run, summarize
from catalogue.core.events import EventLines, ask_to_stop, counts, forget_stop, stopper
from catalogue.core.fetcher import Fetcher, FetchError, StoreBlocked
from catalogue.core.known import KnownProducts, ListedPages, MissingSizes, read_page_list
from catalogue.core.logging import configure_logging
from catalogue.core.runner import Outcome, RunStats, reclean_store, run_scrape
from catalogue.db import repository as repo
from catalogue.db.progress import RunProgress
from catalogue.db.repository import StoreNotFound
from catalogue.db.session import get_engine, session_scope
from catalogue.importing import DumpError, merge, restored
from catalogue.schema import RawProduct
from catalogue.seed import SeedConfigError, count_rows, run_seed

app = typer.Typer(help="Naqshkaar catalogue scraper", no_args_is_help=True, add_completion=False)
report_app = typer.Typer(help="Reports about the catalogue.", no_args_is_help=True)
app.add_typer(report_app, name="report")


@app.callback()
def main(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show progress logs."),
) -> None:
    configure_logging("INFO" if verbose else "WARNING")


def build_fetcher(
    delay: float | None = None,
    cache: bool | None = None,
    max_requests: int | None = None,
    stop: Callable[[], bool] | None = None,
    on_request: Callable[[int], None] | None = None,
) -> Fetcher:
    """A Fetcher configured from .env (User-Agent, delay). `cache=True` keeps downloaded pages
    in .cache/http so repeated runs while developing do not hit the website again."""
    settings = get_settings()
    use_cache = settings.http_cache_enabled if cache is None else cache
    return Fetcher(
        user_agent=settings.user_agent,
        delay_seconds=settings.default_delay_seconds if delay is None else delay,
        max_requests=max_requests,
        stop=stop,
        on_request=on_request,
        gate_dir=settings.gate_dir,
        cache_dir=settings.http_cache_dir if use_cache else None,
    )


@app.command()
def seed() -> None:
    """Load stores, the category tree and fallback dimensions (safe to run repeatedly)."""
    settings = get_settings()
    try:
        with session_scope() as session:
            summary = run_seed(session, settings.config_dir)
    except SeedConfigError as exc:
        typer.secho(f"Configuration error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except SQLAlchemyError as exc:
        typer.secho(
            "Database error. Is PostgreSQL running and are the migrations applied?\n"
            "  docker compose up -d\n  alembic upgrade head\n\n"
            f"{exc.__class__.__name__}: {str(exc).splitlines()[0]}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Seed OK: {summary.stores} store(s), {summary.categories} categories "
        f"({summary.leaf_categories} leaves), {summary.defaults} default sizes."
    )


@app.command("db-check")
def db_check() -> None:
    """Check the database connection, the pg_trgm extension, the tables and row counts."""
    engine = get_engine()
    try:
        with engine.connect() as conn:
            version = conn.execute(text("SHOW server_version")).scalar_one()
            trgm = conn.execute(
                text("SELECT count(*) FROM pg_extension WHERE extname = 'pg_trgm'")
            ).scalar_one()
            tables = [
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                        "ORDER BY tablename"
                    )
                )
            ]
            revision = None
            if "alembic_version" in tables:
                revision = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except SQLAlchemyError as exc:
        typer.secho(
            f"Cannot connect to the database: {str(exc).splitlines()[0]}\n"
            "Check that `docker compose up -d` is running and DATABASE_URL in .env is correct.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1) from exc

    typer.echo(f"PostgreSQL {version}: connected")
    typer.echo(
        f"pg_trgm extension: {'installed' if trgm else 'MISSING (run alembic upgrade head)'}"
    )
    typer.echo(f"Migration revision: {revision or 'none (run alembic upgrade head)'}")
    typer.echo(f"Tables ({len(tables)}): {', '.join(tables) or '-'}")
    if "stores" in tables and "categories" in tables:
        with session_scope(engine) as session:
            counts = count_rows(session)
        typer.echo("Rows: " + ", ".join(f"{k}={v}" for k, v in counts.items()))


@app.command("clean-check")
def clean_check(
    path: Path = typer.Argument(
        ..., exists=True, dir_okay=False, help="JSON file with one raw product"
    ),
    store: str = typer.Option("habitt", help="Store slug (selects its category map)"),
) -> None:
    """Run ONE raw product (a JSON file) through the cleaning rules and print the result.

    Try it with examples/raw_product_sample.json, then edit the file (remove the price,
    change the dimensions, ...) to see how the rules react.
    """
    settings = get_settings()
    try:
        data = {"store_slug": store, **json.loads(path.read_text(encoding="utf-8"))}
        raw = RawProduct.model_validate(data)
        context = CleaningContext.from_config(settings.config_dir, raw.store_slug)
    except (ValueError, ValidationError, SeedConfigError) as exc:
        typer.secho(f"Cannot read {path}: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    try:
        product = clean(raw, context)
    except RecordRejected as exc:
        typer.secho("REJECTED: " + ", ".join(exc.reasons), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(product.model_dump_json(indent=2))
    if product.needs_review:
        typer.secho(
            "needs_review: " + ", ".join(product.review_reasons), fg=typer.colors.YELLOW, err=True
        )


@app.command("robots-check")
def robots_check(
    url: str = typer.Argument(..., help="Any URL on the site, e.g. https://habitt.com/"),
) -> None:
    """Show what a site's robots.txt says about our bot: allowed or not, crawl delay, sitemaps."""
    try:
        with build_fetcher() as fetcher:
            info = fetcher.robots_info(url)
    except FetchError as exc:
        typer.secho(f"Could not check robots.txt: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Allowed to fetch {url}: {'yes' if info['allowed'] else 'NO'}")
    typer.echo(
        f"Crawl-delay: {info['crawl_delay'] if info['crawl_delay'] is not None else 'not set'}"
    )
    typer.echo("Sitemaps: " + (", ".join(info["sitemaps"]) if info["sitemaps"] else "none listed"))


def _describe(item: DryRunItem) -> str:
    if item.error:
        return f"[ERROR   ] {item.url}\n            {item.error}"
    if item.rejected:
        return f"[REJECTED] {item.url}\n            {', '.join(item.rejected)}"
    p = item.product
    assert p is not None
    size = (
        f"{p.width_cm}x{p.depth_cm}x{p.height_cm} cm ({p.dimension_source}/{p.dimension_confidence})"
        if p.width_cm is not None
        else "no dimensions"
    )
    head = f"[{'REVIEW  ' if p.needs_review else 'OK      '}] {p.title[:50]} | {p.currency} {p.price:,.0f}"
    line = f"{head} | {size} | {p.category_slug or 'UNMAPPED'} | images={len(p.image_urls)}"
    if p.needs_review:
        line += f"\n            review: {', '.join(p.review_reasons)}"
    return line


@app.command()
def scrape(
    store: str = typer.Argument(..., help=f"Store to scrape: {', '.join(available_stores())}"),
    dry_run_flag: bool = typer.Option(
        False, "--dry-run", help="Show results without saving anything."
    ),
    limit: int = typer.Option(None, help="Maximum number of products (dry-run default: 5)."),
    all_products: bool = typer.Option(False, "--all", help="Scrape every product of the store."),
    category: str = typer.Option(None, help="Only collections of this category, e.g. Sofas."),
    take: str = typer.Option(
        None, help='Product pages per category, e.g. "Sofas=9, Beds=8". Others are skipped.'
    ),
    known: bool = typer.Option(
        False, "--known", help="Only the products already saved: today's price, stock and size."
    ),
    pages: Path = typer.Option(
        None, help="Only the product pages in this file: one '<url> <category>' per line."
    ),
    missing_sizes: bool = typer.Option(
        False,
        "--missing-sizes",
        help="Read the page of each saved product whose size the API does not give. Slow: use --limit.",
    ),
    reader: str = typer.Option(
        None,
        help="api (the store's Storefront API) or pages. Default: the API when the store has one.",
    ),
    max_requests: int = typer.Option(
        None, help="End the run after this many requests to the store, robots.txt included."
    ),
    json_out: bool = typer.Option(
        False, "--json", help="(dry-run) print cleaned products as JSON."
    ),
    cache: bool = typer.Option(
        None,
        "--cache/--no-cache",
        help="Reuse pages from .cache/http. Default: on for --dry-run, off for a real run.",
    ),
    events: bool = typer.Option(
        False, "--events", help="Say what happens as one JSON object per line (for the dashboard)."
    ),
) -> None:
    """Scrape a store into the database (or, with --dry-run, just show what would be saved).

    A real run needs --limit N, --take, --known, --pages or --all, so a typo can never start a huge scrape.
    Only a complete run (--all, no --category) may mark products that disappeared as inactive.
    The weekly run is --all: through a store's API that is a few requests. A run that was cut short
    goes on where it stopped when the same command is given again.
    --known visits only the products we already have; --missing-sizes reads the few pages the API cannot replace.
    """
    settings = get_settings()
    chosen = limit is not None or all_products or take or known or pages or missing_sizes
    if not dry_run_flag and not chosen:
        typer.secho(
            "Add --limit N (try --limit 20), --take, --known, --pages or --all to start a real run.",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(code=2)
    if limit is not None and all_products:
        typer.secho("Use either --limit or --all, not both.", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)
    try:
        adapter = get_adapter(store, settings.config_dir, category=category)
        context = CleaningContext.from_config(settings.config_dir, store)
        if take:
            adapter.take = _quotas(take, {c.category for c in adapter.config.collections})
        if known and (take or category or all_products):
            raise ValueError("--known visits the saved products; it takes only --limit")
        if missing_sizes and (known or pages or take or category or all_products):
            raise ValueError("--missing-sizes visits saved products; it takes only --limit")
        listed = None
        if pages:
            if known or take or category or all_products:
                raise ValueError("--pages reads its own list; it takes only --limit")
            listed = read_page_list(
                pages.read_text(encoding="utf-8"),
                adapter.config.base_url,
                {c.category for c in adapter.config.collections},
            )
    except (KeyError, ValueError, OSError, SeedConfigError, StoreNotAllowed) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    try:
        use_api = _use_api(adapter.config, "pages" if missing_sizes else reader)
    except ValueError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    if use_api:
        scope = f"category:{category.strip().casefold()}" if category else "all"
        progress = None if dry_run_flag else RunProgress(get_engine(), store, scope)
        adapter = StorefrontAdapter(adapter, progress)
    if missing_sizes:
        adapter = MissingSizes(adapter, get_engine())
    if known:
        adapter = KnownProducts(adapter, get_engine())
    if listed:
        adapter = ListedPages(adapter, get_engine(), listed)
    if not any(c.enabled for c in adapter.config.collections):
        typer.secho(
            "No collections to scrape (check --category and config/stores).",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    # A dry run is for tuning selectors, so repeating it should not hit the shop again. A real run
    # must see today's prices and stock, so it never reuses a cached page unless asked to.
    if dry_run_flag:
        _scrape_dry_run(
            adapter,
            context,
            limit if limit is not None else 5,
            json_out,
            cache if cache is not None else True,
            max_requests,
        )
    else:
        _scrape_real(
            adapter,
            context,
            limit,
            complete=all_products and category is None and not take,
            cache=cache if cache is not None else False,
            max_requests=max_requests,
            events=EventLines() if events else None,
        )


def _use_api(config: StoreConfig, reader: str | None) -> bool:
    wanted = reader or get_settings().scrape_source
    if wanted not in ("auto", "api", "pages"):
        raise ValueError(f"--reader is api or pages, not '{wanted}'")
    if wanted == "api" and config.api is None:
        raise ValueError(f"{config.name} has no `api` in config/stores/{config.slug}.yaml")
    return wanted != "pages" and config.api is not None


def _delay(adapter) -> float:
    """Between requests: an API answer holds a hundred products, so its pause is its own."""
    return getattr(adapter, "delay_seconds", None) or adapter.config.delay_seconds


def _quotas(text: str, categories: set[str]) -> dict[str, int]:
    """'Sofas=9, Beds=8' -> {'Sofas': 9, 'Beds': 8}; every name must be one the store's config uses."""
    names = {c.casefold(): c for c in categories}
    out: dict[str, int] = {}
    for part in text.split(","):
        name, _, count = (x.strip() for x in part.partition("="))
        if name.casefold() not in names or not count.isdigit() or int(count) < 1:
            raise ValueError(
                f"--take: '{part.strip()}' is not '<category>=<number>'. "
                f"Categories: {', '.join(sorted(categories))}"
            )
        out[names[name.casefold()]] = int(count)
    return out


def _scrape_dry_run(
    adapter, context, limit: int, json_out: bool, cache: bool, max_requests: int | None = None
) -> None:
    items: list[DryRunItem] = []
    options = {} if max_requests is None else {"max_requests": max_requests}
    with build_fetcher(delay=_delay(adapter), cache=cache, **options) as fetcher:
        for item in dry_run(adapter, fetcher, context, limit=limit):
            items.append(item)
            if not json_out:
                typer.echo(_describe(item))
    if json_out:
        typer.echo(
            json.dumps([i.product.model_dump(mode="json") for i in items if i.product], indent=2)
        )
    summary = summarize(items)
    typer.echo(
        f"\nDone: {summary['total']} product(s): {summary['ok']} ok, {summary['needs_review']} need review, "
        f"{summary['rejected']} rejected, {summary['errors']} errors.",
        err=json_out,
    )
    if summary["reasons"]:
        typer.echo(
            "Reasons: " + ", ".join(f"{k} x{v}" for k, v in summary["reasons"].items()),
            err=json_out,
        )
    if summary["errors"] and summary["errors"] == summary["total"]:
        raise typer.Exit(code=1)


_LABELS = {
    "new": "NEW      ",
    "updated": "UPDATED  ",
    "unchanged": "unchanged",
    "rejected": "REJECTED ",
    "error": "ERROR    ",
}


def _print_outcome(outcome: Outcome) -> None:
    title = (outcome.title or outcome.url)[:48]
    line = f"[{_LABELS[outcome.kind]}] {title}"
    if outcome.detail:
        line += f"\n            {outcome.detail}"
    typer.echo(line)


def _scrape_real(
    adapter,
    context,
    limit: int | None,
    *,
    complete: bool,
    cache: bool,
    max_requests: int | None = None,
    events: EventLines | None = None,
) -> None:
    settings = get_settings()
    engine = get_engine()
    stats = RunStats()

    def refuse(message: str, code: int) -> typer.Exit:
        if events:
            events.say("error", message=message)
        typer.secho(message, fg=typer.colors.RED, err=True)
        return typer.Exit(code=code)

    scope = (
        "the whole store"
        if complete
        else (f"up to {limit} products" if limit else "selected collections")
    )
    if events:
        events.say("start", store=adapter.store_slug, scope=scope, pause_seconds=_delay(adapter))
    else:
        typer.echo(
            f"Scraping {adapter.store_slug}: {scope}. Requests are {_delay(adapter):g} s apart. "
            f"To end it: python -m catalogue.cli stop {adapter.store_slug}"
        )
    ours = False  # is the store's gate ours? A second run must not touch what belongs to the first
    try:
        options: dict[str, Any] = {} if max_requests is None else {"max_requests": max_requests}
        options["stop"] = stopper(settings.gate_dir, adapter.store_slug)
        if events:
            options["on_request"] = events.request
        with build_fetcher(delay=_delay(adapter), cache=cache, **options) as fetcher:
            fetcher.take_store(adapter.config.base_url)
            ours = True
            forget_stop(settings.gate_dir, adapter.store_slug)
            result = run_scrape(
                engine=engine,
                adapter=adapter,
                fetcher=fetcher,
                ctx=context,
                max_images=settings.max_images_per_product,
                limit=limit,
                complete=complete,
                progress=events.product(stats) if events else _print_outcome,
                stats=stats,
            )
    except StoreNotFound as exc:
        raise refuse(str(exc), 2) from exc
    except StoreBlocked as exc:  # another run has the store, or the store wants to be left alone
        raise refuse(str(exc), 1) from exc
    except SQLAlchemyError as exc:
        why = str(exc).splitlines()[0]
        raise refuse(
            f"Database error: {why}\nIs PostgreSQL running and are the migrations applied?", 1
        ) from exc
    finally:
        if ours:
            forget_stop(settings.gate_dir, adapter.store_slug)

    st = result.stats
    ends = {"failed": 1, "suspect": 3, "stopped": 4}
    if events:
        events.say(
            "end", status=result.status, run_id=result.run_id, counts=counts(st), notes=result.notes,
            requests=fetcher.requests_made, gone=getattr(adapter, "gone", 0) + result.deactivated,
        )  # fmt: skip
        if result.status in ends:
            raise typer.Exit(code=ends[result.status])
        return
    typer.echo(
        f"\nRun #{result.run_id} {result.status.upper()}: {st.urls_found} product(s) found: {st.new} new, "
        f"{st.updated} updated, {st.unchanged} unchanged, {st.rejected} rejected, {st.errors} errors; "
        f"{st.flagged} need review. Image links: +{st.images_added} -{st.images_removed}."
    )
    if st.model_refresh_flagged:
        typer.echo(f"{st.model_refresh_flagged} product(s) flagged for a 3D model refresh.")
    typer.echo(f"Requests to the store: {fetcher.requests_made} (robots.txt included).")
    for note in result.notes:
        typer.secho(f"Note: {note}", fg=typer.colors.YELLOW)
    if getattr(adapter, "gone", 0):
        typer.echo(f"{adapter.gone} product(s) whose page the store removed were switched off.")
    if result.status in ("failed", "stopped"):
        raise typer.Exit(code=ends[result.status])
    if result.status == "suspect":
        typer.secho(
            "This run looks wrong, so nothing was marked inactive. Check the notes above.",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(code=3)


@app.command()
def stop(store: str = typer.Argument(..., help="Store whose run should end.")) -> None:
    """End a running scrape before its next request. What it has read is saved; the same `scrape` command goes on from
    there within two days."""
    ask_to_stop(get_settings().gate_dir, store)
    typer.echo(f"The run of {store} ends before its next request to the store.")


@app.command()
def doctor(
    store: str = typer.Option(None, help="Only this store."),
    ask: bool = typer.Option(
        False,
        "--ask",
        help="Also ask the store itself: its robots.txt and the API version it answers with.",
    ),
    json_out: bool = typer.Option(False, "--json", help="For another program."),
) -> None:
    """Is everything ready for a run? The database, the tables, each store's rules and pause, the disk, the last run.

    Nothing is asked of a store without --ask. Exit code 1 when something stops a run."""
    settings = get_settings()
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    script = Config(str(PROJECT_ROOT / "alembic.ini"))
    script.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    head = ScriptDirectory.from_config(script).get_current_head() or ""
    try:
        configs = [
            StoreConfig.load(settings.config_dir, s)
            for s in ([store] if store else available_stores())
        ]
    except StoreConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    with build_fetcher(
        delay=max((c.api.delay_seconds if c.api else c.delay_seconds) for c in configs), cache=False
    ) as fetcher:
        found = examine(
            engine=get_engine(), stores=configs, gate_dir=settings.gate_dir, folder=PROJECT_ROOT, head=head,
            fetcher=fetcher if ask else None,
        )  # fmt: skip
    if json_out:
        typer.echo(as_lines(found))
    else:
        marks = {
            "ok": ("ok   ", typer.colors.GREEN),
            "warn": ("look ", typer.colors.YELLOW),
            "fail": ("STOP ", typer.colors.RED),
        }
        for f in found:
            mark, colour = marks[f.state]
            typer.secho(
                f"{mark} {f.store + ': ' if f.store else ''}{f.text}",
                fg=None if f.state == "ok" else colour,
            )
            if f.todo:
                typer.echo(f"      {f.todo}")
    if any(f.state == "fail" for f in found):
        raise typer.Exit(code=1)


def _decide(product_id: int, what: str | None, accept: bool) -> None:
    try:
        with session_scope() as session:
            product, done = repo.decide_change(session, product_id, accept=accept, what=what)
            said = f"Product {product.id} ({product.title[:60]}), Rs {product.price:,.0f}"
    except (ValueError, LookupError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except SQLAlchemyError as exc:
        typer.secho(f"Database error: {str(exc).splitlines()[0]}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"{'Taken over' if accept else 'Kept as it was'}: {', '.join(done)}. {said}")


@app.command("accept-change")
def accept_change(
    product_id: int = typer.Argument(..., help="Product id (see list-needs-review)."),
    what: str = typer.Option(None, help="Only this one: price, name or pictures."),
) -> None:
    """The store's strange new price, name or pictures are right: take them over."""
    _decide(product_id, what, accept=True)


@app.command("refuse-change")
def refuse_change(
    product_id: int = typer.Argument(..., help="Product id (see list-needs-review)."),
    what: str = typer.Option(None, help="Only this one: price, name or pictures."),
) -> None:
    """The store made a mistake: keep what we have, and do not ask again until the store says something else."""
    _decide(product_id, what, accept=False)


@app.command()
def reclean(
    store: str = typer.Argument(..., help="Store whose saved raw records are cleaned again."),
) -> None:
    """Re-run cleaning on the saved raw records WITHOUT fetching any page.

    Use it after you improve a cleaning rule, a category map or a default size. Manual
    dimensions and the 3D pipeline's fields are never changed.
    """
    settings = get_settings()
    try:
        context = CleaningContext.from_config(settings.config_dir, store)
        stats = reclean_store(
            engine=get_engine(),
            store_slug=store,
            ctx=context,
            max_images=settings.max_images_per_product,
            progress=_print_outcome_changes,
        )
    except (ValueError, SeedConfigError, StoreNotFound) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except SQLAlchemyError as exc:
        typer.secho(f"Database error: {str(exc).splitlines()[0]}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"\nRe-cleaned {stats.processed} record(s): {stats.updated} updated, {stats.unchanged} unchanged, "
        f"{stats.rejected} rejected, {stats.errors} errors; {stats.flagged} need review."
    )


def _print_outcome_changes(outcome: Outcome) -> None:
    """For reclean: list only what changed or went wrong."""
    if outcome.kind != "unchanged":
        _print_outcome(outcome)


@app.command("set-dimensions")
def set_dimensions_cmd(
    product_id: int = typer.Argument(..., help="Product id (see list-needs-review)."),
    width: float = typer.Option(..., "--width", "-w", help="Width in cm (left to right)."),
    depth: float = typer.Option(..., "--depth", "-d", help="Depth in cm (front to back)."),
    height: float = typer.Option(..., "--height", "-H", help="Height in cm."),
) -> None:
    """Record sizes you checked by hand. The scraper never overwrites them afterwards."""
    try:
        with session_scope() as session:
            product = repo.set_dimensions(
                session, product_id, Decimal(str(width)), Decimal(str(depth)), Decimal(str(height))
            )
            summary = (
                f"Product {product.id} ({product.title[:40]}): {product.width_cm} x {product.depth_cm} x "
                f"{product.height_cm} cm, source=manual, confidence=high"
            )
            refresh = product.needs_model_refresh
    except (ValueError, LookupError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except SQLAlchemyError as exc:
        typer.secho(f"Database error: {str(exc).splitlines()[0]}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(summary)
    if refresh:
        typer.echo("This product already has a 3D model: it was flagged for a refresh.")


@app.command("set-category")
def set_category_cmd(
    product_id: int = typer.Argument(..., help="Product id (see list-needs-review)."),
    slug: str = typer.Argument(..., help="Our category slug, e.g. armchair."),
) -> None:
    """File a product under the category you chose. The scraper never changes it afterwards.

    Use it when a store lists something in the wrong collection (a review reason
    category_conflict:<slug> suggests one). The product is then cleaned again at once, so its
    placement and any size taken from a category default follow the new category."""
    settings = get_settings()
    try:
        with session_scope() as session:
            product = repo.set_category(session, product_id, slug)
            store_slug = session.scalar(
                text("SELECT slug FROM stores WHERE id = :i"), {"i": product.store_id}
            )
            source_id, title = product.source_product_id, product.title
        stats = reclean_store(
            engine=get_engine(),
            store_slug=store_slug,
            ctx=CleaningContext.from_config(settings.config_dir, store_slug),
            max_images=settings.max_images_per_product,
            source_product_ids=[source_id],
        )
        with session_scope() as session:
            p = session.get(repo.Product, product_id)
            size = (
                f"{p.width_cm} x {p.depth_cm} x {p.height_cm} cm ({p.dimension_source})"
                if p.width_cm is not None
                else "no dimensions"
            )
            reasons = list(p.review_reasons or [])
    except (ValueError, LookupError, SeedConfigError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except SQLAlchemyError as exc:
        typer.secho(f"Database error: {str(exc).splitlines()[0]}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Product {product_id} ({title[:40]}): category {slug} (manual), size {size}")
    if not stats.processed:
        typer.echo("No saved raw record to re-clean; the category applies from the next scrape.")
    typer.echo(
        "Still needs review: " + ", ".join(reasons) if reasons else "No review reasons left."
    )


@app.command("list-needs-review")
def list_needs_review_cmd(
    store: str = typer.Option(None, help="Only this store."),
    limit: int = typer.Option(20, help="How many products to show."),
) -> None:
    """Active products that need a human look: id, size, why, and the store link to check."""
    try:
        with session_scope() as session:
            rows = [
                (
                    p.id,
                    slug,
                    p.title,
                    p.width_cm,
                    p.depth_cm,
                    p.height_cm,
                    p.dimension_source,
                    list(p.review_reasons or []),
                    p.product_url,
                )
                for p, slug in repo.list_needs_review(session, store, limit)
            ]
    except SQLAlchemyError as exc:
        typer.secho(f"Database error: {str(exc).splitlines()[0]}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    if not rows:
        typer.echo("Nothing needs review.")
        return
    for pid, slug, title, w, d, h, source, reasons, url in rows:
        size = f"{w}x{d}x{h} cm ({source})" if w is not None else "no dimensions"
        typer.echo(f"#{pid} [{slug}] {title[:50]} | {size}\n     {', '.join(reasons)}\n     {url}")
    typer.echo(
        f"\n{len(rows)} shown. Fix a size with: python -m catalogue.cli set-dimensions <id> -w <cm> -d <cm> -H <cm>"
        "\nFix a category with:  python -m catalogue.cli set-category <id> <slug>"
    )


def _reports_dir() -> Path:
    return PROJECT_ROOT / "reports"


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


@report_app.command("quality")
def report_quality(
    store: str = typer.Option(None, help="Only this store."),
    output: Path = typer.Option(
        None, help="Where to save it (default: reports/quality_<date>.md)."
    ),
    save: bool = typer.Option(
        True, "--save/--no-save", help="Also save the report as a Markdown file."
    ),
) -> None:
    """Data-quality report: products and prices per category, how trustworthy the sizes are,
    image coverage, the review queue, the 3D queue and the latest runs."""
    try:
        with session_scope() as session:
            data = reports.collect_quality(session, store)
    except SQLAlchemyError as exc:
        typer.secho(f"Database error: {str(exc).splitlines()[0]}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    markdown = reports.render_markdown(data, datetime.now())
    typer.echo(markdown)
    if save:
        path = output or _reports_dir() / f"quality_{_today()}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")
        typer.echo(f"Saved to {path}")


@app.command("sample-check")
def sample_check(
    n: int = typer.Option(20, "--n", help="How many random products to check."),
    store: str = typer.Option(None, help="Only this store."),
    seed: int = typer.Option(
        None, help="Fix the random choice so the same sample can be drawn again."
    ),
    output: Path = typer.Option(
        None, help="CSV to write (default: reports/sample_check_<date>.csv)."
    ),
) -> None:
    """Pick random products to verify BY HAND against the store's own pages.

    Writes a CSV with empty columns (store_width_cm ... dimensions_correct, price_correct ...). Open it in
    Excel, compare each product with its page, answer y or n, then run `sample-score` on the file.
    """
    try:
        with session_scope() as session:
            rows = sampling.pick_sample(session, n, store=store, seed=seed)
    except SQLAlchemyError as exc:
        typer.secho(f"Database error: {str(exc).splitlines()[0]}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    if not rows:
        typer.secho(
            "No active products to sample. Run a scrape first.", fg=typer.colors.YELLOW, err=True
        )
        raise typer.Exit(code=1)
    path = output or _reports_dir() / f"sample_check_{_today()}.csv"
    sampling.write_sample_csv(rows, path)
    for row in rows:
        size = (
            f"{row['our_width_cm']}x{row['our_depth_cm']}x{row['our_height_cm']} cm "
            f"({row['dimension_source']}/{row['dimension_confidence']})"
            if row["our_width_cm"] is not None
            else "no dimensions"
        )
        typer.echo(
            f"#{row['product_id']} {row['title'][:50]} | {row['category']} | {size} | {row['our_currency']} {row['our_price']:,.0f}\n     {row['product_url']}"
        )
    typer.echo(f"\n{len(rows)} product(s) written to {path}")
    typer.echo(
        "Next: open the file, compare each row with its page, fill the *_correct columns with y or n, "
        f"then run: python -m catalogue.cli sample-score {path}"
    )
    typer.echo(sampling.DIMENSION_TOLERANCE_NOTE)


@app.command("sample-score")
def sample_score(
    file: Path = typer.Argument(
        ..., exists=True, dir_okay=False, help="The filled-in sample-check CSV."
    ),
    output: Path = typer.Option(
        None, help="Where to save the result (default: reports/sample_score_<date>.md)."
    ),
) -> None:
    """Turn your hand-checked sample into accuracy figures with 95% confidence intervals."""
    try:
        score = sampling.score_csv(file)
    except sampling.SampleError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    markdown = sampling.render_score(score)
    typer.echo(markdown)
    path = output or _reports_dir() / f"sample_score_{_today()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")
    typer.echo(f"Saved to {path}")


@app.command("targets")
def targets_cmd(
    output: Path = typer.Option(
        None, help="Where to save it (default: reports/targets_<date>.md)."
    ),
    ids: Path = typer.Option(
        None,
        "--ids",
        help="Also save the product ids, one per line, for `naqshkaar-dashboard select`.",
    ),
    candidates: Path = typer.Option(
        None,
        "--candidates",
        help="Also save the groups and their candidates for `naqshkaar-dashboard choose`.",
    ),
) -> None:
    """Candidates for the first 3D models (config/targets.yaml), and what holds the others back."""
    try:
        with session_scope() as session:
            groups = target_list.pick(session, get_settings().config_dir)
            markdown = target_list.render(groups)
            id_lines = target_list.id_lines(groups)
            offered = target_list.as_json(groups)
    except (ValueError, SeedConfigError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except SQLAlchemyError as exc:
        typer.secho(f"Database error: {str(exc).splitlines()[0]}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(markdown)
    path = output or _reports_dir() / f"targets_{_today()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")
    typer.echo(f"Saved to {path}")
    if ids is not None:
        ids.write_text(id_lines, encoding="utf-8")
        typer.echo(f"Product ids saved to {ids}")
    if candidates is not None:
        candidates.write_text(json.dumps(offered, indent=1, ensure_ascii=False), encoding="utf-8")
        typer.echo(f"Candidates saved to {candidates}")


@app.command("data-dictionary")
def data_dictionary(
    output: Path = typer.Option(None, help="File to write (default: docs/data_dictionary.md)."),
    check: bool = typer.Option(False, "--check", help="Only check that the file is up to date."),
) -> None:
    """(Re)generate docs/data_dictionary.md from the real table definitions."""
    path = output or PROJECT_ROOT / "docs" / "data_dictionary.md"
    markdown = datadict.render()
    if check:
        if not path.exists() or path.read_text(encoding="utf-8") != markdown:
            typer.secho(
                f"{path} is out of date. Run: python -m catalogue.cli data-dictionary",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1)
        typer.echo(f"{path} is up to date.")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")
    typer.echo(f"Wrote {path}")


@app.command("save-fixture")
def save_fixture(
    url: str = typer.Argument(
        ..., help="Page to download, e.g. https://habitt.com/products/<handle>"
    ),
    name: str = typer.Argument(..., help="File name without extension, e.g. real_osborne_sofa"),
    store: str = typer.Option("habitt", help="Store folder under tests/fixtures/"),
) -> None:
    """Download one page as-is into tests/fixtures/<store>/<name>.html (respects robots.txt).

    Real saved pages make the adapter tests meaningful: name them real_*.html and
    tests/test_habitt_real_fixtures.py checks them automatically.
    """
    safe = "".join(ch for ch in name if ch.isalnum() or ch in "-_") or "page"
    target = PROJECT_ROOT / "tests" / "fixtures" / store / f"{safe}.html"
    try:
        config = store_of_url(url, get_settings().config_dir)
    except (StoreNotAllowed, StoreConfigError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    try:
        with build_fetcher(delay=config.delay_seconds, cache=False) as fetcher:
            result = fetcher.get(url, refresh=True)
    except FetchError as exc:
        typer.secho(f"Could not download: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(result.content)
    typer.echo(f"Saved {len(result.content):,} bytes to {target}")


@app.command("import-dump")
def import_dump(
    path: Path = typer.Argument(
        ..., exists=True, dir_okay=False, help="A teammate's pg_dump file (-Fc, tar or plain SQL)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Only count what would be taken."),
    keep: bool = typer.Option(False, "--keep", help="Leave the restored copy for a look."),
    links: Path = typer.Option(
        Path("reports"), help="Folder for the lists of product links that came without a record."
    ),
) -> None:
    """Take the raw records and product links of a teammate's database dump.

    The dump is restored into a database of its own, never into ours. A product we read at the same
    time or later is left as it is. No store is contacted.
    """
    settings = get_settings()
    try:
        with restored(path, settings.database_url, keep=keep) as url:
            source = get_engine(url)
            try:
                typer.echo(
                    f"Restored apart, as {source.url.database}" + (" (kept)" if keep else "")
                )
                result = merge(
                    source,
                    get_engine(),
                    settings.config_dir,
                    max_images=settings.max_images_per_product,
                    dry_run=dry_run,
                )
            finally:
                source.dispose()
    except (DumpError, StoreNotFound, SeedConfigError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except SQLAlchemyError as exc:
        typer.secho(f"Database error: {str(exc).splitlines()[0]}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    for note in result.notes:
        typer.secho(note, fg=typer.colors.YELLOW)
    c = result.counts
    if dry_run:
        typer.echo(f"Would take {c['would_import']} of {c['records']} record(s).")
    else:
        typer.echo(
            f"{c['records']} record(s): {c['new']} new, {c['updated']} updated, "
            f"{c['unchanged']} unchanged, {c['rejected']} rejected."
        )
    typer.echo(
        f"Left as they are: {c['ours_is_newer']} where ours is newer, {c['unusable']} unusable, "
        f"{c['other_store']} of other stores."
    )
    for slug, lines in result.links.items():
        links.mkdir(parents=True, exist_ok=True)
        target = links / f"import_links_{slug}.txt"
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        typer.echo(
            f"{len(lines)} product link(s) without a usable record: {target}\n"
            f"  python -m catalogue.cli scrape {slug} --pages {target}"
        )
    if c["new"]:
        typer.echo("The next full run switches off what the store no longer sells.")


if __name__ == "__main__":
    app()
