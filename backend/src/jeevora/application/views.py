import uuid
from datetime import datetime
from typing import Any, TypeVar

from jeevora.camel import CamelModel
from jeevora.domain.enums import (
    AcceptanceStatus,
    AppointmentStatus,
    ApprovalStatus,
    CaseStatus,
    DeliveryStatus,
    EvidenceType,
    FeatureFlag,
    OutboxKind,
    OutboxStatus,
    OutcomeStatus,
    Pathway,
    ShadowKind,
    TaskStatus,
    TaskType,
    UnderstandingStatus,
)

T = TypeVar("T")


class PageResponse[T](CamelModel):
    items: list[T]
    page: int
    size: int
    total: int


class CaseView(CamelModel):
    id: uuid.UUID
    synthetic_patient_id: str
    source_system: str | None = None
    result_category: str | None = None
    status: CaseStatus
    owner_id: str | None = None
    owner_team: str | None = None
    escalation_level: int = 0
    next_action_type: str | None = None
    next_action_due_at: datetime | None = None
    overdue: bool
    pathway: Pathway | None = None
    exception_reason: str | None = None
    closure_status: str
    closure_outcome: str | None = None
    flag_reasons: list[str]
    available_actions: list[str]
    version: int
    received_at: datetime
    updated_at: datetime


class EventView(CamelModel):
    id: uuid.UUID
    event_type: str
    event_timestamp: datetime
    actor_id: str | None = None
    source: str | None = None
    details: dict[str, Any]
    correlation_id: str | None = None


class EvidenceView(CamelModel):
    id: uuid.UUID
    type: EvidenceType
    reference: str
    recorded_by: str
    recorded_at: datetime


class ReferralView(CamelModel):
    id: uuid.UUID
    sending_provider_id: str
    receiving_provider_id: str
    sent_at: datetime
    acceptance_status: AcceptanceStatus
    accepted_at: datetime | None = None
    appointment_status: AppointmentStatus
    outcome_status: OutcomeStatus
    prepared_at: datetime | None = None
    received_at: datetime | None = None
    supersedes_referral_id: uuid.UUID | None = None


class AppointmentView(CamelModel):
    id: uuid.UUID
    case_id: uuid.UUID
    referral_id: uuid.UUID
    attempt: int
    scheduled_at: datetime | None = None
    status: AppointmentStatus
    created_at: datetime
    updated_at: datetime


class TaskView(CamelModel):
    id: uuid.UUID
    task_type: TaskType
    rule_id: str | None = None
    description: str | None = None
    assigned_owner_id: str | None = None
    due_at: datetime | None = None
    status: TaskStatus
    created_at: datetime
    completed_at: datetime | None = None
    completion_evidence_reference: str | None = None


class CommunicationView(CamelModel):
    id: uuid.UUID
    case_id: uuid.UUID
    channel: str
    approval_status: ApprovalStatus
    approved_by: str | None = None
    sent_at: datetime | None = None
    delivery_status: DeliveryStatus
    acknowledgement_status: str
    understanding_status: UnderstandingStatus = UnderstandingStatus.UNKNOWN
    support_requested: bool = False
    human_outreach_required: bool = False
    draft_text: str
    ai_generated: bool
    generated_by: str | None = None
    supporting_facts: list[dict[str, Any]]
    missing_information: list[str]
    created_by: str | None = None
    created_at: datetime


class OutboxEventView(CamelModel):
    id: uuid.UUID
    case_id: uuid.UUID | None = None
    kind: OutboxKind
    aggregate_id: uuid.UUID | None = None
    status: OutboxStatus
    attempts: int
    max_attempts: int
    available_at: datetime
    last_error: str | None = None
    correlation_id: str | None = None
    created_at: datetime
    processed_at: datetime | None = None


class WorkerView(CamelModel):
    worker_id: str
    started_at: datetime
    last_beat_at: datetime
    seconds_since_beat: float
    stale: bool
    loops: int
    last_summary: dict[str, Any] | None = None


class FeatureFlagView(CamelModel):
    flag: FeatureFlag
    description: str
    enabled: bool
    default: bool
    overridden: bool
    locked_by_configuration: bool = False  # the deployment forbids turning it on (e.g. JEEVORA_AI_ENABLED=false)
    reason: str | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None


class ShadowActionView(CamelModel):
    id: uuid.UUID
    case_id: uuid.UUID | None = None
    kind: ShadowKind
    description: str
    details: dict[str, Any]
    created_at: datetime


class ShadowReport(CamelModel):
    """What shadow mode would have done: totals per kind and the newest entries."""

    shadow_mode: bool
    counts: dict[str, int]
    items: list[ShadowActionView]
    page: int
    size: int
    total: int


class OperationsStatus(CamelModel):
    """What an operator needs to see at a glance: is the worker alive, is the outbox draining, is anything stuck."""

    healthy: bool
    workers: list[WorkerView]
    outbox_counts: dict[str, int]
    oldest_pending_age_seconds: float | None = None
    dead_letters: int
    problems: list[str]


class ClosureCheck(CamelModel):
    eligible: bool
    required_evidence: list[EvidenceType]
    missing_evidence: list[EvidenceType]
    blocking_reasons: list[str]
    required_approval_role: str
    workflow_version: str
    # True when only evidence is missing and an authorised override could still close the case.
    override_possible: bool = False


