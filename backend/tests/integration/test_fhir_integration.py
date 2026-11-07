from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from jeevora.config import Settings
from jeevora.domain.enums import ReferralEventType
from jeevora.integrations.fhir import FhirMappingError, diagnostic_report_to_case, service_request_to_referral_event
from jeevora.integrations.ports import (
    SimulatedProviderDirectory,
    SimulatedReferralSystem,
    SimulatedResultFeed,
    SimulatedScheduling,
)
from jeevora.runtime import Runtime
from tests.support.api import Api

REPORT: dict[str, Any] = {
    "resourceType": "DiagnosticReport",
    "id": "rep-1",
    "status": "final",
    "subject": {"reference": "Patient/SYN-7001"},
    "code": {"coding": [{"system": "x", "code": "actionable-result-a"}]},
    "conclusion": "free text that must never be copied",
}


def test_diagnostic_report_maps_to_a_case_without_copying_free_text() -> None:
    cmd = diagnostic_report_to_case(REPORT, "LAB-FEED")
    assert cmd.synthetic_patient_id == "SYN-7001"
    assert cmd.result_category == "ACTIONABLE_RESULT_A"
    assert cmd.external_event_id == "DR-rep-1" and cmd.source_system == "LAB-FEED"
    assert "free text" not in cmd.model_dump_json()


@pytest.mark.parametrize(
    "change",
    [
        {"resourceType": "Observation"},
        {"status": "preliminary"},
        {"subject": {"reference": "Group/1"}},
        {"subject": {"reference": "Patient/REAL-PERSON"}},
        {"code": {"coding": []}},
        {"id": "bad id!"},
    ],
)
def test_diagnostic_report_that_does_not_fit_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(FhirMappingError):
        diagnostic_report_to_case({**REPORT, **change}, "LAB-FEED")


def test_service_request_status_maps_to_a_referral_event() -> None:
    meta = {"versionId": "3", "lastUpdated": "2026-11-01T10:00:00+00:00"}
    sr = {"resourceType": "ServiceRequest", "id": "sr-9", "status": "revoked", "meta": meta}
    cmd = service_request_to_referral_event(sr)
    assert cmd.type == ReferralEventType.REJECTED and cmd.external_event_id == "SR-sr-9-3"
    assert cmd.occurred_at == datetime.fromisoformat("2026-11-01T10:00:00+00:00")
    for status in ("draft", "entered-in-error", "unknown"):
        with pytest.raises(FhirMappingError):
            service_request_to_referral_event({**sr, "status": status})


@pytest.fixture
def enabled(rt: Runtime) -> Runtime:
    object.__setattr__(rt.settings, "integrations_enabled", True)
    return rt


def test_endpoints_are_off_by_default(client: TestClient) -> None:
    Api(client).post("/api/v1/integrations/fhir/diagnostic-reports", "integration1", REPORT, 404)


def test_ingest_is_idempotent_and_role_checked(enabled: Runtime, client: TestClient) -> None:
    api = Api(client)
    url = "/api/v1/integrations/fhir/diagnostic-reports"
    first = api.post(url, "integration1", REPORT, 201)
    again = api.post(url, "integration1", REPORT, 200)
    assert first["id"] == again["id"]
    api.post(url, "auditor1", REPORT, 403)
    api.post(url, None, REPORT, 401)
    api.post(url, "integration1", {**REPORT, "status": "preliminary"}, 422)


def test_service_request_endpoint_maps_then_looks_up_the_referral(enabled: Runtime, client: TestClient) -> None:
    api = Api(client)
    url = "/api/v1/integrations/fhir/referrals/00000000-0000-0000-0000-000000000001/service-request"
    api.post(url, "integration1", {"resourceType": "ServiceRequest", "id": "sr-1", "status": "draft"}, 422)
    api.post(url, "integration1", {"resourceType": "ServiceRequest", "id": "sr-1", "status": "active"}, 404)


def test_simulated_ports_are_deterministic_and_idempotent() -> None:
    feed = SimulatedResultFeed([REPORT])
    assert feed.fetch_new() == [REPORT] and feed.fetch_new() == []
    referrals = SimulatedReferralSystem()
    a = referrals.submit("r1", "PROV-001", "key-1")
    assert referrals.submit("r1", "PROV-001", "key-1") == a != referrals.submit("r2", "PROV-001", "key-2")
    start = datetime(2026, 11, 6, 15)
    slots = SimulatedScheduling().find_slots("PROV-001", start, 2)
    assert len(slots) == 2 and slots[0].start > start and slots[1].start - slots[0].start == timedelta(hours=1)
    directory = SimulatedProviderDirectory()
    assert directory.find("PROV-001") is not None and directory.find("NOPE") is None


def test_integrations_flag_defaults_to_off(settings: Settings) -> None:
    assert settings.integrations_enabled is False
