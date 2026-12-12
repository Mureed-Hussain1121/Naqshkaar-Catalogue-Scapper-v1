"""drop the Cloudinary columns from product_images

Product pictures are no longer copied to Cloudinary. The scraper records only where each picture
lives on the store's site; the 3D studio downloads the ones it needs, and the single thumbnail the
app serves is published to Supabase Storage.

Revision ID: 0003
Revises: 0002
"""

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_COLUMNS = ("cloudinary_public_id", "cloudinary_url", "width_px", "height_px",
            "upload_attempts", "last_upload_error")


def upgrade() -> None:
    for name in _COLUMNS:
        op.drop_column("product_images", name)
    # The warning only the upload step could set is meaningless now; leaving it behind would keep
    # products in the review queue for ever with no way to clear them.
    op.execute(
        "UPDATE products "
        "SET review_reasons = array_remove(review_reasons, 'image_upload_failed') "
        "WHERE 'image_upload_failed' = ANY(review_reasons)"
    )
    op.execute(
        "UPDATE products SET needs_review = false "
        "WHERE needs_review AND coalesce(array_length(review_reasons, 1), 0) = 0"
    )


def downgrade() -> None:
    op.add_column("product_images", sa.Column("cloudinary_public_id", sa.String(300)))
    op.add_column("product_images", sa.Column("cloudinary_url", sa.Text()))
    op.add_column("product_images", sa.Column("width_px", sa.Integer()))
    op.add_column("product_images", sa.Column("height_px", sa.Integer()))
    op.add_column("product_images",
                  sa.Column("upload_attempts", sa.Integer(), server_default=sa.text("0"),
                            nullable=False))
    op.add_column("product_images", sa.Column("last_upload_error", sa.Text()))
