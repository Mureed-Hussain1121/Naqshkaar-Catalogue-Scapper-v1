"""initial schema: all catalogue tables, indexes and the pg_trgm extension

Revision ID: 0001
Revises:
Create Date: 2026-11-24 06:42:24.439970
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # pg_trgm powers fast text search on product titles (ix_products_title_trgm below).
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        "categories",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("placement_type", sa.String(length=20), nullable=True),
        sa.CheckConstraint(
            "placement_type IS NULL OR placement_type IN ('floor', 'wall', 'ceiling', 'surface')",
            name=op.f("ck_categories_placement_type"),
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"], ["categories.id"], name=op.f("fk_categories_parent_id_categories")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_categories")),
        sa.UniqueConstraint("slug", name=op.f("uq_categories_slug")),
    )
    op.create_index(op.f("ix_categories_parent_id"), "categories", ["parent_id"], unique=False)
    op.create_table(
        "stores",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("base_url", sa.String(length=300), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stores")),
        sa.UniqueConstraint("slug", name=op.f("uq_stores_slug")),
    )
    op.create_table(
        "category_defaults",
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("width_cm", sa.Numeric(precision=6, scale=1), nullable=False),
        sa.Column("depth_cm", sa.Numeric(precision=6, scale=1), nullable=False),
        sa.Column("height_cm", sa.Numeric(precision=6, scale=1), nullable=False),
        sa.CheckConstraint(
            "width_cm > 0 AND depth_cm > 0 AND height_cm > 0",
            name=op.f("ck_category_defaults_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_category_defaults_category_id_categories"),
        ),
        sa.PrimaryKeyConstraint("category_id", name=op.f("pk_category_defaults")),
    )
    op.create_table(
        "products",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("store_id", sa.Integer(), nullable=False),
        sa.Column("source_product_id", sa.String(length=200), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("brand", sa.String(length=100), nullable=True),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("style", sa.String(length=100), nullable=True),
        sa.Column("color", sa.String(length=100), nullable=True),
        sa.Column("material", sa.String(length=100), nullable=True),
        sa.Column("price", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("currency", sa.String(length=3), server_default="PKR", nullable=False),
        sa.Column("in_stock", sa.Boolean(), nullable=True),
        sa.Column("width_cm", sa.Numeric(precision=6, scale=1), nullable=True),
        sa.Column("depth_cm", sa.Numeric(precision=6, scale=1), nullable=True),
        sa.Column("height_cm", sa.Numeric(precision=6, scale=1), nullable=True),
        sa.Column("dimension_source", sa.String(length=20), nullable=True),
        sa.Column("dimension_confidence", sa.String(length=10), nullable=True),
        sa.Column("placement_type", sa.String(length=20), nullable=True),
        sa.Column("needs_review", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "review_reasons",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("product_url", sa.Text(), nullable=False),
        sa.Column(
            "attributes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("model3d_url", sa.Text(), nullable=True),
        sa.Column(
            "model_status", sa.String(length=20), server_default="needs_model", nullable=False
        ),
        sa.Column(
            "needs_model_refresh", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_scraped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "dimension_confidence IS NULL OR dimension_confidence IN ('high', 'medium', 'low')",
            name=op.f("ck_products_dimension_confidence"),
        ),
        sa.CheckConstraint(
            "dimension_source IS NULL OR dimension_source IN ('scraped_spec', 'parsed_text', 'category_default', 'manual')",
            name=op.f("ck_products_dimension_source"),
        ),
        sa.CheckConstraint(
            "model_status IN ('needs_model', 'placeholder', 'generated', 'verified', 'failed')",
            name=op.f("ck_products_model_status"),
        ),
        sa.CheckConstraint(
            "placement_type IS NULL OR placement_type IN ('floor', 'wall', 'ceiling', 'surface')",
            name=op.f("ck_products_placement_type"),
        ),
        sa.CheckConstraint(
            "price IS NULL OR price >= 0", name=op.f("ck_products_price_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["category_id"], ["categories.id"], name=op.f("fk_products_category_id_categories")
        ),
        sa.ForeignKeyConstraint(
            ["store_id"], ["stores.id"], name=op.f("fk_products_store_id_stores")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_products")),
        sa.UniqueConstraint(
            "store_id", "source_product_id", name=op.f("uq_products_store_id_source_product_id")
        ),
    )
    op.create_index(
        "ix_products_attributes", "products", ["attributes"], unique=False, postgresql_using="gin"
    )
    op.create_index("ix_products_category_id", "products", ["category_id"], unique=False)
    op.create_index("ix_products_needs_review", "products", ["needs_review"], unique=False)
    op.create_index("ix_products_price", "products", ["price"], unique=False)
    op.create_index("ix_products_store_id", "products", ["store_id"], unique=False)
    op.create_index(
        "ix_products_title_trgm",
        "products",
        ["title"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    )
    op.create_table(
        "raw_products",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("store_id", sa.Integer(), nullable=False),
        sa.Column("source_product_id", sa.String(length=200), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["store_id"],
            ["stores.id"],
            name=op.f("fk_raw_products_store_id_stores"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_raw_products")),
    )
    op.create_index(
        "ix_raw_products_store_source",
        "raw_products",
        ["store_id", "source_product_id", "fetched_at"],
        unique=False,
    )
    op.create_table(
        "scrape_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("store_id", sa.Integer(), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="running", nullable=False),
        sa.Column("urls_found", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("products_new", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("products_updated", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("products_unchanged", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("products_failed", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("products_flagged", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'success', 'suspect', 'failed')",
            name=op.f("ck_scrape_runs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["store_id"],
            ["stores.id"],
            name=op.f("fk_scrape_runs_store_id_stores"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scrape_runs")),
    )
    op.create_index(op.f("ix_scrape_runs_store_id"), "scrape_runs", ["store_id"], unique=False)
    op.create_table(
        "store_category_map",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("store_id", sa.Integer(), nullable=False),
        sa.Column("store_category_path", sa.String(length=300), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_store_category_map_category_id_categories"),
        ),
        sa.ForeignKeyConstraint(
            ["store_id"],
            ["stores.id"],
            name=op.f("fk_store_category_map_store_id_stores"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_store_category_map")),
        sa.UniqueConstraint(
            "store_id",
            "store_category_path",
            name=op.f("uq_store_category_map_store_id_store_category_path"),
        ),
    )
    op.create_table(
        "product_images",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("source_url_hash", sa.String(length=64), nullable=False),
        sa.Column("cloudinary_public_id", sa.String(length=300), nullable=True),
        sa.Column("cloudinary_url", sa.Text(), nullable=True),
        sa.Column("width_px", sa.Integer(), nullable=True),
        sa.Column("height_px", sa.Integer(), nullable=True),
        sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name=op.f("fk_product_images_product_id_products"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_product_images")),
        sa.UniqueConstraint(
            "product_id",
            "source_url_hash",
            name=op.f("uq_product_images_product_id_source_url_hash"),
        ),
    )
    op.create_index(
        op.f("ix_product_images_product_id"), "product_images", ["product_id"], unique=False
    )
    op.create_index(
        "uq_product_images_one_primary",
        "product_images",
        ["product_id"],
        unique=True,
        postgresql_where=sa.text("is_primary"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_product_images_one_primary",
        table_name="product_images",
        postgresql_where=sa.text("is_primary"),
    )
    op.drop_index(op.f("ix_product_images_product_id"), table_name="product_images")
    op.drop_table("product_images")
    op.drop_table("store_category_map")
    op.drop_index(op.f("ix_scrape_runs_store_id"), table_name="scrape_runs")
    op.drop_table("scrape_runs")
    op.drop_index("ix_raw_products_store_source", table_name="raw_products")
    op.drop_table("raw_products")
    op.drop_index(
        "ix_products_title_trgm",
        table_name="products",
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    )
    op.drop_index("ix_products_store_id", table_name="products")
    op.drop_index("ix_products_price", table_name="products")
    op.drop_index("ix_products_needs_review", table_name="products")
    op.drop_index("ix_products_category_id", table_name="products")
    op.drop_index("ix_products_attributes", table_name="products", postgresql_using="gin")
    op.drop_table("products")
    op.drop_table("category_defaults")
    op.drop_table("stores")
    op.drop_index(op.f("ix_categories_parent_id"), table_name="categories")
    op.drop_table("categories")
    # The pg_trgm extension is intentionally left installed (it may be shared).
