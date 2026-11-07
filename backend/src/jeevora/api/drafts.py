import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Query

from jeevora.api.deps import AckRecorder, Approver, Drafter, Svc
from jeevora.application.commands import (
    DraftApproveCommand,
    DraftEditCommand,
    DraftRejectCommand,
    PatientResponseCommand,
)
from jeevora.application.outbox_dispatcher import dispatch_inline
from jeevora.application.pagination import DEFAULT_PAGE_SIZE
from jeevora.application.queries import communication_view
from jeevora.application.views import CommunicationView, PageResponse

router = APIRouter(prefix="/drafts")
communications_router = APIRouter(prefix="/communications")
_OUT: dict[str, Any] = {"response_model_exclude_none": True}


@communications_router.post("/{communication_id}/patient-response", response_model=CommunicationView, **_OUT)
def patient_response(
    communication_id: uuid.UUID, cmd: PatientResponseCommand, svc: Svc, actor: AckRecorder
) -> CommunicationView:
    return communication_view(svc.outreach.record_response(communication_id, cmd, actor))


@router.get("", response_model=PageResponse[CommunicationView], **_OUT)
def pending(
    svc: Svc,
    actor: Drafter,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> PageResponse[CommunicationView]:
    return svc.drafts.pending(page, size, actor)


@router.patch("/{draft_id}", response_model=CommunicationView, **_OUT)
def edit(draft_id: uuid.UUID, cmd: DraftEditCommand, svc: Svc, actor: Drafter) -> CommunicationView:
    return communication_view(svc.drafts.edit(draft_id, cmd.text, actor))


@router.post("/{draft_id}/reject", response_model=CommunicationView, **_OUT)
def reject(draft_id: uuid.UUID, cmd: DraftRejectCommand, svc: Svc, actor: Approver) -> CommunicationView:
    return communication_view(svc.drafts.reject(draft_id, cmd.reason, actor))


@router.post("/{draft_id}/approve", response_model=CommunicationView, **_OUT)
def approve(
    draft_id: uuid.UUID, svc: Svc, actor: Approver, cmd: DraftApproveCommand | None = Body(default=None)
) -> CommunicationView:
    m = svc.drafts.approve(draft_id, cmd.simulated_delivery if cmd else None, actor)
    dispatch_inline(svc)  # commits the approval and its outbox event, then sends so the reply shows the outcome
    svc.session.refresh(m)
    return communication_view(m)
