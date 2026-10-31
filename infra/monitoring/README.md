# Monitoring: telemetry, alerts and runbooks (plan items P2.4, P2.5)

What is measured, where it goes, which alerts watch it and what to do when one fires. Rules:
[alerts.yml](alerts.yml); their tests: [alerts.test.yml](alerts.test.yml); collector: [otel-collector.yaml](otel-collector.yaml);
local stack: [compose.yml](compose.yml). Design of the telemetry itself: `backend/src/jeevora/observability/` and
docs/ARCHITECTURE.md section 11.

## How it fits together

```
API ─┐   OTLP/HTTP   ┌────────────────┐  scrape   ┌────────────┐   alerts   ┌──────────────┐
     ├──────────────►│ OpenTelemetry  ├──────────►│ Prometheus ├───────────►│ Alertmanager │ (or Azure Monitor action groups)
Worker┘  traces +    │ Collector      │  metrics  │ + rules    │            └──────────────┘
         metrics     └──────┬─────────┘
                            └─► traces to Tempo / Jaeger / Azure Monitor (collector pipeline `traces`)
```

Turn it on with `JEEVORA_OTEL_ENABLED=true` and `JEEVORA_OTEL_ENDPOINT=http://<collector>:4318` on the API and the
worker (`.env.production.example`). Off, nothing is exported and the instruments cost nothing.

**Privacy.** Spans and metrics never carry patient identifiers, user names, request bodies, headers, credentials or
query strings: a span processor strips them (tested in `tests/integration/test_telemetry.py`), SQL is recorded with
placeholders only, health probes are not traced and metric labels are fixed vocabularies. Metrics are summed across
organisations; there is no per-organisation label.

**One trace per request.** The API's request span, its database statements and the worker's `outbox.dispatch` span share
a trace: the request's W3C trace context is stored on the outbox event and the worker continues it. The request's
`X-Correlation-Id` is also stored and appears on the worker's case events and logs.

## Metrics

| Metric (Prometheus name) | Type | Emitted by | Labels | Meaning |
|---|---|---|---|---|
| `http_server_duration_milliseconds_*` | histogram | API | `http_status_code`, `http_method`, `http_target` (route) | request latency and the 4xx/5xx rates |
| `jeevora_case_transition_duration_seconds_*` | histogram | API, worker | `from`, `to` | time a case spent in a state before it moved |
| `jeevora_outbox_processed_total` | counter | worker, API (inline) | `outcome` | done, discarded, retried, dead_lettered, deferred |
| `jeevora_outbox_dispatch_duration_seconds_*` | histogram | worker, API | `outcome` | time to handle one outbox event |
| `jeevora_ai_requests_total` | counter | API | `outcome`, `kind` | ok, provider_error, consent, disabled |
| `jeevora_access_denied_total` | counter | API | `status` | 401 and 403 responses |
| `jeevora_worker_ticks_total` | counter | worker | | completed loops; stops growing when the worker stalls |
| `jeevora_audit_verifications_total` | counter | worker | `result` | ok or broken runs |
| `jeevora_outbox_events` | gauge | worker | `status` | events per status (every status is written, empties as 0) |
| `jeevora_outbox_oldest_pending_age_seconds` | gauge | worker | | outbox lag |
| `jeevora_cases_open`, `jeevora_cases_overdue` | gauge | worker | `state` | open and overdue cases per state |
| `jeevora_audit_chain_ok` | gauge | worker | | 1 while every chain verifies, 0 after a break |

Gauges come from the database through the worker (every `JEEVORA_METRICS_COLLECT_SECONDS`, default 30). With several
worker replicas each reports the same number, so the rules aggregate with `max`.

## Alerts and SLOs

