import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.access import require_write
from jeevora.application.audit import AuditService
from jeevora.application.commands import PatientResponseCommand
from jeevora.domain.actor import Actor
from jeevora.domain.enums import ApprovalStatus, UnderstandingStatus
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import CaseRecord, Communication
from jeevora.runtime import Runtime

_NEEDS_PERSON = (UnderstandingStatus.PARTIAL, UnderstandingStatus.NOT_UNDERSTOOD)


def case_needs_outreach(session: Session, case_id: uuid.UUID) -> bool:
    """True while any message to the patient needs a person to follow up; gap detection raises the task from this."""
    return (
        session.scalar(
            select(Communication.id)
            .where(Communication.case_id == case_id, Communication.human_outreach_required.is_(True))
            .limit(1)
        )
        is not None
    )


class OutreachService:
    """Records the patient's reaction to a sent message and flags it for human outreach when a person must step in."""

    def __init__(self, session: Session, rt: Runtime, audit: AuditService) -> None:
        self.session = session
        self.rt = rt
        self.audit = audit

    def record_response(self, communication_id: uuid.UUID, cmd: PatientResponseCommand, actor: Actor) -> Communication:
        actor.authorize(Permission.RECORD_ACKNOWLEDGEMENT)
        m = self.session.get(Communication, communication_id)
        if m is None:
            raise ApiError.not_found("Communication")
        if m.approval_status != ApprovalStatus.APPROVED or m.sent_at is None:
            raise ApiError.rule("NOT_SENT", "A patient response can only be recorded for a message that was sent")
        c = self.session.get(CaseRecord, m.case_id)
        if c is None:
            raise ApiError.not_found("Case")
        require_write(self.session, self.rt, c, actor)
        before = _state(m)
        m.understanding_status = cmd.understanding_status
        m.support_requested = cmd.support_requested
        m.human_outreach_required = cmd.understanding_status in _NEEDS_PERSON or cmd.support_requested
        self.audit.record(c.id, actor, "PATIENT_RESPONSE_RECORDED", before, _state(m), None)
        return m


def _state(m: Communication) -> dict[str, object]:
    return {
        "understandingStatus": m.understanding_status,
        "supportRequested": m.support_requested,
        "humanOutreachRequired": m.human_outreach_required,
    }
