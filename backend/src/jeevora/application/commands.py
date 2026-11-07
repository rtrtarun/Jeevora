import uuid
from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints

from jeevora.camel import CamelModel
from jeevora.domain.enums import (
    ActionType,
    AppointmentStatus,
    CareDecision,
    CaseStatus,
    ConsentPurpose,
    ConsentStatus,
    ConsultationKind,
    EvidenceType,
    Pathway,
    ReferralEventType,
    Role,
    TaskStatus,
    UnderstandingStatus,
)

# Request contracts (validated at the API boundary and consumed unchanged by the services).

SyntheticId = Annotated[str, StringConstraints(pattern=r"^SYN-[A-Z0-9-]{3,40}$")]
UserName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._@|-]{2,100}$")]
ProviderId = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9-]{3,40}$")]


class ConsentInput(CamelModel):
    purpose: ConsentPurpose
    status: ConsentStatus = ConsentStatus.GRANTED
    channel: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9_]{2,40}$")] | None = None


class RecordConsentCommand(ConsentInput):
    synthetic_patient_id: SyntheticId
    source: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{2,100}$")] = "MANUAL-ENTRY"


class CreateCaseCommand(CamelModel):
    synthetic_patient_id: SyntheticId
    result_category: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9_]{3,60}$")]
    source_system: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{2,60}$")]
    external_event_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,100}$")] | None = None
    owner_id: UserName | None = None
    # Consent supplied with the result event by the source system.
    consents: Annotated[list[ConsentInput], Field(max_length=10)] = Field(default_factory=list)


class AssignCommand(CamelModel):
    owner_id: UserName | None = None
    team_code: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{2,40}$")] | None = None
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    expected_version: int


class CreateTeamCommand(CamelModel):
    code: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{2,40}$")]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    handles_role: Role | None = None


class TeamMemberCommand(CamelModel):
    username: UserName
    lead: bool = False


class ActionCommand(CamelModel):
    action: ActionType
    expected_version: int
    reference: Annotated[str, Field(max_length=500)] | None = None
    note: Annotated[str, Field(max_length=1000)] | None = None
    decision: Pathway | None = None
    target_status: CaseStatus | None = None
    care_decision: CareDecision | None = None
    consultation_kind: ConsultationKind | None = None


class CreateReferralCommand(CamelModel):
    expected_version: int
    receiving_provider_id: ProviderId
    sending_provider_id: ProviderId | None = None


class ReferralEventCommand(CamelModel):
    external_event_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,100}$")]
    type: ReferralEventType
    occurred_at: datetime | None = None


class CloseCommand(CamelModel):
    expected_version: int
    note: Annotated[str, Field(max_length=1000)] | None = None
    # Close on the strength of an approved override request instead of complete evidence.
    override_request_id: uuid.UUID | None = None


class OverrideRequestCommand(CamelModel):
    expected_version: int
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    waived_evidence: Annotated[list[EvidenceType], Field(min_length=1, max_length=20)]


class OverrideDecisionCommand(CamelModel):
    approve: bool
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class ReopenCommand(CamelModel):
    expected_version: int
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class DraftEditCommand(CamelModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class DraftApproveCommand(CamelModel):
    simulated_delivery: str | None = None


class DraftRejectCommand(CamelModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class PatientResponseCommand(CamelModel):
    """What staff learned from the patient about an approved message (coded; no free text is stored)."""

    understanding_status: UnderstandingStatus
    support_requested: bool = False


class OutboxDecisionCommand(CamelModel):
    """Why an administrator replays or discards a dead-lettered event; recorded in the audit trail."""

    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class SetFeatureFlagCommand(CamelModel):
    enabled: bool
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class CreateTaskCommand(CamelModel):
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    assigned_owner_id: UserName | None = None
    due_at: datetime | None = None


class UpdateTaskCommand(CamelModel):
    status: TaskStatus | None = None
    assigned_owner_id: UserName | None = None
    completion_evidence_reference: Annotated[str, Field(max_length=500)] | None = None


class BookAppointmentCommand(CamelModel):
    scheduled_at: datetime
    expected_version: int | None = None


class UpdateAppointmentCommand(CamelModel):
    status: AppointmentStatus
    scheduled_at: datetime | None = None
    expected_version: int | None = None
