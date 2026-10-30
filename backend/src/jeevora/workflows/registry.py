import threading
import time
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jeevora.domain.errors import ApiError
from jeevora.domain.tenancy import PATHWAY_A_V1_ID, PATHWAY_CODE
from jeevora.infrastructure.models import (
    EscalationRule,
    EvidenceRule,
    WorkflowDefinition,
    WorkflowStage,
    WorkflowTransition,
)
from jeevora.workflows.policy import WorkflowPolicy

_CURRENT_TTL_SECONDS = 30.0


class PolicyRegistry:
    """Loads published workflow definitions from the database and hands out the policy for a case.

    A definition version is immutable once published, so loaded policies are cached for good. The identity of the
    *current* version (the one new cases start under) is re-read every few seconds so a newly published version is
    picked up without a restart.
    """

    def __init__(self, session_factory: sessionmaker[Session], sla_overrides: dict[str, int] | None = None) -> None:
        self._factory = session_factory
        self._sla = dict(sla_overrides or {})
        self._by_id: dict[uuid.UUID, WorkflowPolicy] = {}
        self._current: dict[str, tuple[float, uuid.UUID]] = {}
        self._lock = threading.Lock()

    def invalidate(self) -> None:
        with self._lock:
            self._by_id.clear()
            self._current.clear()

    def current(self, code: str = PATHWAY_CODE) -> WorkflowPolicy:
        """The highest published version of a pathway: what a newly created case is pinned to."""
        with self._lock:
            hit = self._current.get(code)
            if hit is not None and time.monotonic() - hit[0] < _CURRENT_TTL_SECONDS:
                return self._by_id[hit[1]]
        with self._factory() as session:
            row = session.scalars(
                select(WorkflowDefinition)
                .where(WorkflowDefinition.code == code, WorkflowDefinition.status == "PUBLISHED")
                .order_by(WorkflowDefinition.version.desc())
            ).first()
            if row is None:
                raise ApiError(503, "NO_WORKFLOW", "No published workflow definition is available")
            policy = self._load(session, row)
        with self._lock:
            self._by_id[row.id] = policy
            self._current[code] = (time.monotonic(), row.id)
        return policy

    def by_id(self, definition_id: uuid.UUID | None) -> WorkflowPolicy:
        """Policy of a stored definition; cases created before definitions existed use version 1."""
        key = definition_id or PATHWAY_A_V1_ID
        with self._lock:
            hit = self._by_id.get(key)
        if hit is not None:
            return hit
        with self._factory() as session:
            row = session.get(WorkflowDefinition, key)
            if row is None:
                raise ApiError(500, "UNKNOWN_WORKFLOW", "The case refers to a workflow definition that does not exist")
            policy = self._load(session, row)
        with self._lock:
            self._by_id[key] = policy
        return policy

    def _load(self, session: Session, row: WorkflowDefinition) -> WorkflowPolicy:
        stages = [
            (s.status, s.owner_role, s.next_action_type, s.sla_hours, s.auto_next, s.auto_reason, s.terminal)
            for s in session.scalars(select(WorkflowStage).where(WorkflowStage.definition_id == row.id))
        ]
        transitions = [
            (t.from_status, t.to_status)
            for t in session.scalars(select(WorkflowTransition).where(WorkflowTransition.definition_id == row.id))
        ]
        evidence = [
            (e.pathway, e.evidence_type)
            for e in session.scalars(select(EvidenceRule).where(EvidenceRule.definition_id == row.id))
        ]
        ladder = [
            (r.status, r.level, r.after_hours, r.destination_type, r.destination_ref)
            for r in session.scalars(select(EscalationRule).where(EscalationRule.definition_id == row.id))
        ]
        return WorkflowPolicy.from_rows(
            row.code, row.version, stages, transitions, evidence, self._sla, row.id, escalation=ladder
        )
