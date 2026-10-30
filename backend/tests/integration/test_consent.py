import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.config import ConfigurationError
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.infrastructure.models import AuditEvent, TaskItem
from jeevora.infrastructure.tenancy import scope_session
from jeevora.main import create_app
from jeevora.runtime import Runtime, build_runtime
from tests.conftest import make_settings
from tests.support.api import Api
from tests.support.production import production_settings

COORD, INTEG = "coordinator1", "integration1"
NOTIFY = {"purpose": "NOTIFICATION", "status": "GRANTED"}
AI = {"purpose": "AI_ASSISTANCE", "status": "GRANTED"}


@pytest.fixture
def enforced(tmp_path: Path) -> Runtime:
    rt = build_runtime(make_settings(tmp_path, consent_mode="enforce"))
    upgrade_schema(rt.engine)
    from jeevora.security.users import UserDirectory

    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        UserDirectory(s).ensure_demo_users(rt.clock.now())
        s.commit()
    return rt


@pytest.fixture
def api(enforced: Runtime):  # type: ignore[no-untyped-def]
    with TestClient(create_app(runtime=enforced)) as client:
        yield Api(client)


def _case(api: Api, patient: str, consents: list[dict[str, str]] | None = None) -> str:
    body = {
        "syntheticPatientId": patient, "resultCategory": "ACTIONABLE_RESULT_A", "sourceSystem": "CONSENT-LAB",
        "externalEventId": f"C-{patient}", "consents": consents or [],
    }  # fmt: skip
    return str(api.post("/api/v1/cases", INTEG, body, 201)["id"])


def test_notification_is_blocked_without_consent_and_a_human_outreach_task_is_opened(
    api: Api, enforced: Runtime
) -> None:
    cid = _case(api, "SYN-K-1")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", COORD, None, 201)
    blocked = api.post(f"/api/v1/drafts/{draft['id']}/approve", COORD, {}, 422)
    assert blocked["code"] == "CONSENT_REQUIRED" and "No notification consent" in blocked["message"]
    assert api.status(cid) == "NOTIFICATION_PENDING"  # nothing was sent and the case did not move

    with scope_session(enforced.session_factory(), DEFAULT_ORG_ID) as s:
        tasks = list(s.scalars(select(TaskItem).where(TaskItem.case_id == uuid.UUID(cid))))
        audit = [a.action for a in s.scalars(select(AuditEvent).where(AuditEvent.case_id == uuid.UUID(cid)))]
    outreach = [t for t in tasks if t.rule_id == "R-CONSENT"]
    assert len(outreach) == 1 and outreach[0].description.startswith("Human outreach required")
    assert "SEND_BLOCKED_NO_CONSENT" in audit

    api.post(f"/api/v1/drafts/{draft['id']}/approve", COORD, {}, 422)  # retrying opens no duplicate task
    with scope_session(enforced.session_factory(), DEFAULT_ORG_ID) as s:
        assert (
            len(
                [
                    t
                    for t in s.scalars(select(TaskItem).where(TaskItem.case_id == uuid.UUID(cid)))
                    if t.rule_id == "R-CONSENT"
                ]
            )
            == 1
        )


def test_granted_consent_allows_the_send(api: Api) -> None:
    cid = _case(api, "SYN-K-2", [NOTIFY])
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", COORD, None, 201)
    api.post(f"/api/v1/drafts/{draft['id']}/approve", COORD, {})
    assert api.status(cid) == "ACKNOWLEDGEMENT_PENDING"
    consents = api.get(f"/api/v1/cases/{cid}", COORD)["consents"]
    assert [(c["purpose"], c["status"]) for c in consents] == [("NOTIFICATION", "GRANTED")]


