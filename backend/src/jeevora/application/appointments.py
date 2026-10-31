import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jeevora.application.access import require_write
from jeevora.application.audit import AuditService
from jeevora.application.commands import BookAppointmentCommand, UpdateAppointmentCommand
from jeevora.application.evidence import EvidenceService
from jeevora.application.features import FeatureFlags
from jeevora.application.guards import require_open, require_version
from jeevora.domain.actor import Actor
from jeevora.domain.enums import (
    AcceptanceStatus,
    AppointmentStatus,
    EvidenceType,
    FeatureFlag,
    TaskStatus,
    TaskType,
)
from jeevora.domain.enums import CaseStatus as S
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import Appointment, CaseRecord, Referral, TaskItem
from jeevora.runtime import Runtime
from jeevora.workflows.engine import WorkflowService

_ACTIVE = (AppointmentStatus.BOOKED, AppointmentStatus.CONFIRMED)


class AppointmentService:
    """Appointments as their own tracked entity, with recovery after a miss.

    Each booking is an attempt. A miss creates a follow-up task for the case owner and returns the case to a visible
    queue; rebooking is allowed until the configured number of misses is reached, after which the case is escalated
    to a person. Attendance alone does not close a case (a documented care decision and the outcome are also
    required by the pathway).
    """

    def __init__(
        self, session: Session, rt: Runtime, workflow: WorkflowService, evidence: EvidenceService, audit: AuditService
    ) -> None:
        self.session = session
        self.rt = rt
        self.workflow = workflow
        self.evidence = evidence
        self.audit = audit

    def for_case(self, case_id: uuid.UUID) -> list[Appointment]:
        stmt = (
            select(Appointment)
            .where(Appointment.case_id == case_id)
            .order_by(Appointment.created_at, Appointment.attempt)
        )
        return list(self.session.scalars(stmt))

    def book_for_referral(self, referral_id: uuid.UUID, cmd: BookAppointmentCommand, actor: Actor) -> Appointment:
        actor.authorize(Permission.MANAGE_APPOINTMENTS)
        if actor.is_integration:
            FeatureFlags(self.session, self.rt).require(FeatureFlag.INTEGRATION_REFERRAL_FEED, "The scheduling feed")
        r = self._referral(referral_id)
        c = self._case(r.case_id)
        if cmd.expected_version is not None:
            require_version(c, cmd.expected_version)
        require_open(c)
        require_write(self.session, self.rt, c, actor)
        return self._book(r, c, cmd.scheduled_at, actor)

    def update(self, appointment_id: uuid.UUID, cmd: UpdateAppointmentCommand, actor: Actor) -> Appointment:
        actor.authorize(Permission.MANAGE_APPOINTMENTS)
        if actor.is_integration:
            FeatureFlags(self.session, self.rt).require(FeatureFlag.INTEGRATION_REFERRAL_FEED, "The scheduling feed")
        a = self.session.get(Appointment, appointment_id)
        if a is None:
            raise ApiError.not_found("Appointment")
        r = self._referral(a.referral_id)
        c = self._case(a.case_id)
        if cmd.expected_version is not None:
            require_version(c, cmd.expected_version)
        require_open(c)
        require_write(self.session, self.rt, c, actor)
        if a.status not in _ACTIVE:
            raise ApiError.conflict("ALREADY_DECIDED", f"Appointment is already {a.status}")
        match cmd.status:
            case AppointmentStatus.CONFIRMED:
                self._set(a, AppointmentStatus.CONFIRMED, actor)
            case AppointmentStatus.ATTENDED:
                self.mark_attended(r, c, actor, a)
            case AppointmentStatus.MISSED:
                self.mark_missed(r, c, actor, a)
            case AppointmentStatus.CANCELLED:
                self._set(a, AppointmentStatus.CANCELLED, actor)
                r.appointment_status = AppointmentStatus.CANCELLED
            case AppointmentStatus.RESCHEDULED:
                if cmd.scheduled_at is None:
                    raise ApiError.bad_request("VALIDATION_FAILED", "scheduledAt is required to reschedule")
                self._set(a, AppointmentStatus.RESCHEDULED, actor)
                self._book(r, c, cmd.scheduled_at, actor)
            case _:
                raise ApiError.bad_request(
                    "VALIDATION_FAILED", "status must be CONFIRMED, ATTENDED, MISSED, CANCELLED or RESCHEDULED"
                )
        return a

    def record_booked(self, r: Referral, c: CaseRecord, scheduled_at: datetime | None, actor: Actor) -> str | None:
        """Integration entry point (an appointment-booked event). Returns a reason when it is not applicable."""
        if r.acceptance_status != AcceptanceStatus.ACCEPTED or self._active(r.id) is not None:
            return "Appointment booking is not applicable in the current referral state"
        if c.status not in (S.APPOINTMENT_PENDING, S.APPOINTMENT_MISSED):
            return "Appointment booking is not applicable in the current referral state"
        self._book(r, c, scheduled_at, actor)
        return None

    def mark_attended(self, r: Referral, c: CaseRecord, actor: Actor, a: Appointment | None = None) -> str:
        a = a or self._active(r.id)
        if a is not None:
            self._set(a, AppointmentStatus.ATTENDED, actor)
        r.appointment_status = AppointmentStatus.ATTENDED
        self.evidence.record(c.id, EvidenceType.APPOINTMENT_ATTENDED, f"referral:{r.id}", actor)
        if c.status == S.APPOINTMENT_MISSED:  # the patient did attend: correct the earlier miss
            c = self.workflow.transition(
                c, S.APPOINTMENT_PENDING, actor, "Attendance recorded after a missed appointment"
            )
        if c.status == S.APPOINTMENT_PENDING:
            saved = self.workflow.transition(c, S.APPOINTMENT_COMPLETED, actor, "Appointment attended")
            return f"Appointment attended; case is now {saved.status}"
        return "Attendance recorded; case state not changed"

    def mark_missed(self, r: Referral, c: CaseRecord, actor: Actor, a: Appointment | None = None) -> str:
        a = a or self._active(r.id)
        if a is not None:
            self._set(a, AppointmentStatus.MISSED, actor)
        r.appointment_status = AppointmentStatus.MISSED
        if c.status != S.APPOINTMENT_PENDING:
            return "Missed appointment recorded; case state not changed"
        misses = (
            self.session.scalar(
                select(func.count())
                .select_from(Appointment)
                .where(Appointment.referral_id == r.id, Appointment.status == AppointmentStatus.MISSED)
            )
            or 0
        )
        if self.workflow.policy_for(c).allowed(S.APPOINTMENT_PENDING, S.APPOINTMENT_MISSED):
            if misses >= self.rt.settings.appointment_max_attempts:
                self.workflow.transition(
                    c,
                    S.APPOINTMENT_MISSED,
                    actor,
                    f"Appointment missed ({misses} of {self.rt.settings.appointment_max_attempts})",
                )
                self.workflow.transition(
                    c,
                    S.OPEN_ACTION_REQUIRED,
                    actor,
                    f"Appointment attempts exhausted after {misses} missed appointments",
                )
                return "Appointment missed; attempts exhausted, escalated for a person to resolve"
            self.workflow.transition(c, S.APPOINTMENT_MISSED, actor, f"Appointment missed (attempt {misses})")
            self._follow_up_task(c, "Rebook the missed appointment")
            return "Appointment missed; rebooking required"
        self.workflow.transition(c, S.FOLLOW_UP_REQUIRED, actor, "Appointment missed or unconfirmed")
        return "Appointment missed; follow-up required"

    def _book(self, r: Referral, c: CaseRecord, scheduled_at: datetime | None, actor: Actor) -> Appointment:
        if r.acceptance_status != AcceptanceStatus.ACCEPTED:
            raise ApiError.rule("INVALID_STATE", "An appointment can only be booked for an accepted referral")
        if c.status not in (S.APPOINTMENT_PENDING, S.APPOINTMENT_MISSED):
            raise ApiError.rule("INVALID_STATE", f"Cannot book an appointment while the case is in {c.status}")
        active = self._active(r.id)
        if active is not None and active.status != AppointmentStatus.RESCHEDULED:
            raise ApiError.conflict("ACTIVE_APPOINTMENT", "The referral already has an active appointment")
        now = self.rt.clock.now()
        attempt = (
            self.session.scalar(
                select(func.coalesce(func.max(Appointment.attempt), 0)).where(Appointment.referral_id == r.id)
            )
            or 0
        ) + 1
        a = Appointment(
            id=uuid.uuid4(), case_id=c.id, referral_id=r.id, attempt=attempt, scheduled_at=scheduled_at,
            status=AppointmentStatus.BOOKED, created_at=now, updated_at=now,
        )  # fmt: skip
        self.session.add(a)
        r.appointment_status = AppointmentStatus.BOOKED
        details = {"appointmentId": a.id, "attempt": attempt, "scheduledAt": scheduled_at}
        self.workflow.record_event(c.id, "APPOINTMENT_BOOKED", actor, "appointment", details)
        self.audit.record(c.id, actor, "APPOINTMENT_BOOKED", None, details, None)
        if c.status == S.APPOINTMENT_MISSED:
            self.workflow.transition(c, S.APPOINTMENT_PENDING, actor, f"Appointment rebooked (attempt {attempt})")
            self._close_follow_up_tasks(c)
        return a

    def _set(self, a: Appointment, status: AppointmentStatus, actor: Actor) -> None:
        before = {"status": a.status}
        a.status = status
        a.updated_at = self.rt.clock.now()
        self.workflow.record_event(a.case_id, f"APPOINTMENT_{status}", actor, "appointment", {"appointmentId": a.id})
        self.audit.record(a.case_id, actor, f"APPOINTMENT_{status}", before, {"status": status}, None)

    def _follow_up_task(self, c: CaseRecord, description: str) -> None:
        now = self.rt.clock.now()
        sla = self.workflow.policy_for(c).sla(S.APPOINTMENT_MISSED)
        self.session.add(
            TaskItem(
                id=uuid.uuid4(), case_id=c.id, task_type=TaskType.FOLLOW_UP, description=description,
                assigned_owner_id=c.owner_id, due_at=None if sla is None else now + sla, status=TaskStatus.OPEN,
                created_at=now,
            )
        )  # fmt: skip

    def _close_follow_up_tasks(self, c: CaseRecord) -> None:
        now = self.rt.clock.now()
        open_tasks = self.session.scalars(
            select(TaskItem).where(
                TaskItem.case_id == c.id,
                TaskItem.task_type == TaskType.FOLLOW_UP,
                TaskItem.status == TaskStatus.OPEN,
                TaskItem.description == "Rebook the missed appointment",
            )
        )
        for t in open_tasks:
            t.status = TaskStatus.DONE
            t.completed_at = now
            t.completion_evidence_reference = "appointment rebooked"

    def _active(self, referral_id: uuid.UUID) -> Appointment | None:
        return self.session.scalars(
            select(Appointment)
            .where(Appointment.referral_id == referral_id, Appointment.status.in_(_ACTIVE))
            .order_by(Appointment.attempt.desc())
        ).first()

    def _referral(self, referral_id: uuid.UUID) -> Referral:
        r = self.session.get(Referral, referral_id)
        if r is None:
            raise ApiError.not_found("Referral")
        return r

    def _case(self, case_id: uuid.UUID) -> CaseRecord:
        c = self.session.get(CaseRecord, case_id)
        if c is None:
            raise ApiError.not_found("Case")
        return c
