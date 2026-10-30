import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.audit import AuditService
from jeevora.domain.actor import Actor
from jeevora.domain.enums import EvidenceType
from jeevora.infrastructure.models import Evidence
from jeevora.runtime import Runtime
from jeevora.workflows.engine import WorkflowService


class EvidenceService:
    def __init__(self, session: Session, rt: Runtime, workflow: WorkflowService, audit: AuditService) -> None:
        self.session = session
        self.rt = rt
        self.workflow = workflow
        self.audit = audit

    def record(self, case_id: uuid.UUID, evidence_type: EvidenceType, reference: str, actor: Actor) -> Evidence:
        e = Evidence(
            id=uuid.uuid4(),
            case_id=case_id,
            type=evidence_type,
            reference=reference[:500],
            recorded_by=actor.id,
            recorded_at=self.rt.clock.now(),
        )
        self.session.add(e)
        details = {"type": evidence_type, "evidenceId": e.id}
        self.workflow.record_event(case_id, "EVIDENCE_RECORDED", actor, "workflow", details)
        self.audit.record(case_id, actor, "EVIDENCE_RECORDED", None, details, None)
        return e

    def for_case(self, case_id: uuid.UUID) -> list[Evidence]:
        stmt = select(Evidence).where(Evidence.case_id == case_id).order_by(Evidence.recorded_at, Evidence.id)
        return list(self.session.scalars(stmt))
