import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from jeevora.application.access import can_read, read_condition
from jeevora.application.actions import available_actions
from jeevora.application.closure import ClosureValidator
from jeevora.application.consent import ConsentService, consent_view
from jeevora.application.pagination import clamp, paginate_query
from jeevora.application.views import (
    AppointmentView,
    AuditView,
    CaseDetail,
    CaseView,
    ClosureRecordView,
    CommunicationView,
    EventView,
    EvidenceView,
    OverrideRequestView,
    PageResponse,
    ReferralView,
    TaskView,
)
from jeevora.domain.actor import Actor
from jeevora.domain.enums import (
    CASE_OPEN,
    ApprovalStatus,
    CaseStatus,
    DeliveryStatus,
    OutboxStatus,
    TaskStatus,
    TaskType,
)
from jeevora.domain.errors import ApiError
from jeevora.infrastructure.models import (
    Appointment,
    AuditEvent,
    CaseEvent,
    CaseRecord,
    ClosureOverrideRequest,
    ClosureRecord,
    Communication,
    Evidence,
    OutboxEvent,
    Referral,
    TaskItem,
    Team,
)
from jeevora.runtime import Runtime

EXCEPTION_STATUSES = frozenset(
    {
        CaseStatus.NOTIFICATION_FAILED,
        CaseStatus.OPEN_ACTION_REQUIRED,
        CaseStatus.REFERRAL_REJECTED,
        CaseStatus.REFERRAL_STALLED,
        CaseStatus.REFERRAL_INFO_REQUESTED,
        CaseStatus.ALTERNATIVE_PROVIDER_REQUIRED,
        CaseStatus.APPOINTMENT_MISSED,
    }
)
MAX_CASE_PAGE_SIZE = 100
# Why a case sitting in one of these states is flagged for a person, whatever else is going on.
_STATUS_FLAGS = {
    CaseStatus.NOTIFICATION_FAILED: "Notification delivery failed",
    CaseStatus.REFERRAL_INFO_REQUESTED: "Receiving provider requested more information",
    CaseStatus.ALTERNATIVE_PROVIDER_REQUIRED: "Referral rejected; an alternative provider is required",
    CaseStatus.APPOINTMENT_MISSED: "Appointment missed; rebooking required",
}
_QUEUES = (
    "ALL",
    "OPEN",
    "UNASSIGNED",
    "OVERDUE",
    "EXCEPTION",
    "DUE_SOON",
    "APPOINTMENT_MISSED",
    "HUMAN_REVIEW",
    "BLOCKED_FROM_CLOSURE",
    "INTEGRATION_FAILURE",
    "ESCALATED",
    "OUTREACH",
)
DUE_SOON_HOURS = 24
MAX_SEARCH_CHARS = 60
_OPEN_DRAFT = (ApprovalStatus.DRAFT, ApprovalStatus.EDITED)


@dataclass(frozen=True)
class CaseFilters:
    """Optional narrowing of a case list; every field that is set must match."""

    team: str | None = None
    received_from: datetime | None = None
    received_to: datetime | None = None
    text: str | None = None  # matches the synthetic patient id, result category or source system
    sort: str = "due"  # `due` (soonest action first) or `priority` (escalated, then overdue, then due)


