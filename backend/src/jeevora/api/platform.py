import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query

from jeevora.api.deps import (
    AuditVerifier,
    ConsentManager,
    CurrentActor,
    GapRunner,
    Reader,
    Svc,
    TeamManager,
    UserLister,
    UserManager,
)
from jeevora.application.commands import CreateTeamCommand, RecordConsentCommand, TeamMemberCommand
from jeevora.application.consent import consent_view
from jeevora.application.pagination import DEFAULT_PAGE_SIZE, paginate_list
from jeevora.application.views import (
    AnalyticsSummary,
    AuditVerificationView,
    ConsentView,
    DemoUserView,
    GapRunSummary,
    JourneyAnalytics,
    MeResponse,
    PageResponse,
    TeamView,
    UserStatusView,
    WorkflowDetail,
    WorkflowSummary,
)
from jeevora.domain.enums import Role
from jeevora.security.users import DirectoryUser
from jeevora.workflows.gap_detection import GapDetectionService

router = APIRouter()
_OUT: dict[str, Any] = {"response_model_exclude_none": True}


def _user_view(u: DirectoryUser) -> DemoUserView:
    return DemoUserView(username=u.username, display_name=u.display_name, roles=sorted(r.value for r in u.roles))


@router.get("/me", response_model=MeResponse, **_OUT)
def me(actor: CurrentActor) -> MeResponse:
    return MeResponse(username=actor.id, roles=sorted(r.value for r in actor.roles))


