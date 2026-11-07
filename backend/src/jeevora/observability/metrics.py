"""The metrics Jeevora emits (plan item P2.4). Names are the contract the alert rules in `infra/monitoring/` depend on.

Instruments come from whichever meter provider `configure_telemetry` installed; until then (and in every process that
leaves telemetry off) they are no-ops, so call sites never check whether telemetry is on. No metric carries a patient
identifier, a user name or free text: labels are fixed vocabularies (states, outcomes, status codes).

Prometheus sees these as `jeevora_<name>` with dots turned into underscores, `_total` on counters and `_seconds` on
second-valued instruments.
"""

from opentelemetry.metrics import Meter, NoOpMeterProvider


class Instruments:
    def __init__(self, meter: Meter) -> None:
        # -- recorded where the thing happens (API or worker)
        self.transition_seconds = meter.create_histogram(
            "jeevora.case.transition.duration", unit="s",
            description="Time a case spent in a state before it moved on (labels: from, to)",
        )  # fmt: skip
        self.ai_requests = meter.create_counter(
            "jeevora.ai.requests",
            description="AI summaries and drafts by outcome: ok, provider_error, consent, disabled",
        )
        self.access_denied = meter.create_counter(
            "jeevora.access.denied", description="Requests refused for authentication (401) or authorisation (403)"
        )
        self.ai_tokens = meter.create_counter(
            "jeevora.ai.tokens", description="Model tokens used (labels: provider, direction input|output)"
        )
        self.ai_provider_seconds = meter.create_histogram(
            "jeevora.ai.provider.duration", unit="s", description="Time of one model provider call (label: provider)"
        )
        self.ai_circuit_opened = meter.create_counter(
            "jeevora.ai.circuit.opened", description="Times the model provider circuit breaker opened"
        )
        self.outbox_processed = meter.create_counter(
            "jeevora.outbox.processed",
            description="Outbox events by outcome: done, discarded, retried, dead_lettered, deferred",
        )
        self.outbox_send_seconds = meter.create_histogram(
            "jeevora.outbox.dispatch.duration", unit="s", description="Time to handle one outbox event"
        )
        self.worker_ticks = meter.create_counter(
            "jeevora.worker.ticks", description="Completed worker loops; it stops growing when the worker stalls"
        )
        self.audit_verifications = meter.create_counter(
            "jeevora.audit.verifications", description="Audit-chain verification runs by result: ok, broken"
        )
        # -- refreshed by the worker from the database (observability/ops_metrics.py)
        self.outbox_events = meter.create_gauge(
            "jeevora.outbox.events", description="Outbox events by status, all organisations"
        )
        self.outbox_oldest_pending = meter.create_gauge(
            "jeevora.outbox.oldest.pending.age", unit="s", description="Age of the oldest pending outbox event"
        )
        self.open_cases = meter.create_gauge("jeevora.cases.open", description="Open cases by state")
        self.overdue_cases = meter.create_gauge(
            "jeevora.cases.overdue", description="Open cases past their next-action due time, by state"
        )
        self.audit_chain_ok = meter.create_gauge(
            "jeevora.audit.chain.ok", description="1 while every organisation's audit chain verified, 0 after a break"
        )


_current = Instruments(NoOpMeterProvider().get_meter("jeevora"))


def instruments() -> Instruments:
    return _current


def install(meter: Meter | None) -> None:
    """Points the instruments at a real meter (or, with None, back at the no-op one)."""
    global _current
    _current = Instruments(meter if meter is not None else NoOpMeterProvider().get_meter("jeevora"))
