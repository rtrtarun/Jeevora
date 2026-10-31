import logging
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from jeevora.application.pagination import paginate_query
from jeevora.application.views import PageResponse
from jeevora.domain.actor import Actor
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.audit_chain import (
    AuditChainVerifier,
    ChainVerification,
    queue_audit_event,
    record_verification,
)
from jeevora.infrastructure.models import AuditEvent, AuditVerification, Organization
from jeevora.infrastructure.tenancy import scope_session
from jeevora.observability.correlation import current_correlation_id
from jeevora.observability.metrics import instruments
from jeevora.runtime import Runtime

log = logging.getLogger(__name__)


class AuditService:
    def __init__(self, session: Session, rt: Runtime) -> None:
        self.session = session
        self.rt = rt

    def record(
        self,
        case_id: uuid.UUID | None,
        actor: Actor,
        action: str,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        reason: str | None = None,
    ) -> AuditEvent:
        """Joins the caller's transaction so the audit row commits atomically with the state change.

        The row is sealed into the audit hash chain and inserted when that transaction commits.
        """
        event = _build(self.rt, case_id, actor.id, action, before, after, reason)
        queue_audit_event(self.session, event)
        return event

    def record_standalone(self, case_id: uuid.UUID | None, actor_id: str, action: str, reason: str | None) -> None:
        """Commits independently, for denials and blocked actions whose surrounding transaction rolls back."""
        org = self.session.info.get("org_id")
        write_standalone(self.rt, case_id, actor_id, action, reason, org if org is not None else DEFAULT_ORG_ID)

    def for_case(self, case_id: uuid.UUID) -> list[AuditEvent]:
        self.rt.audit_sealer.seal(self.session)
        return list(self.session.scalars(self._case_stmt(case_id)))

    def page_for_case[Item](
        self, case_id: uuid.UUID, page: int, size: int, to_item: Callable[[AuditEvent], Item]
    ) -> PageResponse[Item]:
        self.rt.audit_sealer.seal(self.session)
        return paginate_query(self.session, self._case_stmt(case_id), page, size, to_item)

    def verify_chain(self) -> ChainVerification:
        """Recomputes the session's organisation's audit chain and records the result."""
        self.rt.audit_sealer.seal(self.session)
        org = self.session.info["org_id"]
        result = AuditChainVerifier(self.rt.settings.audit_key_bytes).verify(self.session, org)
        record_verification(self.session, result, self.rt.clock.now())
        _report(result)
        return result

    def page_verifications[Item](
        self, page: int, size: int, to_item: Callable[[AuditVerification], Item]
    ) -> PageResponse[Item]:
        stmt = select(AuditVerification).order_by(AuditVerification.checked_at.desc(), AuditVerification.id)
        return paginate_query(self.session, stmt, page, size, to_item)

    @staticmethod
    def _case_stmt(case_id: uuid.UUID) -> Select[Any]:
        return select(AuditEvent).where(AuditEvent.case_id == case_id).order_by(AuditEvent.occurred_at, AuditEvent.id)


def _build(
    rt: Runtime,
    case_id: uuid.UUID | None,
    actor_id: str,
    action: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    reason: str | None,
) -> AuditEvent:
    return AuditEvent(
        id=uuid.uuid4(),
        case_id=case_id,
        actor_id=actor_id,
        action=action,
        occurred_at=rt.clock.now(),
        before_state=before,
        after_state=after,
        reason=None if reason is None else reason[:1000],
        correlation_id=current_correlation_id(),
    )


def write_standalone(
    rt: Runtime,
    case_id: uuid.UUID | None,
    actor_id: str,
    action: str,
    reason: str | None,
    org_id: uuid.UUID = DEFAULT_ORG_ID,
) -> None:
    with rt.session_factory() as own:
        scope_session(own, org_id)
        queue_audit_event(own, _build(rt, case_id, actor_id, action, None, None, reason))
        own.commit()


def _report(result: ChainVerification) -> None:
    """One log line per run. A break is logged at CRITICAL for the alerting pipeline; the head is kept for anchoring."""
    if result.ok:
        log.info(
            "AUDIT_CHAIN_OK org=%s rows=%d head_seq=%s head_hash=%s",
            result.org_id, result.rows_checked, result.last_seq, result.head_hash,
        )  # fmt: skip
    else:
        log.critical(
            "AUDIT_CHAIN_BROKEN org=%s first_break_seq=%s problem=%s",
            result.org_id, result.first_break_seq, result.problem,
        )  # fmt: skip


def verify_all_organisations(rt: Runtime) -> list[ChainVerification]:
    """The worker's verification job: one scoped session per organisation, results stored and logged."""
    with rt.session_factory() as s:
        orgs = list(s.scalars(select(Organization.id).where(Organization.active.is_(True)).order_by(Organization.code)))
    results: list[ChainVerification] = []
    for org_id in orgs:
        with scope_session(rt.session_factory(), org_id) as s:
            results.append(AuditService(s, rt).verify_chain())
            s.commit()
    for r in results:
        instruments().audit_verifications.add(1, {"result": "ok" if r.ok else "broken"})
    instruments().audit_chain_ok.set(1 if all(r.ok for r in results) else 0)
    return results
