"""products.category_source: protect a category chosen by a person

`scraped` (default): the category comes from the store's collection, as before.
`manual`: chosen with `set-category`; scraping and reclean keep it and use it for placement and
default sizes, exactly as `dimension_source = 'manual'` protects hand-checked sizes.

Revision ID: 0004
Revises: 0003
"""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "products",
        sa.Column("category_source", sa.Text(), server_default=sa.text("'scraped'"), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_products_category_source"), "products", "category_source IN ('scraped', 'manual')"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_products_category_source"), "products", type_="check")
    op.drop_column("products", "category_source")
