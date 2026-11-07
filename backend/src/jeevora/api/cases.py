import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response

from jeevora.agents.types import SummaryResult
from jeevora.api.deps import (
    AiUser,
    AppointmentManager,
    Assigner,
    AuditReader,
    CaseCreator,
    CaseWorker,
    Closer,
    ClosureChecker,
    Drafter,
    OverrideDecider,
    OverrideRequester,
    Reader,
    ReferralCreator,
    ReferralReporter,
    Reopener,
    Svc,
    TaskManager,
)
from jeevora.api.versioning import API_PREFIX
from jeevora.application.commands import (
    ActionCommand,
    AssignCommand,
    BookAppointmentCommand,
    CloseCommand,
    CreateCaseCommand,
    CreateReferralCommand,
    CreateTaskCommand,
    OverrideDecisionCommand,
    OverrideRequestCommand,
    ReferralEventCommand,
    ReopenCommand,
    UpdateAppointmentCommand,
    UpdateTaskCommand,
)
from jeevora.application.pagination import DEFAULT_PAGE_SIZE
from jeevora.application.queries import (
    CaseFilters,
    appointment_view,
    audit_view,
    communication_view,
    override_view,
    referral_view,
    task_view,
)
from jeevora.application.views import (
    AppointmentView,
    AuditView,
    CaseDetail,
    CaseView,
    CloseResult,
    ClosureCheck,
    CommunicationView,
    EventView,
    OverrideRequestView,
    OwnershipView,
    PageResponse,
    ReferralEventResult,
    ReferralView,
    TaskView,
)
from jeevora.domain.enums import CaseStatus

router = APIRouter()
_OUT: dict[str, Any] = {"response_model_exclude_none": True}


@router.post("/cases", response_model=CaseView, status_code=201, **_OUT)
def create_case(cmd: CreateCaseCommand, response: Response, svc: Svc, actor: CaseCreator) -> CaseView:
    result = svc.cases.create(cmd, actor)
    view = svc.queries.view(result.record)
    if result.created:
        response.headers["Location"] = f"{API_PREFIX}/cases/{view.id}"
    else:
        response.status_code = 200
    return view


@router.get("/cases", response_model=PageResponse[CaseView], **_OUT)
def list_cases(
    svc: Svc,
    actor: Reader,
    queue: str = "ALL",
    status: CaseStatus | None = None,
    owner: str | None = None,
    team: Annotated[str | None, Query(max_length=40)] = None,
    received_from: Annotated[datetime | None, Query(alias="receivedFrom")] = None,
    received_to: Annotated[datetime | None, Query(alias="receivedTo")] = None,
    q: Annotated[str | None, Query(max_length=60)] = None,
    sort: Annotated[str, Query(max_length=10)] = "due",
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = 25,
) -> PageResponse[CaseView]:
    filters = CaseFilters(team=team, received_from=received_from, received_to=received_to, text=q, sort=sort)
    return svc.queries.search(queue, status, owner, page, size, actor, filters)


@router.get("/cases/{case_id}", response_model=CaseDetail, **_OUT)
def get_case(case_id: uuid.UUID, svc: Svc, actor: Reader) -> CaseDetail:
    return svc.queries.detail(case_id, actor)


