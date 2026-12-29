"""What a run tells another program: one JSON object per line on standard output (`scrape --events`).

    {"event": "start", "store": "habitt", "scope": "the whole store", "pause_seconds": 10}
    {"event": "request", "number": 3}
    {"event": "product", "kind": "updated", "title": "...", "url": "...", "detail": "price", "counts": {"new": 0, ...}}
    {"event": "end", "status": "success", "run_id": 12, "counts": {...}, "notes": [...], "requests": 38}
    {"event": "error", "message": "..."}

`end` or `error` is the last line. A run is stopped by a file (`stop_file`): it ends before its next request, everything it
has read is saved, and the same command goes on from there.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from catalogue.core.runner import Outcome, RunStats

COUNTS = ("products", "new", "updated", "unchanged", "rejected", "errors", "flagged", "held")


def stop_file(folder: Path, store: str) -> Path:
    return folder / f"{re.sub(r'[^a-z0-9_-]', '_', store.casefold())}.stop"


def ask_to_stop(folder: Path, store: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = stop_file(folder, store)
    path.write_text("stop\n", encoding="utf-8")
    return path


def stopper(folder: Path, store: str) -> Callable[[], bool]:
    """For the fetcher: has somebody asked this run to stop?"""
    return stop_file(folder, store).exists


def forget_stop(folder: Path, store: str) -> None:
    """A request from before this run, or for one that has ended, does not count. Only for the run that has the store's gate:
    the request may be meant for another one."""
    stop_file(folder, store).unlink(missing_ok=True)


class EventLines:
    def __init__(self, out: TextIO | None = None):
        self._out = out or sys.stdout

    def say(self, event: str, **more: Any) -> None:
        self._out.write(
            json.dumps({"event": event, **more}, ensure_ascii=False, default=str) + "\n"
        )
        self._out.flush()  # whoever reads it wants to see it now

    def request(self, number: int) -> None:
        self.say("request", number=number)

    def product(self, stats: RunStats) -> Callable[[Outcome], None]:
        def tell(outcome: Outcome) -> None:
            self.say("product", kind=outcome.kind, title=outcome.title, url=outcome.url, detail=outcome.detail, counts=counts(stats))  # fmt: skip

        return tell


def counts(stats: RunStats) -> dict[str, int]:
    return {name: getattr(stats, name) for name in COUNTS}
