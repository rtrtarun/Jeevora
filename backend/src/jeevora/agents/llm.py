import json
import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from jeevora.agents.circuit import CircuitBreaker
from jeevora.agents.prompts import CATALOGUE, Prompt
from jeevora.agents.transports import ProviderError, TransientProviderError, Transport
from jeevora.agents.types import CaseContext, DraftResult, Fact, SummaryResult
from jeevora.observability.metrics import instruments

log = logging.getLogger(__name__)


class _FactOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=300)
    source_event_id: uuid.UUID = Field(alias="sourceEventId")


class _SummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    facts: list[_FactOut] = Field(max_length=50)
    missing_information: list[str] = Field(default_factory=list, max_length=20, alias="missingInformation")


class _DraftOut(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    text: str = Field(min_length=1, max_length=2000)
    supporting_facts: list[_FactOut] = Field(default_factory=list, max_length=10, alias="supportingFacts")
    missing_information: list[str] = Field(default_factory=list, max_length=20, alias="missingInformation")


class LlmGateway:
    """A `ModelGateway` over a hosted model. Provider-specific HTTP lives in the `Transport`; everything here is the
    same for every provider: minimised context in, schema-checked JSON out, bounded retries, a circuit breaker.

    Failures raise; `AiOrchestrator` turns any exception (or output that fails its grounding checks) into the
    deterministic template, so an outage degrades the feature, never the workflow.
    """

    def __init__(
        self,
        name: str,
        model: str,
        transport: Transport,
        *,
        timeout_seconds: float = 10,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
        breaker: CircuitBreaker | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.name = name
        self._model = model
        self._transport = transport
        self._timeout = timeout_seconds
        self._retries = max_retries
        self._backoff = backoff_seconds
        self._breaker = breaker or CircuitBreaker(5, 60)
        self._sleep = sleep

    def summarize(self, context: CaseContext) -> SummaryResult:
        prompt = CATALOGUE["summary"]
        raw = self._call(prompt, context)
        out = self._parse(_SummaryOut, raw)
        return SummaryResult(
            facts=[Fact(text=f.text, source_event_id=f.source_event_id) for f in out.facts],
            missing_information=out.missing_information,
            generated_by=self._label(prompt),
        )

    def draft_communication(self, context: CaseContext) -> DraftResult:
        prompt = CATALOGUE["draft"]
        raw = self._call(prompt, context)
        out = self._parse(_DraftOut, raw)
        return DraftResult(
            channel="SMS_SIMULATED",
            text=out.text.strip(),
            supporting_facts=[Fact(text=f.text, source_event_id=f.source_event_id) for f in out.supporting_facts],
            missing_information=out.missing_information,
            generated_by=self._label(prompt),
        )

    def _label(self, prompt: Prompt) -> str:
        # Recorded on each draft (column is 60 chars, the fallback suffix needs room).
        return f"{self.name}:{self._model[:20]}:{prompt.label}"

    def _call(self, prompt: Prompt, context: CaseContext) -> str:
        self._breaker.before_call()
        user = json.dumps(_context_payload(context), separators=(",", ":"))
        attempt = 0
        while True:
            started = time.monotonic()
            try:
                completion = self._transport.complete(prompt.system, user, timeout=self._timeout)
            except ProviderError as e:
                instruments().ai_provider_seconds.record(time.monotonic() - started, {"provider": self.name})
                if isinstance(e, TransientProviderError) and attempt < self._retries:
                    self._sleep(min(self._backoff * 2**attempt, 8))
                    attempt += 1
                    continue
                self._fail()
                raise
            instruments().ai_provider_seconds.record(time.monotonic() - started, {"provider": self.name})
            tokens = instruments().ai_tokens
            tokens.add(completion.input_tokens, {"provider": self.name, "direction": "input"})
            tokens.add(completion.output_tokens, {"provider": self.name, "direction": "output"})
            self._breaker.record_success()
            return completion.text

    def _parse[T: BaseModel](self, model: type[T], raw: str) -> T:
        text = raw.strip()
        if text.startswith("```"):
            text = text.strip("`").removeprefix("json").strip()
        try:
            return model.model_validate_json(text)
        except ValidationError:
            # A model that cannot follow the schema counts against the breaker like an outage.
            self._fail()
            raise ValueError("provider output does not match the schema") from None

    def _fail(self) -> None:
        was_open = self._breaker.is_open
        self._breaker.record_failure()
        if self._breaker.is_open and not was_open:
            instruments().ai_circuit_opened.add(1, {"provider": self.name})
            log.warning("AI provider circuit opened: %s", self.name)


def _context_payload(c: CaseContext) -> dict[str, Any]:
    """Allowlisted structured facts only: no free text, no owner or user identity."""
    return {
        "caseReference": c.synthetic_patient_id,
        "resultCategory": c.result_category,
        "status": str(c.status),
        "pathway": str(c.pathway) if c.pathway else None,
        "receivedAt": c.received_at.isoformat(),
        "ownerAssigned": c.owner_id is not None,
        "nextActionDueAt": c.next_action_due_at.isoformat() if c.next_action_due_at else None,
        "events": [
            {"id": str(e.id), "type": e.event_type, "at": e.at.isoformat(), "toStatus": e.to_status} for e in c.events
        ],
        "evidencePresent": [str(t) for t in c.evidence_present],
        "evidenceMissing": [str(t) for t in c.evidence_missing],
    }
