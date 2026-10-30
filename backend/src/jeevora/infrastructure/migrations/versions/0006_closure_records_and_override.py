"""Closure records, override requests and closure outcome (plan item P0.5).

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def _ts() -> sa.types.TypeEngine:
    return sa.DateTime(timezone=True)


def upgrade() -> None:
    with op.batch_alter_table("case_record") as batch:
        batch.add_column(sa.Column("closure_outcome", sa.String(30)))
    # Cases closed before this migration closed with full evidence by definition.
    op.execute(sa.text("update case_record set closure_outcome = 'CLOSED' where closure_status = 'CLOSED'"))

    op.create_table(
        "closure_record",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), nullable=False),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id"), nullable=False),
        sa.Column("outcome", sa.String(30), nullable=False),
        sa.Column("evidence_present", sa.JSON(), nullable=False),
        sa.Column("waived_evidence", sa.JSON(), nullable=False),
        sa.Column("override_reason", sa.String(1000)),
        sa.Column("closed_by", sa.String(100), nullable=False),
        sa.Column("approved_by", sa.String(100)),
        sa.Column("workflow_version", sa.String(50)),
        sa.Column("note", sa.String(1000)),
        sa.Column("closed_at", _ts(), nullable=False),
        sa.Column("reopened_at", _ts()),
        sa.Column("reopened_by", sa.String(100)),
        sa.Column("reopen_reason", sa.String(1000)),
    )
    op.create_index("ix_closure_record_org_id", "closure_record", ["org_id"])
    op.create_index("ix_closure_record_case", "closure_record", ["case_id"])

    op.create_table(
        "closure_override_request",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), nullable=False),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id"), nullable=False),
        sa.Column("requested_by", sa.String(100), nullable=False),
        sa.Column("reason", sa.String(1000), nullable=False),
        sa.Column("waived_evidence", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("decided_by", sa.String(100)),
        sa.Column("decision_note", sa.String(500)),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("decided_at", _ts()),
        sa.CheckConstraint("status in ('PENDING', 'APPROVED', 'REJECTED', 'USED')", name="ck_override_status"),
    )
    op.create_index("ix_closure_override_request_org_id", "closure_override_request", ["org_id"])
    op.create_index("ix_override_case", "closure_override_request", ["case_id"])


def downgrade() -> None:
    op.drop_table("closure_override_request")
    op.drop_table("closure_record")
    with op.batch_alter_table("case_record") as batch:
        batch.drop_column("closure_outcome")
