"""Seed behaviour on a real PostgreSQL test database."""

from sqlalchemy import func, select

from catalogue.db.models import Category, CategoryDefault, Store
from catalogue.db.session import session_scope
from catalogue.seed import run_seed


def counts(session):
    return (
        session.scalar(select(func.count()).select_from(Store)),
        session.scalar(select(func.count()).select_from(Category)),
        session.scalar(select(func.count()).select_from(CategoryDefault)),
    )


def test_seed_creates_stores_categories_defaults(db, config_dir):
    with session_scope(db) as s:
        summary = run_seed(s, config_dir)
    with session_scope(db) as s:
        assert counts(s) == (summary.stores, summary.categories, summary.defaults)
        # (only the 20 leaf categories have a default size; room-level parents do not)
        sofas = s.scalar(select(Category).where(Category.slug == "sofa"))
        assert sofas.placement_type == "floor"
        assert sofas.parent.slug == "living-room"
        assert (
            s.scalar(select(Category.placement_type).where(Category.slug == "wall_art")) == "wall"
        )
        assert (
            s.scalar(select(Category.placement_type).where(Category.slug == "ceiling_light"))
            == "ceiling"
        )
        room = s.scalar(select(Category).where(Category.slug == "bedroom"))
        assert room.parent_id is None and room.placement_type is None


def test_seed_is_idempotent(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)
    with session_scope(db) as s:
        first = counts(s)
        first_ids = dict(s.execute(select(Category.slug, Category.id)).all())
    with session_scope(db) as s:
        run_seed(s, config_dir)
        run_seed(s, config_dir)
    with session_scope(db) as s:
        assert counts(s) == first
        assert dict(s.execute(select(Category.slug, Category.id)).all()) == first_ids  # ids stable


def test_seed_updates_changed_values_without_duplicating(db, config_dir, tmp_path):
    import shutil

    cfg = tmp_path / "config"
    shutil.copytree(config_dir, cfg)
    with session_scope(db) as s:
        run_seed(s, cfg)

    defaults = (cfg / "category_defaults.yaml").read_text()
    (cfg / "category_defaults.yaml").write_text(
        defaults.replace(
            "sofa:              {width_cm: 200", "sofa:              {width_cm: 210"
        )
    )
    with session_scope(db) as s:
        run_seed(s, cfg)
    with session_scope(db) as s:
        width = s.scalar(
            select(CategoryDefault.width_cm).join(Category).where(Category.slug == "sofa")
        )
        assert float(width) == 210.0
        assert s.scalar(select(func.count()).select_from(CategoryDefault)) == 31
