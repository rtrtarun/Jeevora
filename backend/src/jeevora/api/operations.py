import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query

from jeevora.api.deps import FeatureManager, IntegrationManager, Svc
from jeevora.application.commands import OutboxDecisionCommand, SetFeatureFlagCommand
from jeevora.application.outbox import outbox_view
from jeevora.application.outbox_dispatcher import dispatch_inline
from jeevora.application.pagination import DEFAULT_PAGE_SIZE
from jeevora.application.views import FeatureFlagView, OperationsStatus, OutboxEventView, PageResponse, ShadowReport
from jeevora.domain.enums import FeatureFlag

router = APIRouter(prefix="/operations", tags=["operations"])
_OUT: dict[str, Any] = {"response_model_exclude_none": True}


@router.get("/status", response_model=OperationsStatus, **_OUT)
def status(svc: Svc, actor: IntegrationManager) -> OperationsStatus:
    """Worker heartbeats, outbox counts and lag, and what needs attention."""
    return svc.operations.status(actor)


@router.get("/integration-failures", response_model=PageResponse[OutboxEventView], **_OUT)
def integration_failures(
    svc: Svc,
    actor: IntegrationManager,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> PageResponse[OutboxEventView]:
    return svc.outbox.failures(page, size, actor)


@router.post("/integration-failures/{event_id}/replay", response_model=OutboxEventView, **_OUT)
def replay(event_id: uuid.UUID, cmd: OutboxDecisionCommand, svc: Svc, actor: IntegrationManager) -> OutboxEventView:
    event = svc.outbox.replay(event_id, cmd.reason, actor)
    dispatch_inline(svc)
    svc.session.refresh(event)
    return outbox_view(event)


@router.post("/integration-failures/{event_id}/discard", response_model=OutboxEventView, **_OUT)
def discard(event_id: uuid.UUID, cmd: OutboxDecisionCommand, svc: Svc, actor: IntegrationManager) -> OutboxEventView:
    return outbox_view(svc.outbox.discard(event_id, cmd.reason, actor))


@router.get("/flags", response_model=list[FeatureFlagView], **_OUT)
def flags(svc: Svc, actor: FeatureManager) -> list[FeatureFlagView]:
    """Every feature flag with its effective value for the caller's organisation."""
    return svc.flags.listing(actor)


@router.post("/flags/{flag}", response_model=FeatureFlagView, **_OUT)
def set_flag(flag: FeatureFlag, cmd: SetFeatureFlagCommand, svc: Svc, actor: FeatureManager) -> FeatureFlagView:
    """Audited switch. `SHADOW_MODE` on means observe only (see the shadow report)."""
    return svc.flags.set(flag, cmd.enabled, cmd.reason, actor)


@router.get("/shadow-report", response_model=ShadowReport, **_OUT)
def shadow_report(
    svc: Svc,
    actor: FeatureManager,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1)] = DEFAULT_PAGE_SIZE,
) -> ShadowReport:
    """What shadow mode would have sent, assigned or escalated, without doing any of it."""
    return svc.shadow.report(page, size, actor, svc.flags.shadow)
