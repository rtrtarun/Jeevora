import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.access import require_write
from jeevora.application.audit import AuditService
from jeevora.application.commands import AssignCommand, CreateCaseCommand, CreateTaskCommand, UpdateTaskCommand
from jeevora.application.consent import ConsentService
from jeevora.application.features import FeatureFlags
from jeevora.application.guards import require_open, require_text, require_version
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CaseStatus, FeatureFlag, Role, TaskStatus, TaskType
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import CaseRecord, TaskItem, Team
from jeevora.runtime import Runtime
from jeevora.security.users import UserDirectory
from jeevora.workflows.engine import WorkflowService


@dataclass(frozen=True)
class CreateResult:
    record: CaseRecord
    created: bool


class CaseService:
    def __init__(
        self,
        session: Session,
        rt: Runtime,
        workflow: WorkflowService,
        audit: AuditService,
        directory: UserDirectory,
        consent: ConsentService,
    ) -> None:
        self.consent = consent
        self.session = session
        self.rt = rt
        self.workflow = workflow
        self.audit = audit
        self.directory = directory

    def get(self, case_id: uuid.UUID) -> CaseRecord:
        c = self.session.get(CaseRecord, case_id)
        if c is None:
            raise ApiError.not_found("Case")
        return c

    def create(self, cmd: CreateCaseCommand, actor: Actor) -> CreateResult:
        """Creates a case from a validated synthetic result event; repeated delivery of the same event is a no-op."""
        actor.authorize(Permission.CREATE_CASE)
        if actor.is_integration:
            FeatureFlags(self.session, self.rt).require(FeatureFlag.INTEGRATION_RESULT_FEED, "The result feed")
        if cmd.external_event_id is not None:
            existing = self.session.scalar(
                select(CaseRecord).where(
                    CaseRecord.source_system == cmd.source_system,
                    CaseRecord.external_event_id == cmd.external_event_id,
                )
            )
            if existing is not None:
                return CreateResult(existing, False)
        if cmd.owner_id is not None:
            self._require_assignable(cmd.owner_id)
        now = self.rt.clock.now()
        policy = self.rt.policy
        c = CaseRecord(
            id=uuid.uuid4(),
            synthetic_patient_id=cmd.synthetic_patient_id,
            source_system=cmd.source_system,
            result_category=cmd.result_category,
            external_event_id=cmd.external_event_id,
            workflow_version=policy.version,
            workflow_definition_id=policy.definition_id,
            received_at=now,
            status=CaseStatus.RESULT_RECEIVED,
            owner_id=cmd.owner_id,
            closure_status="OPEN",
            created_at=now,
            updated_at=now,
        )
        self.session.add(c)
        self.session.flush()
        self.consent.record_for_intake(c.synthetic_patient_id, cmd.consents, cmd.source_system, actor)

        details = {"sourceSystem": cmd.source_system, "resultCategory": cmd.result_category}
        self.workflow.record_event(c.id, "CASE_CREATED", actor, cmd.source_system, details)
        self.audit.record(c.id, actor, "CASE_CREATED", None, self.workflow.snapshot(c), None)
        if c.owner_id is not None:
            self.workflow.ownership.record(c, None, None, "CREATED", actor, "Owner named on intake")
        return CreateResult(
            self.workflow.transition(c, CaseStatus.NOTIFICATION_PENDING, actor, "Pathway started"), True
        )

    def assign(self, case_id: uuid.UUID, cmd: AssignCommand, actor: Actor) -> CaseRecord:
        actor.authorize(Permission.ASSIGN_CASE)
        if cmd.owner_id is None and cmd.team_code is None:
            raise ApiError.bad_request("VALIDATION_FAILED", "ownerId or teamCode is required")
        c = self.get(case_id)
        require_version(c, cmd.expected_version)
        require_open(c)
        require_write(self.session, self.rt, c, actor)
        if cmd.owner_id is not None:
            self._require_assignable(cmd.owner_id)
        team_id = c.owner_team_id
        if cmd.team_code is not None:
            team = self.session.scalar(select(Team).where(Team.code == cmd.team_code))
            if team is None:
                raise ApiError.bad_request("INVALID_TEAM", "Unknown team")
            team_id = team.id
        before = self.workflow.snapshot(c)
        previous, previous_team = c.owner_id, c.owner_team_id
        if cmd.owner_id is not None:
            c.owner_id = cmd.owner_id
        elif cmd.team_code is not None:
            c.owner_id = None  # handed to a team queue: nobody in particular owns it yet
        c.owner_team_id = team_id
        c.updated_at = self.rt.clock.now()
        self.session.flush()
        details = {"from": previous, "to": c.owner_id, "basis": "manual", "team": cmd.team_code}
        self.workflow.record_event(case_id, "OWNER_ASSIGNED", actor, "api", details)
        self.audit.record(case_id, actor, "OWNER_ASSIGNED", before, self.workflow.snapshot(c), cmd.reason)
        self.workflow.ownership.record(c, previous, previous_team, "MANUAL", actor, cmd.reason)
        return c

    def create_task(self, case_id: uuid.UUID, cmd: CreateTaskCommand, actor: Actor) -> TaskItem:
        actor.authorize(Permission.MANAGE_TASKS)
        c = self.get(case_id)
        require_open(c)
        require_write(self.session, self.rt, c, actor)
        if cmd.assigned_owner_id is not None:
            self._require_assignable(cmd.assigned_owner_id)
        t = TaskItem(
            id=uuid.uuid4(),
            case_id=case_id,
            task_type=TaskType.FOLLOW_UP,
            description=cmd.description.strip(),
            assigned_owner_id=cmd.assigned_owner_id or c.owner_id,
            due_at=cmd.due_at,
            status=TaskStatus.OPEN,
            created_at=self.rt.clock.now(),
        )
        self.session.add(t)
        details = {"taskId": t.id, "type": "FOLLOW_UP"}
        self.workflow.record_event(case_id, "TASK_CREATED", actor, "api", details)
        self.audit.record(case_id, actor, "TASK_CREATED", None, details, None)
        return t

    def update_task(self, task_id: uuid.UUID, cmd: UpdateTaskCommand, actor: Actor) -> TaskItem:
        actor.authorize(Permission.MANAGE_TASKS)
        t = self.session.get(TaskItem, task_id)
        if t is None:
            raise ApiError.not_found("Task")
        c = self.get(t.case_id)
        require_write(self.session, self.rt, c, actor)
        require_open(c)
        before = {"status": t.status, "assignedOwnerId": t.assigned_owner_id}
        if cmd.assigned_owner_id is not None:
            self._require_assignable(cmd.assigned_owner_id)
            t.assigned_owner_id = cmd.assigned_owner_id
        if cmd.status is not None and cmd.status != t.status:
            if t.status != TaskStatus.OPEN:
                raise ApiError.rule("TASK_NOT_OPEN", "Only open tasks can change status")
            if cmd.status == TaskStatus.DONE:
                t.completion_evidence_reference = require_text(
                    cmd.completion_evidence_reference, "completionEvidenceReference"
                )
            t.status = cmd.status
            t.completed_at = self.rt.clock.now()
            t.open_key = None
        after = {"status": t.status, "assignedOwnerId": t.assigned_owner_id}
        self.workflow.record_event(t.case_id, "TASK_UPDATED", actor, "api", after)
        self.audit.record(t.case_id, actor, "TASK_UPDATED", before, after, None)
        return t

    def _require_assignable(self, owner_id: str) -> None:
        d = self.directory
        if not (d.has_role(owner_id, Role.COORDINATOR) or d.has_role(owner_id, Role.CLINICIAN)):
            raise ApiError.bad_request("INVALID_OWNER", "Owner must be a coordinator or clinician")
