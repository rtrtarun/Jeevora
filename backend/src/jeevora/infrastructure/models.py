import uuid
from datetime import datetime
from enum import Enum as PyEnum
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    false,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from jeevora.domain.enums import (
    CASE_CLOSED,
    CASE_OPEN,
    AcceptanceStatus,
    AppointmentStatus,
    ApprovalStatus,
    CaseStatus,
    ConsentPurpose,
    ConsentStatus,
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
from jeevora.infrastructure.db import UTCDateTime


def _enum(cls: type[PyEnum], length: int) -> SAEnum:
    return SAEnum(cls, native_enum=False, length=length, validate_strings=True)


def _json() -> JSON:
    return JSON(none_as_null=True)


class Base(DeclarativeBase):
    pass


class OrgScoped:
    """Mixin for tenant data; sessions filter these rows to the caller's organisation (infrastructure/tenancy.py)."""

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organization.id"), index=True)


class Organization(Base):
    """A tenant: the unit of data isolation. Cases, users' work and audit rows belong to exactly one."""

    __tablename__ = "organization"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Team(OrgScoped, Base):
    __tablename__ = "team"
    __table_args__ = (UniqueConstraint("org_id", "code", name="uq_team_org_code"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    # The role whose work this team takes by default (COORDINATOR or CLINICIAN); null for a general team.
    handles_role: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class TeamMember(OrgScoped, Base):
    __tablename__ = "team_member"

    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("team.id"), primary_key=True)
    username: Mapped[str] = mapped_column(ForeignKey("app_user.username"), primary_key=True)
    team_role: Mapped[str] = mapped_column(String(20), default="MEMBER")  # MEMBER or LEAD
    added_at: Mapped[datetime] = mapped_column(UTCDateTime)


class WorkflowDefinition(Base):
    """A versioned care pathway shared by all organisations. Published versions are never edited."""

    __tablename__ = "workflow_definition"
    __table_args__ = (UniqueConstraint("code", "version", name="uq_workflow_definition_version"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(60))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))  # DRAFT, PUBLISHED or RETIRED
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class WorkflowStage(Base):
    __tablename__ = "workflow_stage"
    __table_args__ = (UniqueConstraint("definition_id", "status", name="uq_workflow_stage"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    definition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_definition.id"))
    status: Mapped[str] = mapped_column(String(40))
    owner_role: Mapped[str | None] = mapped_column(String(20))
    default_team_code: Mapped[str | None] = mapped_column(String(40))
    next_action_type: Mapped[str | None] = mapped_column(String(60))
    sla_hours: Mapped[int | None] = mapped_column(Integer)
    auto_next: Mapped[str | None] = mapped_column(String(40))
    auto_reason: Mapped[str | None] = mapped_column(String(300))
    terminal: Mapped[bool] = mapped_column(Boolean, default=False)


class WorkflowTransition(Base):
    __tablename__ = "workflow_transition"
    __table_args__ = (UniqueConstraint("definition_id", "from_status", "to_status", name="uq_workflow_transition"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    definition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_definition.id"))
    from_status: Mapped[str] = mapped_column(String(40))
    to_status: Mapped[str] = mapped_column(String(40))


class SlaRule(OrgScoped, Base):
    """An organisation's override of a stage's default service level (the default lives on the stage)."""

    __tablename__ = "sla_rule"
    __table_args__ = (UniqueConstraint("org_id", "definition_id", "status", name="uq_sla_rule"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    definition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_definition.id"))
    status: Mapped[str] = mapped_column(String(40))
    hours: Mapped[int] = mapped_column(Integer)


class EvidenceRule(Base):
    """Evidence required to close a case; `pathway` is ALL for the baseline that every pathway needs."""

    __tablename__ = "evidence_rule"
    __table_args__ = (UniqueConstraint("definition_id", "pathway", "evidence_type", name="uq_evidence_rule"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    definition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_definition.id"))
    pathway: Mapped[str] = mapped_column(String(20))
    evidence_type: Mapped[str] = mapped_column(String(40))


class EscalationRule(Base):
    """One rung of a stage's escalation ladder: after `after_hours` overdue, escalate to the destination."""

    __tablename__ = "escalation_rule"
    __table_args__ = (UniqueConstraint("definition_id", "status", "level", name="uq_escalation_rule"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    definition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_definition.id"))
    status: Mapped[str] = mapped_column(String(40))
    level: Mapped[int] = mapped_column(Integer)
    after_hours: Mapped[int] = mapped_column(Integer)
    destination_type: Mapped[str] = mapped_column(String(20))  # OWNER, TEAM_LEAD, TEAM or ROLE
    destination_ref: Mapped[str | None] = mapped_column(String(60))


class AppUser(Base):
    """A person or system identity that can own work. Roles come from the demo list or the OIDC token.

    Not tenant-filtered: sign-in must find the user before the organisation is known. The row names its organisation.
    """

    __tablename__ = "app_user"

    username: Mapped[str] = mapped_column(String(100), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organization.id"), index=True)
    display_name: Mapped[str] = mapped_column(String(200))
    roles: Mapped[list[str]] = mapped_column(_json())
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime)


class CaseRecord(OrgScoped, Base):
    __tablename__ = "case_record"
    __table_args__ = (
        UniqueConstraint("org_id", "source_system", "external_event_id", name="uq_case_external_event"),
        Index("ix_case_status", "status"),
        Index("ix_case_owner", "owner_id"),
        Index("ix_case_due", "next_action_due_at"),
        Index("ix_case_closure", "closure_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    synthetic_patient_id: Mapped[str] = mapped_column(String(64))
    source_system: Mapped[str | None] = mapped_column(String(100))
    result_category: Mapped[str | None] = mapped_column(String(100))
    external_event_id: Mapped[str | None] = mapped_column(String(100))
    workflow_version: Mapped[str | None] = mapped_column(String(50))
    # The definition version this case started under; later published versions do not change its rules.
    workflow_definition_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_definition.id"))
    received_at: Mapped[datetime] = mapped_column(UTCDateTime)
    status: Mapped[CaseStatus] = mapped_column(_enum(CaseStatus, 40))
    owner_id: Mapped[str | None] = mapped_column(String(100))
    # The responsible team. A case with a team but no individual is in the team's queue, not unowned.
    owner_team_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("team.id"))
    escalation_level: Mapped[int] = mapped_column(Integer, default=0)
    next_action_type: Mapped[str | None] = mapped_column(String(60))
    next_action_due_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    pathway: Mapped[Pathway | None] = mapped_column(_enum(Pathway, 20))
    previous_status: Mapped[CaseStatus | None] = mapped_column(_enum(CaseStatus, 40))
    exception_reason: Mapped[str | None] = mapped_column(String(500))
    closure_status: Mapped[str] = mapped_column(String(20), default=CASE_OPEN)
    # CLOSED (all required evidence) or CLOSED_WITH_OVERRIDE (an authorised decision waived evidence); null while open.
    closure_outcome: Mapped[str | None] = mapped_column(String(30))
    # Optimistic concurrency: bumped by every UPDATE; callers echo it back as expectedVersion.
    version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)

    __mapper_args__ = {"version_id_col": version}

    @property
    def is_closed(self) -> bool:
        return self.closure_status == CASE_CLOSED


class CaseEvent(OrgScoped, Base):
    """Immutable event history: rows are only ever inserted."""

    __tablename__ = "case_event"
    __table_args__ = (Index("ix_event_case_time", "case_id", "event_timestamp"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_record.id"))
    event_type: Mapped[str] = mapped_column(String(60))
    event_timestamp: Mapped[datetime] = mapped_column(UTCDateTime)
    actor_id: Mapped[str | None] = mapped_column(String(100))
    source: Mapped[str | None] = mapped_column(String(60))
    structured_details: Mapped[dict[str, Any] | None] = mapped_column(_json())
    correlation_id: Mapped[str | None] = mapped_column(String(64))


class TaskItem(OrgScoped, Base):
    __tablename__ = "task_item"
    __table_args__ = (UniqueConstraint("open_key", name="uq_task_open_key"), Index("ix_task_case", "case_id"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_record.id"))
    task_type: Mapped[TaskType] = mapped_column(_enum(TaskType, 20))
    rule_id: Mapped[str | None] = mapped_column(String(40))
    description: Mapped[str | None] = mapped_column(String(500))
    assigned_owner_id: Mapped[str | None] = mapped_column(String(100))
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[TaskStatus] = mapped_column(_enum(TaskStatus, 20), default=TaskStatus.OPEN)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    completion_evidence_reference: Mapped[str | None] = mapped_column(String(500))
    # "caseId:ruleId" while an exception task is open, else NULL. Unique, so raising is idempotent.
    open_key: Mapped[str | None] = mapped_column(String(120))


class Referral(OrgScoped, Base):
    __tablename__ = "referral"
    __table_args__ = (Index("ix_referral_case", "case_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_record.id"))
    sending_provider_id: Mapped[str] = mapped_column(String(60))
    receiving_provider_id: Mapped[str] = mapped_column(String(60))
    sent_at: Mapped[datetime] = mapped_column(UTCDateTime)
    acceptance_status: Mapped[AcceptanceStatus] = mapped_column(
        _enum(AcceptanceStatus, 20), default=AcceptanceStatus.PENDING
    )
    accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    appointment_status: Mapped[AppointmentStatus] = mapped_column(
        _enum(AppointmentStatus, 20), default=AppointmentStatus.NONE
    )
    outcome_status: Mapped[OutcomeStatus] = mapped_column(_enum(OutcomeStatus, 20), default=OutcomeStatus.PENDING)
    prepared_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    received_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Set on a referral that replaces a rejected or stalled one, so the history of handoffs stays visible.
    supersedes_referral_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("referral.id"))


class Appointment(OrgScoped, Base):
    """One booked attempt to see the receiving provider. A miss or reschedule keeps the row and adds an attempt."""

    __tablename__ = "appointment"
    __table_args__ = (
        UniqueConstraint("referral_id", "attempt", name="uq_appointment_attempt"),
        Index("ix_appointment_case", "case_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_record.id"))
    referral_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("referral.id"))
    attempt: Mapped[int] = mapped_column(Integer)
    scheduled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[AppointmentStatus] = mapped_column(_enum(AppointmentStatus, 20), default=AppointmentStatus.BOOKED)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)


class ReferralEvent(OrgScoped, Base):
    __tablename__ = "referral_event"
    __table_args__ = (UniqueConstraint("referral_id", "external_event_id", name="uq_referral_event"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    referral_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("referral.id"))
    external_event_id: Mapped[str] = mapped_column(String(100))
    event_type: Mapped[str] = mapped_column(String(40))
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime)
    applied: Mapped[bool] = mapped_column(Boolean)
    note: Mapped[str | None] = mapped_column(String(500))
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Communication(OrgScoped, Base):
    __tablename__ = "communication"
    __table_args__ = (Index("ix_comm_case", "case_id"), Index("ix_comm_approval", "approval_status"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_record.id"))
    channel: Mapped[str] = mapped_column(String(40))
    template_id: Mapped[str | None] = mapped_column(String(60))
    approval_status: Mapped[ApprovalStatus] = mapped_column(_enum(ApprovalStatus, 20), default=ApprovalStatus.DRAFT)
    approved_by: Mapped[str | None] = mapped_column(String(100))
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Set while the approved send waits in the outbox. Kept apart from `delivery_status` so the stored values stay
    # readable by the previous release (expand and contract).
    queued_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    delivery_status: Mapped[DeliveryStatus] = mapped_column(_enum(DeliveryStatus, 20), default=DeliveryStatus.NOT_SENT)
    acknowledgement_status: Mapped[str] = mapped_column(String(20), default="NONE")
    # Patient-side outcome of the message (plan P3.2). `human_outreach_required` raises the R-OUTREACH task.
    understanding_status: Mapped[UnderstandingStatus] = mapped_column(
        _enum(UnderstandingStatus, 20), default=UnderstandingStatus.UNKNOWN, server_default="UNKNOWN"
    )
    support_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    human_outreach_required: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    draft_text: Mapped[str] = mapped_column(String(2000))
    ai_generated: Mapped[bool] = mapped_column(Boolean)
    generated_by: Mapped[str | None] = mapped_column(String(60))
    supporting_facts: Mapped[list[dict[str, Any]] | None] = mapped_column(_json())
    missing_information: Mapped[list[str] | None] = mapped_column(_json())
    created_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Evidence(OrgScoped, Base):
    __tablename__ = "evidence"
    __table_args__ = (Index("ix_evidence_case", "case_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_record.id"))
    type: Mapped[EvidenceType] = mapped_column("evidence_type", _enum(EvidenceType, 40))
    reference: Mapped[str] = mapped_column(String(500))
    recorded_by: Mapped[str] = mapped_column(String(100))
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime)


class AuditEvent(OrgScoped, Base):
    """Append-only and tamper-evident (plan item P1.4).

    No update or delete path exists in the application, and database triggers refuse both for every role. Each row
    is sealed into a per-organisation HMAC hash chain when its transaction commits (`infrastructure/audit_chain.py`):
    `row_hash` covers the row's content and the previous row's hash, so editing, deleting, inserting or reordering a
    row breaks verification. Rows written before the chain existed have no `seq` and are reported as legacy.

    case_id is deliberately not a foreign key so denials and system events can be recorded without a case.
    """

    __tablename__ = "audit_event"
    __table_args__ = (
        Index("ix_audit_case", "case_id", "occurred_at"),
        UniqueConstraint("org_id", "seq", name="uq_audit_chain_seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    actor_id: Mapped[str | None] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(60))
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime)
    before_state: Mapped[dict[str, Any] | None] = mapped_column(_json())
    after_state: Mapped[dict[str, Any] | None] = mapped_column(_json())
    reason: Mapped[str | None] = mapped_column(String(1000))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    seq: Mapped[int | None] = mapped_column(BigInteger)
    prev_hash: Mapped[str | None] = mapped_column(String(64))
    row_hash: Mapped[str | None] = mapped_column(String(64))


class AuditChainHead(OrgScoped, Base):
    """The newest link of an organisation's audit chain. Locked while a transaction appends, so links never fork."""

    __tablename__ = "audit_chain_head"

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organization.id"), primary_key=True)
    last_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    last_hash: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)


class AuditVerification(OrgScoped, Base):
    """Result of one audit-chain verification run. Insert-only; the newest row per organisation is the current state."""

    __tablename__ = "audit_verification"
    __table_args__ = (Index("ix_audit_verification_org_time", "org_id", "checked_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime)
    ok: Mapped[bool] = mapped_column(Boolean)
    rows_checked: Mapped[int] = mapped_column(Integer)
    legacy_rows: Mapped[int] = mapped_column(Integer, default=0)
    last_seq: Mapped[int | None] = mapped_column(BigInteger)
    head_hash: Mapped[str | None] = mapped_column(String(64))
    first_break_seq: Mapped[int | None] = mapped_column(BigInteger)
    problem: Mapped[str | None] = mapped_column(String(300))


class OwnershipHistory(OrgScoped, Base):
    """Every change of owner or responsible team, including hand-offs to an external party. Insert-only."""

    __tablename__ = "ownership_history"
    __table_args__ = (Index("ix_ownership_case", "case_id", "occurred_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_record.id"))
    from_owner_id: Mapped[str | None] = mapped_column(String(100))
    to_owner_id: Mapped[str | None] = mapped_column(String(100))
    from_team_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    to_team_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    # ROLE_RULE, MANUAL, CREATED or REFERRAL_HANDOFF; external_party names the receiving provider for a hand-off.
    basis: Mapped[str] = mapped_column(String(30))
    external_party: Mapped[str | None] = mapped_column(String(60))
    reason: Mapped[str | None] = mapped_column(String(500))
    actor_id: Mapped[str | None] = mapped_column(String(100))
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime)


class ClosureRecord(OrgScoped, Base):
    """What a closure rested on: the evidence present, anything waived, who decided, under which workflow version."""

    __tablename__ = "closure_record"
    __table_args__ = (Index("ix_closure_record_case", "case_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_record.id"))
    outcome: Mapped[str] = mapped_column(String(30))
    evidence_present: Mapped[list[str]] = mapped_column(_json())
    waived_evidence: Mapped[list[str]] = mapped_column(_json())
    override_reason: Mapped[str | None] = mapped_column(String(1000))
    closed_by: Mapped[str] = mapped_column(String(100))
    approved_by: Mapped[str | None] = mapped_column(String(100))
    workflow_version: Mapped[str | None] = mapped_column(String(50))
    note: Mapped[str | None] = mapped_column(String(1000))
    closed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    reopened_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    reopened_by: Mapped[str | None] = mapped_column(String(100))
    reopen_reason: Mapped[str | None] = mapped_column(String(1000))


class ClosureOverrideRequest(OrgScoped, Base):
    """A clinician's request to close a case without some evidence, decided by a different person."""

    __tablename__ = "closure_override_request"
    __table_args__ = (Index("ix_override_case", "case_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_record.id"))
    requested_by: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(String(1000))
    waived_evidence: Mapped[list[str]] = mapped_column(_json())
    status: Mapped[str] = mapped_column(String(20))  # PENDING, APPROVED, REJECTED or USED
    decided_by: Mapped[str | None] = mapped_column(String(100))
    decision_note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Consent(OrgScoped, Base):
    """A patient's decision about a purpose. Insert-only: the latest row for a patient, purpose and channel decides."""

    __tablename__ = "consent"
    __table_args__ = (Index("ix_consent_patient", "synthetic_patient_id", "purpose"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    synthetic_patient_id: Mapped[str] = mapped_column(String(64))
    purpose: Mapped[ConsentPurpose] = mapped_column(_enum(ConsentPurpose, 30))
    channel: Mapped[str | None] = mapped_column(String(40))  # null = any channel
    status: Mapped[ConsentStatus] = mapped_column(_enum(ConsentStatus, 20))
    source: Mapped[str] = mapped_column(String(100))
    recorded_by: Mapped[str] = mapped_column(String(100))
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime)


class OutboxEvent(OrgScoped, Base):
    """A side effect to perform, written in the same transaction as the state change that caused it (plan P2.1).

    The dispatcher claims due rows, performs the effect and records the result. A claim expires (`locked_until`), so a
    crashed worker's rows are picked up again; `dedupe_key` makes enqueueing idempotent and doubles as the idempotency
    key sent to the external system, so a retry after a crash cannot deliver twice.
    """

    __tablename__ = "outbox_event"
    __table_args__ = (
        UniqueConstraint("org_id", "dedupe_key", name="uq_outbox_dedupe"),
        Index("ix_outbox_due", "status", "available_at"),
        Index("ix_outbox_case", "case_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("case_record.id"))
    kind: Mapped[OutboxKind] = mapped_column(_enum(OutboxKind, 30))
    aggregate_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # the row the effect is about, e.g. the communication
    dedupe_key: Mapped[str] = mapped_column(String(120))
    payload: Mapped[dict[str, Any] | None] = mapped_column(_json())
    status: Mapped[OutboxStatus] = mapped_column(_enum(OutboxStatus, 20), default=OutboxStatus.PENDING)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime)
    locked_by: Mapped[str | None] = mapped_column(String(100))
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str | None] = mapped_column(String(500))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    traceparent: Mapped[str | None] = mapped_column(String(64))  # W3C trace context of the request that queued it
    created_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    processed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class FeatureFlagSetting(OrgScoped, Base):
    """An organisation's override of a feature flag. No row means the flag has its default value."""

    __tablename__ = "feature_flag"
    __table_args__ = (UniqueConstraint("org_id", "flag", name="uq_feature_flag"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    flag: Mapped[FeatureFlag] = mapped_column(_enum(FeatureFlag, 40))
    enabled: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(String(500))
    updated_by: Mapped[str] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)


class ShadowAction(OrgScoped, Base):
    """Something Jeevora would have done in shadow mode and did not (plan P2.7). Insert-only by convention."""

    __tablename__ = "shadow_action"
    __table_args__ = (
        UniqueConstraint("org_id", "dedupe_key", name="uq_shadow_dedupe"),
        Index("ix_shadow_case", "case_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("case_record.id"))
    kind: Mapped[ShadowKind] = mapped_column(_enum(ShadowKind, 30))
    description: Mapped[str] = mapped_column(String(500))
    details: Mapped[dict[str, Any] | None] = mapped_column(_json())
    dedupe_key: Mapped[str] = mapped_column(String(160))  # one row per case, rule and state, however often it is seen
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class WorkerHeartbeat(Base):
    """One row per worker process, refreshed every loop. Not tenant data: a worker serves every organisation."""

    __tablename__ = "worker_heartbeat"

    worker_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_beat_at: Mapped[datetime] = mapped_column(UTCDateTime)
    loops: Mapped[int] = mapped_column(Integer, default=0)
    last_summary: Mapped[dict[str, Any] | None] = mapped_column(_json())
