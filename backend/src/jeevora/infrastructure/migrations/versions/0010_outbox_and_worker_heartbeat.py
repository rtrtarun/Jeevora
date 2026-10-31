"""Transactional outbox and worker heartbeat (plan items P2.1, P2.2, P2.3).

Revision ID: 0010
Revises: 0009

`communication.queued_at` marks a send waiting in the outbox (nullable, so the previous release is unaffected).
`outbox_event` is tenant data (row-level security on PostgreSQL). `worker_heartbeat` is not: a worker serves every
organisation. Notifications approved before this migration were sent synchronously and need no outbox row.
"""

import sqlalchemy as sa
from alembic import op

from jeevora.infrastructure.rls import disable_tenant_rls, enable_tenant_rls

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _ts() -> sa.types.TypeEngine:
    return sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "outbox_event",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), nullable=False),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id")),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("aggregate_id", sa.Uuid()),
        sa.Column("dedupe_key", sa.String(120), nullable=False),
        sa.Column("payload", sa.JSON()),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("available_at", _ts(), nullable=False),
        sa.Column("locked_by", sa.String(100)),
        sa.Column("locked_until", _ts()),
        sa.Column("last_error", sa.String(500)),
        sa.Column("correlation_id", sa.String(64)),
        sa.Column("traceparent", sa.String(64)),
        sa.Column("created_by", sa.String(100)),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("processed_at", _ts()),
        sa.UniqueConstraint("org_id", "dedupe_key", name="uq_outbox_dedupe"),
    )
    op.create_index("ix_outbox_event_org_id", "outbox_event", ["org_id"])
    op.create_index("ix_outbox_due", "outbox_event", ["status", "available_at"])
    op.create_index("ix_outbox_case", "outbox_event", ["case_id"])
    op.create_table(
        "worker_heartbeat",
        sa.Column("worker_id", sa.String(100), primary_key=True),
        sa.Column("started_at", _ts(), nullable=False),
        sa.Column("last_beat_at", _ts(), nullable=False),
        sa.Column("loops", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_summary", sa.JSON()),
    )
    with op.batch_alter_table("communication") as batch:
        batch.add_column(sa.Column("queued_at", _ts()))  # nullable: the previous release ignores it
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        enable_tenant_rls(conn, "outbox_event")


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        disable_tenant_rls(conn, "outbox_event")
    with op.batch_alter_table("communication") as batch:
        batch.drop_column("queued_at")
    op.drop_table("worker_heartbeat")
    op.drop_table("outbox_event")
