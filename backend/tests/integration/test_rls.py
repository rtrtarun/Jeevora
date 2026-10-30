"""Row-level security, least-privilege roles and the start-up role check (plan items P1.1 and P1.11).

These tests need PostgreSQL (`JEEVORA_TEST_POSTGRES_URL`); the rest of the suite runs on it as the restricted role too.
"""

import uuid
from datetime import timedelta

import pytest
import sqlalchemy as sa
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from jeevora.application.services import Services
from jeevora.config import ConfigurationError
from jeevora.domain.enums import TaskStatus
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.migrate import alembic_config
from jeevora.infrastructure.models import AuditEvent, CaseRecord, TaskItem
from jeevora.infrastructure.rls import TENANT_TABLES_0008, tables_without_policy
from jeevora.infrastructure.roles import check_database_role, tenant_table_names
from jeevora.infrastructure.tenancy import _on_execute, scope_session
from jeevora.runtime import Runtime, build_runtime
from jeevora.workflows.gap_detection import GapDetectionService
from tests.conftest import PASSWORD
from tests.integration.test_tenancy import INTEG_A, INTEG_B, _create
from tests.support import pg
from tests.support.orgs import ORG_B

pytestmark = pytest.mark.postgres


def _database(rt: Runtime) -> str:
    return str(rt.engine.url.database)


def _as(role: str, rt: Runtime) -> sa.Engine:
    return sa.create_engine(pg.role_url(role, _database(rt)), isolation_level="AUTOCOMMIT")


def _count(conn: sa.Connection, table: str) -> int:
    return int(conn.execute(sa.text(f'SELECT count(*) FROM "{table}"')).scalar() or 0)


def test_every_tenant_table_has_the_tenant_policy(rt: Runtime) -> None:
    owner = pg.admin_engine(_database(rt))
    with owner.connect() as conn:
        assert tables_without_policy(conn, tenant_table_names()) == []
    owner.dispose()
    assert set(TENANT_TABLES_0008) <= set(tenant_table_names())


def test_raw_sql_sees_only_the_organisation_the_transaction_was_given(two_orgs: Runtime) -> None:
    a = _create(two_orgs, INTEG_A, "SYN-R-1")
    b = _create(two_orgs, INTEG_B, "SYN-R-2")
    with two_orgs.engine.connect() as conn:
        assert _count(conn, "case_record") == 0, "no organisation set: nothing is visible"
        conn.execute(sa.text("SELECT set_config('app.org_id', :o, true)"), {"o": str(DEFAULT_ORG_ID)})
        seen = {r[0] for r in conn.execute(sa.text("SELECT id FROM case_record"))}
        assert seen == {a}
        conn.execute(sa.text("SELECT set_config('app.org_id', :o, true)"), {"o": str(ORG_B)})
        assert {r[0] for r in conn.execute(sa.text("SELECT id FROM case_record"))} == {b}
        conn.rollback()


def test_the_organisation_does_not_leak_through_the_connection_pool(rt: Runtime) -> None:
    engine = sa.create_engine(rt.engine.url, pool_size=1, max_overflow=0)
    with engine.connect() as conn:
        conn.execute(sa.text("SELECT set_config('app.org_id', :o, true)"), {"o": str(DEFAULT_ORG_ID)})
        conn.commit()
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT current_setting('app.org_id', true)")).scalar() in (None, "")
    engine.dispose()


def test_a_row_cannot_be_written_for_another_organisation(two_orgs: Runtime) -> None:
    now = two_orgs.clock.now()
    with two_orgs.engine.connect() as conn:
        conn.execute(sa.text("SELECT set_config('app.org_id', :o, true)"), {"o": str(DEFAULT_ORG_ID)})
        with pytest.raises(sa.exc.DBAPIError, match="row-level security"):
            conn.execute(
                sa.text(
                    "INSERT INTO consent (id, org_id, synthetic_patient_id, purpose, status, source, recorded_by, "
                    "recorded_at) VALUES (:i, :o, 'SYN-X', 'NOTIFICATION', 'GRANTED', 's', 'u', :t)"
                ).bindparams(sa.bindparam("i", type_=sa.Uuid()), sa.bindparam("o", type_=sa.Uuid())),
                {"i": uuid.uuid4(), "o": ORG_B, "t": now},
            )
        conn.rollback()


def test_database_isolation_holds_even_if_the_application_filter_is_missing(
    two_orgs: Runtime, client: TestClient
) -> None:
    """Simulates an application bug: the ORM filter is removed, yet other organisations stay invisible."""
    a = _create(two_orgs, INTEG_A, "SYN-R-1")
    b = _create(two_orgs, INTEG_B, "SYN-R-2")
    event.remove(two_orgs.session_factory, "do_orm_execute", _on_execute)
    try:
        coordinator = ("coordinator1", PASSWORD)
        listed = client.get("/api/v1/cases?size=100", auth=coordinator).json()
        assert {c["id"] for c in listed["items"]} == {str(a)}
        assert client.get(f"/api/v1/cases/{b}", auth=coordinator).status_code == 404
        assert client.post(f"/api/v1/cases/{b}/ai-summary", auth=coordinator).status_code == 404
        assert client.get(f"/api/v1/cases/{b}/timeline", auth=coordinator).status_code == 404
        assert client.get("/api/v1/analytics/summary", auth=coordinator).json()["totalCases"] == 1
        with scope_session(two_orgs.session_factory(), DEFAULT_ORG_ID) as s:
            assert {c.id for c in s.scalars(select(CaseRecord))} == {a}
            assert s.scalars(select(AuditEvent).where(AuditEvent.org_id == ORG_B)).all() == []
    finally:
        event.listen(two_orgs.session_factory, "do_orm_execute", _on_execute)


