"""Tamper-evident audit: hash chain columns, chain head, verification log, immutability (plan item P1.4).

Revision ID: 0009
Revises: 0008

* `audit_event` gains `seq`, `prev_hash`, `row_hash`; rows written before this migration keep them empty (legacy).
* Updates, deletes and truncation of `audit_event` are refused by database triggers for every role, and new rows must
  carry a chain position (a trigger on SQLite, a `NOT VALID` check on PostgreSQL so legacy rows stay untouched).
* `audit_chain_head` holds the newest link per organisation; `audit_verification` logs each verification run.
"""

import sqlalchemy as sa
from alembic import op

from jeevora.infrastructure.rls import disable_tenant_rls, enable_tenant_rls

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

GENESIS_HASH = "0" * 64


def _ts() -> sa.types.TypeEngine:
    return sa.DateTime(timezone=True)


def _create_guards() -> None:
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        op.execute(
            """
            CREATE OR REPLACE FUNCTION audit_event_append_only() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'audit_event is append-only: % refused', TG_OP USING ERRCODE = 'insufficient_privilege';
            END $$
            """
        )
        op.execute(
            "CREATE TRIGGER audit_event_no_change BEFORE UPDATE OR DELETE ON audit_event "
            "FOR EACH ROW EXECUTE FUNCTION audit_event_append_only()"
        )
        op.execute(
            "CREATE TRIGGER audit_event_no_truncate BEFORE TRUNCATE ON audit_event "
            "FOR EACH STATEMENT EXECUTE FUNCTION audit_event_append_only()"
        )
        op.execute(
            "ALTER TABLE audit_event ADD CONSTRAINT ck_audit_event_sealed "
            "CHECK (seq IS NOT NULL AND row_hash IS NOT NULL) NOT VALID"
        )
    else:
        op.execute(
            "CREATE TRIGGER audit_event_no_update BEFORE UPDATE ON audit_event "
            "BEGIN SELECT RAISE(ABORT, 'audit_event is append-only: UPDATE refused'); END"
        )
        op.execute(
            "CREATE TRIGGER audit_event_no_delete BEFORE DELETE ON audit_event "
            "BEGIN SELECT RAISE(ABORT, 'audit_event is append-only: DELETE refused'); END"
        )
        op.execute(
            "CREATE TRIGGER audit_event_sealed BEFORE INSERT ON audit_event "
            "WHEN NEW.seq IS NULL OR NEW.row_hash IS NULL "
            "BEGIN SELECT RAISE(ABORT, 'audit_event rows must be sealed into the chain'); END"
        )


def _drop_guards() -> None:
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        op.execute("ALTER TABLE audit_event DROP CONSTRAINT IF EXISTS ck_audit_event_sealed")
        op.execute("DROP TRIGGER IF EXISTS audit_event_no_truncate ON audit_event")
        op.execute("DROP TRIGGER IF EXISTS audit_event_no_change ON audit_event")
        op.execute("DROP FUNCTION IF EXISTS audit_event_append_only()")
    else:
        for name in ("audit_event_no_update", "audit_event_no_delete", "audit_event_sealed"):
            op.execute(f"DROP TRIGGER IF EXISTS {name}")


def upgrade() -> None:
    with op.batch_alter_table("audit_event") as batch:
        batch.add_column(sa.Column("seq", sa.BigInteger()))
        batch.add_column(sa.Column("prev_hash", sa.String(64)))
        batch.add_column(sa.Column("row_hash", sa.String(64)))
        batch.create_unique_constraint("uq_audit_chain_seq", ["org_id", "seq"])

    op.create_table(
        "audit_chain_head",
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), primary_key=True),
        sa.Column("last_seq", sa.BigInteger(), nullable=False),
        sa.Column("last_hash", sa.String(64), nullable=False),
        sa.Column("updated_at", _ts(), nullable=False),
    )
    op.create_table(
        "audit_verification",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organization.id"), nullable=False),
        sa.Column("checked_at", _ts(), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("rows_checked", sa.Integer(), nullable=False),
        sa.Column("legacy_rows", sa.Integer(), nullable=False),
        sa.Column("last_seq", sa.BigInteger()),
        sa.Column("head_hash", sa.String(64)),
        sa.Column("first_break_seq", sa.BigInteger()),
        sa.Column("problem", sa.String(300)),
    )
    op.create_index("ix_audit_verification_org_id", "audit_verification", ["org_id"])
    op.create_index("ix_audit_verification_org_time", "audit_verification", ["org_id", "checked_at"])
    op.execute(
        sa.text(
            "INSERT INTO audit_chain_head (org_id, last_seq, last_hash, updated_at) "
            "SELECT id, 0, :genesis, created_at FROM organization"
        ).bindparams(genesis=GENESIS_HASH)
    )

    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        enable_tenant_rls(conn, "audit_chain_head")
        enable_tenant_rls(conn, "audit_verification")
    _create_guards()


def downgrade() -> None:
    _drop_guards()
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        disable_tenant_rls(conn, "audit_verification")
        disable_tenant_rls(conn, "audit_chain_head")
    op.drop_table("audit_verification")
    op.drop_table("audit_chain_head")
    with op.batch_alter_table("audit_event") as batch:
        batch.drop_constraint("uq_audit_chain_seq", type_="unique")
        batch.drop_column("row_hash")
        batch.drop_column("prev_hash")
        batch.drop_column("seq")
