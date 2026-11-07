import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.access import require_write
from jeevora.application.commands import ActionCommand
from jeevora.application.evidence import EvidenceService
from jeevora.application.guards import require_open, require_text, require_version
from jeevora.domain.actor import Actor
from jeevora.domain.enums import (
    ActionType,
    ApprovalStatus,
    CaseStatus,
    EvidenceType,
    Pathway,
    Role,
    UnderstandingStatus,
)
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import CaseRecord, Communication
from jeevora.workflows.engine import WorkflowService
from jeevora.workflows.policy import WorkflowPolicy

S = CaseStatus
_RESUME_TARGETS = frozenset(
    {
        S.NOTIFICATION_PENDING, S.ACKNOWLEDGEMENT_PENDING, S.CLINICAL_REVIEW_PENDING,
        S.APPOINTMENT_PENDING, S.FOLLOW_UP_REQUIRED, S.CLOSURE_REVIEW_PENDING, S.CARE_DECISION_PENDING,
    }
)  # fmt: skip


def available_actions(c: CaseRecord, policy: WorkflowPolicy) -> list[str]:
    """Steps a person could take now. Steps the case's workflow version does not define are not offered."""
    if c.is_closed:
        return []

    def can(to: CaseStatus) -> bool:
        return policy.allowed(c.status, to)

    a = ["ASSIGN"]
    match c.status:
        case S.NOTIFICATION_PENDING:
            a.append("DRAFT_COMMUNICATION")
        case S.NOTIFICATION_FAILED:
            a.append("RETRY_NOTIFICATION")
        case S.ACKNOWLEDGEMENT_PENDING:
            a.append("RECORD_ACKNOWLEDGEMENT")
        case S.CLINICAL_REVIEW_PENDING:
            a.append("RECORD_CLINICAL_DECISION")
            if can(S.CONFIRMATORY_TEST_PENDING):
                a.append("ORDER_CONFIRMATORY_TEST")
            if can(S.CONSULTATION_PENDING):
                a.append("REQUEST_CONSULTATION")
        case S.CONFIRMATORY_TEST_PENDING:
            a.append("RECORD_CONFIRMATORY_RESULT")
        case S.CONSULTATION_PENDING:
            a.append("RECORD_CONSULTATION_OUTCOME")
        case S.ACTION_DEFINED | S.ALTERNATIVE_PROVIDER_REQUIRED:
            if c.pathway == Pathway.REFERRAL:
                a.append("CREATE_REFERRAL")
        case S.REFERRAL_INFO_REQUESTED:
            a.append("RESPOND_INFO_REQUEST")
        case S.APPOINTMENT_PENDING:
            a.append("BOOK_APPOINTMENT")
        case S.APPOINTMENT_MISSED:
            a.append("BOOK_APPOINTMENT")
        case S.CARE_DECISION_PENDING:
            a.append("RECORD_CARE_DECISION")
        case S.CONFIRMATION_PENDING:
            a.append("RECORD_CONFIRMATION")
        case S.FOLLOW_UP_REQUIRED:
            a.append("RECORD_FOLLOW_UP")
        case S.OPEN_ACTION_REQUIRED:
            a.append("RESUME")
            if c.previous_status == S.ACKNOWLEDGEMENT_PENDING:
                a.append("RECORD_ACKNOWLEDGEMENT")
            if c.pathway == Pathway.REFERRAL:
                a.append("CREATE_REFERRAL")
        case S.CLOSURE_REVIEW_PENDING:
            a.extend(["CHECK_CLOSURE", "CLOSE"])
    return a


