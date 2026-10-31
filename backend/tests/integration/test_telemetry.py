"""Telemetry: traces, metrics and what must never be exported (plan item P2.4)."""

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from jeevora.application.audit import verify_all_organisations
from jeevora.application.outbox_dispatcher import OutboxDispatcher
from jeevora.main import create_app
from jeevora.observability.ops_metrics import collect_ops_metrics
from jeevora.observability.telemetry import RedactingSpanProcessor, Telemetry, configure_telemetry
from jeevora.runtime import Runtime
from jeevora.workflows.worker_cycle import WorkerCycle
from tests.conftest import PASSWORD
from tests.integration.test_ai_orchestration import FlakyGateway, Mode
from tests.support import pg
from tests.support.api import Api


class Probe:
    """In-memory exporters plus helpers to read what was recorded."""

    def __init__(self, rt: Runtime, app: Any) -> None:
        self.spans = InMemorySpanExporter()
        self.reader = InMemoryMetricReader()
        telemetry = configure_telemetry(
            rt.settings, "jeevora-test", app=app, engine=rt.engine, span_exporter=self.spans, metric_reader=self.reader
        )
        assert telemetry is not None
        self.telemetry: Telemetry = telemetry

    def finished(self) -> list[ReadableSpan]:
        return list(self.spans.get_finished_spans())

    def points(self, name: str) -> list[Any]:
        data = self.reader.get_metrics_data()
        found: list[Any] = []
        for resource in data.resource_metrics if data else []:
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    if metric.name == name:
                        found.extend(metric.data.data_points)
        return found

    def names(self) -> set[str]:
        data = self.reader.get_metrics_data()
        return {m.name for r in (data.resource_metrics if data else []) for s in r.scope_metrics for m in s.metrics}

    def value(self, name: str, **attrs: str) -> float:
        """The summed value (counter or gauge) or count (histogram) of the points whose labels include `attrs`."""
        total = 0.0
        for p in self.points(name):
            if all(p.attributes.get(k) == v for k, v in attrs.items()):
                total += getattr(p, "value", None) if hasattr(p, "value") else p.count
        return total


@pytest.fixture
def probe(rt: Runtime) -> Iterator[tuple[Probe, TestClient]]:
    rt.settings.outbox_inline_dispatch = False
    app = create_app(runtime=rt)
    p = Probe(rt, app)
    with TestClient(app) as client:
        yield p, client
    p.telemetry.shutdown()


def _approved(api: Api, patient: str) -> tuple[str, str]:
    cid = api.new_case(patient, f"EVT-{patient}")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    api.post(f"/api/v1/drafts/{draft['id']}/approve", "coordinator1")
    return cid, str(draft["id"])


def test_telemetry_is_off_by_default(client: TestClient) -> None:
    assert client.app.state.telemetry is None  # type: ignore[attr-defined]


def test_one_trace_shows_the_request_its_database_work_and_the_worker(rt: Runtime, probe: Any) -> None:
    p, client = probe
    _approved(Api(client), "SYN-TEL-100")
    OutboxDispatcher(rt).run_once()
    spans = p.finished()

    server = next(s for s in spans if s.name == "POST /api/v1/drafts/{draft_id}/approve")
    trace_id = server.context.trace_id
    in_trace = [s for s in spans if s.context.trace_id == trace_id]
    assert any(s.attributes and s.attributes.get("db.system") for s in in_trace), (
        "database spans join the request's trace"
    )
    dispatch = next(s for s in spans if s.name == "outbox.dispatch")
    assert dispatch.context.trace_id == trace_id, "the worker continues the request's trace"
    assert dispatch.parent is not None and dispatch.parent.span_id == server.context.span_id
    assert dispatch.attributes["outbox.outcome"] == "done"  # type: ignore[index]


def test_nothing_sensitive_leaves_the_process(rt: Runtime, probe: Any) -> None:
    p, client = probe
    api = Api(client)
    api.get("/api/v1/cases?size=5&secret=hunter2-query", "coordinator1")
    _approved(api, "SYN-TEL-200")
    OutboxDispatcher(rt).run_once()
    api.c.get("/health")
    api.c.get("/ready")
    spans = p.finished()
    assert spans
    blob = " ".join(f"{k}={v}" for s in spans for k, v in (s.attributes or {}).items())
    assert "hunter2-query" not in blob and "secret=" not in blob, "query strings are removed"
    assert PASSWORD not in blob and "Basic " not in blob, "credentials are never recorded"
    assert "SYN-TEL-200" not in blob, "no patient identifier reaches a span (SQL carries placeholders, not values)"
    assert not [s for s in spans if s.name in ("GET /health", "GET /ready")], "probes are not traced"


