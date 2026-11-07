import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from jeevora.application.access import read_condition, require_write
from jeevora.application.ai import AiOrchestrator
from jeevora.application.audit import AuditService
from jeevora.application.consent import ConsentService
from jeevora.application.evidence import EvidenceService
from jeevora.application.features import FeatureFlags
from jeevora.application.outbox import OutboxService
from jeevora.application.pagination import paginate_query
from jeevora.application.queries import communication_view
from jeevora.application.shadow import ShadowService
from jeevora.application.views import CommunicationView, PageResponse
from jeevora.domain.actor import Actor
from jeevora.domain.enums import (
    ApprovalStatus,
    CaseStatus,
    ConsentPurpose,
    DeliveryStatus,
    OutboxKind,
    ShadowKind,
    UnderstandingStatus,
)
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import CaseRecord, Communication
from jeevora.runtime import Runtime
from jeevora.workflows.engine import WorkflowService

_OPEN = (ApprovalStatus.DRAFT, ApprovalStatus.EDITED)


class DraftService:
    """Human-in-the-loop communication drafts.

    Nothing is sent until an authorised reviewer approves, and the case state is revalidated at approval time. Approval
    queues the send in the outbox (same transaction); the dispatcher sends it and records the delivery result.
    """

    def __init__(
        self,
        session: Session,
        rt: Runtime,
        ai: AiOrchestrator,
        workflow: WorkflowService,
        evidence: EvidenceService,
        audit: AuditService,
        consent: ConsentService,
        outbox: OutboxService,
    ) -> None:
        self.consent = consent
        self.outbox = outbox
        self.session = session
        self.rt = rt
        self.ai = ai
        self.workflow = workflow
        self.evidence = evidence
        self.audit = audit

    def pending(self, page: int, size: int, actor: Actor) -> PageResponse[CommunicationView]:
        stmt = select(Communication).where(Communication.approval_status.in_(_OPEN))
        visible = read_condition(self.session, self.rt, actor)
        if visible is not None:
            stmt = stmt.where(Communication.case_id.in_(select(CaseRecord.id).where(visible)))
        stmt = stmt.order_by(Communication.created_at, Communication.id)
        return paginate_query(self.session, stmt, page, size, communication_view)

    def create_draft(self, case_id: uuid.UUID, actor: Actor) -> Communication:
        """Generates a reviewable draft; returns the existing open draft instead of creating a duplicate."""
        actor.authorize(Permission.DRAFT_COMMUNICATION)
        c = self.session.get(CaseRecord, case_id)
        if c is None:
            raise ApiError.not_found("Case")
        require_write(self.session, self.rt, c, actor)
        if c.status != CaseStatus.NOTIFICATION_PENDING:
            raise ApiError.rule(
                "INVALID_STATE", f"A notification draft needs the case in NOTIFICATION_PENDING (now {c.status})"
            )
        existing = self.session.scalars(
            select(Communication).where(Communication.case_id == case_id, Communication.approval_status.in_(_OPEN))
        ).first()
        if existing is not None:
            return existing
        result = self.ai.draft(c, actor)
        missing = list(result.missing_information) + [f"Validation: {w}" for w in result.validation_warnings]
        m = Communication(
            id=uuid.uuid4(),
            case_id=case_id,
            channel=result.channel,
            template_id=result.generated_by,
            approval_status=ApprovalStatus.DRAFT,
            delivery_status=DeliveryStatus.NOT_SENT,
            acknowledgement_status="NONE",
            understanding_status=UnderstandingStatus.UNKNOWN,
            support_requested=False,
            human_outreach_required=False,
            draft_text=result.text,
            ai_generated=True,
            generated_by=f"{result.generated_by} (fallback)" if result.fallback else result.generated_by,
            supporting_facts=[
                f.model_dump(mode="json", by_alias=True, exclude_none=True) for f in result.supporting_facts
            ],
            missing_information=missing,
            created_by=actor.id,
            created_at=self.rt.clock.now(),
        )
        self.session.add(m)
        self._event(case_id, "DRAFT_CREATED", actor, {"draftId": m.id, "generatedBy": m.generated_by})
        return m

    def edit(self, draft_id: uuid.UUID, text: str, actor: Actor) -> Communication:
        actor.authorize(Permission.DRAFT_COMMUNICATION)
        m = self._open_draft(draft_id)
        self._require_team(m, actor)
        before = {"approvalStatus": m.approval_status, "length": len(m.draft_text)}
        self._decide(m, ApprovalStatus.EDITED, draft_text=text.strip())
        self.audit.record(
            m.case_id, actor, "DRAFT_EDITED", before,
            {"approvalStatus": m.approval_status, "length": len(m.draft_text)}, None,
        )  # fmt: skip
        self._event(m.case_id, "DRAFT_EDITED", actor, {"draftId": draft_id})
        return m

    def reject(self, draft_id: uuid.UUID, reason: str, actor: Actor) -> Communication:
        actor.authorize(Permission.APPROVE_COMMUNICATION)
        m = self._open_draft(draft_id)
        self._require_team(m, actor)
        self._decide(m, ApprovalStatus.REJECTED)
        self.audit.record(m.case_id, actor, "DRAFT_REJECTED", None, {"draftId": draft_id}, reason)
        self._event(m.case_id, "DRAFT_REJECTED", actor, {"draftId": draft_id})
        return m

    def approve(self, draft_id: uuid.UUID, simulated_delivery: str | None, actor: Actor) -> Communication:
        """Consequential action.

        Revalidates that the case is still awaiting notification and queues only the bounded send. The dispatcher
        sends it and records delivery separately from approval.
        """
        actor.authorize(Permission.APPROVE_COMMUNICATION)
        if simulated_delivery is not None and simulated_delivery.upper() not in ("DELIVERED", "FAILED"):
            raise ApiError.bad_request("VALIDATION_FAILED", "simulatedDelivery must be DELIVERED or FAILED")
        m = self.session.get(Communication, draft_id)
        if m is None:
            raise ApiError.not_found("Draft")
        if m.approval_status not in _OPEN:
            raise ApiError.conflict("ALREADY_DECIDED", f"Draft is already {m.approval_status}")
        c = self.session.get(CaseRecord, m.case_id)
        if c is None:
            raise ApiError.not_found("Case")
        require_write(self.session, self.rt, c, actor)
        if c.status != CaseStatus.NOTIFICATION_PENDING:
            self.audit.record_standalone(
                c.id, actor.id, "APPROVAL_BLOCKED", f"Case is {c.status}; draft {draft_id} is stale"
            )
            raise ApiError.conflict(
                "STALE_DRAFT", f"The case moved to {c.status}; this draft is stale, refresh and review again"
            )
        if FeatureFlags(self.session, self.rt).shadow:
            ShadowService(self.session, self.rt).record_standalone(
                c.id, ShadowKind.SEND_NOTIFICATION, "Would have approved the draft and sent the notification",
                f"approve:{draft_id}", actor, {"draftId": draft_id, "channel": m.channel},
            )  # fmt: skip
            raise ApiError.conflict(
                "SHADOW_MODE", "Shadow mode is on: this was recorded as 'would have done' and nothing was sent"
            )
        decision = self.consent.check(c.synthetic_patient_id, ConsentPurpose.NOTIFICATION, m.channel)
        if not decision.allowed:
            self.consent.block_contact(c, decision, actor)
            raise ApiError.rule("CONSENT_REQUIRED", f"{decision.reason}; a human outreach task was opened")
        self._decide(m, ApprovalStatus.APPROVED, approved_by=actor.id, queued_at=self.rt.clock.now())
        self.outbox.enqueue(
            OutboxKind.NOTIFICATION_SEND,
            c.id,
            m.id,
            f"notification:{m.id}",
            {"simulatedDelivery": simulated_delivery},
            actor,
        )

        details: dict[str, Any] = {"draftId": draft_id, "deliveryStatus": DeliveryStatus.QUEUED}
        self.audit.record(c.id, actor, "DRAFT_APPROVED", None, details, None)
        self._event(c.id, "DRAFT_APPROVED", actor, details)
        return m

    def _require_team(self, m: Communication, actor: Actor) -> None:
        c = self.session.get(CaseRecord, m.case_id)
        if c is not None:
            require_write(self.session, self.rt, c, actor)

    def _decide(self, m: Communication, to: ApprovalStatus, **values: Any) -> None:
        """Moves an open draft on only if nobody else has, in the database, not on what this request read earlier.

        Of two overlapping decisions (two approvals, or an edit racing an approval) exactly one wins and the other
        gets `ALREADY_DECIDED`: a draft is never approved twice and its text cannot change after approval.
        """
        done = self.session.execute(
            update(Communication)
            .where(Communication.id == m.id, Communication.approval_status.in_(_OPEN))
            .values(approval_status=to, **values)
            .execution_options(synchronize_session=False)
        )
        if done.rowcount != 1:  # type: ignore[attr-defined]
            raise ApiError.conflict(
                "ALREADY_DECIDED", "The draft was decided by someone else while you were reviewing it"
            )
        self.session.refresh(m)

    def _open_draft(self, draft_id: uuid.UUID) -> Communication:
        m = self.session.get(Communication, draft_id)
        if m is None:
            raise ApiError.not_found("Draft")
        if m.approval_status not in _OPEN:
            raise ApiError.conflict("ALREADY_DECIDED", f"Draft is already {m.approval_status}")
        return m

    def _event(self, case_id: uuid.UUID, event_type: str, actor: Actor, details: dict[str, Any]) -> None:
        self.workflow.record_event(case_id, event_type, actor, "communication", details)
