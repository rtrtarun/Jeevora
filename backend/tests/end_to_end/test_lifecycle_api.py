from typing import Any

import pytest
from fastapi.testclient import TestClient

from jeevora.domain.enums import CaseStatus
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import CaseRecord
from jeevora.infrastructure.tenancy import scope_session
from tests.conftest import PASSWORD
from tests.support.api import Api


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client)


def test_referral_lifecycle_requires_evidence_and_authorised_closure(api: Api) -> None:
    cid = api.new_case("SYN-T-100", "EVT-100")
    first = api.case(cid)
    assert first["status"] == "NOTIFICATION_PENDING"
    assert first["ownerId"] in ("coordinator1", "coordinator2")

    # Re-delivery of the same source event does not create a second case.
    again = api.post(
        "/api/v1/cases", "integration1",
        {"syntheticPatientId": "SYN-T-100", "resultCategory": "ACTIONABLE_RESULT_A",
         "sourceSystem": "TEST-LAB", "externalEventId": "EVT-100"},
        200,
    )  # fmt: skip
    assert again["id"] == cid

    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    draft_id = draft["id"]
    assert "diagnos" not in draft["draftText"].lower()
    assert draft["generatedBy"] == "template"
    assert "Validation:" not in str(draft["missingInformation"])
    api.post(f"/api/v1/drafts/{draft_id}/approve", "coordinator1", {})
    api.post(f"/api/v1/drafts/{draft_id}/approve", "coordinator1", {}, 409)

    # A stale version is rejected.
    api.post(
        f"/api/v1/cases/{cid}/actions", "coordinator1",
        {"action": "RECORD_ACKNOWLEDGEMENT", "reference": "ack:x", "expectedVersion": api.version(cid) - 1}, 409,
    )  # fmt: skip
    api.act(cid, "coordinator1", {"action": "RECORD_ACKNOWLEDGEMENT", "reference": "ack:call-log-100"})

    # Only a clinician may record the clinical decision.
    decision = {"action": "RECORD_CLINICAL_DECISION", "decision": "REFERRAL", "note": "Synthetic decision: refer"}
    api.act(cid, "coordinator1", decision, 403)
    api.act(cid, "clinician1", decision)
    assert api.status(cid) == "ACTION_DEFINED"

    referral = api.post(
        f"/api/v1/cases/{cid}/referrals", "coordinator1",
        {"expectedVersion": api.version(cid), "receivingProviderId": "PROVIDER-NORTH"}, 201,
    )  # fmt: skip
    ref_id = referral["id"]
    assert api.status(cid) == "REFERRAL_SENT"

    accepted = api.post(
        f"/api/v1/referrals/{ref_id}/events", "integration1", {"externalEventId": "X-1", "type": "ACCEPTED"}
    )
    assert accepted["applied"] is True
    dup = api.post(f"/api/v1/referrals/{ref_id}/events", "integration1", {"externalEventId": "X-1", "type": "ACCEPTED"})
    assert dup["duplicate"] is True
    assert api.status(cid) == "APPOINTMENT_PENDING"

    # Outcome before attendance is out of order and must not be applied.
    early = api.post(
        f"/api/v1/referrals/{ref_id}/events", "integration1", {"externalEventId": "X-2", "type": "OUTCOME_RECEIVED"}
    )
    assert early["applied"] is False

    api.post(f"/api/v1/referrals/{ref_id}/events", "integration1", {"externalEventId": "X-3", "type": "ATTENDED"})
    # Attendance alone is not the end of the care loop: a documented care decision is required next.
    assert api.status(cid) == "CARE_DECISION_PENDING"
    decision_step = {"action": "RECORD_CARE_DECISION", "careDecision": "SURVEILLANCE_PLAN", "reference": "doc:plan-100"}
    api.act(cid, "coordinator1", decision_step, 403)
    api.act(cid, "clinician1", decision_step)
    assert api.status(cid) == "CLOSURE_REVIEW_PENDING"

    check = api.post(f"/api/v1/cases/{cid}/closure-check", "coordinator1")
    assert check["eligible"] is False
    assert "OUTCOME_RECEIVED" in check["missingEvidence"]

    close = {"note": "Closing"}
    api.post(f"/api/v1/cases/{cid}/close", "coordinator1", {**close, "expectedVersion": api.version(cid)}, 403)
    blocked = api.post(f"/api/v1/cases/{cid}/close", "clinician1", {**close, "expectedVersion": api.version(cid)}, 422)
    assert blocked["closed"] is False
    assert api.status(cid) == "OPEN_ACTION_REQUIRED"

    api.post(
        f"/api/v1/referrals/{ref_id}/events", "integration1", {"externalEventId": "X-4", "type": "OUTCOME_RECEIVED"}
    )
    api.act(
        cid,
        "coordinator1",
        {"action": "RESUME", "targetStatus": "CLOSURE_REVIEW_PENDING", "note": "Outcome now received"},
    )
    closed = api.post(f"/api/v1/cases/{cid}/close", "clinician1", {**close, "expectedVersion": api.version(cid)})
    assert closed["closed"] is True
    assert api.status(cid) == "CLOSED"

    # Closed cases accept no further actions.
    api.act(cid, "clinician1", {"action": "RETRY_NOTIFICATION"}, 422)

    audit = str(api.get(f"/api/v1/cases/{cid}/audit", "auditor1"))
    for action in ("CASE_CLOSED", "CLOSURE_BLOCKED", "DRAFT_APPROVED", "STATE_CHANGED"):
        assert action in audit
    api.get(f"/api/v1/cases/{cid}/audit", "coordinator1", 403)
    types = [e["eventType"] for e in api.get(f"/api/v1/cases/{cid}/timeline", "clinician1")["items"]]
    assert "CASE_CREATED" in types and "CASE_CLOSED" in types


