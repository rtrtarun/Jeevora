import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.access import can_read, require_write
from jeevora.application.audit import AuditService
from jeevora.application.commands import (
    CloseCommand,
    OverrideDecisionCommand,
    OverrideRequestCommand,
    ReopenCommand,
)
from jeevora.application.evidence import EvidenceService
from jeevora.application.guards import require_open, require_text, require_version
from jeevora.application.views import ClosureCheck
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CASE_CLOSED, CaseStatus, EvidenceType, Role, TaskStatus
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import CaseRecord, ClosureOverrideRequest, ClosureRecord, TaskItem
from jeevora.runtime import Runtime
from jeevora.workflows.engine import WorkflowService

OUTCOME_CLOSED = "CLOSED"
OUTCOME_OVERRIDE = "CLOSED_WITH_OVERRIDE"
_EVIDENCE_PREFIX = "Missing required evidence"


def _names(items: list[EvidenceType]) -> str:
    return "[" + ", ".join(items) + "]"


class ClosureValidator:
    """Deterministic closure eligibility: required evidence per pathway plus the case being in closure review."""

    def __init__(self, evidence: EvidenceService, rt: Runtime) -> None:
        self.evidence = evidence
        self.rt = rt

    def check(self, c: CaseRecord) -> ClosureCheck:
        reasons: list[str] = []
        if c.is_closed:
            reasons.append("Case is already closed")
        elif c.status != CaseStatus.CLOSURE_REVIEW_PENDING:
            reasons.append(f"Case is in {c.status}; closure review has not been reached")
        if c.pathway is None:
            reasons.append("Clinical decision (pathway) has not been recorded")
        present = {e.type for e in self.evidence.for_case(c.id)}
        policy = self.rt.policies.by_id(c.workflow_definition_id)
        required = policy.required_evidence(c.pathway)
        missing = [t for t in required if t not in present]
        if missing:
            reasons.append(f"{_EVIDENCE_PREFIX}: {_names(missing)}")
        only_evidence_missing = bool(missing) and all(r.startswith(_EVIDENCE_PREFIX) for r in reasons)
        return ClosureCheck(
            eligible=not reasons,
            required_evidence=required,
            missing_evidence=missing,
            blocking_reasons=reasons,
            required_approval_role=Role.CLINICIAN.value,
            workflow_version=policy.version,
            override_possible=(
                only_evidence_missing
                and self.rt.settings.closure_override_enabled
                and c.status == CaseStatus.CLOSURE_REVIEW_PENDING
            ),
        )