class CaseQueryService:
    """Read side: filtered work queues, case detail, timeline and view mapping."""

    def __init__(self, session: Session, rt: Runtime, validator: ClosureValidator, consent: ConsentService) -> None:
        self.consent = consent
        self.session = session
        self.rt = rt
        self.validator = validator
        self.teams: dict[uuid.UUID, str] = {}

    def search(
        self,
        queue: str,
        status: CaseStatus | None,
        owner: str | None,
        page: int,
        size: int,
        actor: Actor | None = None,
        filters: CaseFilters | None = None,
    ) -> PageResponse[CaseView]:
        page, safe_size = clamp(page, size, MAX_CASE_PAGE_SIZE)
        now = self.rt.clock.now()
        f = filters or CaseFilters()
        q = (queue or "ALL").upper()
        if q not in _QUEUES:
            raise ApiError.bad_request("INVALID_QUEUE", f"queue must be one of {', '.join(_QUEUES)}")
        if f.sort not in ("due", "priority"):
            raise ApiError.bad_request("INVALID_SORT", "sort must be due or priority")
        conditions: list[ColumnElement[bool]] = []
        scope = read_condition(self.session, self.rt, actor) if actor is not None else None
        if scope is not None:
            conditions.append(scope)
        if status is not None:
            conditions.append(CaseRecord.status == status)
        if owner and owner.strip():
            conditions.append(CaseRecord.owner_id == owner)
        if q != "ALL":
            conditions.append(CaseRecord.closure_status == CASE_OPEN)
        if q == "UNASSIGNED":
            conditions.append(CaseRecord.owner_id.is_(None) & CaseRecord.owner_team_id.is_(None))
        elif q == "OVERDUE":
            conditions.append(CaseRecord.next_action_due_at < now)
        elif q == "EXCEPTION":
            conditions.append(CaseRecord.status.in_(EXCEPTION_STATUSES))
        elif q == "DUE_SOON":
            soon = now + timedelta(hours=DUE_SOON_HOURS)
            conditions.append(CaseRecord.next_action_due_at.between(now, soon))
        elif q == "APPOINTMENT_MISSED":
            conditions.append(CaseRecord.status == CaseStatus.APPOINTMENT_MISSED)
        elif q == "HUMAN_REVIEW":
            conditions.append(
                CaseRecord.id.in_(select(Communication.case_id).where(Communication.approval_status.in_(_OPEN_DRAFT)))
            )
        elif q == "BLOCKED_FROM_CLOSURE":
            conditions.append(
                (CaseRecord.status == CaseStatus.OPEN_ACTION_REQUIRED)
                & (CaseRecord.previous_status == CaseStatus.CLOSURE_REVIEW_PENDING)
            )
        elif q == "INTEGRATION_FAILURE":
            conditions.append(
                CaseRecord.id.in_(select(OutboxEvent.case_id).where(OutboxEvent.status == OutboxStatus.DEAD_LETTER))
            )
        elif q == "ESCALATED":
            conditions.append(CaseRecord.escalation_level > 0)
        elif q == "OUTREACH":
            conditions.append(
                CaseRecord.id.in_(select(Communication.case_id).where(Communication.human_outreach_required.is_(True)))
            )
        if f.team:
            conditions.append(CaseRecord.owner_team_id.in_(select(Team.id).where(Team.code == f.team)))
        if f.received_from is not None:
            conditions.append(CaseRecord.received_at >= f.received_from)
        if f.received_to is not None:
            conditions.append(CaseRecord.received_at <= f.received_to)
        if f.text and f.text.strip():
            term = f.text.strip()[:MAX_SEARCH_CHARS]
            conditions.append(
                or_(
                    CaseRecord.synthetic_patient_id.icontains(term, autoescape=True),
                    CaseRecord.result_category.icontains(term, autoescape=True),
                    CaseRecord.source_system.icontains(term, autoescape=True),
                )
            )

        total = self.session.scalar(select(func.count()).select_from(CaseRecord).where(*conditions)) or 0
        order: list[Any] = [CaseRecord.closure_status.desc()]
        if f.sort == "priority":
            order.append(CaseRecord.escalation_level.desc())
        order += [CaseRecord.next_action_due_at.asc().nulls_last(), CaseRecord.id]
        stmt = select(CaseRecord).where(*conditions).order_by(*order).limit(safe_size).offset(page * safe_size)
        records = list(self.session.scalars(stmt))
        return PageResponse[CaseView](items=self.views(records), page=page, size=safe_size, total=total)

    def view(self, c: CaseRecord) -> CaseView:
        return self.views([c])[0]

    def views(self, records: list[CaseRecord]) -> list[CaseView]:
        now = self.rt.clock.now()
        self.teams = {tid: code for tid, code in self.session.execute(select(Team.id, Team.code))}
        ids = [c.id for c in records]
        exception_tasks: dict[uuid.UUID, list[TaskItem]] = {}
        if ids:
            stmt = select(TaskItem).where(
                TaskItem.case_id.in_(ids), TaskItem.task_type == TaskType.EXCEPTION, TaskItem.status == TaskStatus.OPEN
            )
            for t in self.session.scalars(stmt):
                exception_tasks.setdefault(t.case_id, []).append(t)
        return [self._view(c, now, exception_tasks.get(c.id, [])) for c in records]

    def _view(self, c: CaseRecord, now: datetime, tasks: list[TaskItem]) -> CaseView:
        overdue = not c.is_closed and c.next_action_due_at is not None and c.next_action_due_at < now
        flags: list[str] = []

        def add(reason: str | None) -> None:
            if reason and reason not in flags:
                flags.append(reason)

        add(_STATUS_FLAGS.get(c.status))
        if c.status == CaseStatus.OPEN_ACTION_REQUIRED and c.exception_reason:
            add(c.exception_reason)
        for t in tasks:
            add(t.description)
        if overdue and not any(f.startswith("Next action overdue") for f in flags):
            add("Next action overdue")
        if not c.is_closed and c.owner_id is None and c.owner_team_id is None:
            add("No owner assigned")
        elif not c.is_closed and c.owner_id is None:
            add("In the team queue: no individual owner yet")
        return CaseView(
            id=c.id,
            synthetic_patient_id=c.synthetic_patient_id,
            source_system=c.source_system,
            result_category=c.result_category,
            status=c.status,
            owner_id=c.owner_id,
            owner_team=self.teams.get(c.owner_team_id) if c.owner_team_id else None,
            escalation_level=c.escalation_level,
            next_action_type=c.next_action_type,
            next_action_due_at=c.next_action_due_at,
            overdue=overdue,
            pathway=c.pathway,
            exception_reason=c.exception_reason,
            closure_status=c.closure_status,
            closure_outcome=c.closure_outcome,
            flag_reasons=flags,
            available_actions=available_actions(c, self.rt.policies.by_id(c.workflow_definition_id)),
            version=c.version,
            received_at=c.received_at,
            updated_at=c.updated_at,
        )

    def detail(self, case_id: uuid.UUID, actor: Actor | None = None) -> CaseDetail:
        c = self.session.get(CaseRecord, case_id)
        if c is None or (actor is not None and not can_read(self.session, self.rt, c, actor)):
            raise ApiError.not_found("Case")
        evidence = self.session.scalars(
            select(Evidence).where(Evidence.case_id == case_id).order_by(Evidence.recorded_at, Evidence.id)
        )
        referrals = self.session.scalars(
            select(Referral).where(Referral.case_id == case_id).order_by(Referral.sent_at, Referral.id)
        )
        appointments = self.session.scalars(
            select(Appointment)
            .where(Appointment.case_id == case_id)
            .order_by(Appointment.created_at, Appointment.attempt)
        )
        tasks = self.session.scalars(
            select(TaskItem).where(TaskItem.case_id == case_id).order_by(TaskItem.created_at, TaskItem.id)
        )
        comms = self.session.scalars(
            select(Communication)
            .where(Communication.case_id == case_id)
            .order_by(Communication.created_at, Communication.id)
        )
        closures = self.session.scalars(
            select(ClosureRecord).where(ClosureRecord.case_id == case_id).order_by(ClosureRecord.closed_at)
        )
        overrides = self.session.scalars(
            select(ClosureOverrideRequest)
            .where(ClosureOverrideRequest.case_id == case_id)
            .order_by(ClosureOverrideRequest.created_at)
        )
        return CaseDetail(
            case_view=self.view(c),
            evidence=[
                EvidenceView(
                    id=e.id, type=e.type, reference=e.reference, recorded_by=e.recorded_by, recorded_at=e.recorded_at
                )
                for e in evidence
            ],
            referrals=[referral_view(r) for r in referrals],
            appointments=[appointment_view(a) for a in appointments],
            tasks=[task_view(t) for t in tasks],
            communications=[communication_view(m) for m in comms],
            closure=self.validator.check(c),
            closure_history=[closure_record_view(r) for r in closures],
            consents=[consent_view(x) for x in self.consent.current(c.synthetic_patient_id)],
            override_requests=[override_view(o) for o in overrides],
        )

    def timeline(self, case_id: uuid.UUID, page: int, size: int, actor: Actor | None = None) -> PageResponse[EventView]:
        c = self.session.get(CaseRecord, case_id)
        if c is None or (actor is not None and not can_read(self.session, self.rt, c, actor)):
            raise ApiError.not_found("Case")
        stmt = select(CaseEvent).where(CaseEvent.case_id == case_id).order_by(CaseEvent.event_timestamp, CaseEvent.id)
        return paginate_query(self.session, stmt, page, size, event_view)