def test_the_worker_role_can_run_gap_detection_for_every_organisation(two_orgs: Runtime) -> None:
    a = _create(two_orgs, INTEG_A, "SYN-W-1")
    b = _create(two_orgs, INTEG_B, "SYN-W-2")
    worker = build_runtime(two_orgs.settings, pg.role_url("jeevora_worker", _database(two_orgs)))
    try:
        worker.clock.set_offset(timedelta(days=60))
        summary = GapDetectionService(worker).run_once()
        assert summary.evaluated >= 2 and summary.conflicts == 0
    finally:
        worker.engine.dispose()
    for org, case_id in ((DEFAULT_ORG_ID, a), (ORG_B, b)):
        with scope_session(two_orgs.session_factory(), org) as s:
            open_tasks = s.scalars(
                select(TaskItem).where(TaskItem.case_id == case_id, TaskItem.status == TaskStatus.OPEN)
            )
            assert open_tasks.all(), f"no exception task was raised for the case of {org}"
            actions = {a for (a,) in s.execute(select(AuditEvent.action).where(AuditEvent.case_id == case_id))}
            assert actions, "worker activity must be audited"
    with scope_session(two_orgs.session_factory(), DEFAULT_ORG_ID) as s:
        assert Services(s, two_orgs).audit.verify_chain().ok


def _denied(engine: sa.Engine, statement: str, params: dict[str, object] | None = None) -> None:
    with engine.connect() as conn, pytest.raises(sa.exc.DBAPIError, match="permission denied|row-level security"):
        conn.execute(sa.text(statement), params or {})


def test_the_application_role_cannot_rewrite_history_or_reference_data(rt: Runtime) -> None:
    app = _as("jeevora_app", rt)
    for table in ("audit_event", "case_event", "ownership_history", "audit_verification"):
        _denied(app, f'UPDATE "{table}" SET org_id = org_id')
        _denied(app, f'DELETE FROM "{table}"')
    _denied(app, "TRUNCATE audit_event")
    _denied(
        app,
        "INSERT INTO organization (id, code, name, active, created_at) "
        "VALUES (gen_random_uuid(), 'x', 'x', true, now())",
    )
    _denied(app, "UPDATE workflow_definition SET status = 'RETIRED'")
    _denied(app, "DELETE FROM workflow_stage")
    _denied(app, "CREATE TABLE sneaky (id int)")
    app.dispose()


def test_the_worker_role_cannot_touch_what_it_does_not_need(rt: Runtime) -> None:
    worker = _as("jeevora_worker", rt)
    _denied(worker, "DELETE FROM case_record")
    _denied(worker, "UPDATE consent SET status = 'GRANTED'")
    _denied(
        worker,
        "INSERT INTO app_user (username, org_id, display_name, roles, active, created_at, last_seen_at) "
        f"VALUES ('x', '{DEFAULT_ORG_ID}', 'x', '[]', true, now(), now())",
    )
    _denied(worker, "UPDATE audit_event SET org_id = org_id")
    worker.dispose()


def test_the_audit_reader_reads_every_organisations_audit_and_nothing_else(two_orgs: Runtime) -> None:
    _create(two_orgs, INTEG_A, "SYN-A-1")
    _create(two_orgs, INTEG_B, "SYN-A-2")
    reader = _as("jeevora_audit_reader", two_orgs)
    with reader.connect() as conn:
        orgs = {r[0] for r in conn.execute(sa.text("SELECT DISTINCT org_id FROM audit_event"))}
        assert orgs == {DEFAULT_ORG_ID, ORG_B}
        assert _count(conn, "audit_chain_head") >= 2
    _denied(reader, "SELECT * FROM case_record")
    _denied(reader, "UPDATE audit_event SET org_id = org_id")
    _denied(reader, "DELETE FROM audit_event")
    reader.dispose()


def test_a_role_that_bypasses_row_level_security_is_refused_at_start_up(rt: Runtime) -> None:
    settings = rt.settings.model_copy(update={"db_require_restricted_role": True})
    check_database_role(rt.engine, settings)  # jeevora_app: restricted, passes
    owner = sa.create_engine(pg.admin_url(_database(rt)))
    with pytest.raises(ConfigurationError, match="bypasses row-level security"):
        check_database_role(owner, settings)
    owner.dispose()


def test_migrations_are_reversible_on_postgresql(rt: Runtime) -> None:
    owner = pg.admin_engine(_database(rt))
    cfg = alembic_config()
    with owner.connect() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0007")
        policies = sa.text("SELECT count(*) FROM pg_policies WHERE policyname = 'tenant_isolation'")
        assert conn.execute(policies).scalar() == 0
        assert conn.execute(sa.text("SELECT to_regproc('app_current_org')")).scalar() is None
        assert conn.execute(sa.text("SELECT to_regclass('audit_chain_head')")).scalar() is None
        command.upgrade(cfg, "head")
        assert tables_without_policy(conn, tenant_table_names()) == []
    owner.dispose()