def test_withdrawal_blocks_later_sends_and_opens_outreach_on_open_cases(api: Api) -> None:
    cid = _case(api, "SYN-K-3", [NOTIFY])
    api.post(
        "/api/v1/consents",
        INTEG,
        {"syntheticPatientId": "SYN-K-3", "purpose": "NOTIFICATION", "status": "WITHDRAWN"},
        201,
    )
    tasks = api.get(f"/api/v1/cases/{cid}", COORD)["tasks"]
    assert any("withdrew consent" in t["description"] for t in tasks)
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", COORD, None, 201)
    blocked = api.post(f"/api/v1/drafts/{draft['id']}/approve", COORD, {}, 422)
    assert "withdrawn" in blocked["message"]
    # Consent can be granted again; the latest record wins.
    api.post(
        "/api/v1/consents",
        INTEG,
        {"syntheticPatientId": "SYN-K-3", "purpose": "NOTIFICATION", "status": "GRANTED"},
        201,
    )
    api.post(f"/api/v1/drafts/{draft['id']}/approve", COORD, {})


def test_channel_specific_consent_is_respected(api: Api) -> None:
    cid = _case(api, "SYN-K-4", [{"purpose": "NOTIFICATION", "status": "GRANTED", "channel": "EMAIL"}])
    # The only recorded consent is for another channel than the simulated SMS the draft uses.
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", COORD, None, 201)
    assert draft["channel"] == "SMS_SIMULATED"
    # A consent for "any channel" later is more recent and decides.
    api.post("/api/v1/consents", INTEG, {"syntheticPatientId": "SYN-K-4", "purpose": "NOTIFICATION"}, 201)
    api.post(f"/api/v1/drafts/{draft['id']}/approve", COORD, {})


def test_only_permitted_roles_manage_consent_and_listing_is_paginated(api: Api) -> None:
    body = {"syntheticPatientId": "SYN-K-5", "purpose": "NOTIFICATION"}
    api.post("/api/v1/consents", "clinician1", body, 403)
    api.post("/api/v1/consents", "auditor1", body, 403)
    api.post("/api/v1/consents", "admin1", body, 201)
    api.post("/api/v1/consents", INTEG, {"syntheticPatientId": "REAL-NAME", "purpose": "NOTIFICATION"}, 400)
    listed = api.get("/api/v1/consents?patient=SYN-K-5&size=1", "auditor1")
    assert listed["total"] == 1 and listed["size"] == 1


def test_ai_provider_needs_ai_consent_but_the_template_does_not(enforced: Runtime, api: Api) -> None:
    class Recording:
        name = "recording"

        def __init__(self) -> None:
            self.calls = 0

        def summarize(self, context):  # type: ignore[no-untyped-def]
            self.calls += 1
            return enforced.template.summarize(context)

        def draft_communication(self, context):  # type: ignore[no-untyped-def]
            self.calls += 1
            return enforced.template.draft_communication(context)

    provider = Recording()
    enforced.gateways["recording"] = provider  # type: ignore[assignment]
    object.__setattr__(enforced.settings, "ai_provider", "recording")

    without = _case(api, "SYN-K-6", [NOTIFY])
    summary = api.post(f"/api/v1/cases/{without}/ai-summary", COORD)
    assert summary["fallback"] is True and "No ai_assistance consent" in " ".join(summary["validationWarnings"])
    assert provider.calls == 0  # the model provider never saw this patient's facts

    with_consent = _case(api, "SYN-K-7", [NOTIFY, AI])
    summary = api.post(f"/api/v1/cases/{with_consent}/ai-summary", COORD)
    assert summary["fallback"] is False and provider.calls == 1


def test_template_provider_needs_no_ai_consent(api: Api) -> None:
    cid = _case(api, "SYN-K-8", [NOTIFY])
    assert api.post(f"/api/v1/cases/{cid}/ai-summary", COORD)["fallback"] is False


def test_production_requires_consent_enforcement() -> None:
    with pytest.raises(ConfigurationError, match="CONSENT_MODE"):
        production_settings(consent_mode="off").validate_for_environment()
