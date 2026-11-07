# Implementation status

Maps the implementation plan (section 11, Phases 0-14) to this repository. **Built** = implemented and covered by a
test or a live check; **Partial** = implemented with a stated limitation; **Simulated** = runs against a stand-in;
**Not built** = absent. Design detail and the fallback checklist are in [ARCHITECTURE.md](ARCHITECTURE.md).

Backend: Python 3.12, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL (SQLite for local/test). Frontend: React + TypeScript.
Verification: `just ci` (ruff, mypy, backend tests, web build); `just check` / `just prod-check <host>` for a running instance.

## Current position (P2 and P3 written locally; delivery pipeline and live provider untested)

Stages S0, P0 and P1 are built (P1.10 is applied to the dev Auth0 tenant per the owner; its evidence is not recorded). P2.1 to
P2.7, P2.9 and P2.10 are built. The delivery pipeline (P2.8) is written but has never run: it needs a staging host. All six P3
items and the Phase 8 tool seam were added in this working copy; see the table for what each does and does not cover. Nothing
has been committed or pushed, so none of this has run on GitHub Actions.

| Stage | Items | State |
|---|---|---|
| S0, P0 | versioned API, pagination, organisations and teams, workflow v2, appointments, referral exceptions, escalation, closure override, 22 edge cases | Done |
| P1.1 | PostgreSQL row-level security, no bypass | Done |
| P1.2, P1.3 | permission matrix and team scope, patient consent | Done |
| P1.4 | tamper-evident audit (hash chain, triggers, verification) | Done |
| P1.5, P1.6, P1.7 | rate limits and timeouts, Key Vault secrets, log redaction | Done |
| P1.9 | abuse-case tests, ZAP triage, five findings fixed | Done (`dast` job green on GitHub Actions, 2026-10-30) |
| P1.8 | CI scans, SBOMs, Semgrep, Dependabot | Done (all 11 `ci` jobs green on `main`, Dependabot ran; CodeQL dropped, see below) |
| P1.10 | identity: organisation mapping, leaver switch, Auth0 as code, verification script | In progress: applied to the dev Auth0 tenant (owner-reported); **`verify_oidc.py` report and browser sign-in not yet recorded** |
| P1.11 | database roles, backups, restore drill | Done (drill run locally, not on the production server) |
| P2.1, P2.2, P2.3 | outbox, retries and dead letter, worker health | Done (tested on SQLite and PostgreSQL as the app and worker roles) |
| P2.6, P2.7 | feature flags, shadow mode | Done (API only, no admin page; not tried in a pilot) |
| P2.9, P2.10 | resilience tests, load baseline, rollback rule and check | Done locally; the `rollback-check` CI job has not run on GitHub yet |
| P2.4, P2.5 | OpenTelemetry traces and metrics, alert rules with runbook, live drill | Done locally (collector and Prometheus in Docker); not deployed to Azure, the `alerts` CI job has not run on GitHub |
| P2.8 | delivery pipeline | Written, never run: `.github/workflows/deploy.yml` (build, push, cosign, staging, approval-gated production) and `scripts/deploy.sh` (migrate, smoke test, automatic rollback; tested with a stub). Needs a staging host, GitHub environments with reviewers, and secrets |
| P3.1, P3.2 | analytics, communication model | Built: `GET /analytics/journey` (p50 and p90 per stage, ownership coverage, closure completeness, overdue by stage, delay reasons by rule, stage funnel, patient measures by channel); `POST /communications/{id}/patient-response`, `R-OUTREACH` task for failed, unacknowledged or not-understood messages (migration 0012). Not built: baseline-vs-Jeevora report, separate channel-preference store (consent channel is used) |
| P3.3 | real AI provider | Built, see Phase 4; evaluation set and extra draft types not built |
| P3.4 | dashboard filters and queues | Built (see Phase 3); not opened in a browser |
| P3.5 | frontend hardening | Partial: Zod validation of the case list, ESLint with accessibility rules, Vitest, both in CI. Not built: generated API client, TanStack Query, Playwright |
| P3.6 | integration ports | Built, off by default (`JEEVORA_INTEGRATIONS_ENABLED`): FHIR `DiagnosticReport` and `ServiceRequest` mappers, idempotent inbound endpoints, simulated ports in `integrations/ports.py` (dead-letter replay already existed, P2.2) |

