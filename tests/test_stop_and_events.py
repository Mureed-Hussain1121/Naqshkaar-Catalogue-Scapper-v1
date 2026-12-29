"""A run can be watched and ended by another program, and it survives being cut off at any point."""

import io
import json

import pytest
from sqlalchemy import text

from catalogue.core import runner
from catalogue.core.events import EventLines, ask_to_stop, forget_stop, stop_file, stopper
from catalogue.db import progress as places
from test_storefront import SOFAS, api, rows, shop  # noqa: F401 - a fixture


def test_a_run_ends_before_its_next_request_and_goes_on_from_there(shop):
    asked = {"stop": False}
    seen = []

    def stop():
        return asked["stop"]

    original = runner._save

    def save(*args, **kw):
        seen.append(1)
        asked["stop"] = (
            len(seen) >= 2
        )  # a person presses Stop while the first answer is being saved
        return original(*args, **kw)

    runner._save = save
    try:
        first = shop(stop=stop)
    finally:
        runner._save = original
    assert first.status == "stopped" and first.deactivated == 0
    assert len(shop.site.asked) == 1 and first.stats.urls_found == 2  # the whole answer was saved
    assert rows(shop.db, "SELECT status FROM scrape_runs ORDER BY id") == [{"status": "stopped"}]
    shop.site.asked.clear()
    rest = shop()
    assert [a["after"] for a in shop.site.asked] == ["2", "4"] and rest.status == "success"
    assert rows(shop.db, "SELECT count(*) AS n FROM products")[0]["n"] == 13


def test_the_pause_between_requests_is_kept_in_small_steps_so_stopping_is_quick():
    from storefront_site import FakeStorefront, make_fetcher

    calls = []
    fetcher = make_fetcher(FakeStorefront({}), stop=lambda: len(calls) > 3 and True)
    fetcher._sleep = calls.append
    from catalogue.core.fetcher import RunStopped

    with pytest.raises(RunStopped):
        fetcher._pause(60, "https://habitt.com/")
    assert calls == [2, 2, 2, 2]
    calls.clear()
    make = make_fetcher(FakeStorefront({}), stop=lambda: False)
    make._sleep = calls.append
    make._pause(7, "https://habitt.com/")
    assert sum(calls) == 7  # never shorter


def test_a_stop_from_before_the_run_does_not_count(tmp_path):
    ask_to_stop(tmp_path, "habitt")
    stop = stopper(tmp_path, "habitt")
    assert (
        stop()
    )  # only the run that has the store's gate may forget it: it can be meant for another run
    forget_stop(tmp_path, "habitt")
    assert not stop()
    ask_to_stop(tmp_path, "habitt")
    assert stop() and stop_file(tmp_path, "../x").parent == tmp_path


def test_the_command_says_what_happens_line_by_line(shop, test_url, monkeypatch):
    from typer.testing import CliRunner

    from catalogue import cli
    from catalogue.config import get_settings
    from storefront_site import make_fetcher

    monkeypatch.setenv("DATABASE_URL", test_url)
    monkeypatch.setenv("SCRAPE_SOURCE", "api")
    get_settings.cache_clear()
    monkeypatch.setattr(
        cli,
        "build_fetcher",
        lambda delay=None, cache=None, **options: make_fetcher(shop.site, **options),
    )
    done = CliRunner().invoke(
        cli.app, ["scrape", "habitt", "--all", "--category", "Sofas", "--events"]
    )
    said = [json.loads(line) for line in done.stdout.strip().splitlines()]
    assert said[0]["event"] == "start" and said[0]["store"] == "habitt"
    assert [e["number"] for e in said if e["event"] == "request"] == [1, 2, 3, 4]
    products = [e for e in said if e["event"] == "product"]
    assert len(products) == 13 and products[-1]["counts"]["products"] == 13 and products[0]["title"]
    assert (
        said[-1]["event"] == "end" and said[-1]["status"] == "success" and said[-1]["requests"] == 4
    )
    failed = CliRunner().invoke(cli.app, ["scrape", "nowhere", "--all", "--events"])
    assert failed.exit_code == 2


def test_events_are_one_line_each_whatever_is_in_them():
    out = io.StringIO()
    EventLines(out).say("product", title="A\nB “ü”", detail=None)
    assert out.getvalue().count("\n") == 1 and json.loads(out.getvalue())["title"] == "A\nB “ü”"


