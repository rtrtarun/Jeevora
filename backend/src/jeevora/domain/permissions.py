from enum import StrEnum

from jeevora.domain.enums import Role

COORD, CLIN, ADMIN, AUDIT, INTEG = Role.COORDINATOR, Role.CLINICIAN, Role.ADMIN, Role.AUDITOR, Role.INTEGRATION


class Permission(StrEnum):
    """Everything a person or system may be allowed to do. The single place roles are mapped to capabilities."""

    READ_CASES = "READ_CASES"
    LIST_USERS = "LIST_USERS"
    CREATE_CASE = "CREATE_CASE"
    ASSIGN_CASE = "ASSIGN_CASE"
    MANAGE_TASKS = "MANAGE_TASKS"
    WORK_CASE = "WORK_CASE"  # generic recorded steps: confirmation, follow-up, results, retry, resume
    RECORD_ACKNOWLEDGEMENT = "RECORD_ACKNOWLEDGEMENT"
    RECORD_CLINICAL_DECISION = "RECORD_CLINICAL_DECISION"
    ORDER_CONFIRMATORY_TEST = "ORDER_CONFIRMATORY_TEST"
    REQUEST_CONSULTATION = "REQUEST_CONSULTATION"
    RECORD_CONSULTATION_OUTCOME = "RECORD_CONSULTATION_OUTCOME"
    DOCUMENT_CARE_DECISION = "DOCUMENT_CARE_DECISION"
    USE_AI = "USE_AI"
    DRAFT_COMMUNICATION = "DRAFT_COMMUNICATION"
    APPROVE_COMMUNICATION = "APPROVE_COMMUNICATION"
    CREATE_REFERRAL = "CREATE_REFERRAL"
    REPORT_REFERRAL_EVENT = "REPORT_REFERRAL_EVENT"
    MANAGE_APPOINTMENTS = "MANAGE_APPOINTMENTS"
    CHECK_CLOSURE = "CHECK_CLOSURE"
    CLOSE_CASE = "CLOSE_CASE"
    REQUEST_OVERRIDE = "REQUEST_OVERRIDE"
    DECIDE_OVERRIDE = "DECIDE_OVERRIDE"
    REOPEN_CASE = "REOPEN_CASE"
    READ_AUDIT = "READ_AUDIT"
    MANAGE_TEAMS = "MANAGE_TEAMS"
    MANAGE_USERS = "MANAGE_USERS"
    RUN_GAP_DETECTION = "RUN_GAP_DETECTION"
    VERIFY_AUDIT = "VERIFY_AUDIT"
    MANAGE_CONSENT = "MANAGE_CONSENT"
    MANAGE_INTEGRATIONS = "MANAGE_INTEGRATIONS"  # integration-failure queue (replay, discard) and worker status
    MANAGE_FEATURES = "MANAGE_FEATURES"  # feature flags, shadow mode and the shadow report


P = Permission

MATRIX: dict[Permission, frozenset[Role]] = {
    P.READ_CASES: frozenset({COORD, CLIN, ADMIN, AUDIT}),
    P.LIST_USERS: frozenset({COORD, CLIN, ADMIN}),
    P.CREATE_CASE: frozenset({COORD, ADMIN, INTEG}),
    P.ASSIGN_CASE: frozenset({COORD, ADMIN}),
    P.MANAGE_TASKS: frozenset({COORD, CLIN}),
    P.WORK_CASE: frozenset({COORD, CLIN}),
    P.RECORD_ACKNOWLEDGEMENT: frozenset({COORD, CLIN}),
    P.RECORD_CLINICAL_DECISION: frozenset({CLIN}),
    P.ORDER_CONFIRMATORY_TEST: frozenset({CLIN}),
    P.REQUEST_CONSULTATION: frozenset({COORD, CLIN}),
    P.RECORD_CONSULTATION_OUTCOME: frozenset({CLIN}),
    P.DOCUMENT_CARE_DECISION: frozenset({CLIN}),
    P.USE_AI: frozenset({COORD, CLIN}),
    P.DRAFT_COMMUNICATION: frozenset({COORD, CLIN}),
    P.APPROVE_COMMUNICATION: frozenset({COORD, CLIN}),
    P.CREATE_REFERRAL: frozenset({COORD, CLIN}),
    P.REPORT_REFERRAL_EVENT: frozenset({COORD, ADMIN, INTEG}),
    P.MANAGE_APPOINTMENTS: frozenset({COORD, CLIN, ADMIN, INTEG}),
    P.CHECK_CLOSURE: frozenset({COORD, CLIN, ADMIN}),
    P.CLOSE_CASE: frozenset({CLIN}),
    P.REQUEST_OVERRIDE: frozenset({CLIN}),
    P.DECIDE_OVERRIDE: frozenset({ADMIN}),
    P.REOPEN_CASE: frozenset({CLIN, ADMIN}),
    P.READ_AUDIT: frozenset({AUDIT, ADMIN}),
    P.MANAGE_TEAMS: frozenset({ADMIN}),
    P.MANAGE_USERS: frozenset({ADMIN}),
    P.RUN_GAP_DETECTION: frozenset({ADMIN}),
    P.VERIFY_AUDIT: frozenset({AUDIT, ADMIN}),
    P.MANAGE_CONSENT: frozenset({COORD, ADMIN, INTEG}),
    P.MANAGE_INTEGRATIONS: frozenset({ADMIN}),
    P.MANAGE_FEATURES: frozenset({ADMIN}),
}

# Capabilities that are never granted to a role by omission: every permission must be listed in the matrix.
assert set(MATRIX) == set(Permission), "every permission needs an entry in MATRIX"

# Roles that act for the whole organisation instead of through team membership (see application/access.py).
ORG_WIDE_ROLES = frozenset({ADMIN, AUDIT, INTEG})
