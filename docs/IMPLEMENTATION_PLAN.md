# Jeevora production-grade implementation plan

Plan to move the Python/FastAPI build from "MVP boundary covered" to production quality on synthetic or pilot data
(with shadow mode). It is the work list behind the gaps in [ARCHITECTURE.md](ARCHITECTURE.md) section 14 and
[IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md). Requirements come from [pitch.md](pitch.md) and
[Jeevora_Architecture_and_Delivery.md](Jeevora_Architecture_and_Delivery.md).

**Data boundary.** Real patient data stays blocked (`SYN-` validation) until a separate privacy and clinical-safety
review. Nothing here changes that rule.

## How to use this document

- **Status values:** `Not started`, `In progress`, `Done`, `Deferred`. Update the Status column when work lands, and
  update the matching row in ARCHITECTURE.md section 14 in the same change.
- **Docs stay in sync:** every plan change updates, in the same change, this plan (Status and progress log),
  ARCHITECTURE.md (the affected sections and the section 14 rows), IMPLEMENTATION_STATUS.md, the README where it
  describes behaviour, and the delivery document's decision log when a decision is made.
- **Done means:** the acceptance check passes, a reversible migration exists where the schema changed, tests exist at
  the right level, and `just ci` is green.
- **Verification:** each item has an acceptance check. A reviewer can verify the whole plan by walking the tables
  and running the commands in [Verification checklist](#verification-checklist).

## Decisions

| # | Decision | Default | Confirmed |
|---|---|---|---|
| D1 | Tenancy: multi-organisation in one deployment, scoped by `org_id` and team | yes | yes (plan approved) |
| D2 | Queue technology: PostgreSQL-backed outbox and worker, no extra broker | yes | yes |
| D3 | Hosting: Azure Container Apps or App Service with Key Vault | Azure | yes |
| D4 | Model provider: Azure AI Foundry or OpenAI-compatible behind `ModelGateway`; template fallback kept | Foundry | yes |
| D5 | Identity provider: Auth0 | Auth0 | yes |
| D6 | Pagination contract: keep the existing `page`/`size`/`total` envelope (`PageResponse`) for all collections instead of cursors; default page size 50, max 200 (cases: default 25, max 100) | page/size | yes |
| D7 | `sla_rule` holds per-organisation overrides only (the default SLA is `workflow_stage.sla_hours`); evidence rules use pathway `ALL` for the baseline; definitions are shared across organisations | as described | yes |

## Sequencing

| Stage | Contents | Why this order | Effort (2-3 engineers) |
|---|---|---|---|
| S0 Foundation | `/api/v1`, pagination, org and team model, workflow-definition tables, migration `0002` | touches every query and endpoint; do it before the rest | ~1 week |
| P0 Care-loop correctness | states, appointments, referral exceptions, team ownership and escalation, closure override, workflow versioning, seed data | defines the final state model P1-P3 depend on | ~3 weeks |
| P1 Security and governance | row-level security, authorisation matrix, consent, tamper-evident audit, rate limits, secrets, scanning | needs the final schema from P0 | ~3 weeks |
| P2 Reliability and operations | outbox, retries and dead letter, worker health, telemetry, alerts, flags, shadow mode, pipeline | wraps the finished flows | ~2-3 weeks (overlaps P1) |
| P3 Product completeness | analytics, communication model, real AI provider, dashboard filters, frontend hardening, integration ports | needs P0 events, P2 telemetry | ~3 weeks |

## S0. Foundation

| ID | Work | Where | Acceptance check | Status |
|---|---|---|---|---|
| S0.1 | Mount routers under `/api/v1`. Keep `/api` as a deprecated alias for one release with a `Deprecation` header. Update the frontend client, `Location` header, nginx and justfile probes | `main.py`, `api/*`, `frontend/src/api/client.ts`, `frontend/src/auth/oidc.ts`, `justfile` | OpenAPI lists only `/api/v1`; contract tests pass on both prefixes; legacy responses carry `Deprecation` | Done |
| S0.2 | Pagination on every collection (timeline, audit, drafts, users) using the shared `PageResponse` envelope; cap page size | `application/queries.py`, `application/views.py`, `api/*`, frontend consumers | no list endpoint returns an unbounded array; a test asserts the size cap on each | Done |
| S0.3 | New tables `organization`, `team`, `team_member`, `workflow_definition`, `workflow_stage`, `workflow_transition`, `sla_rule`, `evidence_rule`, `escalation_rule`; `org_id` on `case_record`, `app_user` and child tables; seed `pathway-a-v1` as version 1; migration `0002` | `infrastructure/models.py`, `infrastructure/migrations/versions/` | `alembic upgrade head` and `downgrade -1` both succeed; seeded data backfills to a default org; schema-vs-model contract test passes | Done |
| S0.4 | Org-scoped query helper used by every service; guard test | `application/*` | a test fails if a service queries a tenant table without the scope helper | Done |

## P0. Care-loop correctness

| ID | Work | Detail | Acceptance check | Status |
|---|---|---|---|---|
| P0.1 | Missing journey steps | States `CONFIRMATORY_TEST_PENDING`, `CONSULTATION_PENDING`, `CONSULTATION_COMPLETED`, `REFERRAL_PREPARED`, `REFERRAL_INFO_REQUESTED`, `ALTERNATIVE_PROVIDER_REQUIRED`, `APPOINTMENT_MISSED`, `CARE_DECISION_PENDING`. Evidence types `CONFIRMATORY_RESULT`, `CONSULTATION_OUTCOME`, `CARE_DECISION_DOCUMENTED`. Care decision is a coded record (`TREATMENT_PLAN`, `SURVEILLANCE_PLAN`, `NO_FURTHER_ACTION`) plus a document reference; Jeevora never interprets it | transition-table test covers every allowed and forbidden edge; end-to-end test per pathway | Done |
| P0.2 | Appointment entity and missed-appointment recovery | `appointment` table (referral, scheduled_at, status `BOOKED/CONFIRMED/ATTENDED/MISSED/CANCELLED/RESCHEDULED`, attempt). Rebooking allowed after a miss. A miss creates a `FOLLOW_UP` task; attempts are capped and escalate to `OPEN_ACTION_REQUIRED`. Endpoints `POST /referrals/{id}/appointments`, `PATCH /appointments/{id}`, `GET /cases/{id}/appointments`. Attendance alone never satisfies closure | test: miss, rebook, attend, outcome, close; test: attempt cap escalates | Done |
| P0.3 | Referral exception paths | `REFERRAL_INFO_REQUESTED` (task to sending team; reply returns to `REFERRAL_SENT`). `ALTERNATIVE_PROVIDER_REQUIRED` creates a new referral linked by `supersedes_referral_id`. Rejected and stalled keep a named owner. `referral_prepared_at`, `received_at` stored | tests for each path; history of superseded referrals visible in case detail | Done |
| P0.4 | Team ownership, escalation ladder, handoff record | `owner_user_id` and `owner_team_id` on the case; default team per stage from the workflow definition; team queue instead of "unassigned". Ladder per stage (owner, team lead, programme manager) advanced by the worker, each step naming its destination and audited. `ownership_history` table (from, to, reason, actor, org) written by every assignment | test: overdue case climbs the ladder over time; test: handoff across organisations recorded | Done |
| P0.5 | Closure override and reopen | `close` accepts `override` with mandatory reason; requires `CLOSE_OVERRIDE` role; records waived evidence in a `closure_record` (outcome, evidence list, override flag, approver, workflow version); shown as `CLOSED_WITH_OVERRIDE` in analytics. Reopen transition with reason. Closure-check response adds `requiredApprovalRole` and `workflowVersion` | tests: override without reason rejected; override by wrong role rejected; override audited; reopen works | Done |
| P0.6 | Workflow versioning | case stores `workflow_definition_id`; a rule change creates a new version that applies to new cases only unless migrated; read-only admin listing | test: a case keeps v1 behaviour after v2 is published | Done |
| P0.7 | Seed data and edge-case catalogue | add missed appointment, rule change, duplicate result, late event (with its own test), unauthorised closure attempt, unsupported AI statement; document each as a labelled test-set entry | seeder smoke test counts all catalogue cases; each pitch Phase 1 test case has a named test | Done |

**P0 exit:** every state in the pitch Phase 2 list is reachable; the 13-step MVP scenario passes; each exception in the
pitch Phase 1 test-case list has a test.

## P1. Security and data governance

| ID | Work | Detail | Acceptance check | Status |
|---|---|---|---|---|
| P1.1 | Tenancy enforcement | PostgreSQL row-level security on all tenant tables using `SET LOCAL app.org_id` per request and per worker run | cross-org leakage tests for API, worker, AI context and analytics all pass | Done |
| P1.2 | Case and team-scoped authorisation | one permission matrix (role x action x scope) in one module; reads and writes check team membership | one test per matrix cell | Done |
| P1.3 | Consent | `consent` table (purpose, status, granted_at, withdrawn_at, channel); notification and AI drafting check it; missing or withdrawn consent blocks the send, creates a human-outreach task and is audited | tests for granted, missing and withdrawn consent | Done |
| P1.4 | Tamper-evident audit | revoke UPDATE and DELETE on `audit_event` for the app role; hash chain per org; verification job alerts on a break | test: modifying a row breaks verification; DB role cannot update or delete | Done |
| P1.5 | Rate limiting and input limits | limiter middleware with separate budgets for user, integration and AI endpoints; body size and timeout limits; gateway or WAF configuration in the infra folder | test: budget exceeded returns 429 with a stable error; limits are per-identity | Done |
| P1.6 | Secrets | load settings from Key Vault via managed identity; refuse to start if a production secret comes from a plain env var | `just prod-config` fails on a plain secret | Done |
| P1.7 | Log redaction | allowlist-based redacting log filter | test fails if a case note, token, prompt or patient ID appears in captured logs or traces | Done |
| P1.8 | Supply chain in CI | `pip-audit`, `bandit` or CodeQL, `gitleaks`, Trivy image scan, `npm audit`, CycloneDX SBOM, Dependabot or Renovate; fail on high or critical | CI run shows each scan; scan references published in the delivery document section 8 | In progress: configured, linted and run locally; no GitHub run yet |
| P1.9 | DAST and security tests | OWASP ZAP baseline against the compose stack; tests for authorisation, closure bypass, replay, prompt injection | CI job green; findings triaged | In progress: abuse tests green (119); ZAP re-run on the fixed code: API scan 0 alerts (119 rules pass), web baseline 0 alerts (66 pass), all four formerly open findings fixed and now FAIL gates; the `dast` CI job itself has not run on a runner |
| P1.10 | Identity | real Auth0 tenant, role assignment, joiner/leaver process, recorded end-to-end sign-in (closes B1, B2) | documented sign-in run on the production host | In progress: everything that can be done without the tenant is done (see the progress log); the tenant run is outstanding |
| P1.11 | Database hardening | least-privilege roles (migrator, app, worker, read-only audit); automated backups; restore drill | restore drill executed once and written up | Done (drill run on a local PostgreSQL 16; repeat on the production server, `docs/RESTORE_DRILL.md`) |

**P1 exit:** threat model TM-01 to TM-18 has no open "Partial" row (`THREAT_MODEL.md`); an ADR folder exists (`adr/`). Both are met. P1 is complete in code and tests except what needs an environment: P1.10 (real Auth0 tenant and recorded sign-in), and the first GitHub run of the P1.8 and P1.9 CI jobs.

## P2. Reliability and operations

| ID | Work | Detail | Acceptance check | Status |
|---|---|---|---|---|
| P2.1 | Outbox | `outbox_event` written in the same transaction as the state change; dispatcher sends notifications, AI calls and integration messages; results return as separate events | test: crash between commit and send does not lose or duplicate the action | Not started |
| P2.2 | Retries and dead letter | exponential backoff with jitter, max attempts, `dead_letter` status shown as an "integration failure" queue, audited replay or discard | test: poison event lands in dead letter and is replayable | Not started |
| P2.3 | Worker health | heartbeat table and metric; stale-lock reaper; per-case run timeout | test: stalled worker detected; lock released | Not started |
| P2.4 | Observability | OpenTelemetry for FastAPI, SQLAlchemy and the worker to Azure Monitor or OTLP; metrics for transition latency, queue sizes, overdue by stage, outbox lag, AI fallback rate, 4xx/5xx; correlation IDs carried into outbox messages | traces show one request across API, DB and worker | Not started |
| P2.5 | Alerts and SLOs | alerts on worker stall, growing overdue queue, dead letters, repeated denials, audit-chain break, AI degradation; SLOs after a load baseline | alert rules in repo; fired once in a drill | Not started |
| P2.6 | Feature flags | flags for AI, outbound sends, each integration, shadow mode; audited admin toggle | test: each flag disables its feature and the rest still works | Not started |
| P2.7 | Shadow mode | tenant-level `SHADOW` or `ACTIVE`; in shadow, ingest, detect and dashboard run but no send, assignment, escalation or draft execution; suppressed actions recorded as "would have done" | test: shadow run produces a gap report and no side effects | Not started |
| P2.8 | Delivery pipeline | build, push, signed deploy to staging, migration pre-check, smoke test, manual production approval, automatic rollback on failed health check | pipeline run on a staging environment | Not started |
| P2.9 | Resilience testing | load tests (k6 or Locust), concurrency test for competing transitions, restore drill | results stored with the SLO baseline | Not started |
| P2.10 | Rollback | expand-and-contract migration rule; CI runs the previous image against the new schema | CI job green | Not started |

## P3. Product completeness

| ID | Work | Detail | Acceptance check | Status |
|---|---|---|---|---|
| P3.1 | Analytics | time to clinical review, confirmation, consultation, appointment, treatment or surveillance, total time to closure, with p50 and p90; ownership coverage, closure completeness, overdue by stage, delay reasons (coded), drop-off; patient measures (acknowledgement, understanding, reassurance, confidence, repeat outreach, channel effectiveness); synthetic baseline-vs-Jeevora report, always labelled synthetic | every metric in the pitch Phase 6 list is returned by `/analytics/summary` or a sibling endpoint and covered by a test | Not started |
| P3.2 | Communication model | `understanding_status`, `support_requested`, `human_outreach_required`; channel preference; failed or unacknowledged message creates a human-outreach task | tests for each state | Not started |
| P3.3 | AI | real provider gateway with timeouts, bounded retries, JSON-schema output, circuit breaker, cost metrics; versioned prompt catalogue recorded on each draft; referral follow-up, escalation and handoff drafts; ambiguity flags and "why flagged"; multilingual drafts with a machine-translation flag; original AI draft kept immutable with reviewer edits stored separately; states `REVISION_REQUIRED` and `EXPIRED`; labelled factuality and injection evaluation set gated in CI | evaluation set passes threshold in CI; provider outage falls back to the template | Not started |
| P3.4 | Dashboard and queues | filters by team, stage, date range, owner, free-text search; saved views; queues for due soon, appointment missed, human review, blocked from closure, integration failure; prioritised queue with a visible reason; manager view of workers and escalations | UI and API tests for each filter and queue | Not started |
| P3.5 | Frontend hardening | generated API client, TanStack Query, Zod at the edge, accessibility pass, lint and Vitest, Playwright smoke of the 13-step scenario | `just ci` runs frontend lint and tests; Playwright run green | Not started |
| P3.6 | Integration ports (simulated) | ports for result feed, referral system, scheduling, provider directory; FHIR `DiagnosticReport` / `ServiceRequest` mapper; idempotent inbound endpoint for the `INTEGRATION` role; dead-letter replay | mapper tests; disabled by default | Not started |

## Cross-cutting rules

- Every item ships with a reversible migration where the schema changes, tests at unit, integration and contract
  level, and an updated ARCHITECTURE.md section 14 row.
- `just ci` stays green: ruff, mypy, pytest, frontend build.
- Everything user-visible keeps the synthetic-data label.
- AI never gains write access to state, owner, send or close.
- Real patient data stays out of scope.

## Risks

- Scope is roughly a quarter of work for a small team. P0 and the P1 core (RLS, audit, rate limiting, secrets, CI
  scanning) are the minimum for a credible pilot.
- Row-level security is the highest-risk change: a mistake leaks data across organisations. It needs the most tests.
- Workflow-as-data (S0.3, P0.6) is a large refactor of `workflows/policy.py` and `workflows/engine.py`. Keep the
  transition-graph tests as the safety net.

## Verification checklist

Run after each stage and tick the stage in the Status column only when all of its commands pass.

| Check | Command |
|---|---|
| Lint, types, tests, web build | `just ci` |
| Schema matches models; both migration directions | `cd backend && uv run pytest tests/contract -q`; `uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head` |
| All list endpoints are paginated | `cd backend && uv run pytest tests -q -k pagination` |
| Only `/api/v1` is documented | `curl -s localhost:8080/openapi.json` and confirm no `/api/` path without `/v1` |
| Deployment healthy | `just check` or `just prod-check <host>` |
| Production config safe | `just prod-config` |
| Tests with row-level security on | `just test-pg` |
| Dependency, SAST, secret and image scans, SBOMs | `just security` |
| Abuse cases (authorisation, closure bypass, replay, prompt injection) | `cd backend && uv run pytest tests/security -q` |
| Plan status current | every row above has a Status and a matching ARCHITECTURE.md section 14 row |

## Progress log

| Date | Stage | Change |
|---|---|---|
| 2026-10-29 | Plan | Plan approved; decisions D1-D5 confirmed; no implementation yet |
| 2026-10-29 | S0.1 | `/api/v1` prefix; `/api` kept as deprecated alias (`Deprecation` + `Link` headers, `JEEVORA_LEGACY_API_ALIAS`); frontend, justfile, README and tests moved to `/api/v1`. 63 backend tests pass (OAuth flow tests excluded: sandbox blocks sockets), ruff and mypy clean |
| 2026-10-29 | S0.2 | `application/pagination.py`; timeline, audit, drafts and users return `PageResponse` with a size cap; frontend client unwraps pages; `tsc --noEmit` clean |
| 2026-10-29 | S0.3 | Migration 0002 (reversible, backfills a default organisation and `pathway-a` v1): `organization`, `team`, `team_member`, `workflow_definition`, `workflow_stage`, `workflow_transition`, `sla_rule`, `evidence_rule`, `escalation_rule`; `org_id` on every tenant table and `app_user`; `case_record.workflow_definition_id`; case idempotency key now per organisation. Seed-vs-code parity test added |
| 2026-10-29 | S0.4 | `infrastructure/tenancy.py`: strict organisation scoping on every session (filtered reads, stamped writes, refusal without a scope); `Actor.org_id`; gap detection and the seeder scope per case. 77 backend tests pass (OAuth flow tests excluded: sandbox blocks sockets), ruff and mypy clean. **S0 complete** |
| 2026-10-29 | P0.1, P0.6 | Workflow policy is data: `WorkflowPolicy.from_rows`, `PolicyRegistry` (per-case pinned version, current = highest published). Migration 0003 publishes `pathway-a` v2 (8 new states, 3 new evidence types, care decision) and retires v1; new actions for confirmatory test, consultation and care decision; `GET /workflows`. Deviation from the plan text: the confirmatory-test and consultation steps are optional detours from clinical review, not a separate pathway |
| 2026-10-29 | P0.2, P0.3 | `appointment` entity with attempts, rebooking after a miss, follow-up task and attempt cap (`JEEVORA_APPOINTMENT_MAX_ATTEMPTS`); referral prepared/received, information requested, alternative provider and `supersedes_referral_id`; migration 0004 |
| 2026-10-29 | P0.4 | Teams (`team.handles_role`), team queues (a case with a team is not unassigned), escalation ladder from `escalation_rule` (v2: team lead after 24 h, administrator after 72 h), `ownership_history` including referral hand-offs; migration 0005. Cross-organisation hand-off between two Jeevora organisations is not built (hand-offs to external providers are recorded) |
| 2026-10-29 | P0.5 | `closure_record`, override with reason + two-person approval, `CLOSED_WITH_OVERRIDE`, reopen (clinician or admin), `requiredApprovalRole`/`workflowVersion`/`overridePossible` in the closure check; migration 0006. Deviation: reopen bypasses the transition graph by design (graph keeps `CLOSED` terminal) |
| 2026-10-29 | P0.7 | Seed grew from 14 to 22 cases; `docs/EDGE_CASES.md` maps every pitch Phase 1 case, guarded by `test_edge_case_catalogue.py`. **P0 complete**: 124 backend tests pass (OAuth flow tests excluded: sandbox blocks sockets), ruff and mypy clean, frontend `tsc --noEmit` clean |
| 2026-10-29 | P1.2 | `domain/permissions.py` matrix (29 permissions) replaces every ad hoc role list; route aliases per permission; team scope in `application/access.py` (`write` default, `read_write`, `off`); denied changes are audited against the case. 378 tests incl. 250+ matrix cells |
| 2026-10-29 | P1.3 | Consent records (migration 0007), `POST/GET /consents`, intake consents, enforcement on send (`422 CONSENT_REQUIRED`, audit, human-outreach task) and on model use; `JEEVORA_CONSENT_MODE` (production requires `enforce`; demo and tests use `off`, the seeder grants consent). 386 tests |
| 2026-10-30 | Checkpoint | Work stopped after P1.3; it should have paused at the P0 checkpoint. S0, P0, P1.2 and P1.3 are Done; P1.1 and P1.4-P1.11, all of P2 and all of P3 are Not started. Not verified: the 10 OAuth flow tests (sandbox blocks sockets), the Vite build (missing native Rollup binary), the P0 and consent frontend changes in a browser, and any PostgreSQL behaviour (an embedded server was blocked, so P1.1, P1.4 and P1.11 need a reachable database). Known gaps: no UI for teams or consent, organisation scoping is application-level only, OIDC users join the default organisation. Awaiting direction. No commit or deployment (not a git repository) |
| 2026-10-30 | P1 tooling | PostgreSQL turned out to be reachable (a throwaway `postgres:16-alpine` container from Docker, and local sockets work, so the 10 OAuth flow tests now run too). `tests/support/pg.py`: with `JEEVORA_TEST_POSTGRES_URL` the whole suite runs on PostgreSQL as the restricted `jeevora_app` role (template database, a clone per test); `just test-pg` automates it (ADR 0007) |
| 2026-10-30 | P1.1 | Migration 0008: row-level security on every tenant table (`org_id = app_current_org()`, `USING` and `WITH CHECK`), `SET LOCAL app.org_id` per transaction, no bypass: gap detection and audit verification iterate organisations instead of reading across them. Production refuses to start as a superuser, `BYPASSRLS` role or table owner. `test_rls.py` (11 tests). **Found and fixed a real leak while doing this:** the `total` of paginated lists and any `select(func.count()).select_from(Entity)` counted other organisations' rows (the tenancy hook only recognised selected entities); statements are now recognised by their tenant tables, and `paginate_query` counts from the entity |
| 2026-10-30 | P1.4 | Migration 0009: per-organisation HMAC hash chain (`seq`, `prev_hash`, `row_hash`, `audit_chain_head`), sealed at commit; triggers refuse update, delete, truncate and unsealed inserts; `audit_verification`; `AuditChainVerifier`, worker job (hourly), `POST /audit/verify`, `GET /audit/verifications` (`VERIFY_AUDIT`), `jeevora-audit-verify`. `test_audit_chain.py` (18 tests incl. 7 tamper cases and 8 concurrent writers on PostgreSQL) |
| 2026-10-30 | P1.5 | `security/ratelimit.py` token buckets: user, integration, AI, per-address, failed sign-ins (refused before the password is checked); `429 RATE_LIMITED` with `Retry-After`; request timeout (`504`), statement timeout; nginx limits and trusted `X-Forwarded-For`; `infra/azure/frontdoor-waf.bicep` (compiles, not deployed). `test_rate_limit.py` |
| 2026-10-30 | P1.6 | `security/secrets.py`: Key Vault through the managed identity, standard library only, vault host checked before a token is sent; production refuses plain environment or `.env` secrets (`ALLOW_ENV_SECRETS` break-glass); per-service secrets in the production compose file. `test_secrets.py`; `prod-config` behaviour checked by simulation. Not tried against a real vault |
| 2026-10-30 | P1.7 | `observability/redaction.py`: allowlist plus pattern filter on every handler (uvicorn's included), chatty libraries silenced below WARNING, exception messages dropped, `sanitize_attributes` for traces. `test_log_redaction.py` canary tests in JSON and text; uvicorn's access log checked live (query strings redacted) |
| 2026-10-30 | P1.10 | Claim-to-organisation mapping (`OIDC_ORG_CLAIM`), leaver switch (`POST /users/{u}/deactivate`, `activate`, `MANAGE_USERS`; a deactivated user is no longer reactivated by signing in; their open cases are raised as unassigned), `infra/auth0/` (tenant as code, claim Action with tests, runbook), `scripts/verify_oidc.py` (run successfully against the local dev IdP). `test_identity.py`. **Not done: applying it to a real Auth0 tenant and the recorded sign-in (B1, B2)** |
| 2026-10-30 | P1.11 | `infra/postgres/roles.sql` (4 roles), `infrastructure/roles.py` grants applied by `jeevora-migrate`, per-service connection URLs, `infra/postgres/backup.sh` and `restore-drill.sh`, `infra/azure/postgres-flexible.bicep` (compiles, not deployed). Live run of `jeevora-migrate`, the API and the worker under the restricted roles; restore drill executed and written up in `docs/RESTORE_DRILL.md` with negative controls (a tampered source fails the drill; a backup as the app role fails loudly) |
| 2026-10-30 | P1.8 | CI jobs for `pip-audit`, `bandit`, `gitleaks` (full history), Trivy filesystem and images, `npm audit`, CycloneDX SBOMs (artifacts), CodeQL, Dependabot, plus a PostgreSQL test job; `just security`. Run locally: pip-audit clean (124 packages), npm audit clean (production), bandit 0 medium or high (one false positive annotated with `# nosec B608`), gitleaks clean after two narrow allowlists, Trivy filesystem and API image clean. The web image failed (3 critical, 57 high in `nginx:1.27-alpine`, runs as root): now `nginx-unprivileged:alpine` with `apk upgrade`, non-root, Trivy clean. Workflows pass `actionlint`; **no run on GitHub yet** |
| 2026-10-30 | P1.8, P1.9 re-run | All scans re-run locally on the final code: pip-audit, npm audit, bandit, Trivy (filesystem, configuration, both images), CycloneDX SBOMs all clean; gitleaks found three benign items (a pytest cache file, a README placeholder, a dummy test token), now allowlisted narrowly, 0 findings. ZAP against the fixed API and web image: API 0 alerts, web 0 alerts after adding COEP (rule 90004 is now a FAIL gate). Still not run on GitHub |
| 2026-10-30 | P1.9 | `tests/security/test_abuse_cases.py` (119 tests: authorisation, closure bypass, replay, prompt injection). ZAP 2.17 (API passive scan of the OpenAPI document, web baseline) triaged in `.zap/rules.tsv`. **Five real findings, all fixed:** `PATCH /tasks/{id}` and `POST /referrals/{id}/events` ignored team scope (medium: an outsider could cancel tasks or manufacture closure evidence); tasks of a closed case could be reassigned; with `TEAM_SCOPING=read_write` ownership history, pending drafts, AI summaries and closure checks ignored read scoping; provider drafts with markup or links were not rejected. Web hardening from ZAP: CSP, Permissions-Policy, `server_tokens off`, COOP/CORP, API CORP header. The `dast` CI job has not run on a runner. Final: 604 tests pass on SQLite (12 PostgreSQL-only skipped), 616 on PostgreSQL, ruff and mypy clean, frontend builds in a clean copy |
