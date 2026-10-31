"""Feature flags and shadow-mode actions (plan items P2.6, P2.7).

Revision ID: 0011
Revises: 0010

Both tables are tenant data (row-level security on PostgreSQL). Flags are per organisation overrides: without a row a
flag keeps its default, so the migration changes no behaviour.
"""

import sqlalchemy as sa
from alembic import op

from jeevora.infrastructure.rls import disable_tenant_rls, enable_tenant_rls

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def _ts() -> sa.types.TypeEngine:
    return sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "feature_flag",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), nullable=False),
        sa.Column("flag", sa.String(40), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("updated_by", sa.String(100), nullable=False),
        sa.Column("updated_at", _ts(), nullable=False),
        sa.UniqueConstraint("org_id", "flag", name="uq_feature_flag"),
    )
    op.create_index("ix_feature_flag_org_id", "feature_flag", ["org_id"])
    op.create_table(
        "shadow_action",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), nullable=False),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id")),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("details", sa.JSON()),
        sa.Column("dedupe_key", sa.String(160), nullable=False),
        sa.Column("created_by", sa.String(100), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.UniqueConstraint("org_id", "dedupe_key", name="uq_shadow_dedupe"),
    )
    op.create_index("ix_shadow_action_org_id", "shadow_action", ["org_id"])
    op.create_index("ix_shadow_case", "shadow_action", ["case_id"])
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        enable_tenant_rls(conn, "feature_flag")
        enable_tenant_rls(conn, "shadow_action")


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        disable_tenant_rls(conn, "shadow_action")
        disable_tenant_rls(conn, "feature_flag")
    op.drop_table("shadow_action")
    op.drop_table("feature_flag")
