import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from jeevora.domain.enums import CaseStatus
from jeevora.domain.tenancy import DEFAULT_ORG_ID, PATHWAY_A_V1_ID
from jeevora.infrastructure.models import CaseRecord
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from tests.support.api import Api

COORD, CLIN, INTEG = "coordinator1", "clinician1", "integration1"


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client)


def _to_clinical_review(api: Api, patient: str) -> str:
    cid = api.new_case(patient, f"EVT-{patient}")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", COORD, None, 201)
    api.post(f"/api/v1/drafts/{draft['id']}/approve", COORD, {})
    api.act(cid, COORD, {"action": "RECORD_ACKNOWLEDGEMENT", "reference": "ack:call"})
    assert api.status(cid) == "CLINICAL_REVIEW_PENDING"
    return cid


def _to_accepted_referral(api: Api, patient: str) -> tuple[str, str]:
    cid = _to_clinical_review(api, patient)
    api.act(cid, CLIN, {"action": "RECORD_CLINICAL_DECISION", "decision": "REFERRAL", "note": "Synthetic: refer"})
    body = {"expectedVersion": api.version(cid), "receivingProviderId": "PROVIDER-NORTH"}
    ref = api.post(f"/api/v1/cases/{cid}/referrals", COORD, body, 201)["id"]
    api.post(f"/api/v1/referrals/{ref}/events", INTEG, {"externalEventId": f"{patient}-ACC", "type": "ACCEPTED"})
    assert api.status(cid) == "APPOINTMENT_PENDING"
    return cid, str(ref)


def _book(api: Api, ref: str, days: int = 5) -> dict[str, object]:
    when = (datetime.now(UTC) + timedelta(days=days)).isoformat()
    booked: dict[str, object] = api.post(f"/api/v1/referrals/{ref}/appointments", COORD, {"scheduledAt": when}, 201)
    return booked


def _event(api: Api, ref: str, kind: str, key: str) -> dict[str, object]:
    result: dict[str, object] = api.post(
        f"/api/v1/referrals/{ref}/events", INTEG, {"externalEventId": key, "type": kind}
    )
    return result


def test_confirmatory_test_loops_back_to_clinical_review_with_evidence(api: Api) -> None:
    cid = _to_clinical_review(api, "SYN-J-1")
    api.act(cid, COORD, {"action": "ORDER_CONFIRMATORY_TEST", "note": "repeat"}, 403)
    api.act(cid, CLIN, {"action": "ORDER_CONFIRMATORY_TEST", "note": "Synthetic repeat sample"})
    assert api.status(cid) == "CONFIRMATORY_TEST_PENDING"
    api.act(cid, CLIN, {"action": "RECORD_CONFIRMATORY_RESULT"}, 400)  # a reference is required
    api.act(cid, CLIN, {"action": "RECORD_CONFIRMATORY_RESULT", "reference": "lab:synthetic-confirm-1"})
    assert api.status(cid) == "CLINICAL_REVIEW_PENDING"
    evidence = api.get(f"/api/v1/cases/{cid}", COORD)["evidence"]
    assert "CONFIRMATORY_RESULT" in {e["type"] for e in evidence}


@pytest.mark.parametrize("kind", ["PATIENT_TO_CLINICIAN", "CLINICIAN_TO_CLINICIAN"])
def test_consultation_is_requested_completed_and_returns_to_review(api: Api, kind: str) -> None:
    cid = _to_clinical_review(api, f"SYN-J-2-{kind[:3]}")
    api.act(cid, CLIN, {"action": "REQUEST_CONSULTATION", "note": "Discuss"}, 400)  # kind required
    api.act(cid, CLIN, {"action": "REQUEST_CONSULTATION", "consultationKind": kind, "note": "Synthetic discussion"})
    assert api.status(cid) == "CONSULTATION_PENDING"
    api.act(cid, COORD, {"action": "RECORD_CONSULTATION_OUTCOME", "reference": "note:x"}, 403)
    api.act(cid, CLIN, {"action": "RECORD_CONSULTATION_OUTCOME", "reference": "note:synthetic-consult"})
    assert api.status(cid) == "CLINICAL_REVIEW_PENDING"
    types = [e["eventType"] for e in api.get(f"/api/v1/cases/{cid}/timeline?size=200", CLIN)["items"]]
    assert "CONSULTATION_REQUESTED" in types
    available = api.case(cid)["availableActions"]
    assert {"RECORD_CLINICAL_DECISION", "ORDER_CONFIRMATORY_TEST", "REQUEST_CONSULTATION"} <= set(available)


