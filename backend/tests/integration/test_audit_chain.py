import logging
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.application.audit import AuditService, verify_all_organisations, write_standalone
from jeevora.domain.actor import Actor
from jeevora.domain.enums import Role
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.audit_chain import GENESIS_HASH, AuditChainVerifier
from jeevora.infrastructure.models import AuditEvent
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from tests.conftest import PASSWORD, uow
from tests.support import pg
from tests.support.orgs import ORG_B

ACTOR = Actor.of("coordinator1", Role.COORDINATOR)


def _record(rt: Runtime, count: int, org: uuid.UUID = DEFAULT_ORG_ID, action: str = "TEST_EVENT") -> None:
    with scope_session(rt.session_factory(), org) as s:
        audit = AuditService(s, rt)
        for i in range(count):
            audit.record(None, ACTOR, f"{action}_{i}", {"n": i}, {"n": i + 1}, f"reason {i}")
        s.commit()


def _verify(rt: Runtime, org: uuid.UUID = DEFAULT_ORG_ID, key: bytes | None = None):  # type: ignore[no-untyped-def]
    with scope_session(rt.session_factory(), org) as s:
        return AuditChainVerifier(key or rt.settings.audit_key_bytes).verify(s, org)


@contextmanager
def _bypassing_guards(rt: Runtime) -> Iterator[sa.Connection]:
    """A connection that may edit audit rows: what an attacker with owner access to the database could do."""
    if pg.enabled():
        engine = pg.admin_engine(str(rt.engine.url.database))
        with engine.connect() as conn:
            conn.execute(sa.text("ALTER TABLE audit_event DISABLE TRIGGER USER"))
            try:
                yield conn
            finally:
                conn.execute(sa.text("ALTER TABLE audit_event ENABLE TRIGGER USER"))
        engine.dispose()
        return
    with rt.engine.connect() as conn:
        triggers = conn.execute(
            sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'audit_event'")
        ).all()
        for name, _ in triggers:
            conn.execute(sa.text(f"DROP TRIGGER {name}"))
        try:
            yield conn
        finally:
            for _, ddl in triggers:
                conn.execute(sa.text(ddl))
            conn.commit()


def _rows(rt: Runtime, org: uuid.UUID) -> list[AuditEvent]:
    with scope_session(rt.session_factory(), org) as s:
        return list(s.scalars(select(AuditEvent).order_by(AuditEvent.seq)))


def test_events_are_chained_per_organisation_from_one(two_orgs: Runtime) -> None:
    _record(two_orgs, 3)
    _record(two_orgs, 2, ORG_B)
    mine, theirs = _rows(two_orgs, DEFAULT_ORG_ID), _rows(two_orgs, ORG_B)
    assert [r.seq for r in mine] == [1, 2, 3] and [r.seq for r in theirs] == [1, 2]
    assert mine[0].prev_hash == GENESIS_HASH and theirs[0].prev_hash == GENESIS_HASH
    assert mine[1].prev_hash == mine[0].row_hash
    assert {r.row_hash for r in mine}.isdisjoint({r.row_hash for r in theirs})
    result_a, result_b = _verify(two_orgs), _verify(two_orgs, ORG_B)
    assert result_a.ok and result_a.rows_checked == 3 and result_a.last_seq == 3
    assert result_b.ok and result_b.rows_checked == 2


def test_an_empty_trail_verifies(rt: Runtime) -> None:
    result = _verify(rt)
    assert result.ok and result.rows_checked == 0 and result.last_seq is None


def test_a_rolled_back_transaction_leaves_no_trace_but_standalone_denials_survive(rt: Runtime) -> None:
    _record(rt, 1)
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        AuditService(s, rt).record(None, ACTOR, "NEVER_COMMITTED")
        s.rollback()
    write_standalone(rt, None, "coordinator1", "ACCESS_DENIED", "GET /x")
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        actions = [a for (a,) in s.execute(select(AuditEvent.action).order_by(AuditEvent.seq))]
    assert actions == ["TEST_EVENT_0", "ACCESS_DENIED"]
    assert _verify(rt).ok


def test_an_audit_row_can_be_read_back_inside_its_own_transaction(rt: Runtime) -> None:
    with uow(rt) as svc:
        svc.audit.record(None, ACTOR, "READ_BACK", None, None, None)
        assert [a.action for a in svc.audit.for_case(uuid.uuid4())] == []
        assert svc.session.scalars(select(AuditEvent.action)).all() == ["READ_BACK"]


def test_the_database_refuses_to_change_or_remove_audit_rows(rt: Runtime) -> None:
    _record(rt, 2)
    owner = pg.admin_engine(str(rt.engine.url.database)) if pg.enabled() else rt.engine
    for statement in ("UPDATE audit_event SET reason = 'edited'", "DELETE FROM audit_event"):
        with owner.connect() as conn, pytest.raises(sa.exc.DBAPIError, match="append-only"):
            conn.execute(sa.text(statement))
    if pg.enabled():
        with owner.connect() as conn, pytest.raises(sa.exc.DBAPIError, match="append-only"):
            conn.execute(sa.text("TRUNCATE audit_event"))
        owner.dispose()
    assert _verify(rt).ok


