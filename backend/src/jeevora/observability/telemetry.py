"""OpenTelemetry setup (plan item P2.4): traces and metrics from the API and the worker to an OTLP collector.

Nothing global is touched: each process builds its own tracer and meter providers and hands them to the
instrumentations, so tests and processes cannot interfere with each other and telemetry stays off (no-op) by default.

What is recorded, and what deliberately is not:

* spans for every HTTP request, every database statement (SQL text with placeholders, never parameter values), each
  worker tick, gap-detection run and outbox dispatch; an outbox dispatch continues the trace of the request that queued
  the event, so one trace shows the approval in the API, its database work and the send in the worker;
* the standard HTTP metrics (latency, count by status code, which give the 4xx and 5xx rates) plus the domain metrics in
  `observability/metrics.py`;
* never request or response bodies, headers, query strings or credentials: `RedactingSpanProcessor` strips them from
  every span as it starts, as ADR 0006 does for logs. Health probes are not traced.
"""

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from opentelemetry import propagate
from opentelemetry.context import Context
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace import NoOpTracerProvider, Span, SpanKind, Status, StatusCode, Tracer
from sqlalchemy import event

from jeevora.config import Settings
from jeevora.observability import metrics

log = logging.getLogger(__name__)

_QUERY = re.compile(r"\?.*$")
_URL_ATTRIBUTES = ("url.full", "http.url", "http.target", "url.query", "http.query")
_SECRET_KEY = re.compile(r"authorization|cookie|token|password|secret|api[-_.]?key", re.IGNORECASE)
_PROBES = "health,ready,version"


class RedactingSpanProcessor(SpanProcessor):
    """Removes query strings and anything that looks like a credential from a span before it can be exported.

    Instrumentations set these attributes when the span is created, so doing it in `on_start` covers them all.
    """

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        redact_span(span)


def redact_span(span: Any) -> None:
    """Rewrites a span's query-string and credential-like attributes in place."""
    attributes = getattr(span, "attributes", None) or {}
    for key, value in list(attributes.items()):
        if key in _URL_ATTRIBUTES and isinstance(value, str):
            span.set_attribute(key, "" if key in ("url.query", "http.query") else _QUERY.sub("", value))
        elif _SECRET_KEY.search(key):
            span.set_attribute(key, "[redacted]")


def _request_hook(span: Span, scope: dict[str, Any]) -> None:
    """Runs after the ASGI instrumentation has added the URL attributes (it sets them after the span starts)."""
    redact_span(span)


def _instrument_engine(engine: Any, provider: TracerProvider) -> Any:
    """One client span per database statement. Records the statement text (bound parameters are not part of it) and
    the operation, never values. Written here because the packaged instrumentation lags SQLAlchemy releases."""
    db_tracer = provider.get_tracer("jeevora.db")
    system = engine.dialect.name

    def before(conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool) -> None:
        verb = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else "SQL"
        context._jeevora_span = db_tracer.start_span(
            verb, kind=SpanKind.CLIENT,
            attributes={"db.system": system, "db.operation": verb, "db.statement": statement[:500]},
        )  # fmt: skip

    def after(conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool) -> None:
        span = getattr(context, "_jeevora_span", None)
        if span is not None:
            span.end()

    def failed(exception_context: Any) -> None:
        span = getattr(exception_context.execution_context, "_jeevora_span", None)
        if span is not None:
            span.set_status(Status(StatusCode.ERROR, type(exception_context.original_exception).__name__))
            span.end()

    event.listen(engine, "before_cursor_execute", before)
    event.listen(engine, "after_cursor_execute", after)
    event.listen(engine, "handle_error", failed)

    def undo() -> None:
        event.remove(engine, "before_cursor_execute", before)
        event.remove(engine, "after_cursor_execute", after)
        event.remove(engine, "handle_error", failed)

    return undo


@dataclass
class Telemetry:
    """The providers of one process, and what is needed to shut them down cleanly."""

    tracer_provider: TracerProvider
    meter_provider: MeterProvider
    service_name: str
    _undo: list[Any] = field(default_factory=list)

    def shutdown(self) -> None:
        for undo in reversed(self._undo):
            try:
                undo()
            except Exception:
                log.debug("Telemetry cleanup step failed", exc_info=True)
        for provider in (self.tracer_provider, self.meter_provider):
            try:
                provider.shutdown()
            except Exception:
                log.debug("Telemetry provider shutdown failed", exc_info=True)
        metrics.install(None)
        _set_tracer(None)

    def flush(self) -> None:
        self.tracer_provider.force_flush()
        self.meter_provider.force_flush()


_tracer: Tracer = NoOpTracerProvider().get_tracer("jeevora")


def _set_tracer(tracer: Tracer | None) -> None:
    global _tracer
    _tracer = tracer if tracer is not None else NoOpTracerProvider().get_tracer("jeevora")


def tracer() -> Tracer:
    """The process's tracer: a real one after `configure_telemetry`, otherwise a no-op."""
    return _tracer


def current_traceparent() -> str | None:
    """The W3C `traceparent` of the span in progress, to store with work that continues elsewhere (the outbox)."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier.get("traceparent")


@contextmanager
def continue_trace(traceparent: str | None, name: str, attributes: dict[str, Any] | None = None) -> Iterator[Span]:
    """A span that is a child of the stored `traceparent` (or a new root when there is none)."""
    context = propagate.extract({"traceparent": traceparent}) if traceparent else None
    with tracer().start_as_current_span(name, context=context, attributes=attributes or {}) as span:
        yield span


def configure_telemetry(
    settings: Settings,
    service_name: str | None = None,
    *,
    app: Any | None = None,
    engine: Any | None = None,
    span_exporter: SpanExporter | None = None,
    metric_reader: MetricReader | None = None,
) -> Telemetry | None:
    """Builds the providers and instruments the app and database engine. Returns None when telemetry is off.

    `span_exporter` and `metric_reader` replace the OTLP ones (tests pass in-memory ones).
    """
    if not settings.otel_enabled and span_exporter is None and metric_reader is None:
        return None
    name = service_name or settings.otel_service_name
    resource = Resource.create({"service.name": name, "deployment.environment": settings.environment})

    tracer_provider = TracerProvider(
        resource=resource, sampler=ParentBased(TraceIdRatioBased(settings.otel_traces_sample_ratio))
    )
    tracer_provider.add_span_processor(RedactingSpanProcessor())  # first: it must see the span before any exporter
    if span_exporter is not None:
        tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))
    else:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        endpoint = f"{settings.otel_endpoint.rstrip('/')}/v1/traces" if settings.otel_endpoint else None
        tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))

    if metric_reader is None:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter

        endpoint = f"{settings.otel_endpoint.rstrip('/')}/v1/metrics" if settings.otel_endpoint else None
        metric_reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=endpoint),
            export_interval_millis=int(settings.otel_metric_interval_seconds * 1000),
        )
    meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])

    telemetry = Telemetry(tracer_provider, meter_provider, name)
    metrics.install(meter_provider.get_meter("jeevora"))
    _set_tracer(tracer_provider.get_tracer("jeevora"))

    if app is not None:
        FastAPIInstrumentor.instrument_app(
            app, tracer_provider=tracer_provider, meter_provider=meter_provider, excluded_urls=_PROBES,
            server_request_hook=_request_hook,
        )  # fmt: skip
        telemetry._undo.append(lambda: FastAPIInstrumentor.uninstrument_app(app))
    if engine is not None:
        telemetry._undo.append(_instrument_engine(engine, tracer_provider))
    log.info("Telemetry on for %s", name)
    return telemetry
