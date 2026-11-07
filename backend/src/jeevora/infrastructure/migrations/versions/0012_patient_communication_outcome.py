"""Patient-side outcome of a communication (plan item P3.2).

Revision ID: 0012
Revises: 0011

Three defaulted columns on `communication`: the previous release ignores them, and existing rows read as
"unknown, no support requested, no outreach needed", so the migration changes no behaviour.
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "communication",
        sa.Column("understanding_status", sa.String(20), nullable=False, server_default="UNKNOWN"),
    )
    op.add_column(
        "communication", sa.Column("support_requested", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(
        "communication", sa.Column("human_outreach_required", sa.Boolean(), nullable=False, server_default=sa.false())
    )


def downgrade() -> None:
    op.drop_column("communication", "human_outreach_required")
    op.drop_column("communication", "support_requested")
    op.drop_column("communication", "understanding_status")
