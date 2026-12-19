"""Dry run: discover -> fetch -> extract -> clean, WITHOUT touching the database.

The real runner (saving, change detection, run logs) arrives in Sprint 4; this lets us see exactly
what a store adapter produces before anything is saved.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

from catalogue.adapters.base import BaseAdapter
from catalogue.cleaning import CleaningContext, RecordRejected, clean
from catalogue.core.fetcher import Fetcher, FetchError, RobotsUnavailable, StoreBlocked
from catalogue.core.logging import event, get_logger
from catalogue.schema import CleanProduct, RawProduct

log = get_logger("dryrun")


@dataclass
class DryRunItem:
    url: str
    raw: RawProduct | None = None
    product: CleanProduct | None = None
    rejected: list[str] | None = None  # hard failures
    error: str | None = None  # fetch/parse problem

    @property
    def status(self) -> str:
        if self.error:
            return "error"
        if self.rejected:
            return "rejected"
        return "review" if self.product and self.product.needs_review else "ok"


def dry_run(
    adapter: BaseAdapter, fetcher: Fetcher, ctx: CleaningContext, *, limit: int | None = 5
) -> Iterator[DryRunItem]:
    """Yield one DryRunItem per product, as soon as it is processed."""
    urls = adapter.discover_product_urls(fetcher, limit=limit)
    while True:
        try:
            url = next(urls)
        except StopIteration:
            return
        except FetchError as exc:  # e.g. robots.txt forbids the collection page
            yield DryRunItem(url=exc.url, error=f"discovery failed: {exc}")
            return
        item = DryRunItem(url=url)
        try:
            extract_all = getattr(adapter, "extract_all", None)
            raws = extract_all(url, fetcher) if extract_all else [adapter.extract(url, fetcher)]
            for raw in raws[:-1]:  # the last one is yielded below, with any other problem
                yield _cleaned(DryRunItem(url=raw.source_url, raw=raw), ctx)
            item = _cleaned(DryRunItem(url=raws[-1].source_url, raw=raws[-1]), ctx)
        except (StoreBlocked, RobotsUnavailable) as exc:
            item.error = str(exc)
            yield item
            return
        except FetchError as exc:
            item.error = str(exc)
        except Exception as exc:  # noqa: BLE001 - one broken page must not stop the run
            item.error = f"{exc.__class__.__name__}: {exc}"
            event(log, "unexpected error", url=url, problem=item.error)
        yield item


def _cleaned(item: DryRunItem, ctx: CleaningContext) -> DryRunItem:
    assert item.raw is not None
    try:
        item.product = clean(item.raw, ctx)
    except RecordRejected as exc:
        item.rejected = exc.reasons
    return item


def summarize(items: list[DryRunItem]) -> dict[str, object]:
    reasons: Counter[str] = Counter()
    for item in items:
        if item.product:
            reasons.update(r.split(":", 1)[0] for r in item.product.review_reasons)
        if item.rejected:
            reasons.update(f"REJECTED:{r}" for r in item.rejected)
    return {
        "total": len(items),
        "ok": sum(i.status == "ok" for i in items),
        "needs_review": sum(i.status == "review" for i in items),
        "rejected": sum(i.status == "rejected" for i in items),
        "errors": sum(i.status == "error" for i in items),
        "reasons": dict(reasons.most_common()),
    }