@router.get("/users", response_model=PageResponse[DemoUserView], **_OUT)
def users(
    svc: Svc,
    actor: UserLister,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> PageResponse[DemoUserView]:
    assignable = [u for u in svc.directory.all() if u.roles & {Role.COORDINATOR, Role.CLINICIAN}]
    return paginate_list(
        assignable,
        page,
        size,
        lambda u: DemoUserView(
            username=u.username, display_name=u.display_name, roles=sorted(r.value for r in u.roles)
        ),
    )


@router.get("/analytics/summary", response_model=AnalyticsSummary, **_OUT)
def analytics(svc: Svc, actor: Reader) -> AnalyticsSummary:
    return svc.analytics.summary()


@router.get("/analytics/journey", response_model=JourneyAnalytics, **_OUT)
def journey_analytics(svc: Svc, actor: Reader) -> JourneyAnalytics:
    return svc.analytics.journey()


@router.post("/consents", response_model=ConsentView, status_code=201, **_OUT)
def record_consent(cmd: RecordConsentCommand, svc: Svc, actor: ConsentManager) -> ConsentView:
    return consent_view(svc.consent.record(cmd, actor))


@router.get("/consents", response_model=PageResponse[ConsentView], **_OUT)
def consents(
    svc: Svc,
    actor: Reader,
    patient: Annotated[str | None, Query(pattern=r"^SYN-[A-Z0-9-]{3,40}$")] = None,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> PageResponse[ConsentView]:
    return svc.consent.listing(patient, page, size)


@router.get("/teams", response_model=PageResponse[TeamView], **_OUT)
def teams(
    svc: Svc,
    actor: Reader,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> PageResponse[TeamView]:
    return svc.ownership.teams(page, size)


@router.post("/teams", response_model=TeamView, status_code=201, **_OUT)
def create_team(cmd: CreateTeamCommand, svc: Svc, actor: TeamManager) -> TeamView:
    team = svc.ownership.create_team(cmd.code, cmd.name, cmd.handles_role, actor)
    svc.session.flush()
    return svc.ownership.team_view(team)


@router.post("/teams/{team_code}/members", response_model=TeamView, **_OUT)
def set_team_member(team_code: str, cmd: TeamMemberCommand, svc: Svc, actor: TeamManager) -> TeamView:
    team = svc.ownership.add_member(team_code, cmd.username, cmd.lead, actor)
    svc.session.flush()
    return svc.ownership.team_view(team)


@router.get("/workflows", response_model=list[WorkflowSummary], **_OUT)
def workflows(svc: Svc, actor: Reader) -> list[WorkflowSummary]:
    return svc.workflows.list()


@router.get("/workflows/{definition_id}", response_model=WorkflowDetail, **_OUT)
def workflow_detail(definition_id: uuid.UUID, svc: Svc, actor: Reader) -> WorkflowDetail:
    return svc.workflows.detail(definition_id)


@router.post("/admin/gap-detection/run", response_model=GapRunSummary, **_OUT)
def run_gap_detection(svc: Svc, actor: GapRunner) -> GapRunSummary:
    """Runs the exception rules now instead of waiting for the scheduler."""
    s = GapDetectionService(svc.rt).run_once()
    return GapRunSummary(
        evaluated=s.evaluated,
        state_changes=s.state_changes,
        raised=s.raised,
        resolved=s.resolved,
        conflicts=s.conflicts,
    )


def _verification_view(v: Any) -> AuditVerificationView:
    return AuditVerificationView(
        checked_at=v.checked_at, ok=v.ok, rows_checked=v.rows_checked, legacy_rows=v.legacy_rows,
        last_seq=v.last_seq, head_hash=v.head_hash, first_break_seq=v.first_break_seq, problem=v.problem,
    )  # fmt: skip


@router.post("/audit/verify", response_model=AuditVerificationView, **_OUT)
def verify_audit_chain(svc: Svc, actor: AuditVerifier) -> AuditVerificationView:
    """Recomputes the organisation's audit hash chain now and stores the result."""
    result = svc.audit.verify_chain()
    return AuditVerificationView(
        checked_at=svc.rt.clock.now(), ok=result.ok, rows_checked=result.rows_checked, legacy_rows=result.legacy_rows,
        last_seq=result.last_seq, head_hash=result.head_hash, first_break_seq=result.first_break_seq,
        problem=result.problem,
    )  # fmt: skip


@router.get("/audit/verifications", response_model=PageResponse[AuditVerificationView], **_OUT)
def audit_verifications(
    svc: Svc,
    actor: AuditVerifier,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> PageResponse[AuditVerificationView]:
    """Recent verification runs of the organisation's audit chain, newest first (the worker runs one hourly)."""
    return svc.audit.page_verifications(page, size, _verification_view)


def _set_user_active(username: str, active: bool, svc: Any, actor: Any) -> UserStatusView:
    from sqlalchemy import func, select

    from jeevora.domain.enums import CASE_OPEN
    from jeevora.domain.errors import ApiError
    from jeevora.infrastructure.models import CaseRecord

    if not active and username == actor.id:
        raise ApiError.conflict("CANNOT_DEACTIVATE_SELF", "Ask another administrator to deactivate your own account")
    previous = svc.directory.set_active(username, active, actor.org_id)
    if previous is None:
        raise ApiError.not_found("User")
    if previous != active:
        action = "USER_ACTIVATED" if active else "USER_DEACTIVATED"
        svc.audit.record(
            None, actor, action, {"username": username, "active": previous}, {"username": username, "active": active}
        )
    open_cases = svc.session.scalar(
        select(func.count())
        .select_from(CaseRecord)
        .where(CaseRecord.owner_id == username, CaseRecord.closure_status == CASE_OPEN)
    )
    return UserStatusView(username=username, active=active, open_cases_owned=int(open_cases or 0))


@router.post("/users/{username}/deactivate", response_model=UserStatusView, **_OUT)
def deactivate_user(
    username: Annotated[str, Path(pattern=r"^[A-Za-z0-9._@|-]{2,100}$")], svc: Svc, actor: UserManager
) -> UserStatusView:
    """Leaver step: the account stops working at once (even with a still-valid token). Reassign their open cases."""
    return _set_user_active(username, False, svc, actor)


@router.post("/users/{username}/activate", response_model=UserStatusView, **_OUT)
def activate_user(
    username: Annotated[str, Path(pattern=r"^[A-Za-z0-9._@|-]{2,100}$")], svc: Svc, actor: UserManager
) -> UserStatusView:
    return _set_user_active(username, True, svc, actor)
