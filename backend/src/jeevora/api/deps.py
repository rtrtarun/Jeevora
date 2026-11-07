import secrets
import uuid
from collections.abc import Callable, Iterator
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBasic, HTTPBasicCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.services import Services
from jeevora.domain.actor import Actor
from jeevora.domain.enums import Role
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import Organization
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from jeevora.security.users import UserDirectory

_basic = HTTPBasic(auto_error=False, description="Placeholder demo credentials (local/test only)")
_bearer = HTTPBearer(auto_error=False, description="OIDC access token")

# Everything that touches the transaction is function-scoped so the commit happens before the response is sent.


def get_runtime(request: Request) -> Runtime:
    rt: Runtime = request.app.state.runtime
    return rt


def get_session(rt: Annotated[Runtime, Depends(get_runtime)]) -> Iterator[Session]:
    """One transaction per request: commit on success, roll back on any error."""
    with rt.session_factory() as session:
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise


SessionDep = Annotated[Session, Depends(get_session, scope="function")]


def get_services(session: SessionDep, rt: Annotated[Runtime, Depends(get_runtime)]) -> Services:
    return Services(session, rt)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _spend(rt: Runtime, budget: str, key: str) -> None:
    if rt.limiter is not None:
        decision = rt.limiter.check(budget, key)
        if not decision.allowed:
            raise ApiError.rate_limited(decision.retry_after_seconds)


def authenticate(
    request: Request,
    basic: Annotated[HTTPBasicCredentials | None, Depends(_basic)],
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    rt: Annotated[Runtime, Depends(get_runtime)],
    session: SessionDep,
) -> Actor:
    if rt.limiter is not None:
        braked = rt.limiter.peek("auth_fail", _client_key(request))
        if not braked.allowed:
            # A client that keeps failing is refused before its credentials are even checked, so it cannot guess.
            raise ApiError.rate_limited(braked.retry_after_seconds)
    try:
        actor = _identify(rt, session, basic, bearer)
    except ApiError as e:
        if e.status == 401:
            _spend(rt, "auth_fail", _client_key(request))  # becomes 429 once a client keeps failing to sign in
        raise
    _spend(rt, "integration" if Role.INTEGRATION in actor.roles else "user", f"{actor.org_id}:{actor.id}")
    scope_session(session, actor.org_id)
    request.state.actor = actor
    return actor


def _claimed_organisation(session: Session, rt: Runtime, claims: dict[str, Any]) -> uuid.UUID | None:
    """Maps the token's organisation claim to an organisation. Unset claim setting: everyone joins the default one."""
    assert rt.oidc is not None
    if not rt.oidc.maps_organisations:
        return None
    code = rt.oidc.organisation_code(claims)
    org = session.scalars(select(Organization).where(Organization.code == code, Organization.active.is_(True))).first()
    if code is None or org is None:
        raise ApiError(403, "UNKNOWN_ORGANISATION", "The token does not name a known organisation")
    return org.id


def _identify(
    rt: Runtime,
    session: Session,
    basic: HTTPBasicCredentials | None,
    bearer: HTTPAuthorizationCredentials | None,
) -> Actor:
    directory = UserDirectory(session)
    if rt.oidc is not None:
        if bearer is None:
            raise ApiError(401, "UNAUTHENTICATED", "Authentication required")
        claims = rt.oidc.verify(bearer.credentials)
        username, display, roles = rt.oidc.identity(claims)
        org_id = _claimed_organisation(session, rt, claims)
        directory.upsert(username, display, roles, rt.clock.now(), org_id or DEFAULT_ORG_ID)
        member = directory.find(username)
        if member is None:
            raise ApiError(403, "ACCOUNT_DISABLED", "This account has been deactivated")
        if org_id is not None and member.org_id != org_id:
            raise ApiError(403, "ORGANISATION_MISMATCH", "The token names a different organisation than the account")
        actor = Actor(username, roles, member.org_id)
    else:
        user = directory.find(basic.username) if basic else None
        supplied = basic.password.encode() if basic else b""
        # Always compare, so timing does not reveal whether the username exists.
        password_ok = secrets.compare_digest(supplied, rt.settings.demo_password.encode())
        if user is None or not password_ok:
            raise ApiError(401, "UNAUTHENTICATED", "Authentication required")
        actor = Actor(user.username, user.roles, user.org_id)
    return actor