def test_the_span_processor_redacts_query_strings_and_credentials() -> None:
    class FakeSpan:
        def __init__(self, attributes: dict[str, Any]) -> None:
            self.attributes = attributes

        def set_attribute(self, key: str, value: Any) -> None:
            self.attributes[key] = value

    span = FakeSpan(
        {
            "url.full": "http://h/api/v1/cases?q=SYN-1&x=2",
            "http.target": "/api/v1/cases?q=SYN-1",
            "url.query": "q=SYN-1",
            "http.request.header.authorization": "Basic abc",
            "app.api_key": "k",
            "http.route": "/api/v1/cases",
        }
    )
    RedactingSpanProcessor().on_start(span)  # type: ignore[arg-type]
    assert span.attributes["url.full"] == "http://h/api/v1/cases"
    assert span.attributes["http.target"] == "/api/v1/cases" and span.attributes["url.query"] == ""
    assert span.attributes["http.request.header.authorization"] == "[redacted]"
    assert span.attributes["app.api_key"] == "[redacted]"
    assert span.attributes["http.route"] == "/api/v1/cases"


def test_http_metrics_give_the_error_rates(rt: Runtime, probe: Any) -> None:
    p, client = probe
    api = Api(client)
    api.get("/api/v1/cases", "coordinator1")
    api.get("/api/v1/cases/not-a-uuid", "coordinator1", 400)
    api.get("/api/v1/operations/status", "coordinator1", 403)
    assert any(n.startswith("http.server") for n in p.names()), p.names()
    assert p.value("jeevora.access.denied", status="403") == 1


def test_domain_metrics_follow_the_care_loop(rt: Runtime, probe: Any) -> None:
    p, client = probe
    api = Api(client)
    cid, _ = _approved(api, "SYN-TEL-300")
    assert p.value("jeevora.ai.requests", outcome="ok", kind="draft") == 1
    OutboxDispatcher(rt).run_once()
    assert p.value("jeevora.outbox.processed", outcome="done") == 1
    assert p.value("jeevora.outbox.dispatch.duration", outcome="done") == 1  # one observation
    assert p.value("jeevora.case.transition.duration", **{"from": "NOTIFICATION_PENDING"}) >= 1
    api.act(cid, "coordinator1", {"action": "RECORD_ACKNOWLEDGEMENT", "reference": "ack:telemetry"})
    assert p.value("jeevora.case.transition.duration", **{"from": "ACKNOWLEDGEMENT_PENDING"}) >= 1


def test_ai_outcomes_are_counted_by_kind_of_degradation(rt: Runtime, probe: Any) -> None:
    p, client = probe
    api = Api(client)
    gateway = FlakyGateway()
    gateway.mode = Mode.THROW
    rt.gateways["flaky"] = gateway
    rt.settings.ai_provider = "flaky"
    cid = api.new_case("SYN-TEL-350", "EVT-TEL-350")
    api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    assert p.value("jeevora.ai.requests", outcome="provider_error", kind="draft") == 1
    api.post("/api/v1/operations/flags/AI_ASSISTANCE", "admin1", {"enabled": False, "reason": "incident"})
    api.post(f"/api/v1/cases/{cid}/ai-summary", "coordinator1")
    assert p.value("jeevora.ai.requests", outcome="disabled", kind="summary") == 1


def test_the_worker_refreshes_queue_overdue_and_health_gauges(rt: Runtime, probe: Any) -> None:
    p, client = probe
    api = Api(client)
    cid, _ = _approved(api, "SYN-TEL-400")  # approved, send still queued
    collect_ops_metrics(rt)
    assert p.value("jeevora.outbox.events", status="PENDING") == 1
    assert p.value("jeevora.outbox.events", status="DEAD_LETTER") == 0  # every status is written, empty ones as 0
    assert p.value("jeevora.cases.open", state="NOTIFICATION_PENDING") == 1
    rt.clock.set_offset(timedelta(minutes=10))
    collect_ops_metrics(rt)
    assert p.points("jeevora.outbox.oldest.pending.age")[-1].value >= 600

    summary = WorkerCycle(rt, "w-tel").tick()  # sends, beats, verifies the chain
    assert summary["outbox"]["done"] == 1
    assert p.value("jeevora.worker.ticks") == 1
    assert p.value("jeevora.audit.chain.ok") == 1 and p.value("jeevora.audit.verifications", result="ok") >= 1
    rt.clock.set_offset(timedelta(days=30))
    collect_ops_metrics(rt)
    assert p.value("jeevora.cases.overdue", state="ACKNOWLEDGEMENT_PENDING") == 1
    assert uuid.UUID(cid)


def test_a_broken_audit_chain_is_reported_as_zero(rt: Runtime, probe: Any) -> None:
    p, client = probe
    _approved(Api(client), "SYN-TEL-500")
    OutboxDispatcher(rt).run_once()
    verify_all_organisations(rt)
    assert p.value("jeevora.audit.chain.ok") == 1
    from sqlalchemy import text

    # Simulate tampering the way a test can: the database refuses edits, so break the stored head instead.
    owner = pg.admin_engine(str(rt.engine.url.database)) if pg.enabled() else rt.engine  # the app role cannot
    with owner.begin() as conn:
        conn.execute(text("UPDATE audit_chain_head SET last_hash = :h"), {"h": "f" * 64})
    verify_all_organisations(rt)
    assert p.value("jeevora.audit.chain.ok") == 0 and p.value("jeevora.audit.verifications", result="broken") >= 1
