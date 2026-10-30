"""Workflow definition `pathway-a` version 2 (plan items P0.1 and P0.6).

Publishes version 2 (new journey states, appointment recovery, documented care decision), retires version 1 for
new cases and widens the case status check constraint. Cases already started keep their pinned version 1 rules.

Revision ID: 0003
Revises: 0002
"""

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from jeevora.infrastructure.migrations import seed_pathway_a_v1 as v1
from jeevora.infrastructure.migrations import seed_pathway_a_v2 as v2

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

V1_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
V2_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a2")


def _status_check(stages: tuple[tuple[object, ...], ...]) -> str:
    return "status in (" + ", ".join(f"'{s[0]}'" for s in stages) + ")"


def upgrade() -> None:
    now = datetime.now(UTC)
    with op.batch_alter_table("case_record") as batch:
        batch.drop_constraint("ck_case_status", type_="check")
        batch.create_check_constraint("ck_case_status", _status_check(v2.STAGES))

    definition = sa.table(
        "workflow_definition",
        sa.column("id", sa.Uuid()), sa.column("code", sa.String()), sa.column("version", sa.Integer()),
        sa.column("status", sa.String()), sa.column("name", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)), sa.column("published_at", sa.DateTime(timezone=True)),
    )  # fmt: skip
    op.execute(definition.update().where(definition.c.id == V1_ID).values(status="RETIRED"))
    op.bulk_insert(
        definition,
        [{
            "id": V2_ID, "code": v2.DEFINITION_CODE, "version": v2.DEFINITION_VERSION, "status": "PUBLISHED",
            "name": "Reference screening pathway A, version 2 (fictional)", "created_at": now, "published_at": now,
        }],
    )  # fmt: skip
    stage = sa.table(
        "workflow_stage",
        sa.column("id", sa.Uuid()), sa.column("definition_id", sa.Uuid()), sa.column("status", sa.String()),
        sa.column("owner_role", sa.String()), sa.column("default_team_code", sa.String()),
        sa.column("next_action_type", sa.String()), sa.column("sla_hours", sa.Integer()),
        sa.column("auto_next", sa.String()), sa.column("auto_reason", sa.String()), sa.column("terminal", sa.Boolean()),
    )  # fmt: skip
    op.bulk_insert(
        stage,
        [
            {
                "id": uuid.uuid4(), "definition_id": V2_ID, "status": s, "owner_role": role, "default_team_code": None,
                "next_action_type": action, "sla_hours": hours, "auto_next": auto, "auto_reason": reason,
                "terminal": terminal,
            }
            for s, role, action, hours, auto, reason, terminal in v2.STAGES
        ],
    )  # fmt: skip
    transition = sa.table(
        "workflow_transition",
        sa.column("id", sa.Uuid()), sa.column("definition_id", sa.Uuid()),
        sa.column("from_status", sa.String()), sa.column("to_status", sa.String()),
    )  # fmt: skip
    op.bulk_insert(
        transition,
        [{"id": uuid.uuid4(), "definition_id": V2_ID, "from_status": f, "to_status": t} for f, t in v2.TRANSITIONS],
    )
    evidence = sa.table(
        "evidence_rule",
        sa.column("id", sa.Uuid()), sa.column("definition_id", sa.Uuid()),
        sa.column("pathway", sa.String()), sa.column("evidence_type", sa.String()),
    )  # fmt: skip
    op.bulk_insert(
        evidence,
        [{"id": uuid.uuid4(), "definition_id": V2_ID, "pathway": p, "evidence_type": e} for p, e in v2.EVIDENCE],
    )


def downgrade() -> None:
    # Cases pinned to version 2 may sit in states version 1 cannot hold; refuse rather than corrupt them.
    bind = op.get_bind()
    in_use = bind.execute(
        sa.text("select count(*) from case_record where workflow_definition_id = :id"), {"id": V2_ID.hex}
    ).scalar()
    if in_use:
        raise RuntimeError(f"{in_use} case(s) use workflow pathway-a v2; migrate or remove them before downgrading")
    for table in ("evidence_rule", "workflow_transition", "workflow_stage"):  # constant table names, value bound
        bind.execute(sa.text(f"delete from {table} where definition_id = :id"), {"id": V2_ID.hex})  # noqa: S608  # nosec B608
    bind.execute(sa.text("delete from workflow_definition where id = :id"), {"id": V2_ID.hex})
    bind.execute(sa.text("update workflow_definition set status = 'PUBLISHED' where id = :id"), {"id": V1_ID.hex})
    with op.batch_alter_table("case_record") as batch:
        batch.drop_constraint("ck_case_status", type_="check")
        batch.create_check_constraint("ck_case_status", _status_check(v1.STAGES))
