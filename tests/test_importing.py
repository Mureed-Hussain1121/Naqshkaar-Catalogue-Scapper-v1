"""A teammate's dump: restored apart, read with our rules, and never over something newer."""

import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from typer.testing import CliRunner

from catalogue.config import get_settings
from catalogue.db import repository as repo
from catalogue.db.models import Base, Category, Product, Store
from catalogue.db.models import RawProduct as RawRow
from catalogue.db.session import session_scope
from catalogue.importing import (
    CONTAINER,
    DumpError,
    dump_kind,
    merge,
    restored,
    restricted_script,
)
from catalogue.schema import RawProduct
from catalogue.seed import run_seed
from conftest import _ensure_database

NOW = datetime.now(UTC)
OLD, NEWER = NOW - timedelta(days=9), NOW - timedelta(days=1)


def record(handle="noor-sofa", price="Rs. 45,999", **over) -> RawProduct:
    values = {
        "store_slug": "habitt",
        "source_url": f"https://habitt.com/products/{handle}",
        "source_product_id": handle,
        "title": "Noor Sofa",
        "price_raw": price,
        "category_path": ["Sofas"],
        "image_urls": ["https://habitt.com/cdn/shop/files/noor.jpg?v=1"],
        "spec_table": {"Dimensions": "200 W x 90 D x 80 H cm"},
    }
    return RawProduct(**{**values, **over})


