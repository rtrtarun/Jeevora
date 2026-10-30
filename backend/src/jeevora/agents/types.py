import uuid
from dataclasses import dataclass
from datetime import datetime

from jeevora.camel import CamelModel
from jeevora.domain.enums import CaseStatus, EvidenceType, Pathway

# Provider-independent AI contracts. Contexts carry only allowlisted, structured facts.


@dataclass(frozen=True)
class ContextEvent:
    id: uuid.UUID
    event_type: str
    at: datetime
    to_status: str


@dataclass(frozen=True)
class CaseContext:
    case_id: uuid.UUID
    synthetic_patient_id: str
    result_category: str | None
    status: CaseStatus
    pathway: Pathway | None
    received_at: datetime
    owner_id: str | None
    next_action_due_at: datetime | None
    events: list[ContextEvent]
    evidence_present: list[EvidenceType]
    evidence_missing: list[EvidenceType]


class Fact(CamelModel):
    text: str
    source_event_id: uuid.UUID | None = None


class SummaryResult(CamelModel):
    facts: list[Fact]
    missing_information: list[str]
    generated_by: str
    fallback: bool = False
    validation_warnings: list[str] = []


class DraftResult(CamelModel):
    channel: str
    text: str
    supporting_facts: list[Fact]
    missing_information: list[str]
    generated_by: str
    fallback: bool = False
    validation_warnings: list[str] = []
