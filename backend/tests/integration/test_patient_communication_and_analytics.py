import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.application.commands import CreateCaseCommand
from jeevora.application.outbox_dispatcher import OutboxDispatcher
from jeevora.domain.actor import Actor
from jeevora.domain.enums import Role, TaskStatus
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import TaskItem
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from jeevora.workflows.gap_detection import R_OUTREACH, GapDetectionService
from tests.conftest import uow
from tests.support.api import Api

COORD, CLIN = "coordinator1", "clinician1"


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client)


def _sent(api: Api, patient: str, simulated: str | None = None) -> tuple[str, dict[str, Any]]:
    cid = api.new_case(patient, f"EVT-{patient}")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", COORD, None, 201)
    sent = api.post(
        f"/api/v1/drafts/{draft['id']}/approve", COORD, {"simulatedDelivery": simulated} if simulated else {}
    )
    return cid, sent  # type: ignore[no-any-return]


def _outreach_tasks(rt: Runtime, case_id: str | uuid.UUID) -> list[TaskItem]:
    case_id = uuid.UUID(str(case_id))
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        return list(
            s.scalars(
                select(TaskItem).where(
                    TaskItem.case_id == case_id, TaskItem.rule_id == R_OUTREACH, TaskItem.status == TaskStatus.OPEN
                )
            )
        )


def test_new_messages_start_unknown_with_no_outreach_needed(api: Api) -> None:
    _cid, sent = _sent(api, "SYN-P-100")
    assert sent["understandingStatus"] == "UNKNOWN"
    assert sent["supportRequested"] is False and sent["humanOutreachRequired"] is False


def test_partial_understanding_or_a_support_request_raises_one_outreach_task(api: Api, rt: Runtime) -> None:
    cid, sent = _sent(api, "SYN-P-200")
    url = f"/api/v1/communications/{sent['id']}/patient-response"
    flagged = api.post(url, COORD, {"understandingStatus": "PARTIAL", "supportRequested": False})
    assert flagged["humanOutreachRequired"] is True
    GapDetectionService(rt).run_once()
    GapDetectionService(rt).run_once()
    assert len(_outreach_tasks(rt, cid)) == 1  # idempotent across runs

    cleared = api.post(url, COORD, {"understandingStatus": "UNDERSTOOD"})
    assert cleared["humanOutreachRequired"] is False
    GapDetectionService(rt).run_once()
    assert _outreach_tasks(rt, cid) == []

    asked = api.post(url, COORD, {"understandingStatus": "UNDERSTOOD", "supportRequested": True})
    assert asked["humanOutreachRequired"] is True


def test_a_failed_delivery_needs_a_person(api: Api, rt: Runtime) -> None:
    cid, sent = _sent(api, "SYN-P-300", simulated="FAILED")
    assert sent["deliveryStatus"] == "FAILED" and sent["humanOutreachRequired"] is True
    GapDetectionService(rt).run_once()
    assert len(_outreach_tasks(rt, cid)) == 1


def test_an_unacknowledged_message_needs_a_person_after_the_deadline(rt: Runtime) -> None:
    rt.clock.set_offset(timedelta(days=-5))
    actor = Actor.of(COORD, Role.COORDINATOR)
    with uow(rt) as svc:
        cmd = CreateCaseCommand(
            synthetic_patient_id="SYN-P-400", result_category="ACTIONABLE_RESULT_A", source_system="P-LAB",
            external_event_id="P-400",
        )  # fmt: skip
        case_id = svc.cases.create(cmd, actor).record.id
    with uow(rt) as svc:
        draft = svc.drafts.create_draft(case_id, actor)
        svc.session.flush()
        svc.drafts.approve(draft.id, None, actor)
    OutboxDispatcher(rt).drain(DEFAULT_ORG_ID, case_id)
    rt.clock.reset()
    GapDetectionService(rt).run_once()
    assert len(_outreach_tasks(rt, str(case_id))) == 1


def test_a_response_needs_a_sent_message_and_the_right_role(api: Api) -> None:
    cid = api.new_case("SYN-P-500", "EVT-P-500")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", COORD, None, 201)
    url = f"/api/v1/communications/{draft['id']}/patient-response"
    body = {"understandingStatus": "UNDERSTOOD"}
    api.post(url, COORD, body, 422)  # draft, never sent
    api.post(url, "auditor1", body, 403)
    api.post(url, COORD, {"understandingStatus": "MAYBE"}, 400)
    api.post("/api/v1/communications/00000000-0000-0000-0000-000000000009/patient-response", COORD, body, 404)


def test_journey_analytics_reports_timings_coverage_and_patient_measures(api: Api, rt: Runtime) -> None:
    cid, sent = _sent(api, "SYN-P-600")
    api.act(cid, COORD, {"action": "RECORD_ACKNOWLEDGEMENT", "reference": "ack:call"})
    api.post(f"/api/v1/communications/{sent['id']}/patient-response", COORD, {"understandingStatus": "UNDERSTOOD"})
    _sent(api, "SYN-P-601", simulated="FAILED")

    j = api.get("/api/v1/analytics/journey", CLIN)
    assert j["synthetic"] is True
    clinical = j["timeFromResult"]["clinicalReview"]
    assert clinical["count"] == 1 and clinical["p50Hours"] <= clinical["p90Hours"]
    assert j["ownershipCoverage"] == 100.0
    assert "closureCompleteness" not in j  # nothing closed yet
    assert j["reachedStage"]["CLINICAL_REVIEW_PENDING"] == 1
    p = j["patient"]
    assert p["messagesSent"] == 2 and p["acknowledged"] == 1 and p["acknowledgementRate"] == 50.0
    assert p["understanding"]["UNDERSTOOD"] == 1 and p["humanOutreachOpen"] == 1
    assert p["byChannel"]["SMS_SIMULATED"] == {"sent": 2, "delivered": 1, "acknowledged": 1}
    api.get("/api/v1/analytics/journey", None, 401)
