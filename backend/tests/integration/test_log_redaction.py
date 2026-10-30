import io
import logging
import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from jeevora.observability.logging import configure_logging
from jeevora.observability.redaction import RedactingFilter, redact, safe_traceback, sanitize_attributes
from tests.conftest import PASSWORD
from tests.support.api import Api

PATIENT = "SYN-CANARY-7731"
NOTE = "canary-note-chest-pain-ward-4"
DRAFT_TEXT = "canary-draft-text-bring-your-insurance-card"
TOKEN = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJjYW5hcnkifQ.c2lnbmF0dXJlLWNhbmFyeQ"
SECRET = "canary-database-secret-xyz"
EMAIL = "canary.person@example.org"


# ---- the rules themselves ----


@pytest.mark.parametrize(
    ("text", "forbidden"),
    [
        (f"GET /x with Authorization: Bearer {TOKEN}", TOKEN),
        ("Authorization: Basic Y2FuYXJ5OnNlY3JldC12YWx1ZQ==", "Y2FuYXJ5OnNlY3JldC12YWx1ZQ"),
        (f"token {TOKEN} rejected", TOKEN),
        (f"connecting to postgresql://app:{SECRET}@db.internal:5432/jeevora", SECRET),
        (f"password={SECRET} user=app", SECRET),
        (f'settings {{"client_secret": "{SECRET}"}}', SECRET),
        (f"api_key: {SECRET}", SECRET),
        (f"patient {PATIENT} was contacted", PATIENT),
        (f'"GET /api/v1/consents?patient={PATIENT}&x=1 HTTP/1.1" 200', PATIENT),
        (f"mail sent to {EMAIL}", EMAIL),
    ],
)
def test_sensitive_shapes_are_redacted(text: str, forbidden: str) -> None:
    assert forbidden not in redact(text)


def test_redaction_keeps_the_useful_parts_of_a_message() -> None:
    out = redact("Authentication failed: GET /api/v1/cases/9d4d57d6-3a5b-4d45-8e83-5b6f8a1a4a11/timeline")
    assert out == "Authentication failed: GET /api/v1/cases/9d4d57d6-3a5b-4d45-8e83-5b6f8a1a4a11/timeline"
    assert redact("Gap detection run: evaluated=5 conflicts=0") == "Gap detection run: evaluated=5 conflicts=0"


def test_custom_patterns_can_be_added() -> None:
    record = logging.LogRecord("x", logging.INFO, "f", 1, "member MRN-99812 seen", (), None)
    RedactingFilter([re.compile(r"MRN-\d+")]).filter(record)
    assert "MRN-99812" not in record.getMessage()


def test_only_allowlisted_record_attributes_survive() -> None:
    record = logging.LogRecord("x", logging.INFO, "f", 1, "hello %s", ("world",), None)
    record.patient = PATIENT
    record.correlation_id = "abc"
    RedactingFilter().filter(record)
    assert record.getMessage() == "hello world"
    assert not hasattr(record, "patient") and record.correlation_id == "abc"


def test_exception_messages_never_reach_the_log() -> None:
    try:
        raise ValueError(f"bad note: {NOTE} for {PATIENT}")
    except ValueError as e:
        text = safe_traceback(type(e), e.__traceback__)
        record = logging.LogRecord("x", logging.ERROR, "f", 1, "failed", (), (type(e), e, e.__traceback__))
    assert "ValueError" in text and NOTE not in text and PATIENT not in text
    RedactingFilter().filter(record)
    assert record.exc_info is None and record.error_type == "ValueError" and NOTE not in (record.exc_text or "")


def test_chatty_libraries_are_silent_below_warning() -> None:
    f = RedactingFilter()
    sql = logging.LogRecord("sqlalchemy.engine.Engine", logging.INFO, "f", 1, "INSERT ... %s", (PATIENT,), None)
    assert f.filter(sql) is False
    warning = logging.LogRecord("sqlalchemy.engine.Engine", logging.WARNING, "f", 1, "slow", (), None)
    assert f.filter(warning) is True


def test_trace_attributes_use_the_same_rules() -> None:
    attrs = {"http.method": "GET", "case.id": "c1", "patient": PATIENT, "http.target": f"/consents?patient={PATIENT}"}
    clean = sanitize_attributes(attrs, allowed=["http.method", "http.target", "case.id"])
    assert set(clean) == {"http.method", "http.target", "case.id"} and PATIENT not in str(clean)


# ---- the running application ----


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved, level = list(root.handlers), root.level
    sqlalchemy_level = logging.getLogger("sqlalchemy.engine").level
    yield io.StringIO()
    root.handlers[:] = saved
    root.setLevel(level)
    logging.getLogger("sqlalchemy.engine").setLevel(sqlalchemy_level)


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_no_canary_appears_in_the_logs_of_a_full_journey(client: TestClient, captured: io.StringIO, fmt: str) -> None:
    configure_logging("DEBUG", fmt, "test", captured)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.INFO)  # would print statements with parameters
    control = logging.getLogger("jeevora.test")
    control.info("direct log", extra={"patient": PATIENT, "note": NOTE})
    control.info("careless log of patient %s with %s and password=%s mail %s", PATIENT, TOKEN, SECRET, EMAIL)

    api = Api(client)
    case_id = api.new_case(PATIENT, "EVT-CANARY")
    api.post(f"/api/v1/cases/{case_id}/tasks", "coordinator1", {"description": NOTE}, 201)
    api.post(f"/api/v1/cases/{case_id}/ai-summary", "coordinator1")
    draft = api.post(f"/api/v1/cases/{case_id}/draft-communication", "coordinator1", None, 201)
    api.call("PATCH", f"/api/v1/drafts/{draft['id']}", "coordinator1", {"text": DRAFT_TEXT})
    api.post(f"/api/v1/drafts/{draft['id']}/approve", "clinician1", {})
    api.post("/api/v1/consents", "coordinator1", {"syntheticPatientId": PATIENT, "purpose": "NOTIFICATION"}, 201)
    api.get(f"/api/v1/consents?patient={PATIENT}", "coordinator1")
    client.get("/api/v1/cases", headers={"Authorization": f"Bearer {TOKEN}"})  # refused: demo sign-in is Basic
    client.get("/api/v1/cases", auth=("coordinator1", SECRET))  # wrong password
    api.get(f"/api/v1/cases/{case_id}/audit", "coordinator1", 403)  # denied: audited, logged

    @client.app.get("/boom-for-test")  # type: ignore[attr-defined]
    def boom() -> None:
        raise RuntimeError(f"{NOTE} for {PATIENT} {EMAIL}")

    assert client.get("/boom-for-test").status_code == 500

    output = captured.getvalue()
    assert "Unhandled error" in output and "RuntimeError" in output, "the failure itself must still be logged"
    assert "[REDACTED-PATIENT]" in output and "[REDACTED-TOKEN]" in output, "the filter was not applied"
    for canary in (PATIENT, NOTE, DRAFT_TEXT, TOKEN, SECRET, EMAIL, PASSWORD, "INSERT INTO", "canary"):
        assert canary not in output, f"{canary!r} leaked into the log"
