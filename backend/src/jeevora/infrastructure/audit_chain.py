"""Tamper-evident audit trail (plan item P1.4).

Each organisation has one hash chain over its `audit_event` rows:

    row_hash = HMAC-SHA256(key, canonical(row fields, seq, prev_hash))        prev_hash = previous row's row_hash

The key lives outside the database (`JEEVORA_AUDIT_CHAIN_KEY`, a Key Vault secret in production), so someone with
write access to the database alone cannot recompute a valid chain after editing, deleting or inserting rows.

Rows are sealed when the owning transaction commits, not when they are created. That keeps the chain lock
(`audit_chain_head`, `SELECT ... FOR UPDATE`) held only for the commit itself: a request that records a denial through
its own short transaction while its main transaction is still open can never wait on itself.

What the chain does not stop: someone with the key and database access can rewrite everything, and truncating the tail
together with the head row is only noticed by comparing the head against a copy kept elsewhere. Verification therefore
logs the head (`seq`, `hash`) of every run for the log pipeline to retain.
"""

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Table, event, func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session, sessionmaker

from jeevora.infrastructure.db import json_dumps
from jeevora.infrastructure.models import AuditChainHead, AuditEvent, AuditVerification
from jeevora.infrastructure.tenancy import TenantScopeError

GENESIS_HASH = "0" * 64
PENDING_KEY = "audit_pending"
DEV_KEY = b"jeevora-development-audit-chain-key"  # never accepted in production (Settings.validate_for_environment)


def _normalise(value: Any) -> Any:
    """The form a JSON value has after a database round trip, so hashing before and after storage agrees."""
    return None if value is None else json.loads(json_dumps(value))


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def row_hash(key: bytes, e: AuditEvent, org_id: uuid.UUID, seq: int, prev_hash: str) -> str:
    payload = {
        "v": 1,
        "id": str(e.id),
        "org": str(org_id),
        "seq": seq,
        "prev": prev_hash,
        "case": None if e.case_id is None else str(e.case_id),
        "actor": e.actor_id,
        "action": e.action,
        "at": _timestamp(e.occurred_at),
        "before": _normalise(e.before_state),
        "after": _normalise(e.after_state),
        "reason": e.reason,
        "cid": e.correlation_id,
    }
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def queue_audit_event(session: Session, event_row: AuditEvent) -> None:
    """Holds the row until the transaction commits, when it is sealed into the chain and inserted."""
    session.info.setdefault(PENDING_KEY, []).append(event_row)


class AuditChainSealer:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def attach(self, factory: sessionmaker[Session]) -> None:
        event.listen(factory, "before_commit", self.seal)
        event.listen(factory, "after_soft_rollback", _discard_pending)

    def seal(self, session: Session) -> None:
        """Appends the session's queued audit rows to their organisation's chain (also called to read them back)."""
        pending: list[AuditEvent] = session.info.pop(PENDING_KEY, [])
        if not pending:
            return
        org = session.info.get("org_id")
        if org is None:
            raise TenantScopeError("Audit events were recorded by a session with no organisation scope")
        head = self._lock_head(session, org)
        for e in pending:
            if e.org_id is not None and e.org_id != org:
                raise TenantScopeError("Audit event belongs to another organisation than the session")
            seq = head.last_seq + 1
            e.org_id = org
            e.seq = seq
            e.prev_hash = head.last_hash
            e.row_hash = row_hash(self._key, e, org, seq, head.last_hash)
            head.last_seq, head.last_hash = seq, e.row_hash
            head.updated_at = e.occurred_at
            session.add(e)
        session.flush()

    @staticmethod
    def _lock_head(session: Session, org: uuid.UUID) -> AuditChainHead:
        stmt = select(AuditChainHead).where(AuditChainHead.org_id == org).with_for_update()
        head = session.scalars(stmt).first()
        if head is not None:
            return head
        table = cast(Table, AuditChainHead.__table__)
        values = {"org_id": org, "last_seq": 0, "last_hash": GENESIS_HASH, "updated_at": datetime.now(UTC)}
        dialect = session.get_bind().dialect.name
        insert = postgresql.insert if dialect == "postgresql" else sqlite.insert
        # Two first writers may race; the loser's insert is ignored and both then lock the one row.
        session.connection().execute(insert(table).values(**values).on_conflict_do_nothing(index_elements=["org_id"]))
        return session.scalars(stmt).one()


def _discard_pending(session: Session, _previous: Any) -> None:
    session.info.pop(PENDING_KEY, None)


@dataclass(frozen=True)
class ChainVerification:
    org_id: uuid.UUID
    ok: bool
    rows_checked: int
    legacy_rows: int
    last_seq: int | None
    head_hash: str | None
    first_break_seq: int | None = None
    problem: str | None = None


class AuditChainVerifier:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def verify(self, session: Session, org_id: uuid.UUID) -> ChainVerification:
        """Recomputes the whole chain of one organisation. `session` must be scoped to it."""
        legacy = session.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.seq.is_(None))) or 0
        head = session.scalars(select(AuditChainHead).where(AuditChainHead.org_id == org_id)).first()
        rows = session.scalars(
            select(AuditEvent)
            .where(AuditEvent.seq.is_not(None))
            .order_by(AuditEvent.seq)
            .execution_options(yield_per=500)
        )
        expected_seq, prev, count = 1, GENESIS_HASH, 0
        for e in rows:
            count += 1
            assert e.seq is not None
            problem: str | None = None
            if e.seq != expected_seq:
                problem = f"sequence gap: expected {expected_seq}, found {e.seq}"
            elif e.prev_hash != prev:
                problem = "previous hash does not match the preceding row"
            elif e.org_id != org_id or not hmac.compare_digest(
                e.row_hash or "", row_hash(self._key, e, org_id, e.seq, prev)
            ):
                problem = "row content does not match its hash"
            if problem is not None:
                return ChainVerification(org_id, False, count, legacy, expected_seq - 1, prev, e.seq, problem)
            prev, expected_seq = e.row_hash or "", expected_seq + 1
        last_seq = expected_seq - 1
        if head is None and count:
            return ChainVerification(org_id, False, count, legacy, last_seq, prev, last_seq, "chain head is missing")
        if head is not None and (head.last_seq != last_seq or head.last_hash != (prev if count else GENESIS_HASH)):
            return ChainVerification(
                org_id, False, count, legacy, last_seq, prev, last_seq + 1,
                "rows at the end of the chain were removed or the head was altered",
            )  # fmt: skip
        return ChainVerification(org_id, True, count, legacy, last_seq or None, prev if count else None)


def record_verification(session: Session, result: ChainVerification, now: datetime) -> AuditVerification:
    row = AuditVerification(
        id=uuid.uuid4(),
        checked_at=now,
        ok=result.ok,
        rows_checked=result.rows_checked,
        legacy_rows=result.legacy_rows,
        last_seq=result.last_seq,
        head_hash=result.head_hash,
        first_break_seq=result.first_break_seq,
        problem=result.problem,
    )
    session.add(row)
    return row