| Alert | Severity | Fires when | Protects |
|---|---|---|---|
| [JeevoraErrorBudgetFastBurn](#jeevoraerrorbudgetfastburn) | critical | 5xx over 7.2% for the last hour and 5 minutes | availability SLO 99.5% |
| [JeevoraErrorBudgetSlowBurn](#jeevoraerrorbudgetslowburn) | warning | 5xx over 3% for 6 hours and 30 minutes | availability SLO |
| [JeevoraWriteLatencyHigh](#jeevorawritelatencyhigh) | warning | write p95 over 1 s for 15 minutes | write latency SLO |
| [JeevoraWorkerStalled](#jeevoraworkerstalled) | critical | no worker loop for 5 minutes (or no worker at all) | deadlines, escalations, sends |
| [JeevoraOutboxLagging](#jeevoraoutboxlagging) | warning | oldest queued send older than 60 s for 5 minutes | send SLO (30 s) |
| [JeevoraDeadLetters](#jeevoradeadletters) | warning | any dead-lettered event for 5 minutes | integration failures not left unattended |
| [JeevoraOverdueQueueGrowing](#jeevoraoverduequeuegrowing) | warning | over 25 overdue cases and rising for 30 minutes | the care loop itself |
| [JeevoraAuditChainBroken](#jeevoraauditchainbroken) | critical | any chain failed verification | tamper evidence |
| [JeevoraAuditVerificationMissing](#jeevoraauditverificationmissing) | warning | no verification for 3 hours | tamper evidence |
| [JeevoraRepeatedDenials](#jeevorarepeateddenials) | warning | over 30 refused requests a minute for 5 minutes | access control |
| [JeevoraAiDegraded](#jeevoraaidegraded) | warning | over 20% of provider calls fail (at least 5) for 10 minutes | AI assistance |

Thresholds are starting points set from the baseline in [docs/perf](../../docs/perf/README.md); tune them after the pilot.
Severity `critical` should page; `warning` goes to the team channel.

## Run it locally

```
just monitoring-up                      # collector on :4318, Prometheus on :9090 (Alerts tab)
JEEVORA_OTEL_ENABLED=true JEEVORA_OTEL_ENDPOINT=http://localhost:4318 ...   # API and worker
just alerts-test                        # promtool: lint the rules and run the unit tests (no stack needed)
just alerts-drill                       # live drill: real failures, real alerts, throwaway stack
```

The unit tests ([alerts.test.yml](alerts.test.yml)) simulate the metric series of each failure and assert the alert
fires with the right labels and text, and that healthy series (and a cleared backlog, occasional AI errors, a
deliberately switched-off AI) stay quiet. The live drill proves the whole path, from process to collector to Prometheus.

### Drill result (2026-10-31, laptop, `for:` shortened to 10 s)

| Step | Result |
|---|---|
| Healthy system with traffic | no alert |
| Worker frozen (SIGSTOP) | JeevoraWorkerStalled fired after 40 s, cleared 10 s after resume |
| Outbox event set to dead letter | JeevoraDeadLetters fired after 24 s, cleared 10 s after it was restored |
| Audit chain head corrupted | JeevoraAuditChainBroken fired after 16 s, cleared 20 s after it was restored |

## On Azure

The rules are plain Prometheus rules, so they load into **Azure Monitor managed Prometheus** (rule groups) unchanged,
with the collector pushing metrics there (or to Application Insights via its OTLP ingestion); action groups replace
Alertmanager. Nothing here was deployed to Azure (see docs/IMPLEMENTATION_STATUS.md).

## Runbook

Every first step starts with `GET /api/v1/operations/status` as an administrator: worker heartbeats, outbox counts and
lag, dead letters and a plain list of problems.

### JeevoraErrorBudgetFastBurn
**Meaning.** More than 7.2% of API requests fail with 5xx. **Look at.** Correlation IDs of failing requests in the logs
(every error body carries `correlationId`), the trace of one failing request, `/ready` (database), recent deploys.
**Do.** If it follows a release, roll back (`just prod-rollback`; migrations are expand-only, so the previous image works).
If the database is the cause, check connections and `statement_timeout` (`JEEVORA_DB_*`).

### JeevoraErrorBudgetSlowBurn
**Meaning.** A steady 3% or more of requests fail. **Look at.** Which route (`http_target`) and status code carry it;
usually one failing dependency or one bad client. **Do.** Fix forward in the next release; page only if it grows.

### JeevoraWriteLatencyHigh
**Meaning.** Writes are slower than one second at the 95th percentile. **Look at.** The slowest spans (writes seal the
audit chain, so database time dominates), database CPU, lock waits, and `GET /analytics/summary` if the data grew
(it reads every case; see docs/perf). **Do.** Scale the database, or the API replicas if CPU bound.

### JeevoraWorkerStalled
**Meaning.** No `jeevora-worker` loop completed for five minutes, or none exists. Deadlines, escalations and notification
sends are not running. **Look at.** The worker deployment (crash loop, out of memory), its logs, the last heartbeat in
`/operations/status`, database reachability from the worker. **Do.** Restart or redeploy the worker; sends and escalations
catch up on their own (the outbox keeps every approved send). Cases are never altered while it is down.

### JeevoraOutboxLagging
**Meaning.** Approved notifications are queued and not going out. **Look at.** Is the worker alive (above)? Is the
`OUTBOUND_SENDS` flag off (`GET /operations/flags`)? Held sends do not count as lag, so the flag is not the cause; look
for a failing channel provider (retries show as `jeevora_outbox_processed_total{outcome="retried"}`).
**Do.** Fix the provider; nothing is lost, events retry with backoff and dead-letter after five attempts.

### JeevoraDeadLetters
**Meaning.** A send used all its retries; a patient was not notified by the system. **Look at.**
`GET /operations/integration-failures` for the case, the last error and the correlation ID. **Do.** Fix the cause, then
replay (`POST /operations/integration-failures/{id}/replay`) or, if a person has already reached the patient, discard with
the reason. Both are audited. Until handled the case stays in `NOTIFICATION_PENDING` and will escalate when overdue.

### JeevoraOverdueQueueGrowing
**Meaning.** More cases pass their due time than are cleared. **Look at.** `jeevora_cases_overdue` by `state` to see
where it piles up, ownership (unassigned cases), escalation tasks, and whether the worker is running. **Do.** Rebalance
ownership, check the escalation ladder reaches a person who is available, add capacity.

### JeevoraAuditChainBroken
**Meaning.** The audit hash chain failed verification for some organisation: rows were altered, removed or re-ordered,
or the chain key changed. **Treat as a security incident.** **Look at.** The worker log line `AUDIT_CHAIN_BROKEN` (first
broken sequence and the problem), `just audit-verify` against the database, recent restores or key rotations.
**Do.** Preserve the database and logs, restrict access, then investigate before changing anything; a legitimate restore
from backup is verified by the restore drill (docs/RESTORE_DRILL.md). Do not "fix" the chain.

### JeevoraAuditVerificationMissing
**Meaning.** The hourly verification has not run for three hours, so a break would go unnoticed. **Look at.** The worker
(usually also JeevoraWorkerStalled) and its log for verification errors. **Do.** Restore the worker; run `just audit-verify`
by hand meanwhile.

### JeevoraRepeatedDenials
**Meaning.** Sustained 401 or 403 responses (more than 30 a minute). **Look at.** `jeevora_access_denied_total` by
`status`; 401 usually an expired or misconfigured client credential, 403 a client calling something its role may not do or
someone probing. Each 403 is audited as `ACCESS_DENIED` with the user and path. **Do.** Fix or rotate the client; if it
looks like probing, block at the WAF (infra/azure/frontdoor-waf.bicep) and review the audit trail for that user.

### JeevoraAiDegraded
**Meaning.** The model provider fails or its output is rejected for over 20% of requests. Drafts still work: the
deterministic template is used and is labelled. **Look at.** The provider's status, the worker or API log for
`AI provider failed`. **Do.** Wait it out, or switch AI off for the organisation (`POST /operations/flags/AI_ASSISTANCE`,
audited). Deliberate switch-off and missing consent are not counted as degradation.