def event_view(e: CaseEvent) -> EventView:
    return EventView(
        id=e.id,
        event_type=e.event_type,
        event_timestamp=e.event_timestamp,
        actor_id=e.actor_id,
        source=e.source,
        details=e.structured_details or {},
        correlation_id=e.correlation_id,
    )


def closure_record_view(r: ClosureRecord) -> ClosureRecordView:
    return ClosureRecordView(
        id=r.id, outcome=r.outcome, evidence_present=list(r.evidence_present), waived_evidence=list(r.waived_evidence),
        override_reason=r.override_reason, closed_by=r.closed_by, approved_by=r.approved_by,
        workflow_version=r.workflow_version, note=r.note, closed_at=r.closed_at, reopened_at=r.reopened_at,
        reopened_by=r.reopened_by, reopen_reason=r.reopen_reason,
    )  # fmt: skip


def override_view(o: ClosureOverrideRequest) -> OverrideRequestView:
    return OverrideRequestView(
        id=o.id, case_id=o.case_id, requested_by=o.requested_by, reason=o.reason,
        waived_evidence=list(o.waived_evidence), status=o.status, decided_by=o.decided_by,
        decision_note=o.decision_note, created_at=o.created_at, decided_at=o.decided_at,
    )  # fmt: skip


def audit_view(a: AuditEvent) -> AuditView:
    return AuditView(
        id=a.id,
        case_id=a.case_id,
        actor_id=a.actor_id,
        action=a.action,
        occurred_at=a.occurred_at,
        before_state=a.before_state,
        after_state=a.after_state,
        reason=a.reason,
        correlation_id=a.correlation_id,
    )


