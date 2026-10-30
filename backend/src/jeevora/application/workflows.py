import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jeevora.application.views import WorkflowDetail, WorkflowSummary
from jeevora.domain.errors import ApiError
from jeevora.infrastructure.models import (
    EscalationRule,
    EvidenceRule,
    WorkflowDefinition,
    WorkflowStage,
    WorkflowTransition,
)
from jeevora.runtime import Runtime


class WorkflowCatalogue:
    """Read-only view of the stored workflow definitions. Publishing a new version is a migration, not an API."""

    def __init__(self, session: Session, rt: Runtime) -> None:
        self.session = session
        self.rt = rt

    def list(self) -> list[WorkflowSummary]:
        current = self.rt.policy.definition_id
        rows = self.session.scalars(
            select(WorkflowDefinition).order_by(WorkflowDefinition.code, WorkflowDefinition.version.desc())
        )
        return [self._summary(d, d.id == current) for d in rows]

    def detail(self, definition_id: uuid.UUID) -> WorkflowDetail:
        d = self.session.get(WorkflowDefinition, definition_id)
        if d is None:
            raise ApiError.not_found("Workflow definition")
        stages = self.session.scalars(
            select(WorkflowStage).where(WorkflowStage.definition_id == d.id).order_by(WorkflowStage.status)
        )
        edges = self.session.scalars(
            select(WorkflowTransition)
            .where(WorkflowTransition.definition_id == d.id)
            .order_by(WorkflowTransition.from_status, WorkflowTransition.to_status)
        )
        evidence: dict[str, list[str]] = {}
        for rule in self.session.scalars(select(EvidenceRule).where(EvidenceRule.definition_id == d.id)):
            evidence.setdefault(rule.pathway, []).append(rule.evidence_type)
        ladder = self.session.scalars(
            select(EscalationRule)
            .where(EscalationRule.definition_id == d.id)
            .order_by(EscalationRule.status, EscalationRule.level)
        )
        return WorkflowDetail(
            summary=self._summary(d, d.id == self.rt.policy.definition_id),
            stages=[
                {
                    "status": s.status, "ownerRole": s.owner_role, "nextActionType": s.next_action_type,
                    "slaHours": s.sla_hours, "autoNext": s.auto_next, "terminal": s.terminal,
                }
                for s in stages
            ],
            transitions=[{"from": e.from_status, "to": e.to_status} for e in edges],
            closure_evidence={k: sorted(v) for k, v in evidence.items()},
            escalation_ladder=[
                {
                    "status": r.status, "level": r.level, "afterHours": r.after_hours,
                    "destinationType": r.destination_type, "destinationRef": r.destination_ref,
                }
                for r in ladder
            ],
        )  # fmt: skip

    def _summary(self, d: WorkflowDefinition, current: bool) -> WorkflowSummary:
        stages = self.session.scalar(
            select(func.count()).select_from(WorkflowStage).where(WorkflowStage.definition_id == d.id)
        )
        edges = self.session.scalar(
            select(func.count()).select_from(WorkflowTransition).where(WorkflowTransition.definition_id == d.id)
        )
        return WorkflowSummary(
            id=d.id, code=d.code, version=d.version, status=d.status, name=d.name, current=current,
            stages=stages or 0, transitions=edges or 0,
        )  # fmt: skip
