"""Feature flags and shadow mode (plan items P2.6 and P2.7)."""

import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.application.outbox_dispatcher import OutboxDispatcher
from jeevora.application.services import Services
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CaseStatus, DeliveryStatus, FeatureFlag, OutboxStatus, Role, TaskStatus
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import AuditEvent, CaseRecord, Communication, OutboxEvent, TaskItem
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from jeevora.workflows.gap_detection import GapDetectionService
from tests.integration.test_outbox import FlakyAdapter
from tests.support.api import Api
from tests.support.orgs import ORG_B

FLAGS = "/api/v1/operations/flags"
SHADOW = "/api/v1/operations/shadow-report"


@pytest.fixture
def api(rt: Runtime, client: TestClient) -> Api:
    rt.settings.outbox_inline_dispatch = False
    return Api(client)


def _set(api: Api, flag: str, enabled: bool, reason: str = "operator decision", expect: int = 200) -> Any:
    return api.post(f"{FLAGS}/{flag}", "admin1", {"enabled": enabled, "reason": reason}, expect)


def _draft(api: Api, patient: str) -> tuple[str, str]:
    cid = api.new_case(patient, f"EVT-{patient}")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    return cid, str(draft["id"])


def _comm(rt: Runtime, draft_id: str) -> Communication:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        m = s.get(Communication, uuid.UUID(draft_id))
        assert m is not None
        return m


def _events(rt: Runtime) -> list[OutboxEvent]:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        return list(s.scalars(select(OutboxEvent)))


def _audit(rt: Runtime, action: str) -> list[AuditEvent]:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        return list(s.scalars(select(AuditEvent).where(AuditEvent.action == action)))


def _open_tasks(rt: Runtime, case_id: str) -> int:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        stmt = select(TaskItem).where(TaskItem.case_id == uuid.UUID(case_id), TaskItem.status == TaskStatus.OPEN)
        return len(list(s.scalars(stmt)))


# ---------------------------------------------------------------- feature flags (P2.6)


def test_flags_start_at_their_defaults_and_only_administrators_manage_them(api: Api) -> None:
    flags = {f["flag"]: f for f in api.get(FLAGS, "admin1")}
    assert set(flags) == {f.value for f in FeatureFlag}
    assert all(flags[k]["enabled"] for k in flags if k != "SHADOW_MODE")
    assert flags["SHADOW_MODE"]["enabled"] is False and not any(f["overridden"] for f in flags.values())
    for user in ("coordinator1", "clinician1", "auditor1", "integration1"):
        api.get(FLAGS, user, 403)
        api.post(f"{FLAGS}/AI_ASSISTANCE", user, {"enabled": False, "reason": "no"}, 403)
        api.get(SHADOW, user, 403)


def test_a_toggle_needs_a_reason_is_audited_and_changes_the_value(api: Api, rt: Runtime) -> None:
    _set(api, "AI_ASSISTANCE", False, "xx", 400)
    out = _set(api, "AI_ASSISTANCE", False, "Model provider incident")
    assert out["enabled"] is False and out["overridden"] is True and out["updatedBy"] == "admin1"
    (event,) = _audit(rt, "FEATURE_FLAG_CHANGED")
    assert event.actor_id == "admin1" and event.reason == "Model provider incident"
    assert event.before_state == {"flag": "AI_ASSISTANCE", "enabled": True}
    assert event.after_state == {"flag": "AI_ASSISTANCE", "enabled": False}
    _set(api, "AI_ASSISTANCE", True, "Incident over")
    assert {f["flag"]: f["enabled"] for f in api.get(FLAGS, "admin1")}["AI_ASSISTANCE"] is True
    assert len(_audit(rt, "FEATURE_FLAG_CHANGED")) == 2


def test_turning_ai_off_uses_the_template_and_the_rest_keeps_working(api: Api, rt: Runtime) -> None:
    _set(api, "AI_ASSISTANCE", False)
    cid, draft = _draft(api, "SYN-FL-100")
    assert "(fallback)" in _comm(rt, draft).generated_by  # type: ignore[operator]
    api.post(f"/api/v1/drafts/{draft}/approve", "coordinator1")
    OutboxDispatcher(rt).run_once()
    assert api.status(cid) == "ACKNOWLEDGEMENT_PENDING"
    _set(api, "AI_ASSISTANCE", True)
    _, again = _draft(api, "SYN-FL-101")
    assert "(fallback)" not in _comm(rt, again).generated_by  # type: ignore[operator]