def test_the_database_refuses_an_unsealed_audit_row(rt: Runtime) -> None:
    owner = pg.admin_engine(str(rt.engine.url.database)) if pg.enabled() else rt.engine
    with owner.connect() as conn, pytest.raises(sa.exc.DBAPIError):
        conn.execute(
            sa.text("INSERT INTO audit_event (id, org_id, action, occurred_at) VALUES (:i, :o, 'RAW', :t)").bindparams(
                sa.bindparam("i", type_=sa.Uuid()), sa.bindparam("o", type_=sa.Uuid())
            ),
            {"i": uuid.uuid4(), "o": DEFAULT_ORG_ID, "t": rt.clock.now()},
        )
    if pg.enabled():
        owner.dispose()


def _edit(rt: Runtime, sql: str) -> None:
    with _bypassing_guards(rt) as conn:
        conn.execute(sa.text(sql))
        conn.commit()


@pytest.mark.parametrize(
    ("name", "sql", "expected_break"),
    [
        ("edited content", "UPDATE audit_event SET reason = 'changed' WHERE seq = 2", 2),
        ("edited state", "UPDATE audit_event SET after_state = '{\"n\": 99}' WHERE seq = 3", 3),
        ("actor rewritten", "UPDATE audit_event SET actor_id = 'someone-else' WHERE seq = 1", 1),
        ("deleted middle row", "DELETE FROM audit_event WHERE seq = 2", 3),
        ("reordered rows", "UPDATE audit_event SET seq = seq + 100 WHERE seq = 2", 3),
        ("tail removed but head kept", "DELETE FROM audit_event WHERE seq = 4", 4),
        ("head rewritten", "UPDATE audit_chain_head SET last_seq = 9", 5),
    ],
)
def test_tampering_is_detected(rt: Runtime, name: str, sql: str, expected_break: int) -> None:
    _record(rt, 4)
    assert _verify(rt).ok
    _edit(rt, sql)
    result = _verify(rt)
    assert not result.ok, name
    assert result.first_break_seq == expected_break, f"{name}: {result.problem}"


def test_a_forged_row_without_the_key_is_detected(rt: Runtime) -> None:
    _record(rt, 2)
    with _bypassing_guards(rt) as conn:
        last = conn.execute(sa.text("SELECT row_hash FROM audit_event WHERE seq = 2")).scalar()
        conn.execute(
            sa.text(
                "INSERT INTO audit_event (id, org_id, action, occurred_at, seq, prev_hash, row_hash) "
                "VALUES (:i, :o, 'FORGED', :t, 3, :p, :h)"
            ).bindparams(
                sa.bindparam("i", type_=sa.Uuid()),
                sa.bindparam("o", type_=sa.Uuid()),
                sa.bindparam("t", type_=sa.DateTime(timezone=True)),
            ),
            {"i": uuid.uuid4(), "o": DEFAULT_ORG_ID, "t": rt.clock.now(), "p": last, "h": "f" * 64},
        )
        conn.commit()
    result = _verify(rt)
    assert not result.ok and result.first_break_seq == 3


def test_a_chain_cannot_be_recomputed_without_the_key(rt: Runtime) -> None:
    _record(rt, 2)
    wrong = _verify(rt, key=b"someone-who-guessed-the-algorithm-but-not-the-key")
    assert not wrong.ok and wrong.first_break_seq == 1


def test_worker_job_stores_results_and_logs_a_break_at_critical(rt: Runtime, caplog: pytest.LogCaptureFixture) -> None:
    _record(rt, 3)
    with caplog.at_level(logging.INFO):
        assert [r.ok for r in verify_all_organisations(rt)] == [True]
    assert any("AUDIT_CHAIN_OK" in r.message for r in caplog.records)
    caplog.clear()
    _edit(rt, "UPDATE audit_event SET reason = 'changed' WHERE seq = 1")
    with caplog.at_level(logging.INFO):
        assert [r.ok for r in verify_all_organisations(rt)] == [False]
    broken = [r for r in caplog.records if "AUDIT_CHAIN_BROKEN" in r.message]
    assert broken and broken[0].levelno == logging.CRITICAL and "first_break_seq=1" in broken[0].message


def test_api_lets_an_auditor_verify_and_list_runs_and_refuses_others(rt: Runtime, client: TestClient) -> None:
    _record(rt, 2)
    auditor = ("auditor1", PASSWORD)
    ok = client.post("/api/v1/audit/verify", auth=auditor)
    assert ok.status_code == 200 and ok.json()["ok"] is True and ok.json()["rowsChecked"] >= 2
    listed = client.get("/api/v1/audit/verifications", auth=auditor).json()
    assert listed["total"] == 1 and listed["items"][0]["ok"] is True
    for user in ("coordinator1", "clinician1", "integration1"):
        assert client.post("/api/v1/audit/verify", auth=(user, PASSWORD)).status_code == 403
        assert client.get("/api/v1/audit/verifications", auth=(user, PASSWORD)).status_code == 403
    _edit(rt, "UPDATE audit_event SET reason = 'changed' WHERE seq = 1")
    broken = client.post("/api/v1/audit/verify", auth=auditor).json()
    assert broken["ok"] is False and broken["firstBreakSeq"] == 1


@pytest.mark.postgres
def test_concurrent_writers_never_fork_the_chain(rt: Runtime) -> None:
    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(5):
                write_standalone(rt, None, f"actor{n}", f"CONCURRENT_{n}_{i}", None)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    result = _verify(rt)
    assert result.ok and result.rows_checked == 40 and result.last_seq == 40
