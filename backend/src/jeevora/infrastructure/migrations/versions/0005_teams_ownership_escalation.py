"""Team ownership, ownership history and escalation ladder data (plan item P0.4).

Adds `team.handles_role`, `case_record.owner_team_id` and `escalation_level`, the insert-only `ownership_history`
table, and seeds an escalation ladder for the stages of `pathway-a` version 2. The ladder rows are additive
configuration for cases that previously had no defined escalation beyond the overdue task; the state graph of the
published version is not changed.

Revision ID: 0005
Revises: 0004
"""

import uuid

import sqlalchemy as sa
from alembic import op

from jeevora.infrastructure.migrations import seed_pathway_a_v2 as v2

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

V2_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a2")

# (level, hours overdue before it applies, destination type, destination reference)
LADDER = ((1, 24, "TEAM_LEAD", None), (2, 72, "ROLE", "ADMIN"))


def upgrade() -> None:
    with op.batch_alter_table("team") as batch:
        batch.add_column(sa.Column("handles_role", sa.String(20)))
    with op.batch_alter_table("case_record") as batch:
        batch.add_column(sa.Column("owner_team_id", sa.Uuid()))
        batch.add_column(sa.Column("escalation_level", sa.Integer(), nullable=False, server_default="0"))
        batch.create_foreign_key("fk_case_owner_team", "team", ["owner_team_id"], ["id"])
    with op.batch_alter_table("case_record") as batch:
        batch.alter_column("escalation_level", existing_type=sa.Integer(), server_default=None)

    op.create_table(
        "ownership_history",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), nullable=False),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case_record.id"), nullable=False),
        sa.Column("from_owner_id", sa.String(100)),
        sa.Column("to_owner_id", sa.String(100)),
        sa.Column("from_team_id", sa.Uuid()),
        sa.Column("to_team_id", sa.Uuid()),
        sa.Column("basis", sa.String(30), nullable=False),
        sa.Column("external_party", sa.String(60)),
        sa.Column("reason", sa.String(500)),
        sa.Column("actor_id", sa.String(100)),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ownership_history_org_id", "ownership_history", ["org_id"])
    op.create_index("ix_ownership_case", "ownership_history", ["case_id", "occurred_at"])

    rule = sa.table(
        "escalation_rule",
        sa.column("id", sa.Uuid()), sa.column("definition_id", sa.Uuid()), sa.column("status", sa.String()),
        sa.column("level", sa.Integer()), sa.column("after_hours", sa.Integer()),
        sa.column("destination_type", sa.String()), sa.column("destination_ref", sa.String()),
    )  # fmt: skip
    op.bulk_insert(
        rule,
        [
            {
                "id": uuid.uuid4(), "definition_id": V2_ID, "status": status, "level": level, "after_hours": hours,
                "destination_type": dest, "destination_ref": ref,
            }
            for status, owner_role, _action, sla, *_rest in v2.STAGES
            if owner_role is not None and sla is not None
            for level, hours, dest, ref in LADDER
        ],
    )  # fmt: skip


def downgrade() -> None:
    op.get_bind().execute(sa.text("delete from escalation_rule where definition_id = :id"), {"id": V2_ID.hex})
    op.drop_table("ownership_history")
    with op.batch_alter_table("case_record") as batch:
        batch.drop_constraint("fk_case_owner_team", type_="foreignkey")
        batch.drop_column("escalation_level")
        batch.drop_column("owner_team_id")
    with op.batch_alter_table("team") as batch:
        batch.drop_column("handles_role")