# ---------------------------------------------------------------- it survives anything


class Killed(BaseException):
    """The computer went off."""


class Breaker:
    """Counts every step of a run (each request, and each transaction before and after it is kept) and ends the program at
    one of them. After that nothing works any more, not even writing down that it failed."""

    def __init__(self, at=None):
        self.at, self.count, self.dead = at, 0, False

    def step(self, *_):
        if self.dead:
            raise Killed
        self.count += 1
        if self.count == self.at:
            self.dead = True
            raise Killed

    def scope(self, real):
        from contextlib import contextmanager

        @contextmanager
        def session_scope(engine=None):
            self.step()  # before anything of it is written
            with real(engine) as session:
                yield session
                self.step()  # written, and not kept yet
            self.step()  # kept

        return session_scope


COLUMNS = (
    "source_product_id, source_url, title, price, in_stock, width_cm, depth_cm, height_cm, review_reasons, needs_review, is_active, "
    "attributes, components, line_id, variant_label, model_status, needs_model_refresh"
)


def picture(db):
    """Everything the run is for, without the times and the numbers that rows got."""
    return {
        "products": rows(db, f"SELECT {COLUMNS} FROM products ORDER BY source_product_id"),
        "images": rows(db, "SELECT p.source_product_id, i.source_url, i.position, i.is_primary FROM product_images i JOIN products p "
                           "ON p.id = i.product_id ORDER BY 1, 3"),
        "raw": rows(db, "SELECT source_product_id, content_hash, count(*) AS n FROM raw_products GROUP BY 1, 2 ORDER BY 1, 2"),
        "place": rows(db, "SELECT * FROM scrape_progress"),
        "running": rows(db, "SELECT count(*) AS n FROM scrape_runs WHERE status = 'running'"),
    }  # fmt: skip


@pytest.fixture
def small(shop):
    """Three products of the store; a price goes up, a colour goes, a product goes, and a new one comes."""
    every = shop.site.collections[SOFAS]
    handles = ["billy-2-seater-sofa-1"]
    others = sorted(
        (p for p in every if p["handle"] not in handles), key=lambda p: len(p["variants"]["nodes"])
    )[:3]
    billy = next(p for p in every if p["handle"] == handles[0])
    shop.site.per_page = 1

    def before():
        import copy

        shop.site.collections[SOFAS] = copy.deepcopy([billy, others[0], others[1]])

    def after():
        before()
        import copy

        nodes = shop.site.collections[SOFAS]
        nodes[0]["variants"]["nodes"] = nodes[0]["variants"]["nodes"][:-1]
        for v in nodes[0]["variants"]["nodes"]:
            v["price"]["amount"] = str(float(v["price"]["amount"]) + 1000)
        nodes[1] = copy.deepcopy(others[2])

    def empty():
        with shop.db.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE products, product_images, raw_products, scrape_runs, scrape_progress RESTART IDENTITY CASCADE"
                )
            )

    shop.before, shop.after, shop.empty = before, after, empty
    return shop


def test_a_run_cut_off_at_any_step_leaves_the_next_one_to_the_same_result(small, monkeypatch):
    real_runner, real_place = runner.session_scope, places.session_scope

    def run(breaker=None):
        if breaker is None:
            return small()
        monkeypatch.setattr(runner, "session_scope", breaker.scope(real_runner))
        monkeypatch.setattr(places, "session_scope", breaker.scope(real_place))
        try:
            return small(on_request=breaker.step)
        finally:
            monkeypatch.setattr(runner, "session_scope", real_runner)
            monkeypatch.setattr(places, "session_scope", real_place)

    def start():
        small.empty()
        small.before()
        small()
        small.after()

    start()
    counting = Breaker()
    assert run(counting).status == "success"
    wanted, steps = picture(small.db), counting.count
    assert (
        steps > 30
        and wanted["place"] == []
        and {r["is_active"] for r in wanted["products"]} == {True, False}
    )
    for at in range(1, steps + 1):
        start()
        with pytest.raises(Killed):
            run(Breaker(at))
        result = run()
        assert result.status == "success", (at, result.notes)
        got = picture(small.db)
        for what, rows_ in wanted.items():
            assert got[what] == rows_, f"{what} differs after an end at step {at} of {steps}"
