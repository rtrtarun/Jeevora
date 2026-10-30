"""Frozen snapshot of workflow definition `pathway-a` version 2, as seeded by migration 0003.

Version 2 adds the journey steps the pitch lists but version 1 lacked (confirmatory test, consultation, referral
preparation and information requests, alternative provider, missed-appointment recovery, documented care decision).
It is expressed as explicit changes to the frozen version 1, so the difference is reviewable. Cases started under
version 1 keep version 1 rules.
"""

from jeevora.infrastructure.migrations import seed_pathway_a_v1 as v1

DEFINITION_CODE = v1.DEFINITION_CODE
DEFINITION_VERSION = 2

_REJECTED_REASON = "Referral rejected by receiving provider; an alternative provider is required"

_STAGE_CHANGES = {
    # status: (owner_role, next_action_type, sla_hours, auto_next, auto_reason, terminal)
    "REFERRAL_REJECTED": (None, None, None, "ALTERNATIVE_PROVIDER_REQUIRED", _REJECTED_REASON, False),
    "APPOINTMENT_COMPLETED": (None, None, None, "CARE_DECISION_PENDING", None, False),
}

_NEW_STAGES = (
    ("CONFIRMATORY_TEST_PENDING", "CLINICIAN", "RECORD_CONFIRMATORY_RESULT", 96, None, None, False),
    ("CONSULTATION_PENDING", "CLINICIAN", "RECORD_CONSULTATION_OUTCOME", 120, None, None, False),
    ("CONSULTATION_COMPLETED", None, None, None, "CLINICAL_REVIEW_PENDING", None, False),
    ("REFERRAL_PREPARED", "COORDINATOR", "SEND_REFERRAL", 24, None, None, False),
    ("REFERRAL_INFO_REQUESTED", "COORDINATOR", "RESPOND_INFO_REQUEST", 48, None, None, False),
    ("ALTERNATIVE_PROVIDER_REQUIRED", "COORDINATOR", "CREATE_REFERRAL", 24, None, None, False),
    ("APPOINTMENT_MISSED", "COORDINATOR", "REBOOK_APPOINTMENT", 48, None, None, False),
    ("CARE_DECISION_PENDING", "CLINICIAN", "RECORD_CARE_DECISION", 72, None, None, False),
)

STAGES = (
    tuple(
        (s, *_STAGE_CHANGES[s][:5], _STAGE_CHANGES[s][5]) if s in _STAGE_CHANGES else (s, *rest)
        for s, *rest in v1.STAGES
    )
    + _NEW_STAGES
)

_REMOVED_TRANSITIONS = {
    ("REFERRAL_REJECTED", "OPEN_ACTION_REQUIRED"),
    ("APPOINTMENT_PENDING", "FOLLOW_UP_REQUIRED"),
    ("APPOINTMENT_COMPLETED", "CLOSURE_REVIEW_PENDING"),
}

_ADDED_TRANSITIONS = (
    ("CLINICAL_REVIEW_PENDING", "CONFIRMATORY_TEST_PENDING"),
    ("CONFIRMATORY_TEST_PENDING", "CLINICAL_REVIEW_PENDING"),
    ("CONFIRMATORY_TEST_PENDING", "OPEN_ACTION_REQUIRED"),
    ("CLINICAL_REVIEW_PENDING", "CONSULTATION_PENDING"),
    ("CONSULTATION_PENDING", "CONSULTATION_COMPLETED"),
    ("CONSULTATION_PENDING", "OPEN_ACTION_REQUIRED"),
    ("CONSULTATION_COMPLETED", "CLINICAL_REVIEW_PENDING"),
    ("ACTION_DEFINED", "REFERRAL_PREPARED"),
    ("REFERRAL_PREPARED", "REFERRAL_SENT"),
    ("REFERRAL_PREPARED", "OPEN_ACTION_REQUIRED"),
    ("REFERRAL_SENT", "REFERRAL_INFO_REQUESTED"),
    ("REFERRAL_INFO_REQUESTED", "REFERRAL_SENT"),
    ("REFERRAL_INFO_REQUESTED", "OPEN_ACTION_REQUIRED"),
    ("REFERRAL_REJECTED", "ALTERNATIVE_PROVIDER_REQUIRED"),
    ("ALTERNATIVE_PROVIDER_REQUIRED", "REFERRAL_PREPARED"),
    ("ALTERNATIVE_PROVIDER_REQUIRED", "REFERRAL_SENT"),
    ("ALTERNATIVE_PROVIDER_REQUIRED", "OPEN_ACTION_REQUIRED"),
    ("APPOINTMENT_PENDING", "APPOINTMENT_MISSED"),
    ("APPOINTMENT_MISSED", "APPOINTMENT_PENDING"),
    ("APPOINTMENT_MISSED", "FOLLOW_UP_REQUIRED"),
    ("APPOINTMENT_MISSED", "OPEN_ACTION_REQUIRED"),
    ("APPOINTMENT_COMPLETED", "CARE_DECISION_PENDING"),
    ("CARE_DECISION_PENDING", "CLOSURE_REVIEW_PENDING"),
    ("CARE_DECISION_PENDING", "OPEN_ACTION_REQUIRED"),
    ("OPEN_ACTION_REQUIRED", "CARE_DECISION_PENDING"),
)

TRANSITIONS = tuple(t for t in v1.TRANSITIONS if t not in _REMOVED_TRANSITIONS) + _ADDED_TRANSITIONS

# Attendance alone never satisfies closure: a documented care decision is now required on the referral pathway.
EVIDENCE = (*v1.EVIDENCE, ("REFERRAL", "CARE_DECISION_DOCUMENTED"))
