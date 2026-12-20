"""Where an unfinished run stopped (table scrape_progress): one place per store and scope."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, delete, select
from sqlalchemy.dialects.postgresql import insert

from catalogue.db.models import ScrapeProgress, Store
from catalogue.db.session import session_scope

# An older place is dropped: half a sweep from last week and half from today is not one picture of a store.
KEEP_FOR = timedelta(days=2)


class RunProgress:
    """`scope` says what is being read ("all", "category:sofas"): a run continues only its own kind."""

    def __init__(self, engine: Engine, store_slug: str, scope: str):
        self._engine, self._store, self._scope = engine, store_slug, scope

    def _where(self):
        store = select(Store.id).where(Store.slug == self._store).scalar_subquery()
        return (ScrapeProgress.store_id == store) & (ScrapeProgress.scope == self._scope)

    def load(self) -> dict[str, Any]:
        with session_scope(self._engine) as session:
            row = session.scalar(select(ScrapeProgress).where(self._where()))
            if row is None or row.started_at < datetime.now(UTC) - KEEP_FOR:
                return {}
            return dict(row.state)

    def save(self, state: dict[str, Any]) -> None:
        now = datetime.now(UTC)
        with session_scope(self._engine) as session:
            store_id = session.scalar(select(Store.id).where(Store.slug == self._store))
            row = session.get(ScrapeProgress, (store_id, self._scope))
            if row is not None and row.started_at < now - KEEP_FOR:
                session.delete(row)
                session.flush()
            session.execute(
                insert(ScrapeProgress)
                .values(store_id=store_id, scope=self._scope, state=state, updated_at=now)
                .on_conflict_do_update(
                    index_elements=["store_id", "scope"], set_={"state": state, "updated_at": now}
                )
            )

    def clear(self) -> None:
        with session_scope(self._engine) as session:
            session.execute(delete(ScrapeProgress).where(self._where()))
