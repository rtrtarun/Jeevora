from enum import StrEnum, auto


class NameEnum(StrEnum):
    """String enum whose value equals its member name (what the API and database store)."""

    @staticmethod
    def _generate_next_value_(name: str, start: int, count: int, last_values: list[str]) -> str:
        return name


class CaseStatus(NameEnum):
    RESULT_RECEIVED = auto()
    NOTIFICATION_PENDING = auto()
    NOTIFICATION_SENT = auto()
    NOTIFICATION_FAILED = auto()
    ACKNOWLEDGEMENT_PENDING = auto()
    ACKNOWLEDGED = auto()
    CLINICAL_REVIEW_PENDING = auto()
    ACTION_DEFINED = auto()
    CONFIRMATION_PENDING = auto()
    REFERRAL_SENT = auto()
    REFERRAL_ACCEPTED = auto()
    REFERRAL_REJECTED = auto()
    REFERRAL_STALLED = auto()
    APPOINTMENT_PENDING = auto()
    APPOINTMENT_COMPLETED = auto()
    FOLLOW_UP_REQUIRED = auto()
    OPEN_ACTION_REQUIRED = auto()
    CLOSURE_REVIEW_PENDING = auto()
    CLOSED = auto()
    # Added by workflow definition pathway-a v2 (migration 0003).
    CONFIRMATORY_TEST_PENDING = auto()
    CONSULTATION_PENDING = auto()
    CONSULTATION_COMPLETED = auto()
    REFERRAL_PREPARED = auto()
    REFERRAL_INFO_REQUESTED = auto()
    ALTERNATIVE_PROVIDER_REQUIRED = auto()
    APPOINTMENT_MISSED = auto()
    CARE_DECISION_PENDING = auto()


class Pathway(NameEnum):
    REFERRAL = auto()
    CONFIRMATION = auto()


class EvidenceType(NameEnum):
    NOTIFICATION_DELIVERED = auto()
    ACKNOWLEDGEMENT = auto()
    CLINICAL_DECISION = auto()
    PATIENT_CONFIRMATION = auto()
    FOLLOW_UP_COMPLETED = auto()
    REFERRAL_ACCEPTED = auto()
    APPOINTMENT_ATTENDED = auto()
    OUTCOME_RECEIVED = auto()
    CONFIRMATORY_RESULT = auto()
    CONSULTATION_OUTCOME = auto()
    CARE_DECISION_DOCUMENTED = auto()


class ConsentPurpose(NameEnum):
    NOTIFICATION = auto()  # contacting the patient about the result
    AI_ASSISTANCE = auto()  # using a model provider to draft or summarise from the patient's case facts


class ConsentStatus(NameEnum):
    GRANTED = auto()
    WITHDRAWN = auto()


class UnderstandingStatus(NameEnum):
    """How the patient reported understanding a message, as recorded by staff (never inferred)."""

    UNKNOWN = auto()
    UNDERSTOOD = auto()
    PARTIAL = auto()
    NOT_UNDERSTOOD = auto()


class CareDecision(NameEnum):
    """A coded record of the care decision a clinician documented. Jeevora stores it and never interprets it."""

    TREATMENT_PLAN = auto()
    SURVEILLANCE_PLAN = auto()
    NO_FURTHER_ACTION = auto()


class ConsultationKind(NameEnum):
    PATIENT_TO_CLINICIAN = auto()
    CLINICIAN_TO_CLINICIAN = auto()


class ApprovalStatus(NameEnum):
    DRAFT = auto()
    EDITED = auto()
    APPROVED = auto()
    REJECTED = auto()


class DeliveryStatus(NameEnum):
    NOT_SENT = auto()
    QUEUED = auto()  # API only, never stored: derived from `communication.queued_at` (see ARCHITECTURE.md 12.3)
    DELIVERED = auto()
    FAILED = auto()


class OutboxStatus(NameEnum):
    PENDING = auto()
    PROCESSING = auto()  # claimed by a dispatcher; the claim expires so a crashed worker cannot hold it forever
    DONE = auto()
    DEAD_LETTER = auto()  # retries exhausted: shown as an integration failure until replayed or discarded
    DISCARDED = auto()  # no longer applicable (the case moved on) or dropped by an administrator


class OutboxKind(NameEnum):
    NOTIFICATION_SEND = auto()


class FeatureFlag(NameEnum):
    """Switches an administrator can flip per organisation without a deploy (plan P2.6)."""

    AI_ASSISTANCE = auto()  # off: summaries and drafts come from the deterministic template
    OUTBOUND_SENDS = auto()  # off: approved notifications wait in the outbox, nothing is sent
    INTEGRATION_RESULT_FEED = auto()  # off: the result-feed identity cannot create cases
    INTEGRATION_REFERRAL_FEED = auto()  # off: the referral and scheduling identity cannot report events
    SHADOW_MODE = auto()  # on: observe only; actions that would change things are recorded, not done (P2.7)


class ShadowKind(NameEnum):
    SEND_NOTIFICATION = auto()
    ASSIGN_OWNER = auto()
    STATE_CHANGE = auto()
    EXCEPTION = auto()
    ESCALATION = auto()


class TaskType(NameEnum):
    FOLLOW_UP = auto()
    EXCEPTION = auto()


class TaskStatus(NameEnum):
    OPEN = auto()
    DONE = auto()
    CANCELLED = auto()


class AcceptanceStatus(NameEnum):
    PENDING = auto()
    ACCEPTED = auto()
    REJECTED = auto()


class AppointmentStatus(NameEnum):
    NONE = auto()
    BOOKED = auto()
    CONFIRMED = auto()
    ATTENDED = auto()
    MISSED = auto()
    CANCELLED = auto()
    RESCHEDULED = auto()


class OutcomeStatus(NameEnum):
    PENDING = auto()
    RECEIVED = auto()


class Role(NameEnum):
    COORDINATOR = auto()
    CLINICIAN = auto()
    ADMIN = auto()
    AUDITOR = auto()
    INTEGRATION = auto()


class ReferralEventType(NameEnum):
    ACCEPTED = auto()
    REJECTED = auto()
    APPOINTMENT_BOOKED = auto()
    ATTENDED = auto()
    MISSED = auto()
    OUTCOME_RECEIVED = auto()
    RECEIVED = auto()
    INFO_REQUESTED = auto()


class ActionType(NameEnum):
    RECORD_ACKNOWLEDGEMENT = auto()
    RECORD_CLINICAL_DECISION = auto()
    RECORD_CONFIRMATION = auto()
    RECORD_FOLLOW_UP = auto()
    RETRY_NOTIFICATION = auto()
    RESUME = auto()
    ORDER_CONFIRMATORY_TEST = auto()
    RECORD_CONFIRMATORY_RESULT = auto()
    REQUEST_CONSULTATION = auto()
    RECORD_CONSULTATION_OUTCOME = auto()
    RECORD_CARE_DECISION = auto()
    RESPOND_INFO_REQUEST = auto()


CASE_OPEN = "OPEN"
CASE_CLOSED = "CLOSED"