def communication_view(m: Communication) -> CommunicationView:
    return CommunicationView(
        id=m.id,
        case_id=m.case_id,
        channel=m.channel,
        approval_status=m.approval_status,
        approved_by=m.approved_by,
        sent_at=m.sent_at,
        delivery_status=DeliveryStatus.QUEUED if m.queued_at is not None else m.delivery_status,
        acknowledgement_status=m.acknowledgement_status,
        understanding_status=m.understanding_status,
        support_requested=m.support_requested,
        human_outreach_required=m.human_outreach_required,
        draft_text=m.draft_text,
        ai_generated=m.ai_generated,
        generated_by=m.generated_by,
        supporting_facts=m.supporting_facts or [],
        missing_information=m.missing_information or [],
        created_by=m.created_by,
        created_at=m.created_at,
    )


def referral_view(r: Referral) -> ReferralView:
    return ReferralView(
        id=r.id,
        sending_provider_id=r.sending_provider_id,
        receiving_provider_id=r.receiving_provider_id,
        sent_at=r.sent_at,
        acceptance_status=r.acceptance_status,
        accepted_at=r.accepted_at,
        appointment_status=r.appointment_status,
        outcome_status=r.outcome_status,
        prepared_at=r.prepared_at,
        received_at=r.received_at,
        supersedes_referral_id=r.supersedes_referral_id,
    )


def appointment_view(a: Appointment) -> AppointmentView:
    return AppointmentView(
        id=a.id,
        case_id=a.case_id,
        referral_id=a.referral_id,
        attempt=a.attempt,
        scheduled_at=a.scheduled_at,
        status=a.status,
        created_at=a.created_at,
        updated_at=a.updated_at,
    )


def task_view(t: TaskItem) -> TaskView:
    return TaskView(
        id=t.id,
        task_type=t.task_type,
        rule_id=t.rule_id,
        description=t.description,
        assigned_owner_id=t.assigned_owner_id,
        due_at=t.due_at,
        status=t.status,
        created_at=t.created_at,
        completed_at=t.completed_at,
        completion_evidence_reference=t.completion_evidence_reference,
    )
