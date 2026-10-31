import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.access import require_write
from jeevora.application.appointments import AppointmentService
from jeevora.application.audit import AuditService
from jeevora.application.commands import CreateReferralCommand, ReferralEventCommand
from jeevora.application.evidence import EvidenceService
from jeevora.application.features import FeatureFlags
from jeevora.application.guards import require_open, require_version
from jeevora.domain.actor import Actor
from jeevora.domain.enums import (
    AcceptanceStatus,
    AppointmentStatus,
    EvidenceType,
    FeatureFlag,
    OutcomeStatus,
    Pathway,
    ReferralEventType,
)
from jeevora.domain.enums import CaseStatus as S
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import CaseRecord, Referral, ReferralEvent
from jeevora.runtime import Runtime
from jeevora.workflows.engine import WorkflowService


@dataclass(frozen=True)
class EventResult:
    applied: bool
    duplicate: bool
    state_changed: bool
    message: str
    record: CaseRecord


class ReferralService:
    """Referral handoff and independently tracked outcomes.

    Submission is not completed care: receipt, acceptance, rejection, appointment, attendance and outcome each
    arrive as separate events. Integrations are simulated; the same entry point is where a real adapter would
    deliver events.
    """

    def __init__(
        self,
        session: Session,
        rt: Runtime,
        workflow: WorkflowService,
        evidence: EvidenceService,
        audit: AuditService,
        appointments: AppointmentService,
    ) -> None:
        self.session = session
        self.rt = rt
        self.workflow = workflow
        self.evidence = evidence
        self.audit = audit
        self.appointments = appointments

    def create(self, case_id: uuid.UUID, cmd: CreateReferralCommand, actor: Actor) -> Referral:
        actor.authorize(Permission.CREATE_REFERRAL)
        c = self._case(case_id)
        require_version(c, cmd.expected_version)
        require_open(c)
        require_write(self.session, self.rt, c, actor)
        ok = c.pathway == Pathway.REFERRAL and c.status in (
            S.ACTION_DEFINED, S.OPEN_ACTION_REQUIRED, S.ALTERNATIVE_PROVIDER_REQUIRED
        )  # fmt: skip
        if not ok:
            raise ApiError.rule(
                "INVALID_STATE",
                "A referral can only be created on the referral pathway from ACTION_DEFINED, "
                "ALTERNATIVE_PROVIDER_REQUIRED or OPEN_ACTION_REQUIRED",
            )
        previous = self.session.scalars(
            select(Referral).where(Referral.case_id == case_id).order_by(Referral.sent_at.desc(), Referral.id)
        ).first()
        now = self.rt.clock.now()
        r = Referral(
            id=uuid.uuid4(),
            case_id=case_id,
            sending_provider_id=cmd.sending_provider_id or "PROVIDER-SENDER",
            receiving_provider_id=cmd.receiving_provider_id,
            sent_at=now,
            prepared_at=now,
            supersedes_referral_id=previous.id if previous is not None else None,
            acceptance_status=AcceptanceStatus.PENDING,
            appointment_status=AppointmentStatus.NONE,
            outcome_status=OutcomeStatus.PENDING,
        )
        self.session.add(r)
        if previous is not None:
            self.workflow.record_event(
                case_id, "REFERRAL_SUPERSEDED", actor, "referral", {"referralId": previous.id, "replacedBy": r.id}
            )
        if self.workflow.policy_for(c).allowed(c.status, S.REFERRAL_PREPARED):
            self.workflow.transition(c, S.REFERRAL_PREPARED, actor, f"Referral prepared for {r.receiving_provider_id}")
        details = {"referralId": r.id, "receivingProviderId": r.receiving_provider_id}
        self.workflow.record_event(case_id, "REFERRAL_SENT", actor, "referral", details)
        self.audit.record(case_id, actor, "REFERRAL_SENT", None, details, None)
        self.workflow.transition(c, S.REFERRAL_SENT, actor, f"Referral sent to {r.receiving_provider_id}")
        # The case stays owned here while the receiving provider acts; the hand-off is recorded, not hidden.
        self.workflow.ownership.record(
            c, c.owner_id, c.owner_team_id, "REFERRAL_HANDOFF", actor,
            "Referral sent; this team stays accountable for follow-up", external_party=r.receiving_provider_id,
        )  # fmt: skip
        return r

    def apply_event(self, referral_id: uuid.UUID, cmd: ReferralEventCommand, actor: Actor) -> EventResult:
        actor.authorize(Permission.REPORT_REFERRAL_EVENT)
        if actor.is_integration:
            FeatureFlags(self.session, self.rt).require(FeatureFlag.INTEGRATION_REFERRAL_FEED, "The referral feed")
        r = self.session.get(Referral, referral_id)
        if r is None:
            raise ApiError.not_found("Referral")
        c = self._case(r.case_id)
        require_write(self.session, self.rt, c, actor)
        duplicate = self.session.scalar(
            select(ReferralEvent).where(
                ReferralEvent.referral_id == referral_id, ReferralEvent.external_event_id == cmd.external_event_id
            )
        )
        if duplicate is not None:
            return EventResult(False, True, False, "Duplicate event ignored", c)
        occurred_at = cmd.occurred_at or self.rt.clock.now()
        match cmd.type:
            case ReferralEventType.ACCEPTED:
                result = self._decision(r, c, True, actor)
            case ReferralEventType.REJECTED:
                result = self._decision(r, c, False, actor)
            case ReferralEventType.RECEIVED:
                result = self._received(r, c)
            case ReferralEventType.INFO_REQUESTED:
                result = self._info_requested(r, c, actor)
            case ReferralEventType.APPOINTMENT_BOOKED:
                result = self._booked(r, c, occurred_at, actor)
            case ReferralEventType.ATTENDED:
                result = self._attended(r, c, actor)
            case ReferralEventType.MISSED:
                result = self._missed(r, c, actor)
            case ReferralEventType.OUTCOME_RECEIVED:
                result = self._outcome(r, c, actor)
        self.session.add(
            ReferralEvent(
                id=uuid.uuid4(),
                referral_id=referral_id,
                external_event_id=cmd.external_event_id,
                event_type=cmd.type.value,
                occurred_at=occurred_at,
                applied=result.applied,
                note=result.message,
                recorded_at=self.rt.clock.now(),
            )
        )
        details = {"referralId": referral_id, "type": cmd.type, "applied": result.applied, "note": result.message}
        self.workflow.record_event(c.id, "REFERRAL_EVENT", actor, "referral", details)
        self.audit.record(c.id, actor, "REFERRAL_EVENT", None, details, None)
        return result

    def _decision(self, r: Referral, c: CaseRecord, accepted: bool, actor: Actor) -> EventResult:
        if r.acceptance_status != AcceptanceStatus.PENDING:
            return _ignored(c, f"Referral already {r.acceptance_status}; event not applied")
        r.acceptance_status = AcceptanceStatus.ACCEPTED if accepted else AcceptanceStatus.REJECTED
        if accepted:
            r.accepted_at = self.rt.clock.now()
            self.evidence.record(c.id, EvidenceType.REFERRAL_ACCEPTED, f"referral:{r.id}", actor)
        if c.status == S.REFERRAL_SENT:
            saved = self.workflow.transition(
                c,
                S.REFERRAL_ACCEPTED if accepted else S.REFERRAL_REJECTED,
                actor,
                "Referral accepted" if accepted else None,
            )
            return EventResult(True, False, True, "Referral accepted" if accepted else "Referral rejected", saved)
        return EventResult(
            True, False, False, f"Late event recorded; case state not changed ({c.status}), review required", c
        )

    def _received(self, r: Referral, c: CaseRecord) -> EventResult:
        if r.received_at is not None:
            return _ignored(c, "Referral already marked as received")
        r.received_at = self.rt.clock.now()
        return EventResult(True, False, False, "Referral received by the receiving provider", c)

    def _info_requested(self, r: Referral, c: CaseRecord, actor: Actor) -> EventResult:
        policy = self.workflow.policy_for(c)
        if r.acceptance_status != AcceptanceStatus.PENDING or not policy.allowed(c.status, S.REFERRAL_INFO_REQUESTED):
            return _ignored(c, "Information request is not applicable in the current referral state")
        saved = self.workflow.transition(
            c, S.REFERRAL_INFO_REQUESTED, actor, "Receiving provider requested more information"
        )
        return EventResult(True, False, True, "Additional information requested by the receiving provider", saved)

    def _booked(self, r: Referral, c: CaseRecord, scheduled_at: datetime, actor: Actor) -> EventResult:
        reason = self.appointments.record_booked(r, c, scheduled_at, actor)
        if reason is not None:
            return _ignored(c, reason)
        return EventResult(True, False, True, "Appointment booked", c)

    def _attended(self, r: Referral, c: CaseRecord, actor: Actor) -> EventResult:
        if r.acceptance_status != AcceptanceStatus.ACCEPTED or r.appointment_status == AppointmentStatus.ATTENDED:
            return _ignored(c, "Attendance is not applicable in the current referral state")
        message = self.appointments.mark_attended(r, c, actor)
        return EventResult(True, False, c.status != S.APPOINTMENT_PENDING, message, c)

    def _missed(self, r: Referral, c: CaseRecord, actor: Actor) -> EventResult:
        if r.acceptance_status != AcceptanceStatus.ACCEPTED or r.appointment_status == AppointmentStatus.ATTENDED:
            return _ignored(c, "Missed appointment is not applicable in the current referral state")
        message = self.appointments.mark_missed(r, c, actor)
        return EventResult(True, False, True, message, c)

    def _outcome(self, r: Referral, c: CaseRecord, actor: Actor) -> EventResult:
        if r.appointment_status != AppointmentStatus.ATTENDED or r.outcome_status == OutcomeStatus.RECEIVED:
            return _ignored(c, "Outcome received out of order or already recorded; not applied")
        r.outcome_status = OutcomeStatus.RECEIVED
        self.evidence.record(c.id, EvidenceType.OUTCOME_RECEIVED, f"referral:{r.id}", actor)
        return EventResult(True, False, False, "Outcome received", c)

    def _case(self, case_id: uuid.UUID) -> CaseRecord:
        c = self.session.get(CaseRecord, case_id)
        if c is None:
            raise ApiError.not_found("Case")
        return c


def _ignored(c: CaseRecord, message: str) -> EventResult:
    return EventResult(False, False, False, message, c)