def test_referral_is_prepared_then_sent_and_information_request_returns_to_the_sender(api: Api) -> None:
    cid = _to_clinical_review(api, "SYN-J-3")
    api.act(cid, CLIN, {"action": "RECORD_CLINICAL_DECISION", "decision": "REFERRAL", "note": "Synthetic: refer"})
    body = {"expectedVersion": api.version(cid), "receivingProviderId": "PROVIDER-NORTH"}
    ref = api.post(f"/api/v1/cases/{cid}/referrals", COORD, body, 201)
    assert ref["preparedAt"] is not None and ref.get("receivedAt") is None
    states = [
        e["details"].get("to")
        for e in api.get(f"/api/v1/cases/{cid}/timeline?size=200", COORD)["items"]
        if e["eventType"] == "STATE_CHANGED"
    ]
    assert states.index("REFERRAL_PREPARED") < states.index("REFERRAL_SENT")

    assert _event(api, ref["id"], "RECEIVED", "J3-RCV")["applied"] is True
    assert _event(api, ref["id"], "RECEIVED", "J3-RCV2")["applied"] is False  # already received

    assert _event(api, ref["id"], "INFO_REQUESTED", "J3-INFO")["applied"] is True
    assert api.status(cid) == "REFERRAL_INFO_REQUESTED"
    detail = api.get(f"/api/v1/cases/{cid}", COORD)["caseView"]
    assert detail["ownerId"] is not None and "RESPOND_INFO_REQUEST" in detail["availableActions"]
    api.act(cid, COORD, {"action": "RESPOND_INFO_REQUEST"}, 400)  # a reference is required
    api.act(cid, COORD, {"action": "RESPOND_INFO_REQUEST", "reference": "doc:extra-history"})
    assert api.status(cid) == "REFERRAL_SENT"


def test_rejected_referral_needs_an_alternative_provider_and_keeps_the_history(api: Api) -> None:
    cid = _to_clinical_review(api, "SYN-J-4")
    api.act(cid, CLIN, {"action": "RECORD_CLINICAL_DECISION", "decision": "REFERRAL", "note": "Synthetic: refer"})
    first = api.post(
        f"/api/v1/cases/{cid}/referrals", COORD,
        {"expectedVersion": api.version(cid), "receivingProviderId": "PROVIDER-NORTH"}, 201,
    )  # fmt: skip
    _event(api, first["id"], "REJECTED", "J4-REJ")
    case = api.case(cid)
    assert case["status"] == "ALTERNATIVE_PROVIDER_REQUIRED"
    assert case["ownerId"] is not None  # a rejected handoff keeps a named owner
    assert case["flagReasons"] and "alternative provider" in " ".join(case["flagReasons"]).lower()
    queue = api.get("/api/v1/cases?queue=EXCEPTION&size=100", COORD)["items"]
    assert cid in {c["id"] for c in queue}

    second = api.post(
        f"/api/v1/cases/{cid}/referrals", COORD,
        {"expectedVersion": api.version(cid), "receivingProviderId": "PROVIDER-EAST"}, 201,
    )  # fmt: skip
    assert second["supersedesReferralId"] == first["id"]
    assert api.status(cid) == "REFERRAL_SENT"
    referrals = api.get(f"/api/v1/cases/{cid}", COORD)["referrals"]
    assert {r["receivingProviderId"] for r in referrals} == {"PROVIDER-NORTH", "PROVIDER-EAST"}


