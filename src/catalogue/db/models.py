"""SQLAlchemy tables. See SKILL.md section 7 for the meaning of every column.

Allowed values are enforced with CHECK constraints (not PostgreSQL enums) so that adding a
new value later is a simple migration.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from catalogue.pictures import AI_MARKS

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Allowed values (also used by the seed validation and by later sprints)
PLACEMENT_TYPES = ("floor", "wall", "ceiling", "surface")
DIMENSION_SOURCES = ("scraped_spec", "parsed_text", "category_default", "manual")
DIMENSION_CONFIDENCES = ("high", "medium", "low")
MODEL_STATUSES = ("needs_model", "placeholder", "generated", "verified", "failed")
CATEGORY_SOURCES = ("scraped", "manual")  # manual = chosen with set-category; never overwritten
RUN_STATUSES = ("running", "success", "suspect", "failed", "stopped")  # stopped: by a person
# Products a person added in the dashboard ("Added by us"). The scraper never reads, changes or switches off its rows.
OWN_STORE = "own"


def _in(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Store(Base):
    __tablename__ = "stores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    base_url: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Category(Base):
    """Our own category tree. Parents (rooms) have no placement_type; leaves must have one."""

    __tablename__ = "categories"
    __table_args__ = (
        CheckConstraint(
            "placement_type IS NULL OR " + _in("placement_type", PLACEMENT_TYPES),
            name="placement_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), index=True)
    placement_type: Mapped[str | None] = mapped_column(String(20))

    parent: Mapped[Category | None] = relationship(remote_side="Category.id")


class StoreCategoryMap(Base):
    """Maps a store's own category path (e.g. 'Living > Sofas') to our category."""

    __tablename__ = "store_category_map"
    __table_args__ = (UniqueConstraint("store_id", "store_category_path"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"))
    store_category_path: Mapped[str] = mapped_column(String(300))
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"))


class CategoryDefault(Base):
    """Fallback dimensions (cm) used when a product has none. Approximate and editable."""

    __tablename__ = "category_defaults"
    __table_args__ = (
        CheckConstraint("width_cm > 0 AND depth_cm > 0 AND height_cm > 0", name="positive"),
    )

    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"), primary_key=True)
    width_cm: Mapped[Decimal] = mapped_column(Numeric(6, 1))
    depth_cm: Mapped[Decimal] = mapped_column(Numeric(6, 1))
    height_cm: Mapped[Decimal] = mapped_column(Numeric(6, 1))


class RawProduct(Base):
    """Raw extracted record, kept so cleaning can be re-run without re-scraping."""

    __tablename__ = "raw_products"
    __table_args__ = (
        Index("ix_raw_products_store_source", "store_id", "source_product_id", "fetched_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"))
    source_product_id: Mapped[str] = mapped_column(String(200))
    source_url: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    content_hash: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("store_id", "source_product_id"),
        CheckConstraint(
            "placement_type IS NULL OR " + _in("placement_type", PLACEMENT_TYPES),
            name="placement_type",
        ),
        CheckConstraint(
            "dimension_source IS NULL OR " + _in("dimension_source", DIMENSION_SOURCES),
            name="dimension_source",
        ),
        CheckConstraint(
            "dimension_confidence IS NULL OR " + _in("dimension_confidence", DIMENSION_CONFIDENCES),
            name="dimension_confidence",
        ),
        CheckConstraint(_in("model_status", MODEL_STATUSES), name="model_status"),
        CheckConstraint(_in("category_source", CATEGORY_SOURCES), name="category_source"),
        CheckConstraint("price IS NULL OR price >= 0", name="price_non_negative"),
        Index("ix_products_category_id", "category_id"),
        Index("ix_products_store_id", "store_id"),
        Index("ix_products_price", "price"),
        Index("ix_products_needs_review", "needs_review"),
        Index("ix_products_attributes", "attributes", postgresql_using="gin"),
        Index(
            "ix_products_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # also used by the 3D pipeline
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id"))
    source_product_id: Mapped[str] = mapped_column(String(200))
    source_url: Mapped[str] = mapped_column(Text)

    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    brand: Mapped[str | None] = mapped_column(String(100))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    category_source: Mapped[str] = mapped_column(Text, server_default=text("'scraped'"))
    style: Mapped[str | None] = mapped_column(String(100))
    color: Mapped[str | None] = mapped_column(String(100))
    material: Mapped[str | None] = mapped_column(String(100))

    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), server_default="PKR")
    in_stock: Mapped[bool | None] = mapped_column(Boolean)

    width_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    depth_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    height_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    dimension_source: Mapped[str | None] = mapped_column(String(20))
    dimension_confidence: Mapped[str | None] = mapped_column(String(10))
    placement_type: Mapped[str | None] = mapped_column(String(20))

    needs_review: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    review_reasons: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]")
    )

    # Each colour and size is its own product; line_id groups them, variant_label tells them apart
    line_id: Mapped[str | None] = mapped_column(String(200), index=True)
    variant_label: Mapped[str | None] = mapped_column(String(120))
    components: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))

    product_url: Mapped[str] = mapped_column(Text)  # the retailer page used by the Buy button
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    # Owned by the 3D pipeline (scraper never overwrites model3d_url / model_status)
    model3d_url: Mapped[str | None] = mapped_column(Text)
    model_status: Mapped[str] = mapped_column(String(20), server_default="needs_model")
    needs_model_refresh: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_scraped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    images: Mapped[list[ProductImage]] = relationship(
        back_populates="product", cascade="all, delete-orphan", order_by="ProductImage.position"
    )


class ProductImage(Base):
    __tablename__ = "product_images"
    __table_args__ = (
        UniqueConstraint("product_id", "source_url_hash"),
        CheckConstraint(_in("ai_mark", AI_MARKS), name="ai_mark"),
        Index(
            "uq_product_images_one_primary",
            "product_id",
            unique=True,
            postgresql_where=text("is_primary"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True
    )
    source_url: Mapped[str] = mapped_column(Text)
    source_url_hash: Mapped[str] = mapped_column(String(64))
    position: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    width_px: Mapped[int | None] = mapped_column(Integer)  # the store's full resolution
    height_px: Mapped[int | None] = mapped_column(Integer)
    ai_mark: Mapped[str | None] = mapped_column(
        String(10)
    )  # named | probable (catalogue/pictures.py)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    product: Mapped[Product] = relationship(back_populates="images")


class ScrapeRun(Base):
    __tablename__ = "scrape_runs"
    __table_args__ = (CheckConstraint(_in("status", RUN_STATUSES), name="status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), server_default="running")
    urls_found: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    products_new: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    products_updated: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    products_unchanged: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    products_failed: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    products_flagged: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    notes: Mapped[str | None] = mapped_column(Text)


class ScrapeProgress(Base):
    """Where an unfinished run of a store stopped (db/progress.py). Deleted when the run finishes."""

    __tablename__ = "scrape_progress"

    store_id: Mapped[int] = mapped_column(
        ForeignKey("stores.id", ondelete="CASCADE"), primary_key=True
    )
    scope: Mapped[str] = mapped_column(Text, primary_key=True)
    state: Mapped[dict[str, Any]] = mapped_column(JSONB)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
