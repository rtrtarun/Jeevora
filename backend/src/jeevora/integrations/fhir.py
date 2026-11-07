"""Maps FHIR R4 resources to Jeevora commands (plan item P3.6).

Only identifiers, codes and times are read. Narrative, conclusions and free-text fields are never copied, so a
source system cannot put clinical text into a case through this path.
"""

import re
from datetime import datetime
from typing import Any

from jeevora.application.commands import CreateCaseCommand, ReferralEventCommand
from jeevora.domain.enums import ReferralEventType

_FINAL_REPORT = {"final", "amended", "corrected"}
_REQUEST_EVENTS = {
    "active": ReferralEventType.ACCEPTED,
    "on-hold": ReferralEventType.INFO_REQUESTED,
    "revoked": ReferralEventType.REJECTED,
    "completed": ReferralEventType.OUTCOME_RECEIVED,
}


class FhirMappingError(ValueError):
    """The resource cannot be mapped; the message names the field, never its value."""


def _require(resource: dict[str, Any], rtype: str) -> None:
    if resource.get("resourceType") != rtype:
        raise FhirMappingError(f"resourceType must be {rtype}")


def _id(resource: dict[str, Any]) -> str:
    rid = resource.get("id")
    if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9.-]{1,64}", rid):
        raise FhirMappingError("id is missing or not a valid FHIR id")
    return rid


def _code(value: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", value.upper()).strip("_")


def diagnostic_report_to_case(resource: dict[str, Any], source_system: str) -> CreateCaseCommand:
    _require(resource, "DiagnosticReport")
    if resource.get("status") not in _FINAL_REPORT:
        raise FhirMappingError("status must be final, amended or corrected")
    reference = (resource.get("subject") or {}).get("reference")
    if not isinstance(reference, str) or not reference.startswith("Patient/"):
        raise FhirMappingError("subject.reference must be Patient/<synthetic id>")
    codings = (resource.get("code") or {}).get("coding") or []
    raw = codings[0].get("code") if codings and isinstance(codings[0], dict) else None
    if not isinstance(raw, str) or len(_code(raw)) < 3:
        raise FhirMappingError("code.coding[0].code is missing")
    try:
        return CreateCaseCommand(
            synthetic_patient_id=reference.removeprefix("Patient/"),
            result_category=_code(raw)[:60],
            source_system=source_system,
            external_event_id=f"DR-{_id(resource)}"[:100],
        )
    except ValueError as e:
        if isinstance(e, FhirMappingError):
            raise
        raise FhirMappingError("subject or code does not satisfy the Jeevora contract") from None


def service_request_to_referral_event(resource: dict[str, Any]) -> ReferralEventCommand:
    _require(resource, "ServiceRequest")
    status = resource.get("status")
    event = _REQUEST_EVENTS.get(status) if isinstance(status, str) else None
    if event is None:
        raise FhirMappingError("status must be active, on-hold, revoked or completed")
    meta = resource.get("meta") or {}
    occurred: datetime | None = None
    if isinstance(meta.get("lastUpdated"), str):
        try:
            occurred = datetime.fromisoformat(meta["lastUpdated"])
        except ValueError:
            raise FhirMappingError("meta.lastUpdated is not a valid time") from None
    version = str(meta.get("versionId") or status)
    return ReferralEventCommand(
        external_event_id=f"SR-{_id(resource)}-{re.sub(r'[^A-Za-z0-9.-]', '', version)}"[:100],
        type=event,
        occurred_at=occurred,
    )
