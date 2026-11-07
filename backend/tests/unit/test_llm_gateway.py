import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import SecretStr

from jeevora.agents.circuit import CircuitBreaker, CircuitOpenError
from jeevora.agents.factory import build_llm_gateway
from jeevora.agents.llm import LlmGateway
from jeevora.agents.transports import (
    Completion,
    ProviderError,
    TransientProviderError,
    anthropic_transport,
    azure_openai_transport,
    openai_transport,
)
from jeevora.agents.types import CaseContext, ContextEvent
from jeevora.config import ConfigurationError, Settings
from jeevora.domain.enums import CaseStatus

EVENT = uuid.uuid4()


def _context() -> CaseContext:
    now = datetime(2026, 11, 1, tzinfo=UTC)
    return CaseContext(
        case_id=uuid.uuid4(), synthetic_patient_id="SYN-1", result_category="ACTIONABLE_RESULT_A",
        status=CaseStatus.NOTIFICATION_PENDING, pathway=None, received_at=now, owner_id="coordinator1",
        next_action_due_at=None, events=[ContextEvent(EVENT, "CASE_CREATED", now, "")],
        evidence_present=[], evidence_missing=[],
    )  # fmt: skip


class Scripted:
    """Transport that plays back a list of outcomes (exceptions are raised, strings are returned)."""

    def __init__(self, *outcomes: str | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, *, timeout: float) -> Completion:
        self.calls.append((system, user))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return Completion(outcome, 11, 7)


def _gateway(transport: Scripted, **kw: Any) -> LlmGateway:
    return LlmGateway("openai", "gpt-test", transport, sleep=lambda _s: None, **kw)


DRAFT = json.dumps(
    {
        "text": "Please contact your care team (SYN-1).",
        "supportingFacts": [{"text": "Result received", "sourceEventId": str(EVENT)}],
    }
)


def test_draft_is_parsed_and_records_provider_model_and_prompt_version() -> None:
    result = _gateway(Scripted(DRAFT)).draft_communication(_context())
    assert result.text.startswith("Please contact")
    assert result.supporting_facts[0].source_event_id == EVENT
    assert result.generated_by == "openai:gpt-test:draft-v1" and len(result.generated_by) <= 48


def test_context_sent_to_the_model_is_minimised() -> None:
    transport = Scripted(DRAFT)
    _gateway(transport).draft_communication(_context())
    sent = transport.calls[0][1]
    assert "coordinator1" not in sent and "ownerAssigned" in sent


def test_transient_errors_are_retried_a_bounded_number_of_times() -> None:
    transport = Scripted(TransientProviderError("x"), TransientProviderError("x"), DRAFT)
    _gateway(transport, max_retries=2).draft_communication(_context())
    assert len(transport.calls) == 3
    transport = Scripted(*[TransientProviderError("x")] * 3)
    with pytest.raises(TransientProviderError):
        _gateway(transport, max_retries=2).draft_communication(_context())
    assert len(transport.calls) == 3


def test_permanent_errors_are_not_retried() -> None:
    transport = Scripted(ProviderError("HTTP 401"))
    with pytest.raises(ProviderError):
        _gateway(transport).draft_communication(_context())
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        '{"text": ""}',
        '{"text":"ok","extra":1}',
        '{"text":"ok","supportingFacts":[{"text":"x","sourceEventId":"nope"}]}',
    ],
)
def test_output_that_breaks_the_schema_is_rejected(raw: str) -> None:
    with pytest.raises(ValueError, match="schema"):
        _gateway(Scripted(raw)).draft_communication(_context())


def test_json_in_a_code_fence_is_accepted() -> None:
    assert _gateway(Scripted("```json\n" + DRAFT + "\n```")).draft_communication(_context()).text


def test_circuit_opens_after_repeated_failures_and_recovers_after_the_reset() -> None:
    clock = [0.0]
    breaker = CircuitBreaker(2, 30, now=lambda: clock[0])
    transport = Scripted(ProviderError("a"), ProviderError("b"), DRAFT)
    gateway = _gateway(transport, breaker=breaker)
    for _ in range(2):
        with pytest.raises(ProviderError):
            gateway.summarize(_context())
    with pytest.raises(CircuitOpenError):
        gateway.summarize(_context())
    assert len(transport.calls) == 2  # the open circuit made no call
    clock[0] = 31
    assert gateway.draft_communication(_context()).text
    assert not breaker.is_open


def test_summary_facts_carry_their_source_event() -> None:
    raw = json.dumps({"facts": [{"text": "Result received", "sourceEventId": str(EVENT)}], "missingInformation": []})
    result = _gateway(Scripted(raw)).summarize(_context())
    assert result.facts[0].source_event_id == EVENT and result.generated_by.endswith("summary-v1")


def test_each_provider_builds_the_right_request() -> None:
    seen: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def post(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> dict[str, Any]:
        seen.append((url, headers, body))
        if "anthropic" in url:
            return {"content": [{"type": "text", "text": "{}"}], "usage": {"input_tokens": 3, "output_tokens": 2}}
        return {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}}

    for transport in (
        openai_transport("k", "m", None, 100, post),
        azure_openai_transport("k", "dep", "https://x.openai.azure.com/", "2024-10-21", 100, post),
        anthropic_transport("k", "m", None, 100, post),
    ):
        done = transport.complete("sys", "usr", timeout=1)
        assert (done.input_tokens, done.output_tokens) == (3, 2)
    assert seen[0][0] == "https://api.openai.com/v1/chat/completions" and seen[0][1]["Authorization"] == "Bearer k"
    assert seen[1][0] == "https://x.openai.azure.com/openai/deployments/dep/chat/completions?api-version=2024-10-21"
    assert seen[1][1] == {"api-key": "k"} and "model" not in seen[1][2]
    assert seen[2][0] == "https://api.anthropic.com/v1/messages" and seen[2][2]["system"] == "sys"


def test_settings_are_validated_and_the_factory_builds_a_gateway() -> None:
    template = Settings(_env_file=None, ai_provider="template")
    assert build_llm_gateway(template) is None
    ok = Settings(_env_file=None, ai_provider="anthropic", ai_model="claude", ai_api_key=SecretStr("k"))
    ok.validate_for_environment()
    gateway = build_llm_gateway(ok)
    assert gateway is not None and gateway.name == "anthropic"
    for bad in (
        {"ai_provider": "openai", "ai_model": "m"},
        {"ai_provider": "azure_openai", "ai_model": "m", "ai_api_key": SecretStr("k")},
        {"ai_provider": "nonsense", "ai_model": "m", "ai_api_key": SecretStr("k")},
    ):
        with pytest.raises(ConfigurationError):
            Settings(_env_file=None, **bad).validate_for_environment()  # type: ignore[arg-type]
