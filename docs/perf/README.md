# Performance baseline and proposed SLOs (plan item P2.9)

Results of `just load-baseline` (script: [scripts/load_baseline.py](../../scripts/load_baseline.py)). Each run starts a
throwaway PostgreSQL 16 container, migrates it, starts the API (2 uvicorn processes) and `jeevora-worker`, drives
8 virtual users through the whole care loop for 60 seconds, and then runs the restore drill
([infra/postgres/restore-drill.sh](../../infra/postgres/restore-drill.sh)) on the data the load created.
One virtual user loop: intake, case list, draft, approve and send, wait until the case moves, acknowledge, case
detail, timeline, analytics.

**What these numbers are.** One run on one developer laptop (18 CPUs, macOS), with the load generator, the API, the
worker and PostgreSQL all on the same machine and demo authentication. They are a baseline to compare later runs on
the same kind of machine against, **not** a capacity figure and not a production SLO. Real SLOs need traffic from the
pilot and a production-like environment.

## Results (2026-10-31, commit recorded in each JSON file)

| Run | Care loops | Requests | Errors | Throughput | p50 | p95 | p99 |
|---|---:|---:|---:|---:|---:|---:|---:|
| [inline send](baseline-2026-10-31-inline.json) (default) | 1104 | 7728 | 0 | 127.5 req/s | 38 ms | 156 ms | 231 ms |
| [worker-only send](baseline-2026-10-31-worker-only.json) (`JEEVORA_OUTBOX_INLINE_DISPATCH=false`) | 104 | 728 | 0 | 11.6 req/s | 20 ms | 51 ms | 116 ms |

Time from approval until the case has moved on (the "send" SLI):

| Run | p50 | p95 | max |
|---|---:|---:|---:|
| inline send | 0.14 s | 0.29 s | 0.61 s |
| worker-only send | 5.04 s | 5.17 s | 5.22 s |

In the worker-only run the 5 s is the worker's tick interval (`JEEVORA_OUTBOX_INTERVAL_SECONDS`); throughput there is low
only because every virtual user waits for it. Per-operation percentiles are in the JSON files. After each run:
no dead letters, no pending outbox events, and the restore drill passed (34 425 rows restored and compared in 1 s).

## Observations

- **Analytics grows with the data.** `GET /analytics/summary` had p95 187 ms with ~1100 cases against 38 ms with ~100;
  it reads every case. Fine for a pilot, to be revisited with P3.1 (analytics) before volumes grow.
- **Bugs found while measuring (fixed):** two API processes starting together both created the demo users and one
  failed its start-up (the same race affected two simultaneous first sign-ins of a user); a draft's approval was not
  atomic, so two overlapping approvals both "succeeded" and wrote duplicate audit rows, and an edit could land after
  an approval. Regression tests are in `backend/tests/integration/test_concurrency.py`.
- Reads were never the bottleneck; the slowest operations are the writes that seal the audit chain
  (`draft: approve and send`, `act: record acknowledgement`).

## Proposed starting SLOs (to confirm after the pilot)

Set generously above the baseline so they are not tripped by noise, and measured per rolling 30 days:

| SLI | Proposed objective |
|---|---|
| API availability (non-5xx responses of all requests) | 99.5% |
| API latency, reads (`GET`) | 95% under 500 ms |
| API latency, writes (`POST`/`PATCH`) | 95% under 1 s |
| Approval to delivered, with the worker running | 99% under 30 s |
| Outbox events dead-lettered | under 0.5% of events, and none older than one working day |
| Worker heartbeat | never stale for more than 3 minutes (the `GET /operations/status` rule) |
| Audit chain verification | no break, ever (any break pages) |
| Restore | the drill passes monthly; restore time recorded (1 s for ~34k rows here; production will differ) |

The alert rules in [infra/monitoring/alerts.yml](../../infra/monitoring/alerts.yml) implement these (error-budget burn, write
latency, outbox lag, dead letters, worker heartbeat, audit chain) with a runbook per alert.
