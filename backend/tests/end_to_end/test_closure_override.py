from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.main import create_app
from jeevora.runtime import build_runtime
from tests.conftest import make_settings
from tests.support.api import Api

COORD, CLIN, ADMIN, AUDITOR = "coordinator1", "clinician1", "admin1", "auditor1"
REASON = "Outcome letter cannot be obtained from the closed provider; clinician accepts the documented plan."


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client)


def _to_closure_review_missing_outcome(api: Api, patient: str) -> str:
    """A referral case that is attended and has a care decision, but no outcome (the only missing evidence)."""
    cid = api.new_case(patient, f"EVT-{patient}")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", COORD, None, 201)
    api.post(f"/api/v1/drafts/{draft['id']}/approve", COORD, {})
    api.act(cid, COORD, {"action": "RECORD_ACKNOWLEDGEMENT", "reference": "ack:x"})
    api.act(cid, CLIN, {"action": "RECORD_CLINICAL_DECISION", "decision": "REFERRAL", "note": "refer"})
    body = {"expectedVersion": api.version(cid), "receivingProviderId": "PROVIDER-NORTH"}
    ref = api.post(f"/api/v1/cases/{cid}/referrals", COORD, body, 201)["id"]
    for kind in ("ACCEPTED", "ATTENDED"):
        api.post(
            f"/api/v1/referrals/{ref}/events", "integration1", {"externalEventId": f"{patient}-{kind}", "type": kind}
        )
    api.act(cid, CLIN, {"action": "RECORD_CARE_DECISION", "careDecision": "SURVEILLANCE_PLAN", "reference": "doc:plan"})
    assert api.status(cid) == "CLOSURE_REVIEW_PENDING"
    return cid


def _request(api: Api, cid: str, waived: list[str], reason: str = REASON, expect: int = 201) -> dict[str, object]:
    body = {"expectedVersion": api.version(cid), "reason": reason, "waivedEvidence": waived}
    result: dict[str, object] = api.post(f"/api/v1/cases/{cid}/closure-override-requests", CLIN, body, expect)
    return result


def test_closure_check_reports_approval_role_workflow_version_and_override_possibility(api: Api) -> None:
    cid = _to_closure_review_missing_outcome(api, "SYN-C-1")
    check = api.post(f"/api/v1/cases/{cid}/closure-check", COORD)
    assert check["eligible"] is False and check["missingEvidence"] == ["OUTCOME_RECEIVED"]
    assert check["requiredApprovalRole"] == "CLINICIAN" and check["workflowVersion"] == "pathway-a-v2"
    assert check["overridePossible"] is True


def test_override_needs_a_reason_exact_waiver_a_clinician_and_a_different_approver(api: Api) -> None:
    cid = _to_closure_review_missing_outcome(api, "SYN-C-2")
    body = {"expectedVersion": api.version(cid), "reason": REASON, "waivedEvidence": ["OUTCOME_RECEIVED"]}
    api.post(f"/api/v1/cases/{cid}/closure-override-requests", COORD, body, 403)  # only a clinician may ask
    _request(api, cid, ["OUTCOME_RECEIVED"], reason="too short", expect=400)
    _request(api, cid, ["OUTCOME_RECEIVED", "ACKNOWLEDGEMENT"], expect=422)  # cannot waive more than is missing
    _request(api, cid, ["APPOINTMENT_ATTENDED"], expect=422)  # nor something that is not missing

    request = _request(api, cid, ["OUTCOME_RECEIVED"])
    assert request["status"] == "PENDING" and request["requestedBy"] == CLIN

    # Not approved yet: closing with it is refused and the evidence gate still holds.
    close = {"expectedVersion": api.version(cid), "note": "close", "overrideRequestId": request["id"]}
    refused = api.post(f"/api/v1/cases/{cid}/close", CLIN, close, 422)
    assert refused["code"] == "OVERRIDE_NOT_APPROVED"

    decision = {"approve": True, "note": "Agreed"}
    api.post(f"/api/v1/closure-override-requests/{request['id']}/decision", CLIN, decision, 403)  # not an admin
    api.post(f"/api/v1/closure-override-requests/{request['id']}/decision", AUDITOR, decision, 403)
    approved = api.post(f"/api/v1/closure-override-requests/{request['id']}/decision", ADMIN, decision)
    assert approved["status"] == "APPROVED" and approved["decidedBy"] == ADMIN
    api.post(f"/api/v1/closure-override-requests/{request['id']}/decision", ADMIN, decision, 409)


def test_approved_override_closes_the_case_and_is_recorded_and_counted(api: Api) -> None:
    cid = _to_closure_review_missing_outcome(api, "SYN-C-3")
    request = _request(api, cid, ["OUTCOME_RECEIVED"])
    api.post(f"/api/v1/closure-override-requests/{request['id']}/decision", ADMIN, {"approve": True})
    close = {"expectedVersion": api.version(cid), "note": "Closing on override", "overrideRequestId": request["id"]}
    api.post(f"/api/v1/cases/{cid}/close", COORD, close, 403)
    result = api.post(f"/api/v1/cases/{cid}/close", CLIN, close)
    assert result["closed"] is True
    case = api.get(f"/api/v1/cases/{cid}", AUDITOR)
    assert case["caseView"]["closureStatus"] == "CLOSED"
    assert case["caseView"]["closureOutcome"] == "CLOSED_WITH_OVERRIDE"
    record = case["closureHistory"][0]
    assert record["outcome"] == "CLOSED_WITH_OVERRIDE" and record["waivedEvidence"] == ["OUTCOME_RECEIVED"]
    assert record["approvedBy"] == ADMIN and record["closedBy"] == CLIN and record["overrideReason"] == REASON
    assert record["workflowVersion"] == "pathway-a-v2" and "OUTCOME_RECEIVED" not in record["evidencePresent"]
    assert case["overrideRequests"][0]["status"] == "USED"
    assert api.get("/api/v1/analytics/summary", COORD)["closedWithOverride"] == 1
    audit = str(api.get(f"/api/v1/cases/{cid}/audit?size=200", AUDITOR))
    assert "CLOSURE_OVERRIDE_REQUESTED" in audit and "CLOSURE_OVERRIDE_APPROVED" in audit and "CASE_CLOSED" in audit
    # The same request cannot be used to close another case.
    other = _to_closure_review_missing_outcome(api, "SYN-C-4")
    stolen = {"expectedVersion": api.version(other), "overrideRequestId": request["id"]}
    api.post(f"/api/v1/cases/{other}/close", CLIN, stolen, 404)


