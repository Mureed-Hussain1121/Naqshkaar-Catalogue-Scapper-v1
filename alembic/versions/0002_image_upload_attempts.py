"""image upload attempts: count attempts and remember the last Cloudinary error

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28 14:01:59.453562
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0002'
down_revision: Union[str, None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('product_images', sa.Column('upload_attempts', sa.Integer(), server_default=sa.text('0'), nullable=False))
    op.add_column('product_images', sa.Column('last_upload_error', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('product_images', 'last_upload_error')
    op.drop_column('product_images', 'upload_attempts')