def test_missed_appointment_is_rebooked_attended_and_still_needs_a_care_decision(api: Api) -> None:
    cid, ref = _to_accepted_referral(api, "SYN-J-5")
    first = _book(api, ref)
    assert first["attempt"] == 1
    assert api.status(cid) == "APPOINTMENT_PENDING"

    api.call("PATCH", f"/api/v1/appointments/{first['id']}", COORD, {"status": "MISSED"})
    assert api.status(cid) == "APPOINTMENT_MISSED"
    tasks = api.get(f"/api/v1/cases/{cid}", COORD)["tasks"]
    follow_up = [t for t in tasks if t["taskType"] == "FOLLOW_UP" and t["status"] == "OPEN"]
    assert follow_up and follow_up[0]["assignedOwnerId"] is not None
    assert "APPOINTMENT_MISSED" in {c["status"] for c in api.get("/api/v1/cases?queue=EXCEPTION", COORD)["items"]}

    second = _book(api, ref, days=9)
    assert second["attempt"] == 2 and api.status(cid) == "APPOINTMENT_PENDING"
    assert all(
        t["status"] == "DONE" for t in api.get(f"/api/v1/cases/{cid}", COORD)["tasks"] if t["taskType"] == "FOLLOW_UP"
    )
    api.post(f"/api/v1/referrals/{ref}/appointments", COORD, {"scheduledAt": "2030-01-01T10:00:00Z"}, 409)

    api.call("PATCH", f"/api/v1/appointments/{second['id']}", COORD, {"status": "ATTENDED"})
    assert api.status(cid) == "CARE_DECISION_PENDING"
    appointments = api.get(f"/api/v1/cases/{cid}/appointments", COORD)
    assert [(a["attempt"], a["status"]) for a in appointments] == [(1, "MISSED"), (2, "ATTENDED")]

    check = api.post(f"/api/v1/cases/{cid}/closure-check", COORD)
    assert check["eligible"] is False  # attendance alone is not closure evidence
    assert {"OUTCOME_RECEIVED", "CARE_DECISION_DOCUMENTED"} <= set(check["missingEvidence"])


def test_attempts_are_capped_and_then_escalated_to_a_person(api: Api, rt: Runtime) -> None:
    cap = rt.settings.appointment_max_attempts
    cid, ref = _to_accepted_referral(api, "SYN-J-6")
    for attempt in range(1, cap + 1):
        appointment = _book(api, ref, days=attempt)
        api.call("PATCH", f"/api/v1/appointments/{appointment['id']}", COORD, {"status": "MISSED"})
        if attempt < cap:
            assert api.status(cid) == "APPOINTMENT_MISSED"
    case = api.case(cid)
    assert case["status"] == "OPEN_ACTION_REQUIRED"
    assert "attempts exhausted" in case["exceptionReason"].lower()


def test_integration_events_drive_the_same_appointment_records(api: Api) -> None:
    cid, ref = _to_accepted_referral(api, "SYN-J-7")
    assert _event(api, ref, "APPOINTMENT_BOOKED", "J7-BOOK")["applied"] is True
    assert _event(api, ref, "MISSED", "J7-MISS")["applied"] is True
    assert api.status(cid) == "APPOINTMENT_MISSED"
    assert _event(api, ref, "APPOINTMENT_BOOKED", "J7-BOOK2")["applied"] is True  # rebook
    assert _event(api, ref, "ATTENDED", "J7-ATT")["applied"] is True
    assert api.status(cid) == "CARE_DECISION_PENDING"
    statuses = [a["status"] for a in api.get(f"/api/v1/cases/{cid}/appointments", COORD)]
    assert statuses == ["MISSED", "ATTENDED"]


def test_a_case_keeps_the_workflow_version_it_started_under(api: Api, rt: Runtime) -> None:
    cid = _to_clinical_review(api, "SYN-J-8")
    assert api.get(f"/api/v1/cases/{cid}", COORD)["caseView"]["status"] == "CLINICAL_REVIEW_PENDING"
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        row = s.get(CaseRecord, uuid.UUID(cid))
        assert row is not None and row.workflow_version == "pathway-a-v2"
        row.workflow_definition_id = PATHWAY_A_V1_ID  # as if the case had started before version 2 existed
        row.workflow_version = "pathway-a-v1"
        s.commit()
    assert "ORDER_CONFIRMATORY_TEST" not in api.case(cid)["availableActions"]
    api.act(cid, CLIN, {"action": "ORDER_CONFIRMATORY_TEST", "note": "x"}, 422)
    assert api.status(cid) == CaseStatus.CLINICAL_REVIEW_PENDING