def test_rejected_override_leaves_the_evidence_gate_in_force(api: Api) -> None:
    cid = _to_closure_review_missing_outcome(api, "SYN-C-5")
    request = _request(api, cid, ["OUTCOME_RECEIVED"])
    api.post(f"/api/v1/closure-override-requests/{request['id']}/decision", ADMIN, {"approve": False, "note": "No"})
    close = {"expectedVersion": api.version(cid), "overrideRequestId": request["id"]}
    assert api.post(f"/api/v1/cases/{cid}/close", CLIN, close, 422)["code"] == "OVERRIDE_NOT_APPROVED"
    plain = api.post(f"/api/v1/cases/{cid}/close", CLIN, {"expectedVersion": api.version(cid)}, 422)
    assert plain["closed"] is False and api.status(cid) == "OPEN_ACTION_REQUIRED"


def test_override_cannot_cover_a_case_that_is_not_in_closure_review(api: Api) -> None:
    cid = api.new_case("SYN-C-6", "EVT-C6")
    body = {"expectedVersion": api.version(cid), "reason": REASON, "waivedEvidence": ["ACKNOWLEDGEMENT"]}
    assert (
        api.post(f"/api/v1/cases/{cid}/closure-override-requests", CLIN, body, 422)["code"] == "OVERRIDE_NOT_APPLICABLE"
    )


def test_full_evidence_closes_normally_and_a_closed_case_can_be_reopened_with_a_reason(api: Api) -> None:
    cid = _to_closure_review_missing_outcome(api, "SYN-C-7")
    ref = api.get(f"/api/v1/cases/{cid}", COORD)["referrals"][0]["id"]
    api.post(
        f"/api/v1/referrals/{ref}/events", "integration1", {"externalEventId": "C7-OUT", "type": "OUTCOME_RECEIVED"}
    )
    closed = api.post(f"/api/v1/cases/{cid}/close", CLIN, {"expectedVersion": api.version(cid), "note": "complete"})
    assert closed["closed"] is True
    assert api.case(cid)["closureOutcome"] == "CLOSED"

    reopen = {"expectedVersion": api.version(cid), "reason": "New information about the outcome letter"}
    api.post(f"/api/v1/cases/{cid}/reopen", COORD, reopen, 403)
    api.post(f"/api/v1/cases/{cid}/reopen", CLIN, {**reopen, "reason": " "}, 400)
    case = api.post(f"/api/v1/cases/{cid}/reopen", CLIN, reopen)
    assert case["status"] == "OPEN_ACTION_REQUIRED" and case["closureStatus"] == "OPEN"
    assert "closureOutcome" not in case and "reopened" in case["exceptionReason"].lower()
    history = api.get(f"/api/v1/cases/{cid}", COORD)["closureHistory"]
    assert history[0]["reopenReason"] == reopen["reason"] and history[0]["reopenedBy"] == CLIN
    api.post(f"/api/v1/cases/{cid}/reopen", CLIN, {**reopen, "expectedVersion": api.version(cid)}, 422)  # not closed

    api.act(cid, COORD, {"action": "RESUME", "targetStatus": "CLOSURE_REVIEW_PENDING", "note": "Back to review"})
    again = api.post(f"/api/v1/cases/{cid}/close", CLIN, {"expectedVersion": api.version(cid), "note": "re-closed"})
    assert again["closed"] is True
    assert len(api.get(f"/api/v1/cases/{cid}", COORD)["closureHistory"]) == 2


def test_override_can_be_switched_off_or_made_single_person(tmp_path: Path) -> None:
    (tmp_path / "off").mkdir()
    off = build_runtime(make_settings(tmp_path / "off", closure_override_enabled=False))
    upgrade_schema(off.engine)
    with TestClient(create_app(runtime=off)) as client:
        api = Api(client)
        cid = _to_closure_review_missing_outcome(api, "SYN-C-8")
        assert api.post(f"/api/v1/cases/{cid}/closure-check", COORD)["overridePossible"] is False
        body = {"expectedVersion": api.version(cid), "reason": REASON, "waivedEvidence": ["OUTCOME_RECEIVED"]}
        assert (
            api.post(f"/api/v1/cases/{cid}/closure-override-requests", CLIN, body, 422)["code"] == "OVERRIDE_DISABLED"
        )

    (tmp_path / "one").mkdir()
    single = build_runtime(make_settings(tmp_path / "one", closure_override_two_person=False))
    upgrade_schema(single.engine)
    with TestClient(create_app(runtime=single)) as client:
        api = Api(client)
        cid = _to_closure_review_missing_outcome(api, "SYN-C-9")
        request = _request(api, cid, ["OUTCOME_RECEIVED"])
        assert request["status"] == "APPROVED"
        close = {"expectedVersion": api.version(cid), "overrideRequestId": request["id"]}
        assert api.post(f"/api/v1/cases/{cid}/close", CLIN, close)["closed"] is True
