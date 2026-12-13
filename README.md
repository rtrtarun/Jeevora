# Jeevora

[![CI](https://github.com/rtrtarun/Jeevora/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/rtrtarun/Jeevora/actions/workflows/ci.yml)
[![Release](https://github.com/rtrtarun/Jeevora/actions/workflows/release.yml/badge.svg?branch=main)](https://github.com/rtrtarun/Jeevora/actions/workflows/release.yml)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.121-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![TypeScript](https://img.shields.io/badge/TypeScript-6-3178C6?logo=typescript&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![License](https://img.shields.io/badge/license-not%20chosen%20yet-lightgrey)

> **A screening result that nobody acts on is a result that was never delivered.** Jeevora is a workflow-first, cross-provider care-loop orchestration and accountability platform: every case always has an owner, a next action and a due date, and it closes only with evidence and a clinician's confirmation.

**Live demo:** <https://rtrtarun.github.io/Jeevora/> runs the web app on built-in synthetic data, with no server (the `pages` workflow). Pick a role to explore; a reload resets the data. Build it yourself with `VITE_DEMO=true npm run build` in `frontend/`.

Status: release **0.2.0** (see [docs/releases/0.2.0.md](docs/releases/0.2.0.md) and the [changelog](docs/CHANGELOG.md)). What is built, partial, simulated and not built is listed in [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md).

> **Synthetic data only.** Every patient identifier is fictional (`SYN-...`, enforced by validation). There is no real EHR/FHIR/referral/messaging integration and nothing here proves clinical benefit. The demo sign-in is a placeholder; production uses OIDC (see [Production deployment](#production-deployment)). How it works and what to check if something seems missing: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Table of contents

1. [About the project](#about-the-project)
2. [Key features](#key-features)
3. [Tech stack](#tech-stack)
4. [Project structure](#project-structure)
5. [Getting started](#getting-started)
6. [Usage examples](#usage-examples)
7. [Testing](#testing)
8. [Production deployment](#production-deployment)
9. [Documentation map](#documentation-map)
10. [Releases](#releases)
11. [Roadmap and known issues](#roadmap-and-known-issues)
12. [Contributing](#contributing)
13. [License](#license)
14. [Security notes](#security-notes)

---

## About the project

### What it does

A case follows one fictional pathway from result receipt to documented closure and always has an owner, a next action
and a due date.

```
Result received -> Notification (human-approved draft) -> Acknowledgement -> Clinical review (clinician)
  -> Referral pathway:     referral sent -> accepted/rejected -> appointment -> attended -> outcome received
  -> Confirmation pathway: patient confirmation -> follow-up
  -> Closure review -> CLOSED (only with required evidence AND a clinician's confirmation)
```

- **Deterministic core.** State, owner, due dates, escalation, evidence and closure are code (`workflows/`,
  `application/closure.py`). No model output is consulted.
- **Exception-first.** Gap detection escalates overdue acknowledgements, stalled referrals, overdue actions and
  unassigned cases into visible queues. Re-runs are idempotent.
- **Human-governed AI.** A minimised, structured context goes to a `ModelGateway`; output is validated for grounding
  and clinical wording, with a deterministic template fallback. Drafts are sent only after an authorised person approves
  and the case state is re-checked.
- **Evidence-gated closure.** A blocked closure returns the case to the exception queue and is audited.
- **Audit.** Every transition, approval, rejection, edit, denial and closure decision is recorded with actor,
  before/after state, reason and correlation ID.

### Why it is useful

- Results do not get lost between providers: a gap (an overdue acknowledgement, a stalled referral, an unassigned case) becomes a visible queue item instead of a silent failure.
- Nothing closes on assumption: closure needs the required evidence **and** a clinician's confirmation, and a blocked closure is audited.
- AI never decides: it drafts text for a person to approve, and the case state is re-checked before anything is sent.

---

## Key features

- **Deterministic workflow core:** versioned workflows (`workflows/`), ownership history, tasks, due dates and escalation, all in code.
- **Referrals and appointments:** accepted/rejected/attended/outcome events with out-of-order refusal, missed-appointment and provider-information paths.
- **Human-approved communication:** AI-assisted drafts, grounding and clinical-wording validation, template fallback, approve/reject, simulated delivery with retries and a dead letter.
- **Evidence-gated closure** with an administrator-approved override path.
- **Tamper-evident audit:** hash chain sealed at commit, verified hourly, exposed to auditors.
- **Security by default:** row-level security, role and team permission matrix, patient consent, rate limits, log redaction, OIDC (Authorization Code + PKCE).
- **Operations:** outbox with retries, feature flags, shadow mode, health/readiness/version endpoints, alert rules, rollback check and load baseline.

---

## Tech stack

| Layer | Technology |
|---|---|
| API | Python 3.12, FastAPI, Pydantic 2, SQLAlchemy 2, Alembic |
| Web | React 19, TypeScript, Vite, nginx |
| Database | PostgreSQL 16 (SQLite for local development and tests) |
| Identity | OAuth2 / OIDC (Auth0 as code in `infra/auth0/`), PyJWT |
| Observability | OpenTelemetry (OTLP), Prometheus alert rules (`infra/monitoring/`) |
| Packaging and CI | Docker, Docker Compose, `just`, GitHub Actions, Trivy, Semgrep, Gitleaks |
| Tooling | `uv` (Python), npm, ruff, mypy, pytest, ESLint, Vitest |

---

## Project structure

```
backend/            FastAPI app (src/jeevora/{api,application,domain,infrastructure,workflows,agents,integrations,security,observability}), tests, Dockerfile
frontend/           React + TypeScript (Vite) and nginx image
docs/               ARCHITECTURE.md, IMPLEMENTATION_PLAN.md, IMPLEMENTATION_STATUS.md, THREAT_MODEL.md, RESTORE_DRILL.md, CHANGELOG.md, adr/, releases/, perf/
infra/              postgres/ (roles, backup, restore drill), azure/ (WAF, PostgreSQL), auth0/, gateway/, monitoring/
scripts/            deploy.sh, rollback_check.py, verify_oidc.py, load_baseline.py, alert_drill.py
.github/workflows/  ci.yml, deploy.yml, release.yml
docker-compose.yml  local demo stack          docker-compose.prod.yml  production reference topology
justfile            development, release, deployment, security and operations commands
VERSION             the release number (the only place it is written)
```

---

## Getting started

### Prerequisites

[`just`](https://github.com/casey/just) and Docker. For local development without Docker also `uv` (Python 3.12) and Node 20+.

### Run it

```bash
just up          # PostgreSQL + API + web, demo users, seeded synthetic cases
just check       # liveness, readiness, version, auth enforced, security headers
just down
```

Open <http://localhost:5173>. API docs: <http://localhost:8080/docs> (non-production only).

Local development without Docker (SQLite, seeded automatically):

```bash
just setup
just dev-api     # http://localhost:8080
just dev-web     # http://localhost:5173, proxies /api
just ci          # lint, types, backend tests, web build
```

All commands: `just --list`.

---

## Usage examples

### Demo users

Password for all: `jeevora-demo` (override with `JEEVORA_DEMO_PASSWORD`). Local/test only; refused in production.

| User | Role | Can |
|---|---|---|
| `coordinator1`, `coordinator2` | COORDINATOR | work queues, draft/approve communications, create referrals, acknowledge, assign |
| `clinician1`, `clinician2` | CLINICIAN | record clinical decision, document the care decision, **close cases**, request a closure override, reopen |
| `admin1` | ADMIN | assign, manage teams, approve closure overrides, run gap detection, read everything incl. audit |
| `auditor1` | AUDITOR | read-only incl. audit trail |
| `integration1` | INTEGRATION | create cases, report referral events (simulated external systems) |

### Five-minute walkthrough

1. **coordinator1**: Dashboard. Queues: *Unassigned* (SYN-1001), *Overdue*, *Failed / rejected / stalled*
   (SYN-1003, 1004, 1008, 1009, raised by gap detection).
2. Open **SYN-1002**, *Generate AI-assisted draft*, **Review**, edit, then *Approve & send*. The case moves to
   *Acknowledgement pending*. Try *Fails* in "Simulate delivery" on another case to see the failure/retry path.
3. Open **SYN-1007** (referral sent): *Simulate external event* Accepted, then Attended. Outcome before attendance is
   refused as out-of-order.
4. Sign in as **clinician1**. **SYN-1011** (attended, no outcome): *Confirm closure* is **blocked**, the case returns to the
   exception queue and the missing evidence is listed. **SYN-1012** (all evidence): *Confirm closure* closes it.
5. As **coordinator1**, call `POST /api/v1/cases/{id}/close` through the API: **403**, and the denial is audited.
6. Sign in as **auditor1**: any case, *Audit trail*. Open **Analytics** (labelled synthetic).
7. Edge cases (full list in [docs/EDGE_CASES.md](docs/EDGE_CASES.md)): **SYN-1015** missed appointment (book again as
   coordinator), **SYN-1021** provider asked for information, **SYN-1009** rejected referral needing an alternative
   provider, **SYN-1016** a case still on workflow v1, **SYN-1022** closed on an approved override. To try an override:
   as **clinician1** open a case in closure review that is missing only evidence (SYN-1011), *Request override* with a
   reason, then as **admin1** approve it and as **clinician1** close with it.

### API

| Area | Endpoints |
|---|---|
| Cases | `POST /api/v1/cases` (idempotent on `sourceSystem`+`externalEventId`), `GET /api/v1/cases?queue=&status=&owner=&page=&size=`, `GET /api/v1/cases/{id}`, `GET /api/v1/cases/{id}/timeline`, `GET /api/v1/cases/{id}/audit` |
| Workflow | `POST /api/v1/cases/{id}/assign` (person and/or `teamCode`), `POST /api/v1/cases/{id}/actions` (acknowledge, clinical decision, confirmatory test and result, consultation and outcome, care decision, information response, confirmation, follow-up, retry, resume), `POST /api/v1/cases/{id}/tasks`, `PATCH /api/v1/tasks/{id}`, `GET /api/v1/cases/{id}/ownership-history` |
| AI + approval | `POST /api/v1/cases/{id}/ai-summary`, `POST /api/v1/cases/{id}/draft-communication`, `GET /api/v1/drafts`, `PATCH /api/v1/drafts/{id}`, `POST /api/v1/drafts/{id}/approve`, `POST /api/v1/drafts/{id}/reject` |
| Referrals and appointments | `POST /api/v1/cases/{id}/referrals`, `POST /api/v1/referrals/{id}/events`, `POST /api/v1/referrals/{id}/appointments`, `PATCH /api/v1/appointments/{id}`, `GET /api/v1/cases/{id}/appointments` |
| Closure | `POST /api/v1/cases/{id}/closure-check`, `POST /api/v1/cases/{id}/close`, `POST /api/v1/cases/{id}/closure-override-requests`, `POST /api/v1/closure-override-requests/{id}/decision`, `POST /api/v1/cases/{id}/reopen` |
| Consent | `POST /api/v1/consents`, `GET /api/v1/consents?patient=` (also `consents` on `POST /api/v1/cases`) |
| Teams and workflows | `GET/POST /api/v1/teams`, `POST /api/v1/teams/{code}/members`, `GET /api/v1/workflows`, `GET /api/v1/workflows/{id}` |
| Other | `GET /api/v1/analytics/summary`, `GET /api/v1/me`, `GET /api/v1/users`, `POST /api/v1/users/{username}/deactivate` and `/activate` (administrators), `POST /api/v1/admin/gap-detection/run` |
| Audit | `GET /api/v1/cases/{id}/audit`, `POST /api/v1/audit/verify`, `GET /api/v1/audit/verifications` (auditors and administrators) |
| Ops | `GET /health`, `GET /ready`, `GET /version` (unauthenticated) |

Cross-cutting: role checks on every route, request validation, optimistic concurrency (`expectedVersion` ->
`409 STALE_VERSION`), stable error body `{code, message, correlationId, details?}` (`X-Correlation-Id` is propagated),
bounded pagination, rate limits (`429 RATE_LIMITED` with `Retry-After`), no stack traces or SQL in responses.

---

## Testing

```bash
just ci            # ruff, mypy, backend tests, web lint and build
just test          # backend unit, integration, contract and end-to-end tests
just test-pg       # the suite on PostgreSQL as the restricted role (row-level security applies)
just security      # dependency, SAST, secret and image scans, SBOMs
just rollback-check   # the previous release on the new schema
just alerts-test   # alert rule unit tests
```

CI (`.github/workflows/ci.yml`) runs the same gates on every pull request and push to `main`.

---

## Production deployment

The API refuses to start in `JEEVORA_ENVIRONMENT=production` unless it is safe: OIDC auth, PostgreSQL, no seeding, no
auto-migrate, trusted hosts, https-only CORS, rate limiting on, an audit key of at least 32 characters, secrets from Key
Vault (not plain environment variables) and a database role that cannot bypass row-level security. One image runs the
API, the deadline and audit-verification worker (`jeevora-worker`) and the migration step (`jeevora-migrate`).

```bash
psql "$ADMIN_URL" ... -f infra/postgres/roles.sql   # once per server: migrator, app, worker, audit-reader roles
cp .env.production.example .env.production      # fill in; never commit it (secrets are Key Vault secret NAMES)
TAG=1.0.0 REGISTRY=registry.example.org/jeevora/ just push
just prod-config                                 # validates settings without starting anything
just prod-deploy jeevora.example.org             # migrate, start api + worker + web, wait healthy, verify
just prod-check jeevora.example.org              # re-run the checks any time
TOKEN=<access token> just check-token            # authenticated check
just prod-rollback <previous-tag> jeevora.example.org
```

Checking on a deployment: `just prod-ps`, `just prod-logs api`, `just prod-logs worker`. What "healthy" means and the
rollback and migration policy are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) section 12.

Security and operations commands: `just test-pg` (the test suite on PostgreSQL as the restricted role, so row-level
security applies to every test), `just security` (dependency, SAST, secret, image scans and SBOMs), `just audit-verify`
(recompute the audit hash chain), `just db-backup` and `just db-restore-drill` (`infra/postgres/`),
`just verify-oidc` (identity check against a real tenant), `just rollback-check` (the previous release on the new schema) and
`just load-baseline` (care-loop load test plus restore drill; results in `docs/perf/`), `just alerts-test` and `just alerts-drill`
(alert rules, their unit tests and a live drill; `infra/monitoring/` has the collector config and the runbook).

Known blockers before real production use (details in section 14 of the architecture doc): the Auth0 tenant is written as
code (`infra/auth0/`) but not applied, so there has been no real sign-in yet; Key Vault and the WAF policy have not been
tried in Azure; the restore drill has run locally, not on the production server; metrics and alerting (P2) are not
built; and real patient data needs privacy and clinical-safety review first.

### Sign-in (OAuth2)

The web app signs in with Authorization Code + PKCE and sends the JWT access token as a bearer token; the API validates
it against the identity provider's JWKS. Auth0 is the intended provider. To try the whole flow locally without a tenant:

```bash
just dev-idp 0.0.0.0     # terminal 1: dev OAuth2 provider on :9000 (local only)
just up-oidc             # terminal 2: stack with the API in OIDC mode; open http://localhost:5173
```

---

## Documentation map

| Need | Read |
|---|---|
| How it works, deployment, rollback and migration policy | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| What is built and what is not | [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md) |
| Plan and phases | [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) |
| Threats and mitigations | [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) |
| Edge cases | [docs/EDGE_CASES.md](docs/EDGE_CASES.md) |
| Design decisions | [docs/adr/](docs/adr/README.md) |
| Backup and restore drill | [docs/RESTORE_DRILL.md](docs/RESTORE_DRILL.md) |
| Performance baselines | [docs/perf/](docs/perf/README.md) |
| Every change | [docs/CHANGELOG.md](docs/CHANGELOG.md) |
| Release notes | [docs/releases/](docs/releases/) |
| How to contribute and release | [CONTRIBUTING.md](CONTRIBUTING.md) |

---

## Releases

`VERSION` is the only place the release number is written (`backend/pyproject.toml` must equal it). Merging a change to `VERSION` on `main` runs CI and the [`release`](.github/workflows/release.yml) workflow, which creates the GitHub Release `vX.Y.Z` (a pre-release while `0.x`) with the notes from `docs/releases/X.Y.Z.md`. Deployment is a separate, approved step: run the [`deploy`](.github/workflows/deploy.yml) workflow with the tag. Steps are in [CONTRIBUTING.md](CONTRIBUTING.md#releasing).

---

## Roadmap and known issues

The full plan is in [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md). Known blockers before real production use (details in section 14 of the architecture doc):

- The Auth0 tenant is written as code (`infra/auth0/`) but not applied, so there has been no real sign-in yet.
- Key Vault and the WAF policy have not been tried in Azure.
- The restore drill has run locally, not on the production server.
- The delivery pipeline (`deploy`) has not run against a real staging host.
- Real patient data needs privacy and clinical-safety review first.

---

## Contributing

Contributions are welcome. The short version, with the full rules in [CONTRIBUTING.md](CONTRIBUTING.md):

1. Branch from `main` (`task/<name>`).
2. Keep the workflow core deterministic: no AI call decides state, ownership or closure.
3. Add tests, run `just ci`, and add a line under **Unreleased** in `docs/CHANGELOG.md` in the same commit.
4. Open a pull request describing what changed, what you ran, and anything you could not verify.

---

## License

**No license has been chosen yet**, so by default all rights are reserved and nobody else may legally use, copy or modify the code. Add a `LICENSE` file before accepting outside contributions.

---

## Security notes

- Demo auth is for local/test only and is rejected in production; production validates OAuth2 bearer tokens (signature,
  issuer, audience, expiry, asymmetric algorithms only) issued to the web app through Authorization Code + PKCE.
- Secrets: in production `JEEVORA_DATABASE_URL`, the worker and migration URLs and the audit key come from Azure Key Vault
  through the managed identity; a plain environment variable is refused. `.env.production` is git-ignored and holds only
  Key Vault secret names. Local and demo runs use environment variables.
- The frontend keeps the access token (or demo credentials) in memory only; a reload signs in again.
- Tenant isolation is enforced in the application and, on PostgreSQL, by row-level security; the API and worker run as
  restricted roles that cannot change history or the schema. The audit trail is a tamper-evident hash chain, verified
  hourly. Request budgets are per identity, address and endpoint kind (`429`), logs are redacted, and an OIDC token
  claim maps users to their organisation. Not yet done: a real Auth0 tenant, and a deployed WAF.
