"""Scrape a store into the database (SKILL.md sections 5, 10 and 11).

discover -> fetch -> extract -> save raw -> clean -> validate -> upsert -> record image links

* every product is saved in its OWN transaction: one bad product never loses the others
* every run writes a `scrape_runs` row (counts, status, notes)
* a run that looks wrong is marked `suspect` and never deactivates products
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError

from catalogue.adapters.base import BaseAdapter
from catalogue.cleaning import CleaningContext, RecordRejected, clean
from catalogue.core.fetcher import (
    Fetcher,
    FetchError,
    RobotsUnavailable,
    RunStopped,
    StoreBlocked,
)
from catalogue.core.logging import event, get_logger
from catalogue.db import repository as repo
from catalogue.db.models import RawProduct as RawProductRow
from catalogue.db.models import Store
from catalogue.db.session import session_scope
from catalogue.schema import RawProduct

log = get_logger("runner")

GONE = (404, 410)  # the store took the page down
FAILURE_RATE_LIMIT = 0.30  # more than 30% rejected/failed products: something is wrong
MANY_GONE = 10  # more pages than this, and more than FAILURE_RATE_LIMIT of the run, "gone" at once: not believed
DROP_RATIO_LIMIT = 0.50  # a complete run found under 50% of the known active products: suspicious


@dataclass
class RunStats:
    urls_found: int = 0  # product pages
    products: int = 0  # records on them: one per colour and size
    new: int = 0
    updated: int = 0
    unchanged: int = 0
    rejected: int = 0
    errors: int = 0
    flagged: int = 0
    raw_added: int = 0
    images_added: int = 0
    images_removed: int = 0
    model_refresh_flagged: int = 0
    held: int = 0  # products with a change that waits for a person
    reject_reasons: Counter[str] = field(default_factory=Counter)

    @property
    def failed(self) -> int:
        return self.rejected + self.errors


@dataclass
class Outcome:
    """One processed product, passed to the progress callback."""

    kind: str  # new | updated | unchanged | rejected | error
    url: str
    title: str | None = None
    detail: str = ""


@dataclass
class RunResult:
    run_id: int
    status: str  # success | suspect | failed | stopped
    stats: RunStats
    notes: list[str]
    deactivated: int = 0


Progress = Callable[[Outcome], None]


def judge_run(
    stats: RunStats,
    *,
    active_before: int,
    complete: bool,
    discovery_error: str | None,
    discovery_warnings: list[str] | None = None,
    products_before: int = 0,
) -> tuple[str, list[str]]:
    """Decide whether a run can be trusted. Returns (status, notes)."""
    if discovery_error:
        return "failed", [f"discovery stopped: {discovery_error}"]
    notes: list[str] = list(discovery_warnings or [])
    found = max(stats.urls_found, stats.products)
    if stats.urls_found == 0 and not products_before:
        notes.append("no products found (layout change, wrong URLs or blocked?)")
    elif found and stats.failed / found > FAILURE_RATE_LIMIT:
        notes.append(
            f"{stats.failed} of {found} products failed (more than "
            f"{FAILURE_RATE_LIMIT:.0%}): the site layout may have changed"
        )
    found += products_before  # read by the run this one continues
    if complete and active_before > 0 and found < DROP_RATIO_LIMIT * active_before:
        notes.append(f"found only {found} products but {active_before} are active in the database")
    return ("suspect" if notes else "success"), notes


def run_scrape(
    *,
    engine: Engine,
    adapter: BaseAdapter,
    fetcher: Fetcher,
    ctx: CleaningContext,
    max_images: int,
    limit: int | None = None,
    complete: bool = False,
    progress: Progress | None = None,
    stats: RunStats | None = None,
) -> RunResult:
    """Scrape `adapter`'s store into the database.

    `complete=True` means "this run covered the whole store" (no --limit, no --category). Only
    then, and only if the run is healthy, are products that were not seen marked inactive."""
    emit = progress or (lambda outcome: None)
    stats = stats if stats is not None else RunStats()  # the caller may watch it grow
    seen_urls: set[str] = set()
    unread_pages: set[str] = set()
    gone: list[str] = []  # pages the store says it no longer has

    with session_scope(engine) as session:
        store_id = repo.get_store(session, adapter.store_slug).id
        active_before = repo.active_count(session, store_id)
        categories = repo.category_ids(session, needed=ctx.categories)
        run_id = repo.start_run(
            session, store_id
        )  # committed now: the run is visible while running

    # From here the run row exists. Whatever happens, it must not be left saying 'running':
    # a crash, Ctrl+C or an unforeseen bug closes it as failed before the error travels on.
    try:
        discovery_error: str | None = None
        stopped = False
        urls = adapter.discover_product_urls(fetcher, limit=limit)
        while True:
            try:
                url = next(urls)
            except StopIteration:
                break
            except RunStopped:
                stopped = True
                break
            except FetchError as exc:  # robots.txt problem, network down ...
                discovery_error = str(exc)
                break
            except Exception as exc:  # noqa: BLE001 - never lose the run log to a surprise
                discovery_error = f"{exc.__class__.__name__}: {exc}"
                break
            stats.urls_found += 1
            try:
                outcomes = _process(
                    url, engine, adapter, fetcher, ctx, store_id, categories, max_images, stats,
                    seen_urls, unread_pages, gone,
                )  # fmt: skip
            except RunStopped:
                stopped = True
                break
            except (StoreBlocked, RobotsUnavailable) as exc:  # ask for nothing more
                discovery_error = str(exc)
                break
            for outcome in outcomes:
                emit(outcome)

        # A category page we could not read means we never saw its products. The run then covers only
        # part of the store, however healthy it looks, so it must not conclude that anything is gone.
        discovery_warnings = list(getattr(adapter, "discovery_warnings", []) or [])
        whole_store = complete and not discovery_warnings
        status, notes = judge_run(
            stats,
            active_before=active_before,
            complete=complete,
            discovery_error=discovery_error,
            discovery_warnings=discovery_warnings,
            products_before=getattr(adapter, "products_before", 0),
        )
        if len(gone) > MANY_GONE and len(gone) > FAILURE_RATE_LIMIT * stats.urls_found:
            status = "suspect" if status == "success" else status
            notes.append(
                f"the store says that {len(gone)} of {stats.urls_found} pages are gone: "
                "that is not believed, and nothing was switched off"
            )
        else:
            with session_scope(engine) as session:
                for page in gone:
                    adapter.gone += repo.switch_off_page(session, store_id, page)
        if stopped:
            status = "stopped"
            notes = ["stopped by a person; the same command goes on from here within two days"]
        if stats.held:
            notes.append(f"{stats.held} product(s) have a change that waits for a person")
        deactivated = 0
        unread_pages |= getattr(adapter, "seen_before", set())  # dealt with by the run before
        if whole_store and status == "success":
            with session_scope(engine) as session:
                deactivated = repo.mark_inactive(
                    session, store_id, seen_urls, unread_pages=unread_pages,
                    continues=getattr(adapter, "products_before", 0) > 0,
                )  # fmt: skip
            if deactivated:
                notes.append(f"{deactivated} product(s) no longer listed were marked inactive")
        elif stopped:
            pass  # nothing is gone: the rest was not looked at
        elif complete and discovery_warnings:
            notes.append(
                "products not seen were NOT marked inactive: some category pages could not be read"
            )
        elif complete:
            notes.append("products not seen were NOT marked inactive")
        if stats.reject_reasons:
            notes.append(
                "rejected: " + ", ".join(f"{k} x{v}" for k, v in stats.reject_reasons.most_common())
            )

        with session_scope(engine) as session:
            repo.finish_run(
                session,
                run_id,
                status=status,
                urls_found=stats.urls_found,
                new=stats.new,
                updated=stats.updated,
                unchanged=stats.unchanged,
                failed=stats.failed,
                flagged=stats.flagged,
                notes="; ".join(notes),
            )
        event(log, "run finished", run_id=run_id, status=status, found=stats.urls_found)
        return RunResult(run_id, status, stats, notes, deactivated)
    except BaseException as exc:
        with session_scope(engine) as session:
            repo.finish_run(
                session,
                run_id,
                status="failed",
                urls_found=stats.urls_found,
                new=stats.new,
                updated=stats.updated,
                unchanged=stats.unchanged,
                failed=stats.failed,
                flagged=stats.flagged,
                notes=f"run aborted: {exc.__class__.__name__}: {exc}"[:4000],
            )
        raise


def _process(
    url: str,
    engine: Engine,
    adapter: BaseAdapter,
    fetcher: Fetcher,
    ctx: CleaningContext,
    store_id: int,
    categories: dict[str, int],
    max_images: int,
    stats: RunStats,
    seen_urls: set[str],
    unread_pages: set[str],
    gone: list[str],
) -> list[Outcome]:
    """Fetch one product page, then clean and save each colour and size on it. Problems become an
    'error' outcome; only a refusing store and an unreadable robots.txt travel on: they end the run.

    An adapter with `follows_pages` (--known, --pages) was sent to this page for the products we have
    from it. Those the page no longer has, or all of them when it is gone, are switched off."""
    follows = getattr(adapter, "follows_pages", False)
    try:
        extract_all = getattr(adapter, "extract_all", None)
        raws = extract_all(url, fetcher) if extract_all else [adapter.extract(url, fetcher)]
        if _choices_unreadable(raws, engine, store_id):
            raise ValueError("the page's colours and sizes could not be read")
    except (StoreBlocked, RobotsUnavailable):
        raise
    except Exception as exc:  # noqa: BLE001 - FetchError or a parsing surprise: count it, go on
        stats.errors += 1
        stats.products += 1
        unread_pages.add(url)
        if follows and isinstance(exc, FetchError) and exc.status_code in GONE:
            gone.append(url)  # switched off at the end, when there are not too many of them
        detail = str(exc) if isinstance(exc, FetchError) else f"{exc.__class__.__name__}: {exc}"
        return [Outcome("error", url, detail=detail)]
    stats.products += len(raws)
    outcomes = [
        _save(raw, engine, ctx, store_id, categories, max_images, stats, seen_urls) for raw in raws
    ]
    if follows:
        with session_scope(engine) as session:
            adapter.gone += repo.switch_off_page(
                session, store_id, url, keep={raw.source_url for raw in raws}
            )
    return outcomes


def _choices_unreadable(raws: list[RawProduct], engine: Engine, store_id: int) -> bool:
    """We hold colours and sizes of this page, and today it reads as one product without any: the
    theme changed. Saving it would add a second copy and drop the real ones."""
    if len(raws) != 1 or raws[0].line_id or not raws[0].source_product_id:
        return False
    with session_scope(engine) as session:
        return repo.has_choices(session, store_id, raws[0].source_product_id)


def _save(
    raw: RawProduct,
    engine: Engine,
    ctx: CleaningContext,
    store_id: int,
    categories: dict[str, int],
    max_images: int,
    stats: RunStats,
    seen_urls: set[str],
) -> Outcome:
    url = raw.source_url
    try:
        with session_scope(engine) as session:
            repo.keep_choice_row(session, store_id, raw)
            url = raw.source_url
            seen_urls.add(url)
            if raw.extra.get("first_variant"):
                repo.adopt_single_row(
                    session, store_id, raw.extra.get("handle"), raw.source_product_id
                )
            if repo.save_raw(session, store_id, raw):
                stats.raw_added += 1
            override = repo.manual_category_slug(session, store_id, raw.source_product_id)
            try:
                product = clean(raw, ctx, category_override=override)
            except RecordRejected as exc:  # the raw record is kept; no product row is written
                stats.rejected += 1
                stats.reject_reasons.update(exc.reasons)
                return Outcome("rejected", url, raw.title, ", ".join(exc.reasons))
            saved = repo.save_product(session, store_id, product, categories, max_images)
    except SQLAlchemyError as exc:
        seen_urls.add(url)
        stats.errors += 1
        return Outcome("error", url, raw.title, f"database error: {str(exc).splitlines()[0]}")
    except Exception as exc:  # noqa: BLE001 - a surprise in cleaning or saving costs one product,
        stats.errors += 1  # never the whole run and its log
        return Outcome("error", url, raw.title, f"{exc.__class__.__name__}: {exc}")

    setattr(stats, saved.action, getattr(stats, saved.action) + 1)
    stats.flagged += product.needs_review
    stats.images_added += saved.images_added
    stats.images_removed += saved.images_removed
    stats.model_refresh_flagged += saved.model_refresh_flagged
    stats.held += bool(saved.held)
    detail = ", ".join(saved.changed) if saved.action == "updated" else ""
    reasons = product.review_reasons + [f"change_held:{w}" for w in saved.held]
    if reasons:
        detail = (detail + " | " if detail else "") + "review: " + ", ".join(reasons)
    return Outcome(saved.action, url, product.title, detail)


# ---------------------------------------------------------------------------- reclean


@dataclass
class RecleanStats:
    processed: int = 0
    updated: int = 0
    unchanged: int = 0
    rejected: int = 0
    errors: int = 0
    flagged: int = 0


def reclean_store(
    *,
    engine: Engine,
    store_slug: str,
    ctx: CleaningContext,
    max_images: int,
    progress: Progress | None = None,
    source_product_ids: list[str] | None = None,
) -> RecleanStats:
    """Re-run cleaning, validation and saving over the stored raw records. No page is fetched
    and `last_scraped_at` is left alone. Manual dimensions, manual categories and 3D fields stay
    protected. `source_product_ids` limits it to those products."""
    emit = progress or (lambda outcome: None)
    stats = RecleanStats()
    with session_scope(engine) as session:
        store_id = repo.get_store(session, store_slug).id
        categories = repo.category_ids(session, needed=ctx.categories)
        replaced = repo.split_handles(session, store_id)
        stmt = select(RawProductRow).where(RawProductRow.store_id == store_id)
        if source_product_ids is not None:
            stmt = stmt.where(RawProductRow.source_product_id.in_(source_product_ids))
        latest = session.scalars(
            stmt.distinct(RawProductRow.source_product_id).order_by(
                RawProductRow.source_product_id,
                RawProductRow.fetched_at.desc(),
                RawProductRow.id.desc(),
            )
        ).all()
        # the record from before colours and sizes were split would come back as one more product
        records = [
            (row.source_url, row.payload) for row in latest if row.source_product_id not in replaced
        ]

    for url, payload in records:
        stats.processed += 1
        try:
            raw = RawProduct.model_validate(payload)
            with session_scope(engine) as session:
                override = repo.manual_category_slug(session, store_id, raw.source_product_id)
                product = clean(raw, ctx, category_override=override)
                saved = repo.save_product(
                    session, store_id, product, categories, max_images, touch_scraped_at=False
                )
        except RecordRejected as exc:
            stats.rejected += 1
            emit(Outcome("rejected", url, detail=", ".join(exc.reasons)))
            continue
        except (SQLAlchemyError, ValueError) as exc:
            stats.errors += 1
            emit(Outcome("error", url, detail=str(exc).splitlines()[0]))
            continue
        if saved.action == "new":  # a raw record whose product row never existed
            stats.updated += 1
        else:
            setattr(stats, saved.action, getattr(stats, saved.action) + 1)
        stats.flagged += product.needs_review
        emit(Outcome(saved.action, url, product.title, ", ".join(saved.changed)))
    return stats


def store_exists(engine: Engine, slug: str) -> bool:
    with session_scope(engine) as session:
        return session.scalar(select(Store.id).where(Store.slug == slug)) is not None
