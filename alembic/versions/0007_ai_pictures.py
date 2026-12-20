"""Mark pictures that are, or probably are, made by an AI

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("product_images", sa.Column("ai_mark", sa.String(10)))
    op.create_check_constraint(
        op.f("ck_product_images_ai_mark"), "product_images", "ai_mark IN ('named', 'probable')"
    )
    # the rule of catalogue/pictures.py as it was when this was written; the next run or `reclean` applies today's
    op.execute(
        r"""
        UPDATE product_images SET ai_mark = CASE
          WHEN split_part(source_url, '?', 1) ~* '(chat[ _-]?gpt|gemini[ _-]?generated)[^/]*$' THEN 'named'
          WHEN (least(width_px, height_px), greatest(width_px, height_px))
               IN ((1254, 1254), (1024, 1024), (1024, 1536), (1086, 1448)) THEN 'probable' END
        """
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_product_images_ai_mark"), "product_images", type_="check")
    op.drop_column("product_images", "ai_mark")
