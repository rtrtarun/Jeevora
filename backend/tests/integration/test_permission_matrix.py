import uuid

import pytest
from fastapi.testclient import TestClient

from jeevora.domain.actor import Actor
from jeevora.domain.enums import Role
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import MATRIX, Permission
from tests.conftest import PASSWORD

ROLE_USERS = {
    Role.COORDINATOR: "coordinator1",
    Role.CLINICIAN: "clinician1",
    Role.ADMIN: "admin1",
    Role.AUDITOR: "auditor1",
    Role.INTEGRATION: "integration1",
}
CASE = uuid.uuid4()
OTHER = uuid.uuid4()

# One route per permission that is enforced at the API boundary: (method, url, body). The ids do not exist, so an
# allowed role gets 404/400/422 and a refused role gets 403 before anything is looked up.
ROUTES: dict[Permission, tuple[str, str, dict[str, object] | None]] = {
    Permission.READ_CASES: ("GET", "/api/v1/cases", None),
    Permission.LIST_USERS: ("GET", "/api/v1/users", None),
    Permission.CREATE_CASE: ("POST", "/api/v1/cases", {}),
    Permission.ASSIGN_CASE: ("POST", f"/api/v1/cases/{CASE}/assign", {}),
    Permission.MANAGE_TASKS: ("POST", f"/api/v1/cases/{CASE}/tasks", {}),
    Permission.WORK_CASE: ("POST", f"/api/v1/cases/{CASE}/actions", {}),
    Permission.USE_AI: ("POST", f"/api/v1/cases/{CASE}/ai-summary", None),
    Permission.DRAFT_COMMUNICATION: ("POST", f"/api/v1/cases/{CASE}/draft-communication", None),
    Permission.APPROVE_COMMUNICATION: ("POST", f"/api/v1/drafts/{OTHER}/approve", {}),
    Permission.CREATE_REFERRAL: ("POST", f"/api/v1/cases/{CASE}/referrals", {}),
    Permission.REPORT_REFERRAL_EVENT: ("POST", f"/api/v1/referrals/{OTHER}/events", {}),
    Permission.MANAGE_APPOINTMENTS: ("POST", f"/api/v1/referrals/{OTHER}/appointments", {}),
    Permission.CHECK_CLOSURE: ("POST", f"/api/v1/cases/{CASE}/closure-check", None),
    Permission.CLOSE_CASE: ("POST", f"/api/v1/cases/{CASE}/close", {}),
    Permission.REQUEST_OVERRIDE: ("POST", f"/api/v1/cases/{CASE}/closure-override-requests", {}),
    Permission.DECIDE_OVERRIDE: ("POST", f"/api/v1/closure-override-requests/{OTHER}/decision", {}),
    Permission.REOPEN_CASE: ("POST", f"/api/v1/cases/{CASE}/reopen", {}),
    Permission.READ_AUDIT: ("GET", f"/api/v1/cases/{CASE}/audit", None),
    Permission.MANAGE_TEAMS: ("POST", "/api/v1/teams", {}),
    Permission.RUN_GAP_DETECTION: ("POST", "/api/v1/admin/gap-detection/run", None),
    Permission.VERIFY_AUDIT: ("POST", "/api/v1/audit/verify", None),
    Permission.MANAGE_USERS: ("POST", "/api/v1/users/nobody-here/deactivate", None),
}
# Permissions the services enforce while performing a specific step; the matrix test below covers them by role.
SERVICE_ONLY = set(Permission) - set(ROUTES)


@pytest.mark.parametrize("permission", list(Permission))
@pytest.mark.parametrize("role", list(Role))
def test_actor_permission_follows_the_matrix(permission: Permission, role: Role) -> None:
    actor = Actor.of("someone", role)
    allowed = role in MATRIX[permission]
    assert actor.can(permission) is allowed
    if allowed:
        actor.authorize(permission)
    else:
        with pytest.raises(ApiError) as refused:
            actor.authorize(permission)
        assert refused.value.status == 403


def test_every_permission_is_granted_to_somebody_and_nothing_is_granted_to_everyone() -> None:
    for permission, roles in MATRIX.items():
        assert roles, f"{permission} is granted to nobody"
        assert roles != set(Role), f"{permission} is granted to every role"


@pytest.mark.parametrize("permission", sorted(ROUTES, key=str))
@pytest.mark.parametrize("role", list(Role))
def test_api_routes_enforce_the_matrix_for_every_role(client: TestClient, permission: Permission, role: Role) -> None:
    method, url, body = ROUTES[permission]
    response = client.request(method, url, json=body, auth=(ROLE_USERS[role], PASSWORD))
    if role in MATRIX[permission]:
        assert response.status_code != 403, f"{role} should be allowed to {permission}: {response.text}"
    else:
        assert response.status_code == 403, f"{role} must not {permission}: {response.status_code}"


def test_every_permission_is_either_routed_or_listed_as_service_enforced() -> None:
    assert set(ROUTES) | SERVICE_ONLY == set(Permission)
    assert {
        Permission.RECORD_CLINICAL_DECISION,
        Permission.ORDER_CONFIRMATORY_TEST,
        Permission.DOCUMENT_CARE_DECISION,
        Permission.RECORD_CONSULTATION_OUTCOME,
        Permission.RECORD_ACKNOWLEDGEMENT,
        Permission.REQUEST_CONSULTATION,
    } <= SERVICE_ONLY


def test_unauthenticated_calls_never_reach_a_permission_check(client: TestClient) -> None:
    for permission, (method, url, body) in ROUTES.items():
        response = client.request(method, url, json=body)
        assert response.status_code == 401, permission
