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
        conn.execute(
            sa.text("UPDATE categories SET slug = :new WHERE slug = :old"), {"old": old, "new": new}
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
