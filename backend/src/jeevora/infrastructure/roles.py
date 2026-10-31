"""Least-privilege database roles (plan item P1.11).

Four roles with different reach, none of them able to bypass row-level security or change the audit trail:

- migrator (the schema owner): `jeevora-migrate` only. DDL; never used at run time.
- `jeevora_app`: the API. Reads and writes tenant data; insert-only on the history tables.
- `jeevora_worker`: the deadline and escalation worker. Reads everything, writes only what escalation changes.
- `jeevora_audit_reader`: auditors and the SIEM export. Read-only on the audit tables, across organisations.

Roles (with logins) are created by infrastructure (`infra/postgres/roles.sql`); `apply_role_grants` only grants and
revokes on tables, and is safe to repeat. `jeevora-migrate` runs it after every migration, so a new table never stays
unprotected. Row-level security itself is `infrastructure/rls.py`.
"""

import re

from sqlalchemy import Connection, Engine, text

from jeevora.config import ConfigurationError, Settings
from jeevora.infrastructure.models import OrgScoped
from jeevora.infrastructure.rls import assert_restricted_role

_ROLE_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

# Rows here are never changed or removed once written, by any application role.
INSERT_ONLY = ("audit_event", "case_event", "ownership_history", "audit_verification")
# Reference data changed only by migrations (published workflow versions are immutable).
READ_ONLY_FOR_APP = (
    "organization",
    "workflow_definition",
    "workflow_stage",
    "workflow_transition",
    "evidence_rule",
    "escalation_rule",
    "alembic_version",
)
# What the worker writes: it escalates cases, raises tasks and records audit, and nothing else.
WORKER_INSERT = (
    "case_event",
    "task_item",
    "audit_event",
    "ownership_history",
    "audit_verification",
    "audit_chain_head",
    "evidence",  # delivery evidence recorded when the outbox sends a notification
    "worker_heartbeat",
    "shadow_action",  # what a shadow-mode run would have done
)
WORKER_UPDATE = (
    "case_record",
    "task_item",
    "audit_chain_head",
    "outbox_event",
    "communication",  # delivery status and send time
    "worker_heartbeat",
)
AUDIT_TABLES = ("audit_event", "audit_chain_head", "audit_verification")


def tenant_table_names() -> list[str]:
    return sorted(str(m.__tablename__) for m in OrgScoped.__subclasses__())  # type: ignore[attr-defined]


def _ident(conn: Connection, name: str) -> str:
    if not _ROLE_NAME.match(name):
        raise ConfigurationError(f"Unsafe database role name: {name!r}")
    return conn.dialect.identifier_preparer.quote(name)


def apply_role_grants(engine: Engine, settings: Settings) -> list[str]:
    """Resets and applies table privileges for the application roles. Returns the roles that were configured."""
    if engine.dialect.name != "postgresql":
        return []
    wanted = [settings.db_role_app, settings.db_role_worker, settings.db_role_audit_reader]
    with engine.begin() as conn:
        rows = conn.execute(text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:n)"), {"n": wanted})
        present = {r[0] for r in rows}
        missing = [r for r in wanted if r not in present]
        if missing and settings.is_production:
            raise ConfigurationError(
                f"Database roles are missing: {', '.join(missing)}. Create them first (infra/postgres/roles.sql)."
            )
        rows = conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"))
        tables = {r[0] for r in rows}
        # Ordinary users must not create objects in the schema the application tables live in.
        conn.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
        if settings.db_role_app in present:
            _grant_app(conn, settings.db_role_app, tables)
        if settings.db_role_worker in present:
            _grant_worker(conn, settings.db_role_worker, tables)
        if settings.db_role_audit_reader in present:
            _grant_audit_reader(conn, settings.db_role_audit_reader, tables)
    return sorted(present)


def _reset(conn: Connection, role: str) -> str:
    r = _ident(conn, role)
    conn.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {r}"))
    conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {r}"))
    return r


def _grant_app(conn: Connection, role: str, tables: set[str]) -> None:
    r = _reset(conn, role)
    conn.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {r}"))
    for t in INSERT_ONLY:
        if t in tables:
            conn.execute(text(f'REVOKE UPDATE, DELETE, TRUNCATE ON "{t}" FROM {r}'))
    for t in READ_ONLY_FOR_APP:
        if t in tables:
            conn.execute(text(f'REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON "{t}" FROM {r}'))


def _grant_worker(conn: Connection, role: str, tables: set[str]) -> None:
    r = _reset(conn, role)
    conn.execute(text(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {r}"))
    for t in WORKER_INSERT:
        if t in tables:
            conn.execute(text(f'GRANT INSERT ON "{t}" TO {r}'))
    for t in WORKER_UPDATE:
        if t in tables:
            conn.execute(text(f'GRANT UPDATE ON "{t}" TO {r}'))


def _grant_audit_reader(conn: Connection, role: str, tables: set[str]) -> None:
    r = _reset(conn, role)
    for t in (*AUDIT_TABLES, "organization"):
        if t in tables:
            conn.execute(text(f'GRANT SELECT ON "{t}" TO {r}'))
    for t in AUDIT_TABLES:
        if t in tables:
            conn.execute(text(f'DROP POLICY IF EXISTS audit_reader_select ON "{t}"'))
            conn.execute(text(f'CREATE POLICY audit_reader_select ON "{t}" FOR SELECT TO {r} USING (true)'))


def check_database_role(engine: Engine, settings: Settings) -> None:
    """Start-up check: in production the API and worker must not run as a role that bypasses row-level security."""
    required = settings.is_production
    if settings.db_require_restricted_role is not None:
        required = settings.db_require_restricted_role
    if not required or engine.dialect.name != "postgresql":
        return
    with engine.connect() as conn:
        assert_restricted_role(conn, tenant_table_names())