def test_the_deployment_can_forbid_ai_whatever_the_flag_says(api: Api, rt: Runtime) -> None:
    rt.settings.ai_enabled = False
    _set(api, "AI_ASSISTANCE", True)
    row = next(f for f in api.get(FLAGS, "admin1") if f["flag"] == "AI_ASSISTANCE")
    assert row["enabled"] is False and row["lockedByConfiguration"] is True


def test_turning_sends_off_holds_approved_notifications_without_losing_them(api: Api, rt: Runtime) -> None:
    adapter = FlakyAdapter(fail_times=0)
    rt.communication = adapter
    _set(api, "OUTBOUND_SENDS", False, "Provider maintenance")
    cid, draft = _draft(api, "SYN-FL-200")  # intake and drafting still work
    api.post(f"/api/v1/drafts/{draft}/approve", "coordinator1")
    summary = OutboxDispatcher(rt).run_once()
    assert (summary.deferred, summary.done) == (1, 0) and adapter.calls == 0
    (event,) = _events(rt)
    assert event.status == OutboxStatus.PENDING and event.attempts == 0  # held, no attempt used
    assert _comm(rt, draft).queued_at is not None and api.status(cid) == "NOTIFICATION_PENDING"

    _set(api, "OUTBOUND_SENDS", True, "Maintenance over")
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        s.get(OutboxEvent, event.id).available_at = rt.clock.now() - timedelta(seconds=1)  # type: ignore[union-attr]
        s.commit()
    assert OutboxDispatcher(rt).run_once().done == 1
    assert adapter.calls == 1 and api.status(cid) == "ACKNOWLEDGEMENT_PENDING"


def test_turning_the_result_feed_off_refuses_the_integration_but_not_staff(api: Api) -> None:
    _set(api, "INTEGRATION_RESULT_FEED", False)
    body = {
        "syntheticPatientId": "SYN-FL-300", "resultCategory": "ACTIONABLE_RESULT_A",
        "sourceSystem": "TEST-LAB", "externalEventId": "EVT-FL-300",
    }  # fmt: skip
    refused = api.post("/api/v1/cases", "integration1", body, 503)
    assert refused["code"] == "FEATURE_DISABLED"
    api.post("/api/v1/cases", "coordinator1", {**body, "externalEventId": "EVT-FL-301"}, 201)
    _set(api, "INTEGRATION_RESULT_FEED", True)
    api.post("/api/v1/cases", "integration1", body, 201)


def test_turning_the_referral_feed_off_refuses_integration_events(api: Api) -> None:
    url = f"/api/v1/referrals/{uuid.uuid4()}/events"
    body = {"type": "RECEIVED", "externalEventId": "EVT-FEED-1"}
    api.post(url, "integration1", body, 404)  # on: the request is processed (this referral does not exist)
    _set(api, "INTEGRATION_REFERRAL_FEED", False)
    assert api.post(url, "integration1", body, 503)["code"] == "FEATURE_DISABLED"
    assert api.post(
        f"/api/v1/referrals/{uuid.uuid4()}/appointments", "integration1", {"scheduledAt": "2030-01-01T10:00:00Z"}, 503
    )["code"] == ("FEATURE_DISABLED")
    api.post(url, "coordinator1", body, 404)  # staff are not affected


def test_flags_belong_to_one_organisation(two_orgs: Runtime, client: TestClient) -> None:
    Api(client).post(f"{FLAGS}/SHADOW_MODE", "admin1", {"enabled": True, "reason": "pilot start"})
    with scope_session(two_orgs.session_factory(), DEFAULT_ORG_ID) as s:
        assert Services(s, two_orgs).flags.shadow is True
    with scope_session(two_orgs.session_factory(), ORG_B) as s:
        assert Services(s, two_orgs).flags.shadow is False


# ---------------------------------------------------------------- shadow mode (P2.7)


def test_shadow_mode_ingests_but_assigns_nobody_and_reports_who_it_would_have(api: Api) -> None:
    _set(api, "SHADOW_MODE", True, "Pilot week one")
    cid = api.new_case("SYN-SH-100", "EVT-SH-100")  # ingest runs
    assert api.case(cid).get("ownerId") is None  # no assignment was made
    report = api.get(SHADOW, "admin1")
    assert report["shadowMode"] is True and report["counts"] == {"ASSIGN_OWNER": 1}
    assert report["items"][0]["caseId"] == cid and report["items"][0]["description"].startswith("Would have assigned")


