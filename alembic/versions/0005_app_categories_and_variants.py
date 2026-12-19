"""Categories become the app's own slugs; products know their line, variant and parts

* categories.slug: 'coffee-tables' -> 'coffee_table' and so on (the app's taxonomy, contract v1). Rows keep
  their id, so every product, mapping and default size stays where it is. Reasons that name a slug
  (category_conflict:<slug>) are converted too. `seed` adds the new leaves (king beds, corner sofas ...).
* products.line_id and variant_label: each colour and size is its own product; a line groups them.
* products.components: the parts of a set with their own sizes (the format of contract v1).
* product_images.width_px and height_px: the store's full resolution, for choosing a picture.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

RENAMED = {
    "sofas": "sofa",
    "armchairs": "armchair",
    "coffee-tables": "coffee_table",
    "tv-units": "tv_unit",
    "side-tables": "side_table",
    "beds": "bed",
    "wardrobes": "wardrobe",
    "dressers": "dresser",
    "nightstands": "nightstand",
    "dining-tables": "dining_table",
    "dining-chairs": "chair",
    "desks": "desk",
    "office-chairs": "study_chair",
    "bookshelves": "bookshelf",
    "floor-lamps": "lamp",
    "ceiling-lights": "ceiling_light",
    "wall-lights": "wall_light",
    "rugs": "rug",
    "mirrors": "mirror",
    "wall-art": "wall_art",
}
# 'decor' is a category of the app, so the room that held mirrors and rugs gives the name up
ROOMS = {"decor": "decor-items"}


def _rename(names: dict[str, str]) -> None:
    conn = op.get_bind()
    for old, new in names.items():
        pair = {"old": old, "new": new}
        find = sa.text("SELECT id FROM categories WHERE slug = :slug")
        before = conn.execute(find, {"slug": old}).scalar()
        already = conn.execute(find, {"slug": new}).scalar()
        if before is not None and already is not None:
            # `seed` ran before this migration and added the new name: fold it into the old row,
            # which the products point to
            ids = {"keep": before, "drop": already}
            for table, column in (
                ("products", "category_id"),
                ("store_category_map", "category_id"),
                ("categories", "parent_id"),
            ):
                conn.execute(
                    sa.text(f"UPDATE {table} SET {column} = :keep WHERE {column} = :drop"), ids
                )
            conn.execute(sa.text("DELETE FROM category_defaults WHERE category_id = :drop"), ids)
            conn.execute(sa.text("DELETE FROM categories WHERE id = :drop"), ids)
        conn.execute(
            sa.text("UPDATE categories SET slug = :new WHERE slug = :old"), pair
        )
        conn.execute(
            sa.text(
                "UPDATE products SET review_reasons = array_replace(review_reasons, :old, :new) "
                "WHERE :old = ANY(review_reasons)"
            ),
            {"old": f"category_conflict:{old}", "new": f"category_conflict:{new}"},
        )


def upgrade() -> None:
    _rename({**ROOMS, **RENAMED})
    op.add_column("products", sa.Column("line_id", sa.String(200)))
    op.add_column("products", sa.Column("variant_label", sa.String(120)))
    op.add_column("products", sa.Column("components", postgresql.JSONB()))
    op.create_index("ix_products_line_id", "products", ["line_id"])
    op.add_column("product_images", sa.Column("width_px", sa.Integer()))
    op.add_column("product_images", sa.Column("height_px", sa.Integer()))


def downgrade() -> None:
    op.drop_column("product_images", "height_px")
    op.drop_column("product_images", "width_px")
    op.drop_index("ix_products_line_id", table_name="products")
    op.drop_column("products", "components")
    op.drop_column("products", "variant_label")
    op.drop_column("products", "line_id")
    _rename({new: old for old, new in {**ROOMS, **RENAMED}.items()})
