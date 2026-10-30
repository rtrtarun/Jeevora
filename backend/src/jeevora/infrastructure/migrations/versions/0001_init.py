"""Initial schema (synthetic-data prototype).

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

CASE_STATUSES = (
    "RESULT_RECEIVED", "NOTIFICATION_PENDING", "NOTIFICATION_SENT", "NOTIFICATION_FAILED",
    "ACKNOWLEDGEMENT_PENDING", "ACKNOWLEDGED", "CLINICAL_REVIEW_PENDING", "ACTION_DEFINED",
    "CONFIRMATION_PENDING", "REFERRAL_SENT", "REFERRAL_ACCEPTED", "REFERRAL_REJECTED",
    "REFERRAL_STALLED", "APPOINTMENT_PENDING", "APPOINTMENT_COMPLETED", "FOLLOW_UP_REQUIRED",
    "OPEN_ACTION_REQUIRED", "CLOSURE_REVIEW_PENDING", "CLOSED",
)  # fmt: skip


def _ts() -> sa.types.TypeEngine:
    return sa.DateTime(timezone=True)


def upgrade() -> None:
    status_list = ", ".join(f"'{s}'" for s in CASE_STATUSES)
    op.create_table(
        "app_user",
        sa.Column("username", sa.String(100), primary_key=True),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("roles", sa.JSON(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("last_seen_at", _ts(), nullable=False),
    )
    op.create_table(
        "case_record",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("synthetic_patient_id", sa.String(64), nullable=False),
        sa.Column("source_system", sa.String(100)),
        sa.Column("result_category", sa.String(100)),
        sa.Column("external_event_id", sa.String(100)),
        sa.Column("workflow_version", sa.String(50)),
        sa.Column("received_at", _ts(), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("owner_id", sa.String(100)),
        sa.Column("next_action_type", sa.String(60)),
        sa.Column("next_action_due_at", _ts()),
        sa.Column("pathway", sa.String(20)),
        sa.Column("previous_status", sa.String(40)),
        sa.Column("exception_reason", sa.String(500)),
        sa.Column("closure_status", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("updated_at", _ts(), nullable=False),
        sa.UniqueConstraint("source_system", "external_event_id", name="uq_case_external_event"),
        sa.CheckConstraint("closure_status in ('OPEN', 'CLOSED')", name="ck_case_closure_status"),
        sa.CheckConstraint(f"status in ({status_list})", name="ck_case_status"),
    )
    op.create_index("ix_case_status", "case_record", ["status"])
    op.create_index("ix_case_owner", "case_record", ["owner_id"])
    op.create_index("ix_case_due", "case_record", ["next_action_due_at"])
    op.create_index("ix_case_closure", "case_record", ["closure_status"])

    op.create_table(
        "case_event",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id"), nullable=False),
        sa.Column("event_type", sa.String(60), nullable=False),
        sa.Column("event_timestamp", _ts(), nullable=False),
        sa.Column("actor_id", sa.String(100)),
        sa.Column("source", sa.String(60)),
        sa.Column("structured_details", sa.JSON()),
        sa.Column("correlation_id", sa.String(64)),
    )
    op.create_index("ix_event_case_time", "case_event", ["case_id", "event_timestamp"])

    op.create_table(
        "task_item",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id"), nullable=False),
        sa.Column("task_type", sa.String(20), nullable=False),
        sa.Column("rule_id", sa.String(40)),
        sa.Column("description", sa.String(500)),
        sa.Column("assigned_owner_id", sa.String(100)),
        sa.Column("due_at", _ts()),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("completed_at", _ts()),
        sa.Column("completion_evidence_reference", sa.String(500)),
        sa.Column("open_key", sa.String(120)),
        sa.UniqueConstraint("open_key", name="uq_task_open_key"),
        sa.CheckConstraint("status in ('OPEN', 'DONE', 'CANCELLED')", name="ck_task_status"),
    )
    op.create_index("ix_task_case", "task_item", ["case_id"])

    op.create_table(
        "referral",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id"), nullable=False),
        sa.Column("sending_provider_id", sa.String(60), nullable=False),
        sa.Column("receiving_provider_id", sa.String(60), nullable=False),
        sa.Column("sent_at", _ts(), nullable=False),
        sa.Column("acceptance_status", sa.String(20), nullable=False),
        sa.Column("accepted_at", _ts()),
        sa.Column("appointment_status", sa.String(20), nullable=False),
        sa.Column("outcome_status", sa.String(20), nullable=False),
    )
    op.create_index("ix_referral_case", "referral", ["case_id"])

    op.create_table(
        "referral_event",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("referral_id", sa.Uuid(), sa.ForeignKey("referral.id"), nullable=False),
        sa.Column("external_event_id", sa.String(100), nullable=False),
        sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("occurred_at", _ts(), nullable=False),
        sa.Column("applied", sa.Boolean(), nullable=False),
        sa.Column("note", sa.String(500)),
        sa.Column("recorded_at", _ts(), nullable=False),
        sa.UniqueConstraint("referral_id", "external_event_id", name="uq_referral_event"),
    )

    op.create_table(
        "communication",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id"), nullable=False),
        sa.Column("channel", sa.String(40), nullable=False),
        sa.Column("template_id", sa.String(60)),
        sa.Column("approval_status", sa.String(20), nullable=False),
        sa.Column("approved_by", sa.String(100)),
        sa.Column("sent_at", _ts()),
        sa.Column("delivery_status", sa.String(20), nullable=False),
        sa.Column("acknowledgement_status", sa.String(20), nullable=False),
        sa.Column("draft_text", sa.String(2000), nullable=False),
        sa.Column("ai_generated", sa.Boolean(), nullable=False),
        sa.Column("generated_by", sa.String(60)),
        sa.Column("supporting_facts", sa.JSON()),
        sa.Column("missing_information", sa.JSON()),
        sa.Column("created_by", sa.String(100)),
        sa.Column("created_at", _ts(), nullable=False),
    )
    op.create_index("ix_comm_case", "communication", ["case_id"])
    op.create_index("ix_comm_approval", "communication", ["approval_status"])

    op.create_table(
        "evidence",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id"), nullable=False),
        sa.Column("evidence_type", sa.String(40), nullable=False),
        sa.Column("reference", sa.String(500), nullable=False),
        sa.Column("recorded_by", sa.String(100), nullable=False),
        sa.Column("recorded_at", _ts(), nullable=False),
    )
    op.create_index("ix_evidence_case", "evidence", ["case_id"])

    op.create_table(
        "audit_event",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid()),
        sa.Column("actor_id", sa.String(100)),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("occurred_at", _ts(), nullable=False),
        sa.Column("before_state", sa.JSON()),
        sa.Column("after_state", sa.JSON()),
        sa.Column("reason", sa.String(1000)),
        sa.Column("correlation_id", sa.String(64)),
    )
    op.create_index("ix_audit_case", "audit_event", ["case_id", "occurred_at"])


def downgrade() -> None:
    # Destructive by design; only for disposable environments.
    for table in (
        "audit_event", "evidence", "communication", "referral_event", "referral", "task_item", "case_event",
        "case_record", "app_user",
    ):  # fmt: skip
        op.drop_table(table)