class CaseActionService:
    """Human-driven workflow steps. Each step checks role, version, state and required evidence."""

    def __init__(self, session: Session, workflow: WorkflowService, evidence: EvidenceService) -> None:
        self.session = session
        self.workflow = workflow
        self.evidence = evidence

    def perform(self, case_id: uuid.UUID, cmd: ActionCommand, actor: Actor) -> CaseRecord:
        c = self.session.get(CaseRecord, case_id)
        if c is None:
            raise ApiError.not_found("Case")
        require_version(c, cmd.expected_version)
        require_open(c)
        require_write(self.session, self.workflow.rt, c, actor)
        match cmd.action:
            case ActionType.RECORD_ACKNOWLEDGEMENT:
                return self._acknowledge(c, cmd, actor)
            case ActionType.RECORD_CLINICAL_DECISION:
                return self._clinical_decision(c, cmd, actor)
            case ActionType.RECORD_CONFIRMATION:
                return self._simple_step(
                    c, cmd, actor, S.CONFIRMATION_PENDING, EvidenceType.PATIENT_CONFIRMATION,
                    S.FOLLOW_UP_REQUIRED, "record patient confirmation",
                )  # fmt: skip
            case ActionType.RECORD_FOLLOW_UP:
                return self._simple_step(
                    c, cmd, actor, S.FOLLOW_UP_REQUIRED, EvidenceType.FOLLOW_UP_COMPLETED,
                    S.CLOSURE_REVIEW_PENDING, "record follow-up",
                )  # fmt: skip
            case ActionType.RETRY_NOTIFICATION:
                return self._retry_notification(c, cmd, actor)
            case ActionType.RESUME:
                return self._resume(c, cmd, actor)
            case ActionType.ORDER_CONFIRMATORY_TEST:
                return self._order_confirmatory_test(c, cmd, actor)
            case ActionType.RECORD_CONFIRMATORY_RESULT:
                return self._simple_step(
                    c, cmd, actor, S.CONFIRMATORY_TEST_PENDING, EvidenceType.CONFIRMATORY_RESULT,
                    S.CLINICAL_REVIEW_PENDING, "record a confirmatory test result",
                )  # fmt: skip
            case ActionType.REQUEST_CONSULTATION:
                return self._request_consultation(c, cmd, actor)
            case ActionType.RECORD_CONSULTATION_OUTCOME:
                return self._simple_step(
                    c, cmd, actor, S.CONSULTATION_PENDING, EvidenceType.CONSULTATION_OUTCOME,
                    S.CONSULTATION_COMPLETED, "record a consultation outcome", role=Role.CLINICIAN,
                )  # fmt: skip
            case ActionType.RECORD_CARE_DECISION:
                return self._care_decision(c, cmd, actor)
            case ActionType.RESPOND_INFO_REQUEST:
                return self._simple_step(
                    c, cmd, actor, S.REFERRAL_INFO_REQUESTED, None, S.REFERRAL_SENT,
                    "respond to a referral information request",
                )  # fmt: skip

    def _acknowledge(self, c: CaseRecord, cmd: ActionCommand, actor: Actor) -> CaseRecord:
        actor.authorize(Permission.RECORD_ACKNOWLEDGEMENT)
        late_ack = c.status == S.OPEN_ACTION_REQUIRED and c.previous_status == S.ACKNOWLEDGEMENT_PENDING
        if c.status != S.ACKNOWLEDGEMENT_PENDING and not late_ack:
            raise _wrong_state(c, "record acknowledgement")
        ref = require_text(cmd.reference, "reference")
        self.evidence.record(c.id, EvidenceType.ACKNOWLEDGEMENT, ref, actor)
        approved = self.session.scalars(
            select(Communication).where(
                Communication.case_id == c.id, Communication.approval_status == ApprovalStatus.APPROVED
            )
        )
        for m in approved:
            m.acknowledgement_status = "ACKNOWLEDGED"
            m.human_outreach_required = m.support_requested or m.understanding_status in (
                UnderstandingStatus.PARTIAL,
                UnderstandingStatus.NOT_UNDERSTOOD,
            )
        return self.workflow.transition(c, S.ACKNOWLEDGED, actor, "Acknowledgement recorded")

    def _clinical_decision(self, c: CaseRecord, cmd: ActionCommand, actor: Actor) -> CaseRecord:
        actor.authorize(Permission.RECORD_CLINICAL_DECISION)
        if c.status != S.CLINICAL_REVIEW_PENDING:
            raise _wrong_state(c, "record a clinical decision")
        if cmd.decision is None:
            raise ApiError.bad_request("VALIDATION_FAILED", "decision is required")
        note = require_text(cmd.note, "note")
        c.pathway = cmd.decision
        self.evidence.record(c.id, EvidenceType.CLINICAL_DECISION, note, actor)
        saved = self.workflow.transition(c, S.ACTION_DEFINED, actor, f"Clinical decision recorded: {cmd.decision}")
        if cmd.decision == Pathway.CONFIRMATION:
            saved = self.workflow.transition(saved, S.CONFIRMATION_PENDING, actor, "Confirmation pathway selected")
        return saved

    def _simple_step(
        self,
        c: CaseRecord,
        cmd: ActionCommand,
        actor: Actor,
        required: CaseStatus,
        evidence_type: EvidenceType | None,
        nxt: CaseStatus,
        verb: str,
        role: Role | None = None,
    ) -> CaseRecord:
        actor.authorize(Permission.RECORD_CONSULTATION_OUTCOME if role else Permission.WORK_CASE)
        if c.status != required:
            raise _wrong_state(c, verb)
        reference = require_text(cmd.reference, "reference")
        if evidence_type is not None:
            self.evidence.record(c.id, evidence_type, reference, actor)
        return self.workflow.transition(c, nxt, actor, cmd.note or reference)

    def _order_confirmatory_test(self, c: CaseRecord, cmd: ActionCommand, actor: Actor) -> CaseRecord:
        actor.authorize(Permission.ORDER_CONFIRMATORY_TEST)
        if c.status != S.CLINICAL_REVIEW_PENDING:
            raise _wrong_state(c, "order a confirmatory test")
        note = require_text(cmd.note, "note")
        return self.workflow.transition(c, S.CONFIRMATORY_TEST_PENDING, actor, f"Confirmatory test ordered: {note}")

    def _request_consultation(self, c: CaseRecord, cmd: ActionCommand, actor: Actor) -> CaseRecord:
        actor.authorize(Permission.REQUEST_CONSULTATION)
        if c.status != S.CLINICAL_REVIEW_PENDING:
            raise _wrong_state(c, "request a consultation")
        if cmd.consultation_kind is None:
            raise ApiError.bad_request("VALIDATION_FAILED", "consultationKind is required")
        note = require_text(cmd.note, "note")
        self.workflow.record_event(c.id, "CONSULTATION_REQUESTED", actor, "workflow", {"kind": cmd.consultation_kind})
        return self.workflow.transition(
            c, S.CONSULTATION_PENDING, actor, f"{cmd.consultation_kind} consultation requested: {note}"
        )

    def _care_decision(self, c: CaseRecord, cmd: ActionCommand, actor: Actor) -> CaseRecord:
        actor.authorize(Permission.DOCUMENT_CARE_DECISION)
        if c.status != S.CARE_DECISION_PENDING:
            raise _wrong_state(c, "record a care decision")
        if cmd.care_decision is None:
            raise ApiError.bad_request("VALIDATION_FAILED", "careDecision is required")
        reference = require_text(cmd.reference, "reference")
        # Only the coded decision and the document reference are kept; the plan itself is not interpreted.
        self.evidence.record(c.id, EvidenceType.CARE_DECISION_DOCUMENTED, f"{cmd.care_decision}:{reference}", actor)
        return self.workflow.transition(
            c, S.CLOSURE_REVIEW_PENDING, actor, f"Care decision documented: {cmd.care_decision}"
        )

    def _retry_notification(self, c: CaseRecord, cmd: ActionCommand, actor: Actor) -> CaseRecord:
        actor.authorize(Permission.WORK_CASE)
        if c.status != S.NOTIFICATION_FAILED:
            raise _wrong_state(c, "retry notification")
        return self.workflow.transition(c, S.NOTIFICATION_PENDING, actor, cmd.note or "Retry after failure")

    def _resume(self, c: CaseRecord, cmd: ActionCommand, actor: Actor) -> CaseRecord:
        actor.authorize(Permission.WORK_CASE)
        if c.status != S.OPEN_ACTION_REQUIRED:
            raise _wrong_state(c, "resume")
        note = require_text(cmd.note, "note")
        target = cmd.target_status
        if target is None or target not in _RESUME_TARGETS:
            raise ApiError.rule(
                "INVALID_RESUME_TARGET",
                f"targetStatus must be one of {sorted(_RESUME_TARGETS)} (use create-referral for REFERRAL_SENT)",
            )
        have = {e.type for e in self.evidence.for_case(c.id)}
        match target:
            case S.ACKNOWLEDGEMENT_PENDING:
                _need(EvidenceType.NOTIFICATION_DELIVERED in have, "notification delivery evidence")
            case S.CLINICAL_REVIEW_PENDING:
                _need(EvidenceType.ACKNOWLEDGEMENT in have, "acknowledgement evidence")
            case S.APPOINTMENT_PENDING:
                _need(c.pathway == Pathway.REFERRAL and EvidenceType.REFERRAL_ACCEPTED in have, "an accepted referral")
            case S.CARE_DECISION_PENDING:
                _need(EvidenceType.APPOINTMENT_ATTENDED in have, "recorded attendance")
            case S.FOLLOW_UP_REQUIRED | S.CLOSURE_REVIEW_PENDING:
                _need(c.pathway is not None, "a recorded clinical decision")
        return self.workflow.transition(c, target, actor, note)


def _need(ok: bool, what: str) -> None:
    if not ok:
        raise ApiError.rule("RESUME_PRECONDITION_FAILED", f"Cannot resume to that state without {what}")


def _wrong_state(c: CaseRecord, verb: str) -> ApiError:
    return ApiError.rule("INVALID_STATE", f"Cannot {verb} while the case is in {c.status}")