def test_shadow_mode_refuses_to_execute_an_approval_and_records_it_once(api: Api, rt: Runtime) -> None:
    cid, draft = _draft(api, "SYN-SH-200")
    _set(api, "SHADOW_MODE", True, "Pilot")
    for _ in range(2):
        refused = api.post(f"/api/v1/drafts/{draft}/approve", "coordinator1", None, 409)
        assert refused["code"] == "SHADOW_MODE"
    assert _events(rt) == []  # nothing was queued
    assert _comm(rt, draft).delivery_status == DeliveryStatus.NOT_SENT and api.status(cid) == "NOTIFICATION_PENDING"
    assert api.get(SHADOW, "admin1")["counts"] == {"SEND_NOTIFICATION": 1}  # one row however often it is tried
    assert len(_audit(rt, "SHADOW_SUPPRESSED")) == 2  # every attempt is audited


def test_a_send_queued_before_shadow_mode_is_not_sent_in_shadow_mode(api: Api, rt: Runtime) -> None:
    adapter = FlakyAdapter(fail_times=0)
    rt.communication = adapter
    _, draft = _draft(api, "SYN-SH-300")
    api.post(f"/api/v1/drafts/{draft}/approve", "coordinator1")
    _set(api, "SHADOW_MODE", True, "Pilot")
    summary = OutboxDispatcher(rt).run_once()
    assert summary.discarded == 1 and adapter.calls == 0
    assert _comm(rt, draft).delivery_status == DeliveryStatus.NOT_SENT and _comm(rt, draft).queued_at is None
    assert api.get(SHADOW, "admin1")["counts"] == {"SEND_NOTIFICATION": 1}


def test_a_shadow_run_produces_a_gap_report_and_no_side_effects(api: Api, rt: Runtime) -> None:
    cid, draft = _draft(api, "SYN-SH-400")
    api.post(f"/api/v1/drafts/{draft}/approve", "coordinator1")
    OutboxDispatcher(rt).run_once()
    assert api.status(cid) == "ACKNOWLEDGEMENT_PENDING"
    before_audit = len(_audit(rt, "STATE_CHANGED"))

    _set(api, "SHADOW_MODE", True, "Pilot")
    rt.clock.set_offset(timedelta(days=30))  # long overdue: every rung of the ladder applies
    first = GapDetectionService(rt).run_once()
    assert first.suppressed >= 3 and first.raised == 0 and first.state_changes == 0
    assert api.status(cid) == "ACKNOWLEDGEMENT_PENDING"  # the case was not moved
    assert _open_tasks(rt, cid) == 0 and len(_audit(rt, "STATE_CHANGED")) == before_audit  # nothing was raised
    report = api.get(SHADOW, "admin1")
    assert {"STATE_CHANGE", "EXCEPTION", "ESCALATION"} <= set(report["counts"])
    assert any("OPEN_ACTION_REQUIRED" in i["description"] for i in report["items"])

    assert GapDetectionService(rt).run_once().suppressed == 0  # the same situation is not recorded again

    _set(api, "SHADOW_MODE", False, "Going live")
    live = GapDetectionService(rt).run_once()
    assert live.state_changes >= 1
    assert api.status(cid) == "OPEN_ACTION_REQUIRED"


def test_leaving_shadow_mode_restores_normal_assignment(api: Api) -> None:
    _set(api, "SHADOW_MODE", True, "Pilot")
    _set(api, "SHADOW_MODE", False, "Pilot over")
    cid = api.new_case("SYN-SH-500", "EVT-SH-500")
    assert api.case(cid).get("ownerId") is not None
    assert api.get(SHADOW, "admin1")["counts"] == {}


def test_the_system_actor_is_not_an_integration_identity() -> None:
    assert Actor.of("feed", Role.INTEGRATION).is_integration is True
    assert Actor.system().is_integration is False
    assert Actor.of("both", Role.INTEGRATION, Role.COORDINATOR).is_integration is False
    assert CaseStatus.NOTIFICATION_PENDING and CaseRecord  # imported for the type checker in this module