@router.get("/cases/{case_id}/timeline", response_model=PageResponse[EventView], **_OUT)
def timeline(
    case_id: uuid.UUID,
    svc: Svc,
    actor: Reader,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> PageResponse[EventView]:
    return svc.queries.timeline(case_id, page, size, actor)


@router.get("/cases/{case_id}/audit", response_model=PageResponse[AuditView], **_OUT)
def audit_trail(
    case_id: uuid.UUID,
    svc: Svc,
    actor: AuditReader,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> PageResponse[AuditView]:
    return svc.audit.page_for_case(case_id, page, size, audit_view)


@router.get("/cases/{case_id}/ownership-history", response_model=PageResponse[OwnershipView], **_OUT)
def ownership_history(
    case_id: uuid.UUID,
    svc: Svc,
    actor: Reader,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> PageResponse[OwnershipView]:
    return svc.ownership.history(case_id, page, size, actor)


@router.post("/cases/{case_id}/assign", response_model=CaseView, **_OUT)
def assign(case_id: uuid.UUID, cmd: AssignCommand, svc: Svc, actor: Assigner) -> CaseView:
    return svc.queries.view(svc.cases.assign(case_id, cmd, actor))


@router.post("/cases/{case_id}/actions", response_model=CaseView, **_OUT)
def act(case_id: uuid.UUID, cmd: ActionCommand, svc: Svc, actor: CaseWorker) -> CaseView:
    return svc.queries.view(svc.actions.perform(case_id, cmd, actor))


@router.post("/cases/{case_id}/tasks", response_model=TaskView, status_code=201, **_OUT)
def create_task(case_id: uuid.UUID, cmd: CreateTaskCommand, svc: Svc, actor: TaskManager) -> TaskView:
    return task_view(svc.cases.create_task(case_id, cmd, actor))


@router.patch("/tasks/{task_id}", response_model=TaskView, **_OUT)
def update_task(task_id: uuid.UUID, cmd: UpdateTaskCommand, svc: Svc, actor: TaskManager) -> TaskView:
    return task_view(svc.cases.update_task(task_id, cmd, actor))


@router.post("/cases/{case_id}/ai-summary", response_model=SummaryResult, **_OUT)
def ai_summary(case_id: uuid.UUID, svc: Svc, actor: AiUser) -> SummaryResult:
    return svc.ai.summarize(case_id, actor)


@router.post("/cases/{case_id}/draft-communication", response_model=CommunicationView, status_code=201, **_OUT)
def draft_communication(case_id: uuid.UUID, svc: Svc, actor: Drafter) -> CommunicationView:
    return communication_view(svc.drafts.create_draft(case_id, actor))


@router.post("/cases/{case_id}/referrals", response_model=ReferralView, status_code=201, **_OUT)
def create_referral(case_id: uuid.UUID, cmd: CreateReferralCommand, svc: Svc, actor: ReferralCreator) -> ReferralView:
    return referral_view(svc.referrals.create(case_id, cmd, actor))


@router.post("/referrals/{referral_id}/events", response_model=ReferralEventResult, **_OUT)
def referral_event(
    referral_id: uuid.UUID, cmd: ReferralEventCommand, svc: Svc, actor: ReferralReporter
) -> ReferralEventResult:
    r = svc.referrals.apply_event(referral_id, cmd, actor)
    return ReferralEventResult(
        applied=r.applied, duplicate=r.duplicate, state_changed=r.state_changed, message=r.message,
        case_view=svc.queries.view(r.record),
    )  # fmt: skip


@router.post("/referrals/{referral_id}/appointments", response_model=AppointmentView, status_code=201, **_OUT)
def book_appointment(
    referral_id: uuid.UUID, cmd: BookAppointmentCommand, svc: Svc, actor: AppointmentManager
) -> AppointmentView:
    return appointment_view(svc.appointments.book_for_referral(referral_id, cmd, actor))


@router.patch("/appointments/{appointment_id}", response_model=AppointmentView, **_OUT)
def update_appointment(
    appointment_id: uuid.UUID, cmd: UpdateAppointmentCommand, svc: Svc, actor: AppointmentManager
) -> AppointmentView:
    return appointment_view(svc.appointments.update(appointment_id, cmd, actor))


@router.get("/cases/{case_id}/appointments", response_model=list[AppointmentView], **_OUT)
def case_appointments(case_id: uuid.UUID, svc: Svc, actor: Reader) -> list[AppointmentView]:
    svc.cases.get(case_id)
    return [appointment_view(a) for a in svc.appointments.for_case(case_id)]


@router.post("/cases/{case_id}/closure-check", response_model=ClosureCheck, **_OUT)
def closure_check(case_id: uuid.UUID, svc: Svc, actor: ClosureChecker) -> ClosureCheck:
    return svc.closure.check(case_id, actor)


@router.post("/cases/{case_id}/closure-override-requests", response_model=OverrideRequestView, status_code=201, **_OUT)
def request_override(
    case_id: uuid.UUID, cmd: OverrideRequestCommand, svc: Svc, actor: OverrideRequester
) -> OverrideRequestView:
    return override_view(svc.closure.request_override(case_id, cmd, actor))


@router.post("/closure-override-requests/{request_id}/decision", response_model=OverrideRequestView, **_OUT)
def decide_override(
    request_id: uuid.UUID, cmd: OverrideDecisionCommand, svc: Svc, actor: OverrideDecider
) -> OverrideRequestView:
    return override_view(svc.closure.decide_override(request_id, cmd, actor))


@router.post("/cases/{case_id}/reopen", response_model=CaseView, **_OUT)
def reopen_case(case_id: uuid.UUID, cmd: ReopenCommand, svc: Svc, actor: Reopener) -> CaseView:
    return svc.queries.view(svc.closure.reopen(case_id, cmd, actor))


@router.post("/cases/{case_id}/close", response_model=CloseResult, **_OUT)
def close_case(case_id: uuid.UUID, cmd: CloseCommand, response: Response, svc: Svc, actor: Closer) -> CloseResult:
    closed, check, record = svc.closure.close(case_id, cmd, actor)
    if not closed:
        response.status_code = 422  # a blocked closure is a business outcome that carries the missing evidence
    return CloseResult(closed=closed, check=check, case_view=svc.queries.view(record))