class ClosureRecordView(CamelModel):
    id: uuid.UUID
    outcome: str
    evidence_present: list[str]
    waived_evidence: list[str]
    override_reason: str | None = None
    closed_by: str
    approved_by: str | None = None
    workflow_version: str | None = None
    note: str | None = None
    closed_at: datetime
    reopened_at: datetime | None = None
    reopened_by: str | None = None
    reopen_reason: str | None = None


class OverrideRequestView(CamelModel):
    id: uuid.UUID
    case_id: uuid.UUID
    requested_by: str
    reason: str
    waived_evidence: list[str]
    status: str
    decided_by: str | None = None
    decision_note: str | None = None
    created_at: datetime
    decided_at: datetime | None = None


class ConsentView(CamelModel):
    id: uuid.UUID
    synthetic_patient_id: str
    purpose: str
    channel: str | None = None
    status: str
    source: str
    recorded_by: str
    recorded_at: datetime


class CaseDetail(CamelModel):
    case_view: CaseView
    evidence: list[EvidenceView]
    referrals: list[ReferralView]
    appointments: list[AppointmentView]
    tasks: list[TaskView]
    communications: list[CommunicationView]
    closure: ClosureCheck
    closure_history: list[ClosureRecordView]
    consents: list[ConsentView]
    override_requests: list[OverrideRequestView]


class AuditView(CamelModel):
    id: uuid.UUID
    case_id: uuid.UUID | None = None
    actor_id: str | None = None
    action: str
    occurred_at: datetime
    before_state: dict[str, Any] | None = None
    after_state: dict[str, Any] | None = None
    reason: str | None = None
    correlation_id: str | None = None


class UserStatusView(CamelModel):
    username: str
    active: bool
    # Open cases still owned by the user: reassign them (a deactivated owner counts as unassigned in gap detection).
    open_cases_owned: int


class AuditVerificationView(CamelModel):
    """Outcome of one audit hash-chain verification (plan item P1.4)."""

    checked_at: datetime
    ok: bool
    rows_checked: int
    legacy_rows: int
    last_seq: int | None = None
    head_hash: str | None = None
    first_break_seq: int | None = None
    problem: str | None = None


class CloseResult(CamelModel):
    closed: bool
    check: ClosureCheck
    case_view: CaseView


class ReferralEventResult(CamelModel):
    applied: bool
    duplicate: bool
    state_changed: bool
    message: str
    case_view: CaseView


class MeResponse(CamelModel):
    username: str
    roles: list[str]


class DemoUserView(CamelModel):
    username: str
    display_name: str
    roles: list[str]


class ReferralStats(CamelModel):
    sent: int
    accepted: int
    rejected: int
    appointments_attended: int
    outcomes_received: int
    acceptance_rate: float | None = None


class AnalyticsSummary(CamelModel):
    synthetic: bool
    note: str
    total_cases: int
    open_cases: int
    closed_cases: int
    closed_with_override: int = 0
    overdue: int
    unassigned: int
    exceptions: int
    by_status: dict[str, int]
    referrals: ReferralStats
    closure_blocked_attempts: int
    median_hours_from_result: dict[str, float]


class Timing(CamelModel):
    count: int
    p50_hours: float
    p90_hours: float


class ChannelStats(CamelModel):
    sent: int
    delivered: int
    acknowledged: int


class PatientMeasures(CamelModel):
    messages_sent: int
    acknowledged: int
    acknowledgement_rate: float | None = None
    understanding: dict[str, int]
    support_requested: int
    human_outreach_open: int
    repeat_outreach_cases: int  # cases with more than one approved message
    by_channel: dict[str, ChannelStats]


class JourneyAnalytics(CamelModel):
    """Time and completeness measures over recorded cases (plan item P3.1). Always synthetic."""

    synthetic: bool
    note: str
    time_from_result: dict[str, Timing]
    ownership_coverage: float | None = None  # percent of open cases with a person or a team
    closure_completeness: float | None = None  # percent of closed cases closed with all evidence (no override)
    overdue_by_stage: dict[str, int]
    delay_reasons: dict[str, int]  # exception rule codes raised, all time
    reached_stage: dict[str, int]  # cases that ever reached each stage; the gaps between them are the drop-off
    patient: PatientMeasures


class GapRunSummary(CamelModel):
    evaluated: int
    state_changes: int
    raised: int
    resolved: int
    conflicts: int


class TeamView(CamelModel):
    id: uuid.UUID
    code: str
    name: str
    handles_role: str | None = None
    members: list[str]
    leads: list[str]


class OwnershipView(CamelModel):
    id: uuid.UUID
    case_id: uuid.UUID
    from_owner_id: str | None = None
    to_owner_id: str | None = None
    from_team: str | None = None
    to_team: str | None = None
    basis: str
    external_party: str | None = None
    reason: str | None = None
    actor_id: str | None = None
    occurred_at: datetime


class WorkflowSummary(CamelModel):
    id: uuid.UUID
    code: str
    version: int
    status: str
    name: str
    current: bool
    stages: int
    transitions: int


class WorkflowDetail(CamelModel):
    summary: WorkflowSummary
    stages: list[dict[str, Any]]
    transitions: list[dict[str, str]]
    closure_evidence: dict[str, list[str]]
    escalation_ladder: list[dict[str, Any]]