**Verified:** 735 backend tests pass on SQLite (15 PostgreSQL-only skipped; the PostgreSQL run was not repeated after the P3 changes) and 699 on PostgreSQL as the restricted
role (`just test-pg`, including the worker role sending the outbox for two organisations), including the 10 OAuth flow tests (local sockets work now); `ruff` and `mypy` are clean; the
frontend builds (checked in a clean copy; the repository's own `node_modules` lacks the macOS Rollup binary). Run live
on PostgreSQL 16: `jeevora-migrate` as the owner, the API and the worker as their restricted roles, the restore drill with
negative controls, `scripts/verify_oidc.py` against the local dev identity provider, the hardened web image (non-root,
security headers, Trivy clean). The production configuration check was run inside the built image.

**Not verified:**
- CI on GitHub Actions (run 41054669361 on `main`) passed all jobs, including `dast`, Trivy, gitleaks and the PostgreSQL job. The
  Semgrep step added afterwards has run locally only until it is pushed. CodeQL is removed: code scanning needs a public
  repository or GitHub Advanced Security, and the repository is private (bandit and Semgrep cover SAST). ZAP ran passively
  against SQLite, not the compose stack on PostgreSQL.
- Key Vault was tried against a simulated vault only; the two Bicep files compile but were never deployed.
- Auth0: no tenant, so no real sign-in (B1, B2). The restore drill has not been run on the production server.
- The frontend changes for P0 and consent were never opened in a browser; the new web CSP was checked by headers only.

**Known gaps in what is done:**
- No UI for creating teams, recording consent or deactivating users (API only).
- SQLite (local runs) has no row-level security; per-process rate-limit counters; no audit-key rotation scheme.
- ZAP rule 90004 (Cross-Origin-Embedder-Policy) is fixed (the web container now sends it); the vulnerable dev-only `vite` dependency needs a major bump.

**Decision pending:** nothing needs deciding. Three steps are with you: push the repository so CI runs (the workflows are
ready), apply Auth0 (`infra/auth0/README.md`, "step by step") and deploy Azure (`infra/azure/README.md`). Send back the
`verify_oidc.py` report, the browser sign-in result and the restore-drill numbers and they get recorded; then P1.8,
P1.9 and P1.10 can be marked Done. After that: P2 (reliability and operations).

## Phase 0: Foundation and governance

| Item | Status | Where / note |
|---|---|---|
| Python service skeleton, `pyproject.toml`, uv | Built | `backend/` (layout under `src/jeevora/`, not top-level `src/`) |
| Package boundaries (api, application, domain, infrastructure, workflows, agents, integrations, security, observability) | Built | `backend/src/jeevora/` |
| Test layout (unit, integration, contract, end_to_end) | Built | `backend/tests/` |
| Health, readiness, version endpoints | Built | `/health`, `/ready` (DB + schema at head), `/version` |
| Structured error responses, correlation IDs | Built | `api/errors.py`, `observability/correlation.py` |
| React + TypeScript app, routing, reusable components | Built | `frontend/` (plain React/Vite; no Fluent UI, TanStack Query, Zod or generated client) |
| Role and permission matrix | Built | `domain/permissions.py` (single source), ARCHITECTURE.md 6.3; `tests/integration/test_permission_matrix.py` |
| Case and team-scoped authorisation | Built | `application/access.py`, `JEEVORA_TEAM_SCOPING`; `tests/integration/test_team_scoping.py` |
| Patient consent (notification, AI assistance) | Built | `consent` table, `POST/GET /consents`, enforced on send and model use; `tests/integration/test_consent.py` |
| Synthetic-data policy visible in docs and UI | Built | `SYN-` validation, UI banner, README |
| Secrets management requirements | Built | Key Vault through the managed identity, plain secrets refused in production (`security/secrets.py`); tried with a simulated vault only |
| ADRs, formal threat model | Built | `docs/adr/` (7 records), `docs/THREAT_MODEL.md` (TM-01 to TM-18, none Partial) |
| Dependency and secret scanning | Partial | CI runs `npm audit`; no Python audit, secret scanning or SAST |
| CI validates format, lint, types, tests | Built | `.github/workflows/ci.yml`, `just ci` |

## Phase 1: Deterministic workflow core

| Item | Status | Where / note |
|---|---|---|
| State model, transition validation, workflow policy abstraction | Built | `workflows/policy.py`, `workflows/engine.py` (19 states; plan's `REFERRAL_PENDING`, `CONSULTATION_PENDING` not used) |
| Domain independent of FastAPI | Built | `domain/`, `workflows/`, `application/` import no web framework |
| Immutable event history, audit per transition | Built | `case_event`, `audit_event` written in the change's transaction |
| Optimistic concurrency | Built | `expectedVersion` plus ORM version column, `409 STALE_VERSION` |
| Idempotent intake | Built | unique `(source_system, external_event_id)` |
| Closure validation with specific missing requirements | Built | `application/closure.py` |
| Tables `role`, `user_role`, `approval_request`, `approval_decision` | Not built | roles live in `app_user.roles`; approvals in `communication` |
| Table `outbox_event` | Built | P2.1, migration 0010; ARCHITECTURE.md 8.2a |
| Table `owner_assignment` | Built (as `ownership_history`) | insert-only history of every owner or team change and referral hand-off; migration 0005 |
| Tables `organization` (the plan's `tenant`), `team`, `team_member`, `workflow_definition`, `workflow_stage`, `workflow_transition`, `sla_rule`, `evidence_rule`, `escalation_rule` | Built | migrations 0002, 0003, 0005; the policy is loaded from them (`workflows/registry.py`); `tests/integration/test_workflow_definition_seed.py` keeps stored rows and frozen snapshots equal |
| Versioned workflow definitions (v1 retired, v2 current), cases pinned to a version | Built | migration 0003; `GET /workflows` lists them read-only; publishing a version is a migration |
| Journey states for confirmatory test, consultation, referral prepared, information requested, alternative provider, missed appointment, care decision | Built | workflow v2, ARCHITECTURE.md 6.1; `tests/end_to_end/test_journey_v2.py` |
| Generic `POST /cases/{id}/transitions`, `GET /workflows/{id}`, `GET /cases/{id}/tasks` | Not built | named actions per step with their own role/evidence checks |
| `/api/v1` prefix and pagination on every collection | Built | routers mounted at `/api/v1`; unversioned `/api` is a deprecated alias; `backend/tests/integration/test_api_versioning.py`, `test_pagination.py` |

## Phase 2: Case intake and unified timeline

| Item | Status | Where / note |
|---|---|---|
| Intake validation, manual creation, seeded fixtures | Built | `application/commands.py`, `seed.py` (14 synthetic cases) |
| Idempotency, source system and event ID | Built | `POST /api/v1/cases` returns `200` for a repeated event |
| Ordered timeline without raw payloads | Built | `GET /api/v1/cases/{id}/timeline` (structured details only) |
| Case list and journey UI | Built | `frontend/src/pages` |
| Searchable list | Built | free-text `q` over patient id, category and source; filters for queue, status, owner, team and received date range; `sort=priority`; saved views are kept in the browser |

## Phase 3: Ownership, work queues and escalation

| Item | Status | Where / note |
|---|---|---|
| Role-based owner assignment, manual reassignment | Built | `workflows/engine.py`, `POST /api/v1/cases/{id}/assign` |
| Due dates from policy, overdue and unassigned detection | Built | `workflows/gap_detection.py` (`R-OVERDUE`, `R-UNASSIGNED`, acknowledgement overdue, referral stalled) |
| Idempotent worker, duplicate-run safety | Built | `open_key` uniqueness; PostgreSQL advisory lock; tested |
| Separate worker deployment | Built | `jeevora-worker` |
| Queue categories | Built | Unassigned, Overdue, Exception, Due soon (24 h), Appointment missed, Human review (open drafts), Blocked from closure, Integration failure (dead letters), Escalated, Needs outreach |
| Escalation chains | Built | ladder per stage (`escalation_rule`), destinations team lead and administrator, `ESCALATED` events; `tests/integration/test_ownership_escalation.py` |
| Team queues, teams and members, hand-off history | Built | `POST /teams`, `/teams/{code}/members`, `GET /cases/{id}/ownership-history`; ARCHITECTURE.md 8.7a |
| Worker dashboard | Partial | `GET /operations/status`; an administrator panel on the dashboard shows workers and dead letters |
| Retry limits, dead-letter handling, outbox | Built | P2.1, P2.2; `tests/integration/test_outbox.py`; replay and discard are API only |

## Phase 4: AI assistance and orchestration

| Item | Status | Where / note |
|---|---|---|
| Provider-neutral `ModelGateway` | Built | `agents/gateway.py` |
| Context minimisation, free text excluded | Built | `application/ai.py` `build_context` |
| Output validation, source-event grounding, clinical-wording rejection | Built | `AiOrchestrator._validate_*` |
| Non-AI fallback, feature flag | Built | `TemplateGateway`, `JEEVORA_AI_ENABLED` |
| Capabilities | Partial | case summary and notification draft; no referral follow-up, escalation or handoff drafts |
| Real model provider | Built, never run against a live provider | `agents/llm.py` over `openai`, `azure_openai` or `anthropic` transports (`JEEVORA_AI_PROVIDER`, `_MODEL`, `_API_KEY`, `_ENDPOINT`); timeouts, bounded retries, circuit breaker, token and latency metrics; output schema-checked, then the existing grounding checks; any failure falls back to the template; tested with scripted transports only |
| Versioned prompt catalogue | Built | `agents/prompts.py`; the prompt version is part of `generated_by` on each draft. Not built: evaluation set gated in CI, multilingual drafts, immutable original plus separate edits, `REVISION_REQUIRED` and `EXPIRED` |

## Phase 5: Human-in-the-loop approval

| Item | Status | Where / note |
|---|---|---|
| Draft, edit, approve, reject with actor identity | Built | `application/drafts.py`, review workspace |
| Revalidate case at approval; stale drafts blocked | Built | `409 STALE_DRAFT` plus `APPROVAL_BLOCKED` audit |
| Execute once | Built | repeat approval returns `409 ALREADY_DECIDED` |
| Role enforcement | Built | coordinator and clinician only |
| Extended lifecycle (`REVISION_REQUIRED`, `EXPIRED`, `EXECUTION_PENDING`, `EXECUTION_FAILED`), approval expiry | Not built | four states: `DRAFT`, `EDITED`, `APPROVED`, `REJECTED`; delivery status tracked separately |

## Phase 6: Referral, appointment and outcome tracking

| Item | Status | Where / note |
|---|---|---|
| Referral creation and lifecycle | Built | `application/referrals.py` |
| Acceptance, rejection, late and out-of-order events, duplicates | Built | tested in `test_lifecycle_api.py` |
| Missed appointment creates follow-up; attendance alone does not close | Built | |
| External integrations | Simulated | events posted to `/api/v1/referrals/{id}/events`; delivery via `SimulatedCommunicationAdapter` |
| Appointment as separate entity and endpoints, rebooking after a miss, attempt cap | Built | `appointment` table, `POST /referrals/{id}/appointments`, `PATCH /appointments/{id}`, `GET /cases/{id}/appointments`; migration 0004 |
| "Additional information required", "alternative provider required", referral prepared and received, superseded referral history | Built | ARCHITECTURE.md 8.3 |

## Phase 7: Evidence-gated closure

| Item | Status | Where / note |
|---|---|---|
| Required evidence per pathway, clinician-only close | Built | `application/closure.py` |
| Re-validation inside the closing transaction, blocked closure returns to exception queue | Built | `422` with missing evidence |
| Closure audit with actor, time, reason, evidence | Built | `CASE_CLOSED` event and audit row |
| Closure record table, reopen, `requiredApprovalRole`/`workflowVersion` in the response | Built | `closure_record`, `POST /cases/{id}/reopen`; migration 0006 |
| Authorised override instead of evidence (reason, second approver, audited, counted) | Built | `POST /cases/{id}/closure-override-requests`, `/closure-override-requests/{id}/decision`; `tests/end_to_end/test_closure_override.py` |
| Synthetic edge-case catalogue | Built | 22 seeded cases, `docs/EDGE_CASES.md`, `tests/integration/test_edge_case_catalogue.py` |

## Phase 8: MCP tool integration

Built as a read-only seam, off by default (`JEEVORA_MCP_ENABLED`). `application/tools.py` is an allow-listed registry (`list_cases`,
`get_case`, `check_closure`): each tool names its permission, validates its arguments, is audited (`TOOL_CALLED`, `TOOL_DENIED`) and
runs as the caller's own role; a tool that changes state cannot be registered. `api/mcp.py` serves it as MCP over HTTP (JSON-RPC:
`initialize`, `tools/list`, `tools/call`) at `/api/v1/mcp`, drawing on the AI request budget. No write tools and no real agent has
been connected; `tests/integration/test_mcp_tools.py`.

## Phase 9: Security hardening and tenancy

| Item | Status | Where / note |
|---|---|---|
| OIDC/JWT validation at the API | Built | `security/oidc.py` (signature, issuer, audience, expiry, asymmetric algorithms) |
| Role-based authorisation, denial auditing | Built | |
| Production start-up validation | Built | `config.py` `validate_for_environment` |
| Secure headers, CORS allow-list, trusted hosts, request size limit | Built | `api/middleware.py`, `main.py` |
| Non-root, read-only container | Built | `backend/Dockerfile`, `docker-compose.prod.yml` |
| Web sign-in with OAuth2 (Authorization Code + PKCE) | Built | `frontend/src/auth/oidc.ts`; verified in a browser against a local dev IdP (`just up-oidc`); not yet run against a real Auth0 tenant |
| Token acquisition for service identities (client credentials) | Built | IdP-side; `just token`; covered by tests |
| Auth0 tenant, Action and role assignment | Partial | tenant as code, claim Action (unit-tested) and joiner/leaver runbook in `infra/auth0/`; `scripts/verify_oidc.py` passes against the local dev IdP; applied to the dev tenant (owner-reported), **no recorded run against it yet** |
| Organisation scoping (`org_id` on tenant tables, strict session scoping, per-organisation idempotency) | Built | `infrastructure/tenancy.py`; `tests/integration/test_tenancy.py` covers reads, writes, counts, API isolation, gap detection and migration backfill |
| Database row-level security | Built | migration 0008, `infrastructure/rls.py`; `tests/integration/test_rls.py` (PostgreSQL); the whole suite also runs on PostgreSQL as the restricted role (`just test-pg`) |
| Claim-to-organisation mapping, leaver deactivation | Built | `OIDC_ORG_CLAIM`, `POST /users/{u}/deactivate`; `tests/integration/test_identity.py` |
| Rate limiting, request and statement timeouts | Built | `security/ratelimit.py`, `api/middleware.py`, `frontend/nginx.conf`; `tests/integration/test_rate_limit.py` |
| WAF | Partial | `infra/azure/frontdoor-waf.bicep` compiles (`az bicep build`); not deployed |
| Database-enforced audit protection, tamper-evident audit | Built | hash chain, triggers, revoked privileges, hourly verification (`infrastructure/audit_chain.py`, migration 0009); `tests/integration/test_audit_chain.py` |
| Least-privilege database roles | Built | `infra/postgres/roles.sql`, `infrastructure/roles.py`; verified live under the restricted roles and in `test_rls.py` |
| Log redaction | Built | `observability/redaction.py`; canary tests in `tests/integration/test_log_redaction.py` |
| DAST and abuse-case tests | Built | `tests/security/test_abuse_cases.py` (119 tests); ZAP triaged in `.zap/rules.tsv`; the `dast` CI job has not run on a runner |

## Phase 10: Observability and operational readiness

| Item | Status | Where / note |
|---|---|---|
| Correlation ID through logs, events, audit | Built | |
| Structured JSON logs, redacted | Built | default in production; one redaction filter on every handler |
| Liveness, readiness | Built | `/health`, `/ready` |
| Audit-chain verification as a signal | Built | `AUDIT_CHAIN_OK` / `AUDIT_CHAIN_BROKEN` (CRITICAL) from the worker; alert rule `JeevoraAuditChainBroken` (P2.5) |
| Metrics, traces, alerts | Built | P2.4, P2.5; `infra/monitoring/` (collector config, rules, tests, runbook) |
| Dashboards | Not built | no Grafana or Azure workbook yet |

## Phase 11: CI/CD and deployment

| Item | Status | Where / note |
|---|---|---|
| CI for lint, format, types, tests, web build, image build | Built | `.github/workflows/ci.yml` |
| Versioned images, one image for API/worker/migrate | Built | `backend/Dockerfile`, `just images` |
| Migrations as a release step, expand-only policy | Built | `jeevora-migrate`, `just prod-migrate` |
| Deployment, verification, rollback commands | Built | `just prod-deploy`, `just prod-check`, `just prod-rollback` (verified on a throwaway PostgreSQL) |
| SBOM, image scanning, SAST, dependency and secret scanning | Built | CI jobs (bandit, Semgrep), Dependabot, `just security`; CI ran green on GitHub for everything except the later Semgrep step |
| Deploy to a managed platform | Not built | target platform undecided |

## Phases 12-13: Rollout and rollback

| Item | Status | Where / note |
|---|---|---|
| Local/automated testing stage, controlled demo (seeded dataset) | Built | `just ci`, `just up` |
| Application rollback by image tag | Built | `just prod-rollback` |
| AI rollback | Built | `JEEVORA_AI_ENABLED=false`; existing drafts and audit preserved |
| Shadow mode, feature flags | Built | P2.6, P2.7; ARCHITECTURE.md 8.2b; staged enablement per team is not built |
| Database rollback | By design | forward-only migrations; roll-forward fixes |

## Phase 14: MVP completion scenario

The end-to-end synthetic scenario (intake, owner and due date, queues, grounded summary and draft, human decision,
audited, simulated referral, rejection or stall returning to the queue, blocked then successful closure, failure not
corrupting state) is covered by `tests/end_to_end/test_lifecycle_api.py`, `tests/integration/` and the 14 seeded cases.
The AI steps use the deterministic template gateway; a real model is not integrated.

## Open questions carried forward

Identity provider and claim mapping, web OIDC flow · tenant and cross-provider access model · case/team authorisation
policy · AI provider, region and retention · evidence rules for a real pathway · audit retention and tamper evidence ·
hosting, network, backup and DR · telemetry stack and alert thresholds · SBOM/scan tooling · privacy and clinical-safety
review before any non-synthetic data · pilot success criteria.