class ClosureService:
    """Closing a case: evidence check, optional authorised override, closure record, and reopening.

    A case closes only when the required evidence is present and a clinician confirms. The one exception is an
    override: a clinician states why evidence is being waived, a different person (an administrator, unless the
    deployment turns two-person approval off) approves, and the closure is recorded and counted as an override. An
    override waives evidence only; it never skips the closure-review state.
    """

    def __init__(
        self, session: Session, rt: Runtime, validator: ClosureValidator, workflow: WorkflowService, audit: AuditService
    ) -> None:
        self.session = session
        self.rt = rt
        self.validator = validator
        self.workflow = workflow
        self.audit = audit

    def check(self, case_id: uuid.UUID, actor: Actor) -> ClosureCheck:
        """Read-only eligibility check; never changes state."""
        actor.authorize(Permission.CHECK_CLOSURE)
        c = self._get(case_id)
        if not can_read(self.session, self.rt, c, actor):
            raise ApiError.not_found("Case")
        return self.validator.check(c)

    # ---- override ----

    def request_override(self, case_id: uuid.UUID, cmd: OverrideRequestCommand, actor: Actor) -> ClosureOverrideRequest:
        actor.authorize(Permission.REQUEST_OVERRIDE)
        settings = self.rt.settings
        if not settings.closure_override_enabled:
            raise ApiError.rule("OVERRIDE_DISABLED", "Closure overrides are turned off")
        c = self._get(case_id)
        require_version(c, cmd.expected_version)
        require_open(c)
        require_write(self.session, self.rt, c, actor)
        reason = require_text(cmd.reason, "reason")
        if len(reason) < settings.closure_override_min_reason:
            raise ApiError.bad_request(
                "VALIDATION_FAILED",
                f"reason must explain the decision (at least {settings.closure_override_min_reason} characters)",
            )
        check = self.validator.check(c)
        if not check.override_possible:
            raise ApiError.rule(
                "OVERRIDE_NOT_APPLICABLE",
                "An override applies only to a case in closure review that is missing evidence and nothing else",
            )
        if set(cmd.waived_evidence) != set(check.missing_evidence):
            raise ApiError.rule(
                "OVERRIDE_MUST_NAME_MISSING_EVIDENCE",
                f"waivedEvidence must list exactly the missing evidence {_names(check.missing_evidence)}",
            )
        now = self.rt.clock.now()
        two_person = settings.closure_override_two_person
        req = ClosureOverrideRequest(
            id=uuid.uuid4(), case_id=c.id, requested_by=actor.id, reason=reason,
            waived_evidence=[e.value for e in cmd.waived_evidence],
            status="PENDING" if two_person else "APPROVED", decided_by=None if two_person else actor.id,
            created_at=now, decided_at=None if two_person else now,
        )  # fmt: skip
        self.session.add(req)
        details = {"requestId": req.id, "waivedEvidence": req.waived_evidence, "twoPerson": two_person}
        self.workflow.record_event(c.id, "CLOSURE_OVERRIDE_REQUESTED", actor, "closure", details)
        self.audit.record(c.id, actor, "CLOSURE_OVERRIDE_REQUESTED", None, details, reason)
        return req

    def decide_override(
        self, request_id: uuid.UUID, cmd: OverrideDecisionCommand, actor: Actor
    ) -> ClosureOverrideRequest:
        actor.authorize(Permission.DECIDE_OVERRIDE)
        req = self.session.get(ClosureOverrideRequest, request_id)
        if req is None:
            raise ApiError.not_found("Override request")
        if req.status != "PENDING":
            raise ApiError.conflict("ALREADY_DECIDED", f"The request is already {req.status}")
        if req.requested_by == actor.id:
            raise ApiError.forbidden("The person who requested an override cannot approve it")
        req.status = "APPROVED" if cmd.approve else "REJECTED"
        req.decided_by = actor.id
        req.decision_note = cmd.note
        req.decided_at = self.rt.clock.now()
        action = "CLOSURE_OVERRIDE_APPROVED" if cmd.approve else "CLOSURE_OVERRIDE_REJECTED"
        self.workflow.record_event(req.case_id, action, actor, "closure", {"requestId": req.id})
        self.audit.record(req.case_id, actor, action, None, {"requestId": req.id}, cmd.note)
        return req

    def override_requests(self, case_id: uuid.UUID) -> list[ClosureOverrideRequest]:
        stmt = select(ClosureOverrideRequest).where(ClosureOverrideRequest.case_id == case_id)
        return list(self.session.scalars(stmt.order_by(ClosureOverrideRequest.created_at)))

    def history(self, case_id: uuid.UUID) -> list[ClosureRecord]:
        stmt = select(ClosureRecord).where(ClosureRecord.case_id == case_id).order_by(ClosureRecord.closed_at)
        return list(self.session.scalars(stmt))

    # ---- close and reopen ----

    def close(self, case_id: uuid.UUID, cmd: CloseCommand, actor: Actor) -> tuple[bool, ClosureCheck, CaseRecord]:
        """Closes only when required evidence is present (or an approved override covers the gap) and an authorised
        clinician confirms.

        Validation is re-run immediately before the state change. An incomplete case is returned to the exception
        queue.
        """
        actor.authorize(Permission.CLOSE_CASE)
        c = self._get(case_id)
        require_version(c, cmd.expected_version)
        require_open(c)
        require_write(self.session, self.rt, c, actor)
        if c.status != CaseStatus.CLOSURE_REVIEW_PENDING:
            raise ApiError.rule("NOT_IN_CLOSURE_REVIEW", f"Case is in {c.status}; closure review has not been reached")
        check = self.validator.check(c)
        details: dict[str, Any] = {"missingEvidence": check.missing_evidence}
        override: ClosureOverrideRequest | None = None
        if cmd.override_request_id is not None and not check.eligible:
            override = self._usable_override(c, cmd.override_request_id, check)
        if not check.eligible and override is None:
            self.workflow.record_event(case_id, "CLOSURE_BLOCKED", actor, "closure", details)
            self.audit.record(case_id, actor, "CLOSURE_BLOCKED", None, details, cmd.note)
            saved = self.workflow.transition(
                c,
                CaseStatus.OPEN_ACTION_REQUIRED,
                actor,
                f"Closure blocked: missing evidence {_names(check.missing_evidence)}",
            )
            return False, check, saved
        return True, check, self._finish(c, cmd, actor, check, override)

    def reopen(self, case_id: uuid.UUID, cmd: ReopenCommand, actor: Actor) -> CaseRecord:
        actor.authorize(Permission.REOPEN_CASE)
        c = self._get(case_id)
        require_version(c, cmd.expected_version)
        require_write(self.session, self.rt, c, actor)
        if not c.is_closed:
            raise ApiError.rule("NOT_CLOSED", "Only a closed case can be reopened")
        reason = require_text(cmd.reason, "reason")
        now = self.rt.clock.now()
        latest = self.session.scalars(
            select(ClosureRecord)
            .where(ClosureRecord.case_id == c.id, ClosureRecord.reopened_at.is_(None))
            .order_by(ClosureRecord.closed_at.desc())
        ).first()
        if latest is not None:
            latest.reopened_at, latest.reopened_by, latest.reopen_reason = now, actor.id, reason
        saved = self.workflow.reopen(c, actor, reason)
        self.workflow.record_event(c.id, "CASE_REOPENED", actor, "closure", {"reason": reason})
        self.audit.record(
            c.id, actor, "CASE_REOPENED", {"closureStatus": CASE_CLOSED}, {"closureStatus": "OPEN"}, reason
        )
        return saved

    def _usable_override(self, c: CaseRecord, request_id: uuid.UUID, check: ClosureCheck) -> ClosureOverrideRequest:
        req = self.session.get(ClosureOverrideRequest, request_id)
        if req is None or req.case_id != c.id:
            raise ApiError.not_found("Override request")
        if req.status != "APPROVED":
            raise ApiError.rule("OVERRIDE_NOT_APPROVED", f"The override request is {req.status}, not APPROVED")
        if not check.override_possible:
            raise ApiError.rule("OVERRIDE_NOT_APPLICABLE", "The case is blocked for more than missing evidence")
        if not set(check.missing_evidence) <= set(req.waived_evidence):
            raise ApiError.rule(
                "OVERRIDE_DOES_NOT_COVER", "The approved override no longer covers all the missing evidence"
            )
        return req

    def _finish(
        self,
        c: CaseRecord,
        cmd: CloseCommand,
        actor: Actor,
        check: ClosureCheck,
        override: ClosureOverrideRequest | None,
    ) -> CaseRecord:
        open_tasks = self.session.scalars(
            select(TaskItem).where(TaskItem.case_id == c.id, TaskItem.status == TaskStatus.OPEN)
        )
        for t in open_tasks:
            t.status = TaskStatus.CANCELLED
            t.completed_at = self.rt.clock.now()
            t.open_key = None
        outcome = OUTCOME_OVERRIDE if override is not None else OUTCOME_CLOSED
        waived = list(check.missing_evidence) if override is not None else []
        present = [t.value for t in check.required_evidence if t not in check.missing_evidence]
        saved = self.workflow.transition(c, CaseStatus.CLOSED, actor, cmd.note)
        saved.closure_outcome = outcome
        self.session.add(
            ClosureRecord(
                id=uuid.uuid4(), case_id=c.id, outcome=outcome, evidence_present=present,
                waived_evidence=[w.value for w in waived],
                override_reason=override.reason if override else None, closed_by=actor.id,
                approved_by=override.decided_by if override else None, workflow_version=check.workflow_version,
                note=cmd.note, closed_at=self.rt.clock.now(),
            )
        )  # fmt: skip
        if override is not None:
            override.status = "USED"
        details: dict[str, Any] = {
            "missingEvidence": check.missing_evidence,
            "requiredEvidence": check.required_evidence,
            "outcome": outcome,
        }
        if override is not None:
            details |= {"overrideRequestId": override.id, "approvedBy": override.decided_by}
        self.workflow.record_event(c.id, "CASE_CLOSED", actor, "closure", details)
        self.audit.record(c.id, actor, "CASE_CLOSED", None, details, cmd.note)
        return saved

    def _get(self, case_id: uuid.UUID) -> CaseRecord:
        c = self.session.get(CaseRecord, case_id)
        if c is None:
            raise ApiError.not_found("Case")
        return c