def test_rejects_non_synthetic_identifiers_and_unauthenticated_calls(api: Api) -> None:
    api.post(
        "/api/v1/cases", "integration1",
        {"syntheticPatientId": "JOHN-SMITH", "resultCategory": "ACTIONABLE_RESULT_A", "sourceSystem": "TEST-LAB"}, 400,
    )  # fmt: skip
    api.get("/api/v1/cases", None, 401)
    api.get("/api/v1/cases", "integration1", 403)
    api.get("/api/v1/cases?queue=BOGUS", "coordinator1", 400)
    assert api.c.get("/health").status_code == 200
    wrong = api.c.get("/api/v1/cases", auth=("coordinator1", "nope"))
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "UNAUTHENTICATED"


def test_failed_delivery_can_be_retried_and_stale_drafts_are_blocked(api: Api, rt: Any) -> None:
    cid = api.new_case("SYN-T-200", "EVT-200")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    api.post(f"/api/v1/drafts/{draft['id']}/approve", "coordinator1", {"simulatedDelivery": "FAILED"})
    assert api.status(cid) == "NOTIFICATION_FAILED"
    api.act(cid, "coordinator1", {"action": "RETRY_NOTIFICATION"})
    assert api.status(cid) == "NOTIFICATION_PENDING"

    second = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    edited = api.call(
        "PATCH",
        f"/api/v1/drafts/{second['id']}",
        "coordinator1",
        {"text": "Please call your care team to arrange next steps."},
    )
    assert edited["approvalStatus"] == "EDITED"

    # Someone else moves the case on before the draft is approved.
    import uuid

    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        row = s.get(CaseRecord, uuid.UUID(cid))
        row.status = CaseStatus.ACKNOWLEDGEMENT_PENDING
        s.commit()
    stale = api.post(f"/api/v1/drafts/{second['id']}/approve", "coordinator1", {}, 409)
    assert stale["code"] == "STALE_DRAFT"
    audit = str(api.get(f"/api/v1/cases/{cid}/audit", "auditor1"))
    assert "APPROVAL_BLOCKED" in audit


def test_drafts_can_be_rejected_and_only_authorised_roles_may_review(api: Api) -> None:
    cid = api.new_case("SYN-T-300", "EVT-300")
    draft_id = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)["id"]
    api.post(f"/api/v1/drafts/{draft_id}/approve", "auditor1", {}, 403)
    api.post(f"/api/v1/drafts/{draft_id}/reject", "coordinator1", {"reason": "Wording not appropriate"})
    api.post(f"/api/v1/drafts/{draft_id}/approve", "coordinator1", {}, 409)
    assert api.status(cid) == "NOTIFICATION_PENDING"


def test_access_denials_are_audited(api: Api, rt: Any) -> None:
    cid = api.new_case("SYN-T-400", "EVT-400")
    api.post(f"/api/v1/cases/{cid}/close", "coordinator1", {"expectedVersion": api.version(cid)}, 403)
    from sqlalchemy import select

    from jeevora.infrastructure.models import AuditEvent

    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        denied = list(s.scalars(select(AuditEvent).where(AuditEvent.action == "ACCESS_DENIED")))
    assert any(d.actor_id == "coordinator1" for d in denied)


def test_error_bodies_carry_a_correlation_id_and_no_internals(api: Api) -> None:
    r = api.c.get("/api/v1/cases/not-a-uuid", auth=("coordinator1", PASSWORD), headers={"X-Correlation-Id": "abc-123"})
    assert r.status_code == 400
    assert r.headers["X-Correlation-Id"] == "abc-123"
    body = r.json()
    assert body["correlationId"] == "abc-123"
    assert "Traceback" not in r.text
    missing = api.c.get("/api/v1/cases/00000000-0000-0000-0000-000000000000", auth=("coordinator1", PASSWORD))
    assert missing.status_code == 404 and missing.json()["code"] == "NOT_FOUND"


def test_a_failed_commit_is_reported_instead_of_a_success(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    def failing_commit(self: Session) -> None:
        raise IntegrityError("insert", {}, Exception("boom"))

    monkeypatch.setattr(Session, "commit", failing_commit)
    body = {"syntheticPatientId": "SYN-T-900", "resultCategory": "ACTIONABLE_RESULT_A", "sourceSystem": "TEST-LAB"}
    r = api.c.post("/api/v1/cases", json=body, auth=("integration1", PASSWORD))
    assert r.status_code == 409
    assert r.json()["code"] == "CONFLICT"