# Endpoints that call the model gateway also draw on the stricter AI budget.
_AI_PERMISSIONS = frozenset({Permission.USE_AI, Permission.DRAFT_COMMUNICATION})


def _require(permission: Permission) -> Callable[..., Actor]:
    def dependency(
        actor: Annotated[Actor, Depends(authenticate, scope="function")],
        rt: Annotated[Runtime, Depends(get_runtime)],
    ) -> Actor:
        actor.authorize(permission)
        if permission in _AI_PERMISSIONS:
            _spend(rt, "ai", f"{actor.org_id}:{actor.id}")
        return actor

    return dependency


CurrentActor = Annotated[Actor, Depends(authenticate, scope="function")]
Svc = Annotated[Services, Depends(get_services, scope="function")]


def _dep(permission: Permission) -> Any:
    return Depends(_require(permission), scope="function")


# One alias per permission in domain/permissions.py; routes name the capability they need, never a list of roles.
Reader = Annotated[Actor, _dep(Permission.READ_CASES)]
UserLister = Annotated[Actor, _dep(Permission.LIST_USERS)]
CaseCreator = Annotated[Actor, _dep(Permission.CREATE_CASE)]
Assigner = Annotated[Actor, _dep(Permission.ASSIGN_CASE)]
TaskManager = Annotated[Actor, _dep(Permission.MANAGE_TASKS)]
CaseWorker = Annotated[Actor, _dep(Permission.WORK_CASE)]
AckRecorder = Annotated[Actor, _dep(Permission.RECORD_ACKNOWLEDGEMENT)]
AiUser = Annotated[Actor, _dep(Permission.USE_AI)]
Drafter = Annotated[Actor, _dep(Permission.DRAFT_COMMUNICATION)]
Approver = Annotated[Actor, _dep(Permission.APPROVE_COMMUNICATION)]
ReferralCreator = Annotated[Actor, _dep(Permission.CREATE_REFERRAL)]
ReferralReporter = Annotated[Actor, _dep(Permission.REPORT_REFERRAL_EVENT)]
AppointmentManager = Annotated[Actor, _dep(Permission.MANAGE_APPOINTMENTS)]
ClosureChecker = Annotated[Actor, _dep(Permission.CHECK_CLOSURE)]
Closer = Annotated[Actor, _dep(Permission.CLOSE_CASE)]
OverrideRequester = Annotated[Actor, _dep(Permission.REQUEST_OVERRIDE)]
OverrideDecider = Annotated[Actor, _dep(Permission.DECIDE_OVERRIDE)]
Reopener = Annotated[Actor, _dep(Permission.REOPEN_CASE)]
AuditReader = Annotated[Actor, _dep(Permission.READ_AUDIT)]
AuditVerifier = Annotated[Actor, _dep(Permission.VERIFY_AUDIT)]
UserManager = Annotated[Actor, _dep(Permission.MANAGE_USERS)]
TeamManager = Annotated[Actor, _dep(Permission.MANAGE_TEAMS)]
GapRunner = Annotated[Actor, _dep(Permission.RUN_GAP_DETECTION)]
ConsentManager = Annotated[Actor, _dep(Permission.MANAGE_CONSENT)]
IntegrationManager = Annotated[Actor, _dep(Permission.MANAGE_INTEGRATIONS)]
FeatureManager = Annotated[Actor, _dep(Permission.MANAGE_FEATURES)]
