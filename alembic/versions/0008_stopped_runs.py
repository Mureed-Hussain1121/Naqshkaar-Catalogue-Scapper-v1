"""A run that a person stopped is neither failed nor suspect

Revision ID: 0008
Revises: 0007
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

NAME = "ck_scrape_runs_status"
OLD = "'running', 'success', 'suspect', 'failed'"


def upgrade() -> None:
    op.drop_constraint(op.f(NAME), "scrape_runs", type_="check")
    op.create_check_constraint(op.f(NAME), "scrape_runs", f"status IN ({OLD}, 'stopped')")


def downgrade() -> None:
    op.execute("UPDATE scrape_runs SET status = 'failed' WHERE status = 'stopped'")
    op.drop_constraint(op.f(NAME), "scrape_runs", type_="check")
    op.create_check_constraint(op.f(NAME), "scrape_runs", f"status IN ({OLD})")
