import re
import uuid
from typing import Any

from fastapi import APIRouter, Response

from jeevora.api.deps import CaseCreator, ReferralReporter, Svc
from jeevora.api.versioning import API_PREFIX
from jeevora.application.views import CaseView, ReferralEventResult
from jeevora.domain.errors import ApiError
from jeevora.integrations.fhir import FhirMappingError, diagnostic_report_to_case, service_request_to_referral_event

router = APIRouter(prefix="/integrations/fhir")
_OUT: dict[str, Any] = {"response_model_exclude_none": True}


def _enabled(svc: Svc) -> None:
    if not svc.rt.settings.integrations_enabled:
        raise ApiError.not_found("Integration endpoint")


@router.post("/diagnostic-reports", response_model=CaseView, status_code=201, **_OUT)
def ingest_diagnostic_report(resource: dict[str, Any], response: Response, svc: Svc, actor: CaseCreator) -> CaseView:
    """A repeated report id returns the existing case (200) instead of creating another."""
    _enabled(svc)
    source = re.sub(r"[^A-Za-z0-9_.-]", "_", actor.id)[:60]
    try:
        cmd = diagnostic_report_to_case(resource, source_system=source if len(source) >= 2 else "FHIR")
    except FhirMappingError as e:
        raise ApiError(422, "FHIR_MAPPING_FAILED", str(e)) from None
    result = svc.cases.create(cmd, actor)
    view = svc.queries.view(result.record)
    if result.created:
        response.headers["Location"] = f"{API_PREFIX}/cases/{view.id}"
    else:
        response.status_code = 200
    return view


@router.post("/referrals/{referral_id}/service-request", response_model=ReferralEventResult, **_OUT)
def ingest_service_request(
    referral_id: uuid.UUID, resource: dict[str, Any], svc: Svc, actor: ReferralReporter
) -> ReferralEventResult:
    _enabled(svc)
    try:
        cmd = service_request_to_referral_event(resource)
    except FhirMappingError as e:
        raise ApiError(422, "FHIR_MAPPING_FAILED", str(e)) from None
    r = svc.referrals.apply_event(referral_id, cmd, actor)
    return ReferralEventResult(
        applied=r.applied, duplicate=r.duplicate, state_changed=r.state_changed, message=r.message,
        case_view=svc.queries.view(r.record),
    )  # fmt: skip
