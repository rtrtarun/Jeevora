"""Appointment entity and referral handoff history (plan items P0.2 and P0.3).

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "appointment",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), nullable=False),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id"), nullable=False),
        sa.Column("referral_id", sa.Uuid(), sa.ForeignKey("referral.id"), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("referral_id", "attempt", name="uq_appointment_attempt"),
    )
    op.create_index("ix_appointment_org_id", "appointment", ["org_id"])
    op.create_index("ix_appointment_case", "appointment", ["case_id"])
    with op.batch_alter_table("referral") as batch:
        batch.add_column(sa.Column("prepared_at", sa.DateTime(timezone=True)))
        batch.add_column(sa.Column("received_at", sa.DateTime(timezone=True)))
        batch.add_column(sa.Column("supersedes_referral_id", sa.Uuid()))
        batch.create_foreign_key("fk_referral_supersedes", "referral", ["supersedes_referral_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("referral") as batch:
        batch.drop_constraint("fk_referral_supersedes", type_="foreignkey")
        batch.drop_column("supersedes_referral_id")
        batch.drop_column("received_at")
        batch.drop_column("prepared_at")
    op.drop_table("appointment")