@pytest.fixture
def ours(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
    return db


@pytest.fixture
def theirs(test_url, config_dir):
    """The teammate's catalogue: the same tables, in a database of its own."""
    url = make_url(test_url)
    url = url.set(database=f"{url.database}_theirs")
    _ensure_database(url.render_as_string(hide_password=False))
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
        conn.execute(text("CREATE EXTENSION pg_trgm"))
    Base.metadata.create_all(engine)
    with session_scope(engine) as s:
        run_seed(s, config_dir)
    yield engine
    engine.dispose()


def have(engine, raw: RawProduct, when, store="habitt", payload=None):
    with session_scope(engine) as s:
        store_id = repo.get_store(s, store).id
        repo.save_raw(s, store_id, raw, fetched_at=when)
        if payload is not None:
            s.flush()
            s.scalars(select(RawRow).order_by(RawRow.id.desc())).first().payload = payload


def take(theirs, ours, config_dir, **kw):
    return merge(theirs, ours, config_dir, max_images=6, **kw)


def products(engine) -> dict[str, Product]:
    with session_scope(engine) as s:
        found = {p.source_product_id: p for p in s.scalars(select(Product))}
        s.expunge_all()
        return found


def test_their_record_is_cleaned_by_our_rules_and_dated_when_they_read_it(ours, theirs, config_dir):
    have(theirs, record(), NEWER)
    result = take(theirs, ours, config_dir)
    assert result.counts["new"] == 1
    sofa = products(ours)["noor-sofa"]
    assert (sofa.price, sofa.width_cm, sofa.last_scraped_at) == (D("45999.00"), D("200.0"), NEWER)
    with session_scope(ours) as s:
        assert s.scalar(select(RawRow.fetched_at)) == NEWER
    assert take(theirs, ours, config_dir).counts["ours_is_newer"] == 1  # twice changes nothing


def test_a_newer_record_updates_ours_and_an_older_or_equal_one_never_does(ours, theirs, config_dir):
    have(theirs, record(price="Rs. 45,999"), OLD)
    take(theirs, ours, config_dir)
    before = products(ours)["noor-sofa"]
    have(theirs, record(price="Rs. 39,999"), NEWER)
    assert take(theirs, ours, config_dir).counts["updated"] == 1
    after = products(ours)["noor-sofa"]
    assert (after.id, after.price) == (before.id, D("39999.00"))  # the same product, not a copy

    with session_scope(ours) as s:  # now we read it ourselves, after them
        s.scalar(select(Product)).last_scraped_at = NOW
        s.scalar(select(Product)).price = D("41000.00")
    result = take(theirs, ours, config_dir)
    assert (result.counts["ours_is_newer"], result.counts["updated"]) == (1, 0)
    assert products(ours)["noor-sofa"].price == D("41000.00")


def test_a_product_of_ours_without_a_date_is_kept(ours, theirs, config_dir):
    have(theirs, record(), OLD)
    take(theirs, ours, config_dir)
    with session_scope(ours) as s:
        s.scalar(select(Product)).last_scraped_at = None
    have(theirs, record(price="Rs. 1,000"), NEWER)
    assert take(theirs, ours, config_dir).counts["ours_is_newer"] == 1


def test_their_one_row_does_not_come_back_beside_our_colours_and_their_colours_neither(
    ours, theirs, config_dir
):
    """The page decides, not the id: they may have split it into colours where we have not."""
    red = record(
        source_url="https://habitt.com/products/noor-sofa?variant=1",
        source_product_id="noor-sofa~1",
        variant_label="Red",
    )
    have(ours, red, OLD)
    with session_scope(ours) as s:
        run = repo.get_store(s, "habitt").id
        s.add(
            Product(
                store_id=run, source_product_id="noor-sofa~1", source_url=red.source_url,
                product_url=red.source_url, title="Noor Sofa (Red)", price=D(1), last_scraped_at=OLD,
            )
        )  # fmt: skip
    have(theirs, record(), NEWER)  # newer, but from before the split
    assert take(theirs, ours, config_dir).counts["ours_is_newer"] == 1
    assert set(products(ours)) == {"noor-sofa~1"}


def test_a_fast_clock_on_their_side_does_not_outrank_our_next_run(ours, theirs, config_dir):
    have(theirs, record(), NOW + timedelta(days=400))
    take(theirs, ours, config_dir)
    assert products(ours)["noor-sofa"].last_scraped_at <= datetime.now(UTC)


@pytest.mark.parametrize(
    "change",
    [
        {"store_slug": "interwood"},
        {"source_url": "https://habitt.com.evil.test/products/noor-sofa"},
        {"source_url": "https://habitt.com/pages/noor-sofa"},
        {"source_product_id": "another-sofa"},
        {"image_urls": ["https://evil.test/a.jpg"]},
        {"image_urls": ["http://habitt.com/a.jpg"]},
        {"unknown_field": 1},
    ],
)
def test_a_record_that_is_not_of_this_store_or_not_our_shape_is_left_out(
    ours, theirs, config_dir, change
):
    have(theirs, record(), NEWER, payload=record().model_dump(mode="json") | change)
    result = take(theirs, ours, config_dir)
    assert result.counts["unusable"] == 1 and products(ours) == {}
    # its page is still a product link a person can have read
    assert result.links["habitt"] == ["# https://habitt.com/products/noor-sofa <category>"]


def test_product_links_without_a_record_become_lines_for_pages(ours, theirs, config_dir):
    have(theirs, record(), NEWER)
    with session_scope(theirs) as s:
        store_id = repo.get_store(s, "habitt").id
        king = s.scalar(select(Category.id).where(Category.slug == "bed_king"))
        for n, (url, category) in enumerate(
            [
                ("https://habitt.com/products/a-bed?variant=3", king),
                ("https://habitt.com/products/a-bed?variant=4", king),
                ("https://habitt.com/products/a-thing", None),
                ("https://habitt.com/products/noor-sofa", None),  # its record was taken
                ("https://other.test/products/x", king),
            ]
        ):
            s.add(
                Product(
                    store_id=store_id, source_product_id=str(n), source_url=url, product_url=url,
                    title="T", price=D(1), category_id=category,
                )
            )  # fmt: skip
    lines = take(theirs, ours, config_dir).links["habitt"]
    assert lines == [
        "https://habitt.com/products/a-bed Beds",
        "# https://habitt.com/products/a-thing <category>",
    ]


def test_a_dry_run_changes_nothing_and_unknown_or_forbidden_stores_are_left_out(
    ours, theirs, forbidden_config
):
    have(theirs, record(), NEWER)
    with session_scope(theirs) as s:
        s.add(Store(slug="daraz", name="Daraz", base_url="https://daraz.pk"))
    have(theirs, record(store_slug="daraz"), NEWER, store="daraz")
    have(theirs, record(store_slug="interwood"), NEWER, store="interwood")
    result = take(theirs, ours, forbidden_config, dry_run=True)
    assert (result.counts["would_import"], result.counts["other_store"]) == (1, 2)
    assert len(result.notes) == 2
    with session_scope(ours) as s:
        assert s.scalar(select(func.count()).select_from(RawRow)) == 0


def test_a_dump_of_something_else_is_refused(ours, theirs, config_dir):
    with theirs.begin() as conn:
        conn.execute(text("DROP TABLE raw_products"))
    with pytest.raises(DumpError, match="not our catalogue"):
        take(theirs, ours, config_dir)


# ------------------------------------------------------------------ the file itself


def test_what_a_file_is_comes_from_its_bytes(tmp_path):
    def kind(data: bytes) -> str:
        path = tmp_path / "x.dump"
        path.write_bytes(data)
        return dump_kind(path)

    assert kind(b"PGDMP\x01\x10") == "custom"
    assert kind(b"toc.dat".ljust(257, b"\0") + b"ustar\x0000") == "tar"
    assert kind(b"--\n-- PostgreSQL database dump\n") == "sql"
    with pytest.raises(DumpError, match="unpack"):
        kind(b"\x1f\x8b\x08")
    with pytest.raises(DumpError, match="pg_dump"):
        kind(b"\x00\x01\x02")
    with pytest.raises(DumpError, match="pg_dump"):
        kind(b"")


def test_a_plain_dump_cannot_leave_psqls_restricted_mode(tmp_path):
    old, new = tmp_path / "a.sql", tmp_path / "b.sql"
    old.write_bytes(b"\\restrict abc\nSELECT 1;\n\\unrestrict abc\n\\! echo hi\n")
    restricted_script(old, new)
    first, *rest = new.read_bytes().splitlines()
    assert first.startswith(b"\\restrict ") and first != b"\\restrict abc"
    assert rest == [b"SELECT 1;", b"\\! echo hi"]  # psql refuses the last one: see below


def _container_runs() -> bool:
    if not shutil.which("docker"):
        return False
    seen = subprocess.run(
        ["docker", "exec", CONTAINER, "pg_dump", "--version"], capture_output=True, check=False
    )
    return seen.returncode == 0


needs_container = pytest.mark.skipif(not _container_runs(), reason="the database container is off")


def left_behind(engine) -> list[str]:
    with engine.connect() as conn:
        return list(
            conn.scalars(
                text("SELECT datname FROM pg_database WHERE datname LIKE 'catalogue_imp%'")
            )
        ) + list(
            conn.scalars(text("SELECT rolname FROM pg_roles WHERE rolname LIKE 'catalogue_imp%'"))
        )


@needs_container
@pytest.mark.parametrize("options", [["-Fc"], ["-Ft"], ["-Fp"]])
def test_a_real_dump_goes_through_the_command(
    ours, theirs, test_url, tmp_path, monkeypatch, options
):
    from catalogue.cli import app

    have(theirs, record(), NEWER)
    url = make_url(test_url)
    made = subprocess.run(
        ["docker", "exec", CONTAINER, "pg_dump", "-U", url.username, *options, theirs.url.database],
        capture_output=True, check=True,
    )  # fmt: skip
    path = tmp_path / "theirs.dump"
    path.write_bytes(made.stdout)
    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()
    before = left_behind(ours)
    done = CliRunner().invoke(app, ["import-dump", str(path), "--links", str(tmp_path / "links")])
    assert done.exit_code == 0, done.output
    assert "1 new" in done.output
    assert set(products(ours)) == {"noor-sofa"}
    assert left_behind(ours) == before  # the copy and its role are gone


@needs_container
@pytest.mark.parametrize(
    ("script", "said"),
    [
        (b"\\! echo hi\n", "restricted"),
        (b"COPY (SELECT 1) TO PROGRAM 'true';\n", "denied"),
        (b"CREATE ROLE other SUPERUSER;\n", "denied"),
        (b"SELECT nothing;\n", "nothing"),
    ],
)
def test_a_dump_that_tries_more_than_tables_is_stopped(ours, test_url, tmp_path, script, said):
    path = tmp_path / "bad.sql"
    path.write_bytes(b"-- a dump\n" + script)
    before = left_behind(ours)
    with pytest.raises(DumpError, match=said), restored(path, test_url):
        pass
    assert left_behind(ours) == before
