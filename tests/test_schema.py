"""Schema: migration matches the models, constraints and defaults behave as designed."""

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from catalogue.db.models import Base


def add_store(conn, slug="habitt"):
    return conn.execute(
        text(
            "INSERT INTO stores (slug, name, base_url) VALUES (:s, :s, 'https://x.test') RETURNING id"
        ),
        {"s": slug},
    ).scalar_one()


def add_product(conn, store_id, sid="p1", **extra):
    cols = {
        "store_id": store_id,
        "source_product_id": sid,
        "source_url": "https://x.test/p",
        "title": "Test sofa",
        "product_url": "https://x.test/p",
        **extra,
    }
    names = ", ".join(cols)
    values = ", ".join(f":{k}" for k in cols)
    return conn.execute(
        text(f"INSERT INTO products ({names}) VALUES ({values}) RETURNING id"), cols
    ).scalar_one()


def test_migration_matches_models(engine):
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"compare_type": True})
        assert compare_metadata(ctx, Base.metadata) == []


def test_pg_trgm_extension_installed(engine):
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM pg_extension WHERE extname='pg_trgm'")).scalar()
            == 1
        )


def test_all_expected_tables_exist(engine):
    with engine.connect() as conn:
        names = {
            r[0]
            for r in conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))
        }
    assert {
        "stores",
        "categories",
        "store_category_map",
        "category_defaults",
        "raw_products",
        "products",
        "product_images",
        "scrape_runs",
    } <= names


def test_product_defaults(db):
    with db.begin() as conn:
        pid = add_product(conn, add_store(conn))
        row = conn.execute(text("SELECT * FROM products WHERE id=:i"), {"i": pid}).mappings().one()
    assert row["currency"] == "PKR"
    assert row["is_active"] is True
    assert row["needs_review"] is False
    assert row["review_reasons"] == []
    assert row["attributes"] == {}
    assert row["model_status"] == "needs_model"
    assert row["model3d_url"] is None
    assert row["needs_model_refresh"] is False
    assert row["first_seen_at"] is not None


def test_product_unique_per_store_and_source_id(db):
    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            sid = add_store(conn)
            add_product(conn, sid, "same")
            add_product(conn, sid, "same")
    with db.begin() as conn:  # same source id in a DIFFERENT store is allowed
        a, b = add_store(conn, "a"), add_store(conn, "b")
        add_product(conn, a, "same")
        add_product(conn, b, "same")


@pytest.mark.parametrize(
    "column,bad",
    [
        ("placement_type", "ceilng"),
        ("dimension_source", "guess"),
        ("dimension_confidence", "very-high"),
        ("model_status", "done"),
    ],
)
def test_check_constraints_reject_bad_values(db, column, bad):
    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            add_product(conn, add_store(conn), **{column: bad})


def test_negative_price_rejected(db):
    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            add_product(conn, add_store(conn), price=-1)


def test_valid_dimension_metadata_accepted(db):
    with db.begin() as conn:
        add_product(
            conn,
            add_store(conn),
            width_cm=200.5,
            depth_cm=90,
            height_cm=85,
            dimension_source="category_default",
            dimension_confidence="low",
            placement_type="floor",
            needs_review=True,
        )


def test_images_unique_and_single_primary(db):
    def img(conn, pid, h, primary=False):
        conn.execute(
            text(
                "INSERT INTO product_images (product_id, source_url, source_url_hash, is_primary) "
                "VALUES (:p, 'u', :h, :pr)"
            ),
            {"p": pid, "h": h, "pr": primary},
        )

    with db.begin() as conn:
        pid = add_product(conn, add_store(conn))
        img(conn, pid, "h1", True)
        img(conn, pid, "h2", False)
    with pytest.raises(IntegrityError):  # same source image twice for one product
        with db.begin() as conn:
            img(conn, pid, "h1")
    with pytest.raises(IntegrityError):  # two primary images for one product
        with db.begin() as conn:
            img(conn, pid, "h3", True)


def test_deleting_product_deletes_its_images(db):
    with db.begin() as conn:
        pid = add_product(conn, add_store(conn))
        conn.execute(
            text(
                "INSERT INTO product_images (product_id, source_url, source_url_hash) "
                "VALUES (:p, 'u', 'h')"
            ),
            {"p": pid},
        )
        conn.execute(text("DELETE FROM products WHERE id=:p"), {"p": pid})
        assert conn.execute(text("SELECT count(*) FROM product_images")).scalar() == 0


def test_scrape_run_status_check_and_defaults(db):
    with db.begin() as conn:
        sid = add_store(conn)
        row = conn.execute(
            text(
                "INSERT INTO scrape_runs (store_id) VALUES (:s) RETURNING status, products_new, urls_found"
            ),
            {"s": sid},
        ).one()
        assert tuple(row) == ("running", 0, 0)
    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(
                text("INSERT INTO scrape_runs (store_id, status) VALUES (:s, 'broken')"), {"s": sid}
            )


def test_trigram_title_search_works(db):
    with db.begin() as conn:
        sid = add_store(conn)
        add_product(conn, sid, "a", title="Modern Fabric Sofa Three Seater")
        add_product(conn, sid, "b", title="Wooden Dining Chair")
        hits = (
            conn.execute(text("SELECT source_product_id FROM products WHERE title % 'fabrik sofa'"))
            .scalars()
            .all()
        )
    assert hits == ["a"]
