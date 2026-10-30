"""Tenancy and versioned workflow definitions (plan item S0.3).

Adds organisations, teams, versioned workflow-definition tables, `org_id` on every tenant table and
`case_record.workflow_definition_id`. Existing rows are backfilled to a default organisation and to
`pathway-a` version 1, so a pre-tenancy database keeps working unchanged.

Revision ID: 0002
Revises: 0001
"""

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from jeevora.infrastructure.migrations import seed_pathway_a_v1 as seed

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# Fixed ids (duplicated from jeevora.domain.tenancy on purpose: a migration must not follow later code changes).
DEFAULT_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
PATHWAY_A_V1_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")

TENANT_TABLES = (
    "case_record", "case_event", "task_item", "referral", "referral_event", "communication", "evidence",
    "audit_event",
)  # fmt: skip
ORG_TABLES = ("app_user", *TENANT_TABLES)


def _ts() -> sa.types.TypeEngine:
    return sa.DateTime(timezone=True)


def _org_fk() -> sa.Column:
    return sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), nullable=False)


def _create_tables() -> None:
    op.create_table(
        "organization",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("code", sa.String(40), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
    )
    op.create_table(
        "workflow_definition",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("code", sa.String(60), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("published_at", _ts()),
        sa.UniqueConstraint("code", "version", name="uq_workflow_definition_version"),
        sa.CheckConstraint("status in ('DRAFT', 'PUBLISHED', 'RETIRED')", name="ck_workflow_definition_status"),
    )
    definition_fk = sa.ForeignKey("workflow_definition.id")
    op.create_table(
        "workflow_stage",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("definition_id", sa.Uuid(), definition_fk, nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("owner_role", sa.String(20)),
        sa.Column("default_team_code", sa.String(40)),
        sa.Column("next_action_type", sa.String(60)),
        sa.Column("sla_hours", sa.Integer()),
        sa.Column("auto_next", sa.String(40)),
        sa.Column("auto_reason", sa.String(300)),
        sa.Column("terminal", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("definition_id", "status", name="uq_workflow_stage"),
    )
    op.create_table(
        "workflow_transition",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("definition_id", sa.Uuid(), sa.ForeignKey("workflow_definition.id"), nullable=False),
        sa.Column("from_status", sa.String(40), nullable=False),
        sa.Column("to_status", sa.String(40), nullable=False),
        sa.UniqueConstraint("definition_id", "from_status", "to_status", name="uq_workflow_transition"),
    )
    op.create_table(
        "evidence_rule",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("definition_id", sa.Uuid(), sa.ForeignKey("workflow_definition.id"), nullable=False),
        sa.Column("pathway", sa.String(20), nullable=False),
        sa.Column("evidence_type", sa.String(40), nullable=False),
        sa.UniqueConstraint("definition_id", "pathway", "evidence_type", name="uq_evidence_rule"),
    )
    op.create_table(
        "escalation_rule",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("definition_id", sa.Uuid(), sa.ForeignKey("workflow_definition.id"), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("after_hours", sa.Integer(), nullable=False),
        sa.Column("destination_type", sa.String(20), nullable=False),
        sa.Column("destination_ref", sa.String(60)),
        sa.UniqueConstraint("definition_id", "status", "level", name="uq_escalation_rule"),
    )
    op.create_table(
        "team",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.UniqueConstraint("org_id", "code", name="uq_team_org_code"),
    )
    op.create_index("ix_team_org_id", "team", ["org_id"])
    op.create_table(
        "team_member",
        sa.Column("team_id", sa.Uuid(), sa.ForeignKey("team.id"), primary_key=True),
        sa.Column("username", sa.String(100), sa.ForeignKey("app_user.username"), primary_key=True),
        _org_fk(),
        sa.Column("team_role", sa.String(20), nullable=False),
        sa.Column("added_at", _ts(), nullable=False),
        sa.CheckConstraint("team_role in ('MEMBER', 'LEAD')", name="ck_team_member_role"),
    )
    op.create_index("ix_team_member_org_id", "team_member", ["org_id"])
    op.create_table(
        "sla_rule",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(),
        sa.Column("definition_id", sa.Uuid(), sa.ForeignKey("workflow_definition.id"), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("hours", sa.Integer(), nullable=False),
        sa.UniqueConstraint("org_id", "definition_id", "status", name="uq_sla_rule"),
    )
    op.create_index("ix_sla_rule_org_id", "sla_rule", ["org_id"])


def _seed_reference_data() -> None:
    now = datetime.now(UTC)
    org = sa.table(
        "organization",
        sa.column("id", sa.Uuid()), sa.column("code", sa.String()), sa.column("name", sa.String()),
        sa.column("active", sa.Boolean()), sa.column("created_at", sa.DateTime(timezone=True)),
    )  # fmt: skip
    op.bulk_insert(
        org,
        [{
            "id": DEFAULT_ORG_ID, "code": "default", "name": "Default organisation (synthetic data)",
            "active": True, "created_at": now,
        }],
    )  # fmt: skip
    definition = sa.table(
        "workflow_definition",
        sa.column("id", sa.Uuid()), sa.column("code", sa.String()), sa.column("version", sa.Integer()),
        sa.column("status", sa.String()), sa.column("name", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)), sa.column("published_at", sa.DateTime(timezone=True)),
    )  # fmt: skip
    op.bulk_insert(
        definition,
        [{
            "id": PATHWAY_A_V1_ID, "code": seed.DEFINITION_CODE, "version": seed.DEFINITION_VERSION,
            "status": "PUBLISHED", "name": "Reference screening pathway A (fictional)",
            "created_at": now, "published_at": now,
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
                "id": uuid.uuid4(), "definition_id": PATHWAY_A_V1_ID, "status": s, "owner_role": role,
                "default_team_code": None, "next_action_type": action, "sla_hours": hours, "auto_next": auto,
                "auto_reason": reason, "terminal": terminal,
            }
            for s, role, action, hours, auto, reason, terminal in seed.STAGES
        ],
    )  # fmt: skip
    transition = sa.table(
        "workflow_transition",
        sa.column("id", sa.Uuid()), sa.column("definition_id", sa.Uuid()),
        sa.column("from_status", sa.String()), sa.column("to_status", sa.String()),
    )  # fmt: skip
    op.bulk_insert(
        transition,
        [
            {"id": uuid.uuid4(), "definition_id": PATHWAY_A_V1_ID, "from_status": f, "to_status": t}
            for f, t in seed.TRANSITIONS
        ],
    )
    evidence = sa.table(
        "evidence_rule",
        sa.column("id", sa.Uuid()), sa.column("definition_id", sa.Uuid()),
        sa.column("pathway", sa.String()), sa.column("evidence_type", sa.String()),
    )  # fmt: skip
    op.bulk_insert(
        evidence,
        [
            {"id": uuid.uuid4(), "definition_id": PATHWAY_A_V1_ID, "pathway": p, "evidence_type": e}
            for p, e in seed.EVIDENCE
        ],
    )


def _backfill(table_name: str, **values: object) -> None:
    columns = [sa.column(name, sa.Uuid()) for name in values]
    table = sa.table(table_name, *columns)
    op.execute(table.update().values(**values))


def upgrade() -> None:
    _create_tables()
    _seed_reference_data()

    for name in ORG_TABLES:
        with op.batch_alter_table(name) as batch:
            batch.add_column(sa.Column("org_id", sa.Uuid(), nullable=True))
        _backfill(name, org_id=DEFAULT_ORG_ID)
        with op.batch_alter_table(name) as batch:
            batch.alter_column("org_id", existing_type=sa.Uuid(), nullable=False)
            batch.create_foreign_key(f"fk_{name}_org_id", "organization", ["org_id"], ["id"])
            batch.create_index(f"ix_{name}_org_id", ["org_id"])

    with op.batch_alter_table("case_record") as batch:
        batch.add_column(sa.Column("workflow_definition_id", sa.Uuid(), nullable=True))
    _backfill("case_record", workflow_definition_id=PATHWAY_A_V1_ID)
    with op.batch_alter_table("case_record") as batch:
        batch.create_foreign_key(
            "fk_case_record_workflow_definition", "workflow_definition", ["workflow_definition_id"], ["id"]
        )
        batch.drop_constraint("uq_case_external_event", type_="unique")
        batch.create_unique_constraint("uq_case_external_event", ["org_id", "source_system", "external_event_id"])


def downgrade() -> None:
    # Destructive by design (drops tenancy and workflow-definition data); only for disposable environments.
    with op.batch_alter_table("case_record") as batch:
        batch.drop_constraint("uq_case_external_event", type_="unique")
        batch.create_unique_constraint("uq_case_external_event", ["source_system", "external_event_id"])
        batch.drop_constraint("fk_case_record_workflow_definition", type_="foreignkey")
        batch.drop_column("workflow_definition_id")

    for name in reversed(ORG_TABLES):
        with op.batch_alter_table(name) as batch:
            batch.drop_index(f"ix_{name}_org_id")
            batch.drop_constraint(f"fk_{name}_org_id", type_="foreignkey")
            batch.drop_column("org_id")

    for table in (
        "sla_rule", "team_member", "team", "escalation_rule", "evidence_rule", "workflow_transition",
        "workflow_stage", "workflow_definition", "organization",
    ):  # fmt: skip
        op.drop_table(table)
