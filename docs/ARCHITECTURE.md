# Jeevora architecture

Implementation architecture of the Python/FastAPI build, with a fallback checklist (section 14) for finding what is
missing against the implementation plan (Phases 0-14). It describes what exists in this repository; anything not built
is listed in section 14, never implied.

> **Data boundary.** Intake validation only accepts synthetic patient identifiers (`SYN-...`). Running in production
> means running the platform for synthetic or de-identified use until the privacy and clinical-safety reviews are done
> and that rule is changed on purpose (section 9.5).

## 1. Purpose and scope

Jeevora orchestrates the follow-up of an actionable screening result across providers: every case has an owner, a next
action and a due date, exceptions are surfaced, AI only assists with drafts, and a case closes only with evidence and a
clinician's confirmation. One fictional pathway (`pathway-a-v1`) is implemented.

Principles carried into the code:

| Principle | Where it is enforced |
|---|---|
| Workflow first, deterministic | `workflows/policy.py`, `workflows/engine.py`; no model output is consulted |
| AI assists, never decides | `agents/` + `application/ai.py`; orchestrator has no access to transition or closure commands |
| Evidence before closure | `application/closure.py`, re-validated inside the closing transaction |
| Every change attributable | `case_event` + `audit_event` written in the same transaction as the change |
| Secure failure | provider/worker failure falls back or skips; nothing advances silently |
| Idempotent | unique keys on source event, referral event and open exception task |
| No unowned work | role-based auto-assignment; unowned cases raise `R-UNASSIGNED` |

## 2. System context

```mermaid
flowchart LR
    user[Coordinator / Clinician / Admin / Auditor] --> web[Web app<br/>React + TypeScript]
    ext[Simulated external systems<br/>lab, referral provider] -->|REST, integration role| api
    web -->|/api, Bearer or Basic| api[Jeevora API<br/>FastAPI]
    api --> db[(PostgreSQL)]
    worker[Deadline worker] --> db
    api -. validates tokens .-> idp[OIDC identity provider<br/>TBD]
    api -. future .-> model[Model provider<br/>via ModelGateway]
    api -. future .-> kv[Key Vault / secret store]
```

Solid lines exist today. Dotted lines are designed seams with no implementation behind them.

## 3. Deployable units

```mermaid
flowchart TB
    subgraph Image[jeevora-api image, one build, three commands]
        A[uvicorn jeevora.main:create_app<br/>API]
        W[jeevora-worker<br/>deadline and escalation]
        M[jeevora-migrate<br/>release step]
    end
    N[nginx + static web<br/>jeevora-web image] -->|/api| A
    A --> P[(PostgreSQL)]
    W --> P
    M --> P
```

| Unit | Command | Lifecycle | Scales |
|---|---|---|---|
| API | `uvicorn jeevora.main:create_app --factory` | long-running, health + readiness probes | horizontally, stateless |
| Worker | `jeevora-worker` | long-running loop (`WorkerCycle`): outbox every `JEEVORA_OUTBOX_INTERVAL_SECONDS`, gap detection every `JEEVORA_GAP_INTERVAL_SECONDS`, audit verification hourly; heartbeat each tick | replicas are safe: PostgreSQL advisory lock allows one gap run at a time, outbox claims use `SKIP LOCKED` |
| Migrate | `jeevora-migrate` | one-shot release step, exits | n/a |
| Web | nginx serving the Vite build, proxies `/api/` to the API | long-running | horizontally |

Local development runs everything in one process (`JEEVORA_GAP_ENABLED=true`, SQLite or compose PostgreSQL, demo auth,
seed data). Production runs them as separate units (section 12).

## 4. Backend structure

`backend/src/jeevora/` follows the plan's package boundaries. Dependencies point inward:
`api -> application -> workflows/agents/integrations -> domain`; `infrastructure` supplies persistence and is used by
`application` and `workflows` through SQLAlchemy sessions.

| Package | Responsibility | Key modules |
|---|---|---|
| `domain/` | Enums, `Actor` (carries `org_id`), `ApiError`, tenancy constants; standard library only | `enums.py`, `actor.py`, `errors.py`, `tenancy.py` |
| `workflows/` | Pathway definition and state engine, gap detection, scheduler | `policy.py`, `engine.py`, `gap_detection.py`, `scheduler.py` |
| `application/` | Use cases and the read side. `commands.py` (requests) and `views.py` (responses) are the wire contract; `pagination.py` bounds every collection | `pagination.py`, `cases.py`, `actions.py`, `referrals.py`, `drafts.py`, `closure.py`, `evidence.py`, `queries.py`, `analytics.py`, `audit.py`, `ai.py`, `services.py` |
| `agents/` | `ModelGateway` protocol, AI contracts, deterministic template gateway | `gateway.py`, `types.py`, `template.py` |
| `integrations/` | Outbound adapter boundary (simulated delivery only) | `communication.py` |
| `security/` | User directory (DB-backed), OIDC token verification | `users.py`, `oidc.py` |
| `infrastructure/` | ORM models, engine/session setup, organisation scoping, Alembic migrations, clock | `models.py`, `db.py`, `tenancy.py`, `migrate.py`, `migrations/versions/0001_init.py`, `0002_tenancy_and_workflow_definitions.py` |
| `api/` | FastAPI routers (mounted at `/api/v1`), dependencies, error mapping, middleware, API versioning, health | `cases.py`, `drafts.py`, `platform.py`, `deps.py`, `errors.py`, `middleware.py`, `versioning.py`, `health.py` |
| `observability/` | Correlation ID middleware, structured logging | `correlation.py`, `logging.py` |
| top level | `config.py` (settings + production validation), `runtime.py` (process singletons), `main.py` (app factory), `worker.py`, `seed.py` | |

`Runtime` holds process-wide singletons (settings, engine, session factory, clock, policy, gateways, OIDC verifier).
`Services` is a request-scoped bundle that wires every service to one shared `Session`, so one request is one
transaction. Tests and the seeder build `Services` directly.

## 5. Request lifecycle and transaction model

```mermaid
sequenceDiagram
    participant C as Client
    participant MW as Middleware stack
    participant D as Dependencies
    participant S as Services (one Session)
    participant DB as PostgreSQL
    C->>MW: HTTP request
    MW->>D: host check, CORS, correlation ID, headers, body limit
    D->>D: authenticate (Basic demo or Bearer OIDC), role check
    D->>S: Services(session)
    S->>DB: reads, state change, case_event, audit_event
    S-->>D: result (flush only)
    D->>DB: COMMIT (function-scoped dependency exit)
    D-->>C: response
    Note over D,DB: Any exception => ROLLBACK, then an error handler builds the body
```

- **Commit before response.** The session and service dependencies use `Depends(..., scope="function")`, so the commit
  runs after the endpoint returns and before the response is sent. A failed commit (stale version, constraint) becomes a
  `409`, not a success the client already saw. This is why the aliases in `api/deps.py` all carry `scope="function"`.
- **Middleware order** (outermost first): trusted-host (probes `/health` and `/ready` exempt), CORS, correlation ID
  (also turns unexpected exceptions into the stable `500` body), security headers, request-size limit.
- **Error body** (all errors): `{ "code", "message", "correlationId", "details"? }`. Business rule `422`, stale or
  conflicting `409`, role `403`, validation `400`, no stack traces or SQL.
- **Standalone audit.** Denials (`ACCESS_DENIED`) and stale-draft blocks (`APPROVAL_BLOCKED`) are written by a separate
  short transaction (`write_standalone`) because the request transaction rolls back.
- **Wire format.** camelCase JSON via a shared `CamelModel`; `null` fields omitted (`response_model_exclude_none`).
  A blocked closure returns `422` with the `CloseResult` body (missing evidence), which the web app treats as a normal outcome.

## 6. Domain model

### 6.1 Case state machine

The graph is **data**: each published version of a workflow definition (`pathway-a`, tables in section 7) holds its
stages, transitions, SLAs, owning roles and closure evidence, and `WorkflowPolicy` is built from those rows
(`workflows/registry.py`). A case is pinned to the version it started under (`case_record.workflow_definition_id`), so
publishing a new version never changes a case in flight. Version 1 is retired (no new cases) and version 2 is current.
Transitions are the only way status changes (`WorkflowService.transition`); pass-through states advance automatically.
Reopening a closed case is the one deliberate exception (section 8.8).

Version 2 (current), simplified; dashed edges exist only in version 2:

```mermaid
stateDiagram-v2
    [*] --> RESULT_RECEIVED
    RESULT_RECEIVED --> NOTIFICATION_PENDING: auto
    NOTIFICATION_PENDING --> NOTIFICATION_SENT: draft approved, delivered
    NOTIFICATION_PENDING --> NOTIFICATION_FAILED: draft approved, delivery failed
    NOTIFICATION_SENT --> ACKNOWLEDGEMENT_PENDING: auto
    NOTIFICATION_FAILED --> NOTIFICATION_PENDING: retry
    ACKNOWLEDGEMENT_PENDING --> ACKNOWLEDGED: acknowledgement recorded
    ACKNOWLEDGEMENT_PENDING --> OPEN_ACTION_REQUIRED: overdue (gap detection)
    ACKNOWLEDGED --> CLINICAL_REVIEW_PENDING: auto
    CLINICAL_REVIEW_PENDING --> CONFIRMATORY_TEST_PENDING: order test (v2)
    CONFIRMATORY_TEST_PENDING --> CLINICAL_REVIEW_PENDING: result recorded (v2)
    CLINICAL_REVIEW_PENDING --> CONSULTATION_PENDING: consultation requested (v2)
    CONSULTATION_PENDING --> CONSULTATION_COMPLETED: outcome recorded (v2)
    CONSULTATION_COMPLETED --> CLINICAL_REVIEW_PENDING: auto (v2)
    CLINICAL_REVIEW_PENDING --> ACTION_DEFINED: clinician decision
    ACTION_DEFINED --> REFERRAL_PREPARED: pathway REFERRAL (v2)
    REFERRAL_PREPARED --> REFERRAL_SENT: sent (v2)
    ACTION_DEFINED --> CONFIRMATION_PENDING: pathway CONFIRMATION
    CONFIRMATION_PENDING --> FOLLOW_UP_REQUIRED: patient confirmation
    REFERRAL_SENT --> REFERRAL_INFO_REQUESTED: provider asks for information (v2)
    REFERRAL_INFO_REQUESTED --> REFERRAL_SENT: information sent (v2)
    REFERRAL_SENT --> REFERRAL_ACCEPTED
    REFERRAL_SENT --> REFERRAL_REJECTED
    REFERRAL_SENT --> REFERRAL_STALLED: overdue (gap detection)
    REFERRAL_REJECTED --> ALTERNATIVE_PROVIDER_REQUIRED: auto (v2)
    ALTERNATIVE_PROVIDER_REQUIRED --> REFERRAL_SENT: new referral (v2)
    REFERRAL_STALLED --> OPEN_ACTION_REQUIRED: auto
    REFERRAL_ACCEPTED --> APPOINTMENT_PENDING: auto
    APPOINTMENT_PENDING --> APPOINTMENT_MISSED: missed (v2)
    APPOINTMENT_MISSED --> APPOINTMENT_PENDING: rebooked (v2)
    APPOINTMENT_MISSED --> OPEN_ACTION_REQUIRED: attempts exhausted (v2)
    APPOINTMENT_PENDING --> APPOINTMENT_COMPLETED: attended
    APPOINTMENT_COMPLETED --> CARE_DECISION_PENDING: auto (v2)
    CARE_DECISION_PENDING --> CLOSURE_REVIEW_PENDING: care decision documented (v2)
    FOLLOW_UP_REQUIRED --> CLOSURE_REVIEW_PENDING: follow-up recorded
    OPEN_ACTION_REQUIRED --> CLOSURE_REVIEW_PENDING: resume (guarded by evidence)
    OPEN_ACTION_REQUIRED --> REFERRAL_SENT: create referral
    CLOSURE_REVIEW_PENDING --> CLOSED: clinician confirms, evidence complete or override approved
    CLOSURE_REVIEW_PENDING --> OPEN_ACTION_REQUIRED: closure blocked
    CLOSED --> [*]
```

Differences from version 1: a rejected referral goes to `ALTERNATIVE_PROVIDER_REQUIRED` instead of
`OPEN_ACTION_REQUIRED`; a missed appointment goes to `APPOINTMENT_MISSED` instead of `FOLLOW_UP_REQUIRED`; attendance
leads to `CARE_DECISION_PENDING` instead of straight to closure review; the other new states are optional detours.
`OPEN_ACTION_REQUIRED` can also resume to `NOTIFICATION_PENDING`, `ACKNOWLEDGEMENT_PENDING`, `ACKNOWLEDGED`,
`CLINICAL_REVIEW_PENDING`, `APPOINTMENT_PENDING`, `FOLLOW_UP_REQUIRED` and (v2) `CARE_DECISION_PENDING`, each guarded by
required evidence (`CaseActionService._resume`). The case remembers `previous_status` so a late acknowledgement is
accepted. A version-2 case that tries a step only version 1 lacks (or the reverse) gets `422 ILLEGAL_TRANSITION`, and
`available_actions` only offers steps the case's own version defines.

Next action, SLA and owning role per state (stored on `workflow_stage`; a deployment can override with
`JEEVORA_SLA_HOURS` and an organisation with `sla_rule`):

| State | Next action | SLA | Owner role |
|---|---|---|---|
| `NOTIFICATION_PENDING` | `SEND_NOTIFICATION` | 24 h | coordinator |
| `NOTIFICATION_FAILED` | `RETRY_NOTIFICATION` | 8 h | coordinator |
| `ACKNOWLEDGEMENT_PENDING` | `RECORD_ACKNOWLEDGEMENT` | 72 h | coordinator |
| `CLINICAL_REVIEW_PENDING` | `RECORD_CLINICAL_DECISION` | 48 h | clinician |
| `CONFIRMATORY_TEST_PENDING` (v2) | `RECORD_CONFIRMATORY_RESULT` | 96 h | clinician |
| `CONSULTATION_PENDING` (v2) | `RECORD_CONSULTATION_OUTCOME` | 120 h | clinician |
| `ACTION_DEFINED` | `CREATE_REFERRAL` | 24 h | coordinator |
| `REFERRAL_PREPARED` (v2) | `SEND_REFERRAL` | 24 h | coordinator |
| `CONFIRMATION_PENDING` | `RECORD_CONFIRMATION` | 72 h | coordinator |
| `REFERRAL_SENT` | `AWAIT_REFERRAL_RESPONSE` | 72 h | coordinator |
| `REFERRAL_INFO_REQUESTED` (v2) | `RESPOND_INFO_REQUEST` | 48 h | coordinator |
| `ALTERNATIVE_PROVIDER_REQUIRED` (v2) | `CREATE_REFERRAL` | 24 h | coordinator |
| `APPOINTMENT_PENDING` | `AWAIT_APPOINTMENT_OUTCOME` | 336 h | coordinator |
| `APPOINTMENT_MISSED` (v2) | `REBOOK_APPOINTMENT` | 48 h | coordinator |
| `CARE_DECISION_PENDING` (v2) | `RECORD_CARE_DECISION` | 72 h | clinician |
| `FOLLOW_UP_REQUIRED` | `RECORD_FOLLOW_UP` | 168 h | coordinator |
| `OPEN_ACTION_REQUIRED` | `RESOLVE_EXCEPTION` | 24 h | coordinator |
| `CLOSURE_REVIEW_PENDING` | `REVIEW_CLOSURE` | 24 h | clinician |

Ownership (section 8.7a): entering a state owned by a role the current owner does not hold hands the case to the
least-loaded active user of that role, preferring members of the role's team (ties by username). If nobody can take
it the case stays with the team (a team queue, not unowned). Every change writes `ownership_history` and an
`OWNER_ASSIGNED` event. AI never changes ownership.

### 6.2 Closure evidence

Stored per definition version in `evidence_rule` (`ALL` is the baseline):

| Pathway | Required evidence (version 2) |
|---|---|
| all | `NOTIFICATION_DELIVERED`, `ACKNOWLEDGEMENT`, `CLINICAL_DECISION` |
| `REFERRAL` | + `REFERRAL_ACCEPTED`, `APPOINTMENT_ATTENDED`, `OUTCOME_RECEIVED`, `CARE_DECISION_DOCUMENTED` |
| `CONFIRMATION` | + `PATIENT_CONFIRMATION`, `FOLLOW_UP_COMPLETED` |

Version 1 had no `CARE_DECISION_DOCUMENTED`. Optional steps also record evidence (`CONFIRMATORY_RESULT`,
`CONSULTATION_OUTCOME`). The care decision is a coded value (`TREATMENT_PLAN`, `SURVEILLANCE_PLAN`,
`NO_FURTHER_ACTION`) plus a document reference; Jeevora records that it exists and never interprets it.

Closing needs the `CLINICIAN` role, a matching `expectedVersion`, the case in `CLOSURE_REVIEW_PENDING`, and a fresh
validation inside the same transaction. A failed check records `CLOSURE_BLOCKED`, moves the case to
`OPEN_ACTION_REQUIRED` and returns the missing evidence. The closure check also returns `requiredApprovalRole`,
`workflowVersion` and `overridePossible`. Every closure writes a `closure_record` (evidence present, anything waived,
who closed and approved, workflow version) and sets `case_record.closure_outcome`.

**Override (authorised decision instead of evidence).** Applies only to a case in closure review that is missing
evidence and nothing else. A clinician requests it with a reason (at least `JEEVORA_CLOSURE_OVERRIDE_MIN_REASON`
characters) naming exactly the missing evidence; a different person with the `ADMIN` role approves or rejects
(`JEEVORA_CLOSURE_OVERRIDE_TWO_PERSON=false` makes it single-person, `JEEVORA_CLOSURE_OVERRIDE_ENABLED=false` turns it
off); a clinician then closes with `overrideRequestId`. The gate is re-run at close time and the approved request must
still cover everything missing. The outcome is `CLOSED_WITH_OVERRIDE` and is counted separately in analytics. Requests,
approvals and the closure are audited. An approved request can be used once and only for its own case.

**Reopen.** `POST /cases/{id}/reopen` (clinician or admin, reason required) returns a closed case to
`OPEN_ACTION_REQUIRED` and stamps the closure record with who reopened it and why (section 8.8).

### 6.3 Roles and permissions

The single source is `domain/permissions.py`: a `Permission` enum and a `MATRIX` of permission to roles (an assertion
fails at import if a permission is missing). Routes name the permission they need (`api/deps.py`), services call
`actor.authorize(Permission.X)` again, and nothing lists roles anywhere else. `tests/integration/test_permission_matrix.py`
checks every permission against every role, and every API-enforced permission against a real request for every role.

| Capability | COORDINATOR | CLINICIAN | ADMIN | AUDITOR | INTEGRATION |
|---|:-:|:-:|:-:|:-:|:-:|
| Read cases, timeline, analytics | yes | yes | yes | yes | no |
| Create case (intake) | yes | no | yes | no | yes |
| Assign owner | yes | no | yes | no | no |
| Draft, edit, approve, reject communications | yes | yes | no | no | no |
| Acknowledge, confirmation, follow-up, retry, resume, tasks | yes | yes | no | no | no |
| Create referral | yes | yes | no | no | no |
| Report referral events | yes | no | yes | no | yes |
| Record clinical decision | no | **yes** | no | no | no |
| Closure check | yes | yes | yes | no | no |
| Close case | no | **yes** | no | no | no |
| Request a closure override | no | **yes** | no | no | no |
| Approve or reject an override (not your own) | no | no | **yes** | no | no |
| Reopen a closed case | no | yes | yes | no | no |
| Order confirmatory test, document care decision | no | **yes** | no | no | no |
| Request consultation | yes | yes | no | no | no |
| Book and update appointments | yes | yes | yes | no | yes |
| Create teams, set members | no | no | **yes** | no | no |
| Record patient consent | yes | no | yes | no | yes |
| Read teams, ownership history, workflow definitions | yes | yes | yes | yes | no |
| Read audit trail | no | no | yes | yes | no |
| Run gap detection, list users | users: yes | users: yes | both | no | no |
| Integration-failure queue (replay, discard), worker status | no | no | **yes** | no | no |
| Feature flags, shadow mode and its report | no | no | **yes** | no | no |

Enforced twice: a route-level dependency (`api/deps.py`) and `Actor.authorize(...)` inside each service, so services
stay safe when called from the seeder or worker.

**Team scope (who may change which case).** A role says what someone may do; scope says to which cases
(`application/access.py`, `JEEVORA_TEAM_SCOPING`). Administrators, auditors, integrations and the system act for the
whole organisation. Coordinators and clinicians may change a case they own, a case with no responsible team, a case of
a team they belong to, or a case with an open task assigned to them (escalations, follow-ups). `off` disables it;
`write` (default) scopes changes only, so everyone still sees the same journey; `read_write` also hides other teams'
cases from lists, detail, timeline, ownership history, pending drafts, AI summaries and closure checks (they answer `404`).
Every change path checks the case's team, including task updates and referral events. A closed case accepts no further
task changes. A refused change is `403` and is audited against the case as
`ACCESS_DENIED`. Provider drafts that contain markup or links are rejected like clinical wording (the template is used).

## 7. Data model

```mermaid
erDiagram
    organization ||--o{ team : "has"
    organization ||--o{ app_user : "members"
    organization ||--o{ case_record : "owns"
    team ||--o{ team_member : "members"
    workflow_definition ||--o{ workflow_stage : "stages"
    workflow_definition ||--o{ workflow_transition : "edges"
    workflow_definition ||--o{ evidence_rule : "closure evidence"
    workflow_definition ||--o{ escalation_rule : "ladder"
    workflow_definition ||--o{ sla_rule : "org SLA overrides"
    workflow_definition ||--o{ case_record : "pinned version"
    case_record ||--o{ case_event : "history"
    case_record ||--o{ task_item : "tasks"
    case_record ||--o{ referral : "referrals"
    referral ||--o{ appointment : "attempts"
    case_record ||--o{ ownership_history : "hand-offs"
    case_record ||--o{ closure_record : "closures"
    case_record ||--o{ closure_override_request : "override requests"
    case_record ||--o{ communication : "drafts"
    case_record ||--o{ evidence : "evidence"
    referral ||--o{ referral_event : "external events"
    organization { uuid id PK; string code UK; string name; bool active }
    team { uuid id PK; uuid org_id FK; string code; string name; string handles_role }
    team_member { uuid team_id PK; string username PK; string team_role "MEMBER or LEAD" }
    app_user { string username PK; uuid org_id FK; string display_name; json roles; bool active }
    workflow_definition { uuid id PK; string code; int version; string status "DRAFT PUBLISHED RETIRED" }
    workflow_stage { uuid id PK; string status; string owner_role; string next_action_type; int sla_hours; string auto_next; bool terminal }
    workflow_transition { uuid id PK; string from_status; string to_status }
    evidence_rule { uuid id PK; string pathway "ALL = baseline"; string evidence_type }
    escalation_rule { uuid id PK; string status; int level; int after_hours; string destination_type }
    sla_rule { uuid id PK; uuid org_id FK; string status; int hours }
    case_record { uuid id PK; uuid org_id FK; uuid workflow_definition_id FK; string synthetic_patient_id; string status; string owner_id; uuid owner_team_id FK; int escalation_level; string closure_outcome; datetime next_action_due_at; string pathway; int version }
    case_event { uuid id PK; uuid org_id FK; uuid case_id FK; string event_type; datetime event_timestamp; json structured_details; string correlation_id }
    task_item { uuid id PK; uuid org_id FK; string rule_id; string open_key UK; string status }
    referral { uuid id PK; uuid org_id FK; uuid supersedes_referral_id FK; datetime prepared_at; datetime received_at; string acceptance_status; string appointment_status; string outcome_status }
    appointment { uuid id PK; uuid org_id FK; uuid referral_id FK; int attempt; datetime scheduled_at; string status }
    ownership_history { uuid id PK; uuid org_id FK; uuid case_id FK; string from_owner_id; string to_owner_id; string basis; string external_party; string reason }
    closure_record { uuid id PK; uuid org_id FK; string outcome; json evidence_present; json waived_evidence; string approved_by; string workflow_version; datetime reopened_at }
    consent { uuid id PK; uuid org_id FK; string synthetic_patient_id; string purpose; string channel; string status; string source }
    closure_override_request { uuid id PK; uuid org_id FK; string requested_by; string reason; json waived_evidence; string status }
    referral_event { uuid id PK; uuid org_id FK; string external_event_id; bool applied }
    communication { uuid id PK; uuid org_id FK; string approval_status; string delivery_status; bool ai_generated; json supporting_facts }
    evidence { uuid id PK; uuid org_id FK; string evidence_type; string reference }
    audit_event { uuid id PK; uuid org_id FK; uuid case_id "no FK"; string action; json before_state; json after_state; string correlation_id; bigint seq; string prev_hash; string row_hash }
    audit_chain_head { uuid org_id PK; bigint last_seq; string last_hash }
    audit_verification { uuid id PK; uuid org_id FK; datetime checked_at; bool ok; bigint first_break_seq; string problem }
```

Tenant tables (every table above with `org_id` except `app_user`) are scoped to one organisation. Workflow definitions
are shared by all organisations; an organisation changes a stage's service level through `sla_rule` rather than by
editing the shared definition. `workflow_stage.sla_hours` is the default. Definition rows are seeded by
migrations from frozen snapshots (`migrations/seed_pathway_a_v1.py`, `seed_pathway_a_v2.py`) and read at run time by
`workflows/registry.py`; `tests/integration/test_workflow_definition_seed.py` fails if the stored rows and the
snapshots differ. Escalation rungs for version 2 are seeded by migration 0005.

Integrity rules that carry behaviour (schema: `infrastructure/migrations/versions/`, kept in sync with the
ORM by `tests/contract/test_api_contract.py::test_migrations_match_the_orm_models`):

| Rule | Mechanism |
|---|---|
| One case per source event, per organisation | unique `(org_id, source_system, external_event_id)` |
| One open exception per case and rule | unique `task_item.open_key = "<caseId>:<rule>"`, cleared when resolved |
| One applied event per referral event ID | unique `(referral_id, external_event_id)` |
| No lost updates | `case_record.version` (SQLAlchemy `version_id_col`) plus the caller's `expectedVersion` |
| Valid status values | check constraints on `status`, `closure_status`, task status |
| Audit rows survive denials and cannot be changed | `audit_event.case_id` is not a foreign key; database triggers refuse update, delete and truncate; rows carry a chain position (8.1) |
| Timestamps | timezone-aware UTC on every backend (`UTCDateTime`) |
| Organisation isolation | application layer and PostgreSQL row-level security, section 8.7 |

Concurrency: the API checks `expectedVersion` (`409 STALE_VERSION`); the ORM version column catches a race between two
requests that both passed the check (`409 STALE_VERSION` via `StaleDataError`).

## 8. Key mechanisms

### 8.1 Event history and audit

`case_event` is the operational timeline (what happened, source, actor, structured details, no free text). `audit_event`
is the accountability record (actor, before and after snapshot, reason, correlation ID). Both are written in the
transaction of the change, so there is never a state change without both.

**Tamper evidence (P1.4, ADR 0002).** Each organisation's `audit_event` rows form a hash chain:
`row_hash = HMAC-SHA256(key, canonical(row, seq, prev_hash))`, with the key held outside the database
(`JEEVORA_AUDIT_CHAIN_KEY`, Key Vault in production). Rows are queued in the session and sealed when the transaction
commits: a `before_commit` hook locks the organisation's `audit_chain_head` row (`SELECT ... FOR UPDATE`), assigns the
next sequence numbers and inserts the rows, so concurrent writers of one organisation serialise for the length of a
commit and a request's separate denial transaction can never wait on its own open transaction. Database triggers
refuse UPDATE, DELETE and TRUNCATE of `audit_event` for every role (and an insert without a chain position), and the
application roles hold no such privilege (9.4).

`AuditChainVerifier` recomputes a chain and detects an edited, deleted, inserted or reordered row, a removed tail and
a wrong key. It runs hourly in the worker (`JEEVORA_AUDIT_VERIFY_INTERVAL_SECONDS`), on demand with
`POST /api/v1/audit/verify` (`VERIFY_AUDIT`: auditor, administrator; results via `GET /api/v1/audit/verifications`)
and as `jeevora-audit-verify` (non-zero exit on a break; used by the restore drill). A break is stored in
`audit_verification` and logged at CRITICAL as `AUDIT_CHAIN_BROKEN org=... first_break_seq=...` for the alerting
pipeline; every run logs the chain head (`AUDIT_CHAIN_OK ... head_seq ... head_hash ...`), which is the copy kept
outside the database that makes tail truncation detectable. Rows written before the chain existed have no position
and are counted as `legacy`; the key has no rotation scheme yet.

### 8.2 Gap detection and the worker

`GapDetectionService.run_once()` evaluates every open case in its own transaction:

- `ACKNOWLEDGEMENT_PENDING` past due -> `OPEN_ACTION_REQUIRED` ("Acknowledgement overdue").
- `REFERRAL_SENT` past due -> `REFERRAL_STALLED` -> `OPEN_ACTION_REQUIRED`.
- Rules `R-OVERDUE`, `R-UNASSIGNED` (no person *and* no team) and the escalation rungs `R-ESCALATION-<n>` raise one
  exception task per case and rule (the `open_key` makes this idempotent) and resolve it when the condition clears.
- The escalation ladder (`escalation_rule`, version 2: level 1 after 24 h overdue to the team lead, level 2 after 72 h
  to an administrator) assigns each rung's task to its destination, records an `ESCALATED` event and sets
  `case_record.escalation_level`. Escalation never changes the owner; the level resets when the case moves on.

`run_scheduled()` first takes a PostgreSQL session-level advisory lock; a replica that cannot get it skips the run.
A failure on one case increments `conflicts` and does not stop the run. Runs are safe to repeat (tested). A run has a
time budget (`JEEVORA_WORKER_RUN_TIMEOUT_SECONDS`, default 300 s): when it is exceeded the run stops between cases,
reports `timedOut` and the rest waits for the next run. On PostgreSQL each evaluated case also runs under a statement
timeout (`JEEVORA_WORKER_CASE_TIMEOUT_MS`, default 15 s), so one case that stalls the database is abandoned, not waited on.

### 8.2a Outbox, retries, dead letter and worker health (P2.1 to P2.3)

Approving a draft no longer calls the channel inside the request. It marks the draft as queued (`communication.queued_at`; the API shows `deliveryStatus` `QUEUED`, but the stored
status stays `NOT_SENT` so the previous release can still read it, see 12.3) and
writes an `outbox_event` (kind `NOTIFICATION_SEND`) in the same transaction, so the event exists if and only if the
approval committed. `OutboxDispatcher` (`application/outbox_dispatcher.py`) does the rest:

1. **Claim.** For each organisation (under its own scope, so row-level security applies) it takes due `PENDING` events
   with `FOR UPDATE SKIP LOCKED`, sets `PROCESSING`, counts the attempt and sets an expiry (`JEEVORA_OUTBOX_LOCK_SECONDS`,
   default 120 s). Replicas therefore share the work.
2. **Send, then record.** The handler revalidates what was true at approval (case still `NOTIFICATION_PENDING`, consent
   still granted; otherwise the event is `DISCARDED`, the draft goes back to `NOT_SENT` and the reason is audited),
   sends with the event's `dedupe_key` as **idempotency key**, then records the delivery result, the evidence and the case
   transition and marks the event `DONE` in one transaction. A delivery the provider *reports* as failed is a result
   (`NOTIFICATION_FAILED`), not a retry; an exception from the adapter is transient and retried.
3. **No lost, no doubled action.** A crash before the send leaves a claim that expires; the next dispatcher releases it
   (`reaped`) and sends. A crash after the send repeats the send with the same key, which the provider answers without
   delivering again. The guarantee is at-least-once delivery plus an idempotent receiver. `enqueue` with a key that
   exists returns the existing event, so a repeated request queues one send.
4. **Retries.** Exponential backoff with jitter (`JEEVORA_OUTBOX_BACKOFF_BASE_SECONDS` 30, cap `..._MAX_SECONDS` 3600),
   `JEEVORA_OUTBOX_MAX_ATTEMPTS` (5). After the last attempt the event is `DEAD_LETTER` and audited
   (`OUTBOX_DEAD_LETTERED`). Claims that expire after the last attempt dead-letter too.
5. **Integration-failure queue.** `GET /operations/integration-failures` lists dead letters;
   `POST .../{id}/replay` (fresh attempts, same idempotency key) and `POST .../{id}/discard` need a reason and the
   `MANAGE_INTEGRATIONS` permission (administrators) and are audited (`OUTBOX_REPLAYED`, `OUTBOX_DISCARDED`).
6. **Correlation.** The request's correlation ID is stored on the event and restored while the worker handles it, so
   the worker's case events and log lines carry the ID of the approval that caused them.

`JEEVORA_OUTBOX_INLINE_DISPATCH` (default `true`) makes the approving request drain its own events right after commit,
so the reviewer sees the outcome in the reply; it is only a latency shortcut. With it off the worker sends. A failure of
the inline attempt is never an error for the caller: the event is already durable.

**Worker health.** `WorkerCycle` (`workflows/worker_cycle.py`, shared by `jeevora-worker` and the in-process dev loop)
runs the outbox every `JEEVORA_OUTBOX_INTERVAL_SECONDS` (5), gap detection and audit verification on their own
intervals, never lets one duty's failure stop another, and upserts a `worker_heartbeat` row at the end of every tick.
`GET /operations/status` (administrators) reports each worker's age and `stale` flag (older than
`JEEVORA_WORKER_STALE_SECONDS`, 180), outbox counts per status, the age of the oldest pending event (outbox lag) and a list of
problems (no live worker, dead letters, lag). These are the signals the alerts of P2.5 use (section 11).

### 8.2b Feature flags and shadow mode (P2.6, P2.7)

Flags are per-organisation overrides in `feature_flag` (no row means the default), read on every use (cached per
request), changed by administrators with `POST /operations/flags/{flag}` (a reason is required; audited as
`FEATURE_FLAG_CHANGED`) and listed by `GET /operations/flags`.

| Flag | Default | Off means |
|---|---|---|
| `AI_ASSISTANCE` | on | summaries and drafts use the deterministic template (and `JEEVORA_AI_ENABLED=false` forces this whatever the flag says) |
| `OUTBOUND_SENDS` | on | approved notifications wait in the outbox, are held without using an attempt and go out when it is switched back on |
| `INTEGRATION_RESULT_FEED` | on | the result-feed identity cannot create cases (503 `FEATURE_DISABLED`; staff are unaffected) |
| `INTEGRATION_REFERRAL_FEED` | on | the integration identity cannot report referral events or book appointments (503) |
| `SHADOW_MODE` | **off** | (on) observe only, see below |

**Shadow mode** is for the pilot: Jeevora watches while people do the work elsewhere. Intake and detection run and the
dashboard works, but nothing that would change the world happens, and each such action is written once, per case and
situation, to `shadow_action` as "would have done":

- approving a draft is refused with 409 `SHADOW_MODE` (recorded as `SEND_NOTIFICATION`, audited as `SHADOW_SUPPRESSED`);
  a send queued before the switch is discarded unsent by the dispatcher;
- automatic owner assignment by stage role is not done (`ASSIGN_OWNER` records who would have got the case);
- a gap-detection run evaluates the same rules but creates no task and moves no case; it records the state changes
  (`STATE_CHANGE`), exception tasks (`EXCEPTION`) and escalation rungs (`ESCALATION`) it would have made.

`GET /operations/shadow-report` gives the totals per kind and the newest entries: the gap report to compare with what
people actually did. Turning shadow mode off makes the next run act on whatever is overdue then. Humans' own actions
(assigning, recording a step) are not blocked: shadow mode limits what the system does by itself.

### 8.3 Referral and appointment tracking

External responses arrive as separate events (`RECEIVED`, `INFO_REQUESTED`, `ACCEPTED`, `REJECTED`,
`APPOINTMENT_BOOKED`, `ATTENDED`, `MISSED`, `OUTCOME_RECEIVED`) through `POST /api/v1/referrals/{id}/events`. Each is
idempotent on its external event ID, out-of-order events are recorded but not applied (`applied=false`), and late
events never overwrite a newer case state. Attendance does not close a case: the outcome and a documented care
decision are required.

- **Prepared then sent.** In version 2 creating a referral passes through `REFERRAL_PREPARED` (`prepared_at`);
  `received_at` is set by the `RECEIVED` event. A referral that replaces a rejected or stalled one carries
  `supersedes_referral_id`, so the history of handoffs stays visible.
- **Information requested.** `INFO_REQUESTED` moves the case to `REFERRAL_INFO_REQUESTED` (owned by the sending team);
  `RESPOND_INFO_REQUEST` with a reference returns it to `REFERRAL_SENT`.
- **Alternative provider.** A rejected referral lands in `ALTERNATIVE_PROVIDER_REQUIRED` with a named owner and is in the
  exception queue until a new referral is created.
- **Appointments are an entity** (`appointment`, one row per attempt: `BOOKED`, `CONFIRMED`, `ATTENDED`, `MISSED`,
  `CANCELLED`, `RESCHEDULED`). `POST /referrals/{id}/appointments`, `PATCH /appointments/{id}` and
  `GET /cases/{id}/appointments` work alongside the integration events, which drive the same records
  (`application/appointments.py`). A miss moves the case to `APPOINTMENT_MISSED`, opens a follow-up task for the owner
  and allows rebooking; after `JEEVORA_APPOINTMENT_MAX_ATTEMPTS` (default 3) misses the case escalates to
  `OPEN_ACTION_REQUIRED` for a person. Attendance reported after a miss corrects it.

### 8.4 AI assistance and human approval

```mermaid
flowchart LR
    R[Staff request] --> CTX[Build minimised context<br/>structured fields only, no free text]
    CTX --> G{AI enabled and<br/>provider set?}
    G -- no --> T[Template gateway]
    G -- yes --> P[ModelGateway.provider]
    P -->|exception| T
    P --> V[Validate output]
    V -->|clinical wording, empty, too long| T
    V -->|unsupported facts| F[Drop unsupported facts, add warning]
    F --> D[Draft: status DRAFT, aiGenerated=true]
    T --> D
    D --> H[Human edits / approves / rejects]
    H -->|approve: case still NOTIFICATION_PENDING| X[Adapter send, evidence, transition]
    H -->|case moved| S[409 STALE_DRAFT + APPROVAL_BLOCKED audit]
```

Guardrails in code: free text never enters the context (prompt-injection isolation), facts need a source event ID that
exists in the context, clinical terms are rejected, `JEEVORA_AI_ENABLED=false` forces the template, every call is audited
(`AI_SUMMARY`, `AI_DRAFT`). A draft is not a send: approval re-checks case state, sends once (`ALREADY_DECIDED` on repeat)
and records approval and delivery separately.

### 8.5 Authentication and identity

```mermaid
flowchart TD
    REQ[Request] --> M{JEEVORA_AUTH_MODE}
    M -- demo, local/test only --> B[HTTP Basic<br/>demo password, constant-time compare]
    B --> U1[Look up user in app_user]
    M -- oidc --> T[Bearer token]
    T --> V[PyJWT: signature via JWKS, iss, aud, exp, sub required,<br/>asymmetric algorithms only]
    V --> U2[Upsert app_user, roles from token claim]
    U1 --> A[Actor id + roles]
    U2 --> A
    A --> RC[Role dependency, then service-level check]
```

`app_user` backs owner assignment and assignability checks in both modes. In OIDC mode a user is created on first
sign-in and refreshed from the token (throttled to every 5 minutes or on role change). Roles come from the claim named by
`JEEVORA_OIDC_ROLES_CLAIM`, matched case-insensitively to the five role names; unknown values grant nothing.

**Organisation and leavers (P1.10).** With `JEEVORA_OIDC_ORG_CLAIM` set, the token must name an active organisation
(`organization.code`): a new user joins it, an unknown or missing value is `403 UNKNOWN_ORGANISATION`, and a token that
names another organisation than the existing account's is `403 ORGANISATION_MISMATCH` (a token cannot move a user).
Unset, every OIDC user joins the default organisation. An administrator deactivates a leaver with
`POST /api/v1/users/{username}/deactivate` (`MANAGE_USERS`, own organisation only, never oneself): the account is
refused at once even with a still-valid token (`403 ACCOUNT_DISABLED`), a later sign-in does not reactivate it, the
change is audited, the response counts the open cases the user still owns, and gap detection raises those cases as
unassigned until they are reassigned. The Auth0 side (tenant as code, the claim Action, joiner/leaver steps, the
scripted verification) is in `infra/auth0/`.

### 8.6 OAuth2 sign-in and Auth0 setup

The API is a resource server: it only validates JWT access tokens. Tokens are obtained from the identity provider with
the standard OAuth2 grants, never by the API itself.

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant W as Web app (public client)
    participant A as Auth0
    participant API as Jeevora API
    U->>W: Open app
    W->>API: GET /api/v1/auth/config (issuer, audience, client id, scopes)
    W->>W: state + PKCE verifier, challenge = SHA-256(verifier)
    W->>A: /authorize (response_type=code, code_challenge, state, audience)
    A->>U: Login (and consent)
    A-->>W: redirect with code + state
    W->>W: check state
    W->>A: POST /oauth/token (code, code_verifier)
    A-->>W: access token (JWT, aud = API identifier)
    W->>API: Authorization: Bearer token
    API->>A: fetch JWKS (cached)
    API->>API: verify signature, iss, aud, exp, sub; map roles; upsert app_user
    API-->>W: data
```

| Client | Grant | Where implemented |
|---|---|---|
| Web app (browser, public client) | Authorization Code + PKCE (S256), no client secret, no refresh token; token held in memory, expired session asks to sign in again | `frontend/src/auth/oidc.ts`, `frontend/src/api/client.ts` |
| Service identities (lab feed, referral provider) | Client Credentials; `just token` fetches a token without exposing the secret in the process list | IdP configuration, `justfile` |
| API | Resource server: JWKS signature check, issuer (with or without trailing slash), audience (string or list), expiry, `sub` required, asymmetric algorithms only | `security/oidc.py` |

The API also serves `GET /api/v1/auth/config` (public, no secrets) so the web app needs no build-time identity settings.

**Auth0 tenant setup** (values map to `.env.production.example`):

1. **API** (Applications > APIs > Create): Identifier `https://api.jeevora.example.org` becomes `JEEVORA_OIDC_AUDIENCE`;
   signing algorithm RS256; set a short access-token lifetime (the default is long) and leave offline access off.
2. **Application** (Create > Single Page Web Application): copy the Client ID to `JEEVORA_OIDC_CLIENT_ID`. Add the exact
   app URL with a trailing slash (for example `https://jeevora.example.org/` and `http://localhost:5173/` for development)
   to Allowed Callback URLs, Allowed Logout URLs and Allowed Web Origins. Token endpoint authentication method: None.
3. **Roles** (User Management > Roles): create `COORDINATOR`, `CLINICIAN`, `ADMIN`, `AUDITOR`, `INTEGRATION`; assign to users.
4. **Post-login Action** (Actions > Library, add to the Login flow). Auth0 only puts namespaced custom claims into access tokens:

   ```js
   exports.onExecutePostLogin = async (event, api) => {
     const ns = 'https://jeevora.example.org/';
     if (!event.user.email_verified) return api.access.deny('Email not verified');
     api.accessToken.setCustomClaim(ns + 'roles', event.authorization?.roles ?? []);
     api.accessToken.setCustomClaim(ns + 'username', event.user.email);
   };
   ```

   Set `JEEVORA_OIDC_ROLES_CLAIM=https://jeevora.example.org/roles` and `JEEVORA_OIDC_USERNAME_CLAIM=https://jeevora.example.org/username`.
5. **Machine-to-machine application** for each service identity: authorize it for the API, then add a Machine to Machine
   Action that sets the role (client-credentials tokens carry no user roles):

   ```js
   exports.onExecuteCredentialsExchange = async (event, api) => {
     const ns = 'https://jeevora.example.org/';
     api.accessToken.setCustomClaim(ns + 'roles', ['INTEGRATION']);
     api.accessToken.setCustomClaim(ns + 'username', 'svc-' + event.client.name);
   };
   ```
6. **Verify:** `OIDC_TOKEN_URL=https://YOUR-TENANT.eu.auth0.com/oauth/token OIDC_AUDIENCE=https://api.jeevora.example.org CLIENT_ID=... CLIENT_SECRET=... just token`, then `TOKEN=$(just token) just check-token`.

What is verified and what is not: the flow above is exercised end to end against a local dev identity provider
(`just dev-idp`, `just up-oidc`: browser sign-in, PKCE, sign-out, client credentials, expired/forged/replayed tokens) and
Auth0-shaped tokens (slash issuer, list audience, namespaced claims, `auth0|...` subject) are covered by tests. It has
**not** been run against a real Auth0 tenant, so do step 6 and a browser sign-in once the tenant exists. Before any real
patient data, confirm the plan's compliance terms (for example a business associate agreement), log retention and support
level with Auth0; the plan features listed for the free tier do not state them.

### 8.7 Organisation scoping

Every ORM session declares who it acts for (`infrastructure/tenancy.py`):

| Session setting | Meaning | Set by |
|---|---|---|
| `session.info["org_id"] = <uuid>` | act for one organisation | `api/deps.py::authenticate` after sign-in (from `app_user.org_id`), `GapDetectionService` per case, the seeder, tests |
| `session.info["unscoped"] = True` | application-level opt-out, kept for tests; the database layer ignores it (PostgreSQL shows such a session no tenant rows) | no production code: gap detection and audit verification list organisations (not tenant data) and open one scoped session each |
| neither | **refused**: touching a tenant table raises `TenantScopeError` | default |

With an organisation set, a `do_orm_execute` hook adds `org_id = :org` to every SELECT, UPDATE and DELETE on tenant
tables (including `Session.get`, relationship loads and counts: statements are recognised by the tenant tables in their
FROM clause, because `select(func.count()).select_from(Case)` selects no entity), and a `before_flush` hook
stamps new tenant rows with the organisation or rejects a row that names another one. The result: a user of
organisation B gets `404` for organisation A's case on every endpoint, owner assignment only considers the case's own
organisation, and gap detection raises exception tasks and audit rows in the case's organisation.

**Database layer: PostgreSQL row-level security (P1.1, ADR 0001).** Every transaction of a scoped session starts with
`set_config('app.org_id', <org>, true)` (`SET LOCAL`, so it ends with the transaction and never leaks through the
connection pool; `scope_session` also sets it when the transaction is already open). Migration 0008 enables row-level
security on every tenant table with one policy, `org_id = app_current_org()`, as both `USING` and `WITH CHECK`; later
migrations call `enable_tenant_rls` for their own tables and `test_rls.py` fails if a tenant table has no policy. No
setting means no rows (fail closed), a row cannot be written for another organisation, and there is no bypass setting.
`FORCE ROW LEVEL SECURITY` is not used so the schema owner can still migrate data; the API and worker therefore must not
connect as the owner, a superuser or a `BYPASSRLS` role, and in production they refuse to start if they do
(`check_database_role`). `app_user` has no policy: sign-in must find the user before the organisation is known.

Proof: `tests/integration/test_rls.py` reads and writes through raw SQL, removes the ORM filter and shows the API,
analytics and AI-summary endpoints still isolate, and the whole suite also runs on PostgreSQL as the restricted role
(`just test-pg`). SQLite has no row-level security, so local runs have the application layer only. Counts were
once not filtered at the application layer (a list's `total` included other organisations' rows); that is fixed and
covered by `test_page_totals_count_only_the_callers_organisation`. Raw `text()` SQL is still not filtered by the
application layer, only by the database. Organisations are provisioned by operations (the application role cannot
insert them); a token-claim mapping puts OIDC users into their organisation (8.5).

### 8.7a Teams, ownership and hand-offs

A case has an optional person (`owner_id`) and an optional responsible team (`owner_team_id`); a case with neither is
unassigned and is raised by `R-UNASSIGNED`. A team (`team.handles_role`) takes the work of a role by default.
Administrators create teams and set members and leads through `POST /teams` and `POST /teams/{code}/members`; a
coordinator can hand a case to a team queue with `POST /cases/{id}/assign` and `teamCode`. `ownership_history`
(insert-only; `GET /cases/{id}/ownership-history`) records every change with its basis (`ROLE_RULE`, `MANUAL`, `CREATED`,
`REFERRAL_HANDOFF`), the people and teams involved, a reason, and for a referral hand-off the receiving provider
(`external_party`): the sending team stays accountable while the receiving provider acts.

### 8.8 Reopening

`WorkflowService.reopen` is the only operation that leaves the terminal `CLOSED` state. It is a clinician or admin
decision with a mandatory reason, not a workflow transition, so the transition graph still treats `CLOSED` as terminal.
It sets the case to `OPEN_ACTION_REQUIRED`, clears `closure_outcome`, records `CASE_REOPENED` and audits it. The case
can be resumed to `CLOSURE_REVIEW_PENDING` and closed again; each closure keeps its own record.

### 8.9 Consent

`consent` rows are insert-only: for a patient, purpose (`NOTIFICATION`, `AI_ASSISTANCE`) and optional channel, the most
recent row decides, and nothing recorded means no consent. Source systems may send consent with the result
(`consents` on `POST /cases`); staff and integrations can also record it (`POST /consents`, `GET /consents`).
`JEEVORA_CONSENT_MODE=enforce` (the default, and required in production) makes the checks real:

- **Notification.** Approving a draft without `NOTIFICATION` consent sends nothing, leaves the case where it is, answers
  `422 CONSENT_REQUIRED`, writes `SEND_BLOCKED_NO_CONSENT` to the audit trail and opens one `R-CONSENT` human-outreach task
  for the owner (committed independently so the refusal does not roll it back). Withdrawing consent opens the same task on
  the patient's open cases.
- **AI.** A model provider other than the deterministic template only receives a patient's case facts with
  `AI_ASSISTANCE` consent; otherwise the template is used and the summary says why. The template involves no provider and
  needs no consent.
- Consent never changes case state; a person decides what to do next. Demo and tests run with `off`; the seeder grants
  consent for its synthetic patients.

## 9. Security architecture

### 9.1 Controls in place

| Area | Control |
|---|---|
| AuthN | OIDC JWT validation (production); demo Basic only when `environment != production` |
| AuthZ | role matrix (6.3), double enforcement, `403` audited as `ACCESS_DENIED` |
| Startup safety | `Settings.validate_for_environment()` refuses production with demo auth, SQLite, seeding, auto-migrate, empty trusted hosts, non-https or wildcard CORS, symmetric/`none` JWT algorithms |
| Transport headers | `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`; production adds HSTS and `default-src 'none'` CSP |
| Host/CORS | trusted-host allow-list (probes exempt), explicit CORS origins, methods and headers |
| Input | pydantic validation with regexes (`SYN-` IDs, owner names, enums), page size cap, body size limit (default 1 MB, `413`) |
| Errors | stable body, no internals, correlation ID returned |
| Docs surface | `/docs` and `/openapi.json` off in production |
| Authorisation | one permission matrix, checked at the route and in the service; team scope for staff (6.3) |
| Consent | no patient contact and no model provider without recorded consent (8.9) |
| Tenant isolation | sessions refuse tenant tables without an organisation; reads filtered and writes stamped (8.7); PostgreSQL row-level security behind it, fail closed, no bypass (8.7, ADR 0001) |
| Audit integrity | per-organisation HMAC hash chain sealed at commit, database triggers refuse update, delete and truncate, hourly verification with a CRITICAL log on a break (8.1, ADR 0002) |
| Database privileges | four roles, the application never owns tables, grants re-applied by every migration, production refuses a role that bypasses row-level security (9.4, ADR 0003) |
| Abuse limits | per-identity, per-address and failed-sign-in budgets (`429` `RATE_LIMITED`), request timeout, statement timeout, body cap; nginx and WAF limits in front (9.7, ADR 0005) |
| Container | non-root user (uid 10001), read-only root filesystem, all capabilities dropped, `no-new-privileges` (prod compose) |
| Logging | JSON in production; one filter on every handler: fixed fields only, library chatter below WARNING dropped, exception messages replaced by the type, credentials, tokens, e-mail addresses, patient identifiers and query strings redacted (9.8, ADR 0006) |
| Secrets | production secrets come from Key Vault through the managed identity; a plain environment variable or `.env` entry is refused (9.6, ADR 0004) |
| Identity | token claim names the organisation; leavers are deactivated and refused at once; Auth0 tenant as code (8.5, `infra/auth0/`) |
| Web container | Content-Security-Policy, `Permissions-Policy`, COOP and CORP, version hidden, non-root user, patched base image; the API sends CORP too |

### 9.2 Trust boundaries

```mermaid
flowchart LR
    Internet -->|TLS terminated at LB/WAF, TBD| LB[Load balancer / WAF]
    LB --> WEB[web nginx]
    WEB -->|/api| API
    LB -->|optional direct| API
    API --> DB[(PostgreSQL, private network)]
    API -->|JWKS fetch| IDP[IdP]
```

### 9.3 Threats considered

| Threat | Mitigation | Residual |
|---|---|---|
| Forged or replayed tokens | signature, `iss`, `aud`, `exp`, asymmetric algorithms | revocation depends on IdP token lifetime |
| Privilege escalation via roles claim | only five known role names honoured | IdP must restrict who gets `CLINICIAN` |
| Prompt injection via notes | free text never reaches the model; output validated | real provider needs a fresh review |
| Duplicate or racing actions | idempotency keys, version column | none known |
| Silent AI failure advancing a case | gateway has no workflow access; fallback keeps state unchanged | none known |
| Audit tampering | hash chain, database triggers and revoked privileges, hourly verification and alert (8.1) | a holder of the audit key with database access can rewrite; tail truncation needs the logged head hashes kept outside the database |
| Cross-tenant access | application scoping on every ORM session (8.7) and PostgreSQL row-level security (ADR 0001); per-organisation idempotency keys; token claim to organisation mapping | SQLite (local only) has no database layer; operations must create organisations correctly |
| Abuse and brute force | layered limits (9.7): per identity, per address, failed sign-ins refused before credentials are checked, timeouts, body cap, WAF and nginx in front | per-process counters: with N replicas the per-identity limit is N times the budget; the edge enforces the global ceiling |
| Secret exposure | Key Vault with the managed identity, plain secrets refused in production, scanning in CI (`just security`), per-service secrets (the API never holds the migrator's) | the code was exercised against a simulated vault only |
| Sensitive data in logs and traces | allowlisted fields, pattern redaction, exception messages dropped, canary tests (9.8) | a note logged on purpose is not recognisable by pattern; review and the canary tests are the guard |

### 9.4 Database privileges (P1.11, ADR 0003)

`infra/postgres/roles.sql` creates four login roles; `jeevora-migrate` (run as the owner) migrates and then re-applies
the table grants (`infrastructure/roles.py`, idempotent), so a new table is never left open. None is a superuser or has
`BYPASSRLS`.

| Role | Used by | Privileges |
|---|---|---|
| `jeevora_migrator` | release step only | owns the schema; DDL |
| `jeevora_app` | the API | `SELECT, INSERT, UPDATE, DELETE` on tenant data; `SELECT, INSERT` only on `audit_event`, `case_event`, `ownership_history`, `audit_verification`; `SELECT` only on `organization`, workflow definitions and rules; no DDL, no `TRUNCATE` |
| `jeevora_worker` | `jeevora-worker` | `SELECT` everywhere; `UPDATE` on `case_record`, `task_item`, `audit_chain_head`, `outbox_event`, `communication`, `worker_heartbeat`; `INSERT` on case events, tasks, evidence, audit rows, chain head, ownership history, verification results, `worker_heartbeat` and `shadow_action` (it cannot change feature flags) |
| `jeevora_audit_reader` | auditors, SIEM export | `SELECT` on the audit tables and organisations, across organisations (a read-only policy), nothing else |

Each service has its own connection secret (`JEEVORA_DATABASE_URL`, `JEEVORA_WORKER_DATABASE_URL`,
`JEEVORA_MIGRATE_DATABASE_URL`); the production compose file gives each container only the secrets it needs. Session
timeouts: the application sets `statement_timeout` (default 15 s, `JEEVORA_DB_STATEMENT_TIMEOUT_MS`) and the roles set
`idle_in_transaction_session_timeout`. Verified on PostgreSQL 16 in `test_rls.py` (each privilege above, including
the refusals) and in a live run of `jeevora-migrate`, the API and the worker under these roles.

### 9.5 Synthetic-data rule

`CreateCaseCommand.synthetic_patient_id` is validated against `^SYN-[A-Z0-9-]{3,40}$` and the web app shows a synthetic
banner. Production use with real identifiers needs a deliberate change plus privacy, clinical-safety and retention
decisions.

### 9.6 Secrets (P1.6, ADR 0004)

`database_url`, `worker_database_url`, `migrate_database_url` and `audit_chain_key` are the secret settings. In
production they are fetched at start-up from Azure Key Vault with the workload's managed identity
(`security/secrets.py`: standard library only; the vault host must be a Key Vault domain before any token is sent):

```
JEEVORA_KEYVAULT_URL=https://VAULT.vault.azure.net
JEEVORA_KEYVAULT_SECRETS={"database_url": "jeevora-app-database-url", "audit_chain_key": "jeevora-audit-chain-key"}
```

`Settings.validate_for_environment()` refuses to start in production when any secret setting is a plain environment
variable or a `.env` entry (`just prod-config` fails the same way), unless `JEEVORA_ALLOW_ENV_SECRETS=true`, the
break-glass for platforms that inject Key Vault references as variables themselves. Before the vault is reachable
(`prod-config` on the host) secrets named for the vault count as provided. The production compose file lists only the
secrets each service needs. The audit key must be at least 32 characters and is never accepted from the built-in
development key. The managed-identity flow was tested against a simulated identity endpoint and vault, not against Azure.

### 9.7 Rate limits and bounds (P1.5, ADR 0005)

| Layer | Limit |
|---|---|
| WAF (`infra/azure/frontdoor-waf.bicep`) | 600/min per address for `/api/`, 60/min for the AI endpoints; managed rules and bot protection |
| Web container (`frontend/nginx.conf`) | 20 requests/s per address (burst 40), 20 connections, 1 MB bodies, 35 s timeouts; sets `X-Forwarded-For` itself |
| API budgets (per process) | users 240/min, integrations 1200/min, AI endpoints 30/min on top, 600/min per address before authentication, 20 failed sign-ins/min per address |
| API bounds | request timeout 30 s (`504 REQUEST_TIMEOUT`), body 1 MB (`413`), database statement timeout 15 s |

The API answers `429 RATE_LIMITED` with a `Retry-After` header and the standard error body. A client address that
keeps failing to sign in is refused before its credentials are checked, so it cannot guess. Probes are never limited.
Budgets are settings (`JEEVORA_RATE_LIMIT_*`, `JEEVORA_REQUEST_TIMEOUT_SECONDS`); production requires the limiter on.
Gateway details and the replica caveat: `infra/gateway/README.md`.

### 9.8 Log and trace redaction (P1.7, ADR 0006)

One `RedactingFilter` (`observability/redaction.py`) sits on every handler, uvicorn's access log included. It drops
record attributes outside an allowlist, silences `sqlalchemy.engine`, `httpx` and similar below WARNING, replaces
exception messages by the exception type (frames stay), and redacts bearer and basic credentials, JWTs, URL passwords,
`password=`-style assignments, e-mail addresses, synthetic patient identifiers (`SYN-...`) and URL query strings.
`sanitize_attributes` applies the same rules to trace spans. `tests/integration/test_log_redaction.py` pushes canary
values (patient identifier, note, draft text, token, secret, e-mail, SQL parameters) through a full journey in JSON and
text formats and fails if any appears. Free text that a developer logs deliberately cannot be recognised by pattern.

### 9.9 Backups and restore (P1.11)

Production relies on the managed server's automated backups and point-in-time restore
(`infra/azure/postgres-flexible.bicep`: 35 days, geo-redundant, private access, TLS 1.2). `infra/postgres/backup.sh`
adds an independent logical backup (run as the schema owner; a dump as an application role fails loudly because of
row-level security), and `infra/postgres/restore-drill.sh` proves a backup restores completely and that the audit chain
of the copy still verifies (`just db-restore-drill`). The first drill and its negative controls are recorded in
`docs/RESTORE_DRILL.md`; a drill on the production server is still to be run. The audit key must be recoverable
separately from the backup.

## 10. Configuration reference

All settings are `JEEVORA_<NAME>` environment variables (`config.py`). Lists and maps are JSON.

| Variable | Default | Notes |
|---|---|---|
| `ENVIRONMENT` | `local` | `local`, `test`, `production`; production enables validation and hardening defaults |
| `DATABASE_URL` | `sqlite:///./jeevora-dev.db` | production: `postgresql+psycopg://...` (use `?sslmode=require`) |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | 10, 10 | PostgreSQL only |
| `AUTO_MIGRATE` | `true` | must be `false` in production |
| `AUTH_MODE` | `demo` | production requires `oidc` |
| `DEMO_PASSWORD` | `jeevora-demo` | demo mode only |
| `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_JWKS_URL` | unset | required when `AUTH_MODE=oidc` |
| `OIDC_ALGORITHMS` | `["RS256"]` | asymmetric only |
| `OIDC_ROLES_CLAIM`, `OIDC_USERNAME_CLAIM` | `roles`, `preferred_username` | claim mapping (Auth0: namespaced URLs) |
| `OIDC_CLIENT_ID` | unset | public client id handed to the web app; required in production |
| `OIDC_SCOPES` | `openid profile` | requested by the web app |
| `OIDC_AUTHORIZATION_ENDPOINT`, `OIDC_TOKEN_ENDPOINT`, `OIDC_END_SESSION_ENDPOINT` | discovery | optional overrides when discovery is not usable |
| `SEED_ENABLED` | `true` | must be `false` in production |
| `GAP_ENABLED`, `GAP_INTERVAL_SECONDS` | `true`, 60 | in-process worker; production sets `false` and runs `jeevora-worker` |
| `OUTBOX_INLINE_DISPATCH` | `true` | the approving request also drains its own outbox events; the worker is the safety net |
| `OUTBOX_INTERVAL_SECONDS`, `OUTBOX_BATCH_SIZE` | 5, 25 | how often the worker sends and how many events it claims per round |
| `OUTBOX_MAX_ATTEMPTS`, `OUTBOX_BACKOFF_BASE_SECONDS`, `OUTBOX_BACKOFF_MAX_SECONDS` | 5, 30, 3600 | retries before dead letter; backoff is exponential with jitter |
| `OTEL_ENABLED`, `OTEL_ENDPOINT`, `OTEL_SERVICE_NAME`, `OTEL_TRACES_SAMPLE_RATIO`, `OTEL_METRIC_INTERVAL_SECONDS` | `false`, unset, `jeevora-api`, 1.0, 15 | OpenTelemetry export (section 11); the worker names itself `jeevora-worker` |
| `METRICS_COLLECT_SECONDS` | 30 | how often the worker refreshes the queue, overdue and chain gauges |
| `ALLOW_NEWER_SCHEMA` | `true` | `/ready` stays UP when the database is at a revision this build does not know (a rollback); a missing or older migration is still DOWN |
| `OUTBOX_HOLD_SECONDS` | 60 | how often a send held by the `OUTBOUND_SENDS` switch is looked at again |
| `OUTBOX_LOCK_SECONDS` | 120 | a claim older than this is treated as a crashed worker and released |
| `WORKER_STALE_SECONDS` | 180 | heartbeat age after which a worker counts as stalled |
| `WORKER_RUN_TIMEOUT_SECONDS`, `WORKER_CASE_TIMEOUT_MS` | 300, 15000 | gap-detection run budget; PostgreSQL statement timeout per evaluated case |
| `AI_ENABLED`, `AI_PROVIDER` | `true`, `template` | feature flag and gateway name |
| `CORS_ALLOWED_ORIGINS` | `["http://localhost:5173"]` | production: https origins only |
| `TRUSTED_HOSTS` | `[]` | required in production |
| `MAX_REQUEST_BYTES` | 1000000 | request body cap |
| `DOCS_ENABLED` | on outside production | explicit override |
| `SLA_HOURS` | `{}` | e.g. `{"NOTIFICATION_PENDING": 12}`; overrides the stage default for the whole deployment |
| `LEGACY_API_ALIAS` | `true` | serve the deprecated unversioned `/api/...` alias (with `Deprecation` headers) |
| `APPOINTMENT_MAX_ATTEMPTS` | 3 | missed appointments before a case escalates to a person instead of being rebooked |
| `TEAM_SCOPING` | `write` | `off`, `write` or `read_write` (6.3) |
| `CONSENT_MODE` | `enforce` | `off` only for demo and tests; production requires `enforce` |
| `CLOSURE_OVERRIDE_ENABLED` | `true` | allow closing with an approved override |
| `CLOSURE_OVERRIDE_TWO_PERSON` | `true` | require an administrator, other than the requester, to approve an override |
| `CLOSURE_OVERRIDE_MIN_REASON` | 20 | minimum length of the override reason |
| `LOG_FORMAT`, `LOG_LEVEL` | `text` (`json` in production), `INFO` | |
| `DB_STATEMENT_TIMEOUT_MS` | 15000 | PostgreSQL statement timeout set on every connection; 0 disables |
| `MIGRATE_DATABASE_URL`, `WORKER_DATABASE_URL` | unset | the schema owner for `jeevora-migrate`, and the worker's restricted role; default to `DATABASE_URL` |
| `DB_ROLE_APP`, `DB_ROLE_WORKER`, `DB_ROLE_AUDIT_READER` | `jeevora_app`, `jeevora_worker`, `jeevora_audit_reader` | roles `jeevora-migrate` grants to (9.4) |
| `APPLY_DB_GRANTS` | `true` | `jeevora-migrate` re-applies grants on PostgreSQL; production fails if a role is missing |
| `DB_REQUIRE_RESTRICTED_ROLE` | production: on | refuse to start as a superuser, `BYPASSRLS` role or table owner |
| `AUDIT_CHAIN_KEY` | dev key outside production | HMAC key of the audit chain; production needs 32+ characters from Key Vault |
| `AUDIT_VERIFY_INTERVAL_SECONDS` | 3600 | worker's chain verification interval |
| `RATE_LIMIT_ENABLED` | `true` | production requires `true` |
| `RATE_LIMIT_USER_PER_MINUTE`, `RATE_LIMIT_INTEGRATION_PER_MINUTE`, `RATE_LIMIT_AI_PER_MINUTE` | 240, 1200, 30 | per identity, per process |
| `RATE_LIMIT_ANONYMOUS_PER_MINUTE`, `RATE_LIMIT_AUTH_FAILURES_PER_MINUTE` | 600, 20 | per client address |
| `REQUEST_TIMEOUT_SECONDS` | 30 | `504` beyond it |
| `KEYVAULT_URL`, `KEYVAULT_SECRETS` | unset | secret setting -> Key Vault secret name, e.g. `{"database_url": "name"}` (9.6) |
| `ALLOW_ENV_SECRETS` | `false` | break-glass: accept plain environment secrets in production |
| `OIDC_ORG_CLAIM` | unset | token claim holding the organisation code; unset: users join the default organisation (8.5) |

## 11. Observability

| Signal | State |
|---|---|
| Correlation ID | accepted from `X-Correlation-Id` (validated) or generated; on every response, log line, `case_event` and `audit_event` |
| Logs | structured JSON in production: timestamp, severity, service, environment, correlation ID, logger, message, error type; everything passes the redaction filter (9.8) |
| Audit chain | worker logs `AUDIT_CHAIN_OK org rows head_seq head_hash` per organisation per run and `AUDIT_CHAIN_BROKEN org first_break_seq problem` at CRITICAL: alert on the latter, retain the former (the head is the external anchor); results also in `audit_verification` |
| Liveness `GET /health` | process is up; no dependencies touched |
| Readiness `GET /ready` | database reachable and schema at the expected Alembic head, else `503` |
| Version `GET /version` | service, build version, workflow version |
| Traces | OpenTelemetry spans for requests, database statements, worker ticks, gap runs and outbox dispatches, exported over OTLP/HTTP (`JEEVORA_OTEL_ENABLED`); a request's trace continues in the worker through the outbox |
| Metrics | HTTP latency and status, transition duration, outbox outcomes, AI outcomes, access denials, worker ticks and worker-refreshed gauges (outbox status and lag, open and overdue cases, audit-chain health); catalogue in `infra/monitoring/README.md` |
| Alerts | Prometheus rules in `infra/monitoring/alerts.yml` with a runbook per alert, unit-tested with promtool and drilled live (`just alerts-test`, `just alerts-drill`) |
| Dashboards | not built |

**Telemetry design (P2.4).** `observability/telemetry.py` builds its own tracer and meter providers per process (nothing
global, so tests and processes are isolated) and is a no-op unless `JEEVORA_OTEL_ENABLED=true`. Instruments live in
`observability/metrics.py`; call sites never check whether telemetry is on. Gauges that describe the database (outbox,
overdue, chain health) are refreshed by the worker (`observability/ops_metrics.py`) and summed across organisations, so
no tenant label leaves the database. Spans are redacted before export (query strings, credential-like attributes; SQL
text has placeholders only; probes untraced), see `tests/integration/test_telemetry.py`. Database spans use an in-house
SQLAlchemy listener instead of the packaged instrumentation, which does not support SQLAlchemy 2.1. The outbox stores the
request's W3C trace context so the worker's `outbox.dispatch` span is a child of the request span.


## 12. Deployment and operations

Environments: **local** (`just dev-api`, SQLite), **demo stack** (`just up`, compose with PostgreSQL, demo auth, seed),
**production** (`docker-compose.prod.yml` as a reference topology, or the same three commands on any container platform).
The two compose files use different project names so one never affects the other.

### 12.1 Release flow

```mermaid
flowchart LR
    CI[just ci / CI workflow] --> IMG[just images<br/>tagged, immutable]
    IMG --> PUSH[just push]
    PUSH --> CFG[just prod-config<br/>refuses unsafe settings]
    CFG --> MIG[just prod-migrate<br/>expand-only migrations]
    MIG --> DEP[just prod-deploy host<br/>api, worker, web, wait healthy]
    DEP --> CHK[just prod-check host]
```

| Task | Command |
|---|---|
| Install | `just setup` |
| Quality gate (lint, types, tests, web build) | `just ci` |
| Tests on PostgreSQL as the restricted role (RLS applies everywhere) | `just test-pg` |
| Security scans (dependencies, SAST, secrets, images, SBOM) | `just security` |
| Create the database roles (once per server) | `psql ... -f infra/postgres/roles.sql` (header of the file) |
| Demo stack up / down / reset | `just up` / `just down` / `just reset` |
| Build and push images | `TAG=1.0.0 REGISTRY=registry.example.org/jeevora/ just push` |
| Validate production settings | `just prod-config` |
| Apply migrations | `just prod-migrate` |
| Deploy and verify | `just prod-deploy jeevora.example.org` |
| Roll back to a previous image | `just prod-rollback <previous-tag> jeevora.example.org` |
| Verify a running API | `just check [url] [host]`, `just prod-check host` |
| Authenticated check | `TOKEN=<access token> just check-token` |
| Status and logs | `just prod-ps`, `just prod-logs api`, `just prod-logs worker` |
| Backup / restore drill | `just db-backup` / `just db-restore-drill` (`infra/postgres/`, record in `docs/RESTORE_DRILL.md`) |
| Verify the audit chain | `just audit-verify` (or `POST /api/v1/audit/verify`) |
| Verify identity against the tenant | `just verify-oidc` (`infra/auth0/README.md`) |

### 12.2 What "healthy" means (run after every deploy)

1. `/health` returns `{"status":"UP"}`.
2. `/ready` returns `UP` (database reachable, schema at head).
3. `/version` shows the expected version and `workflowVersion`.
4. An unauthenticated `GET /api/v1/cases` returns `401`.
5. Security headers present (HSTS and CSP too in production).
6. Worker log shows "Worker started" and one gap-detection run per interval with no errors, and `AUDIT_CHAIN_OK` for
   every organisation (never `AUDIT_CHAIN_BROKEN`).
7. An authenticated call (`/api/v1/me`) returns the expected roles for a real token.

`just check` covers 1-5; `just prod-check` adds 6; `just check-token` covers 7.

### 12.3 Rollback and migrations

- Application: re-deploy the previous image tag (`just prod-rollback`); images are immutable and tagged.
- Database: migrations are forward-only (`downgrade()` drops tables and exists for disposable environments). **A
  rollback never downgrades the database**: it runs the previous image on the schema the new release created, so every
  migration must leave the previous release working (expand and contract). Ship additive migrations first, switch the
  code, and remove old columns in a later release that declares itself with `Contract step:` in the migration docstring.
  The rule is enforced three ways: `tests/unit/test_migration_rules.py` rejects, from migration 0010 on, dropping or
  renaming tables or columns, retyping a column and adding a NOT NULL column without a default;
  `scripts/rollback_check.py` (`just rollback-check`, CI job `rollback-check`) runs the previous release (newest `v*` tag,
  else the base commit) against a database migrated by this code, reads and writes through it, then rolls forward
  and checks this code against what the old release wrote; and `/ready` stays UP on a schema newer than the build
  (`JEEVORA_ALLOW_NEWER_SCHEMA`, default true) so a rolled-back replica is not taken out of service. The same rule covers
  stored values: do not persist a new enum value until the previous release can read it (this is why `QUEUED` is
  derived from `queued_at` instead of stored). The first release (before this rule) cannot report ready on a newer
  schema; rolling back to it needs its readiness probe relaxed. Prefer roll-forward fixes. Take or verify a backup before any release that changes the schema. Migrations run as
  `jeevora_migrator`, which re-applies the role grants afterwards; the API and worker never run DDL. Guards that SQLite
  cannot show (policies, triggers) are in `0008` and `0009`; a migration that rebuilds `audit_event` on SQLite drops
  its triggers, so recreate them (`tests/integration/test_audit_chain.py` fails if they are missing).
- AI: set `JEEVORA_AI_ENABLED=false` and restart; existing drafts, approvals and audit rows are preserved.
- Worker: stop the worker deployment to pause escalations; cases are not altered while it is stopped.

### 12.4 Scaling notes

The API is stateless; the connection pool is per process (`DB_POOL_SIZE` x replicas must stay under the database's
connection limit). The worker needs one active instance, enforced by the advisory lock. The read side loads open cases
per request and analytics scans all cases; both are acceptable for the prototype volume and are the first things to
revisit under load.

## 13. Testing

Run with `just test` (SQLite in a temp directory per test, no external services; the OAuth2 tests start a real local
identity provider over HTTP) and `just test-pg` (the same suite on PostgreSQL 16 as the restricted `jeevora_app` role,
a database per test cloned from a migrated template, plus the tests marked `postgres`: row-level security, role
privileges, concurrent audit writers, migration reversibility) and `tests/security/` (abuse cases: authorisation, closure
bypass, replay, prompt injection). At the end of P1: 604 tests passed on SQLite (12 PostgreSQL-only skipped) and 616 on
PostgreSQL, ruff and mypy clean.

| Layer | Location | Covers |
|---|---|---|
| Unit | `tests/unit/` | transition graph invariants, SLA/next action, SLA override, production configuration validation |
| Integration | `tests/integration/` | gap detection idempotency and escalation, AI guardrails (provider failure, clinical text, unsupported facts, disabled flag, prompt-injection isolation), seeded scenarios and analytics, OIDC token validation, trusted hosts, body limit, readiness |
| Contract | `tests/contract/` | routes and fields the frontend relies on, migrations equal the ORM, docs disabled when configured |
| End to end | `tests/end_to_end/` | full referral lifecycle with roles, stale versions, duplicates, out-of-order events, blocked then successful closure, audit access, denial auditing, error body hygiene |

Verified outside pytest: the Docker image builds, the demo stack runs on PostgreSQL 16 (migration, seeding, worker), and
the production path (`prod-config`, `prod-migrate`, `prod-deploy`, `prod-check`, `prod-rollback`) runs against a
throwaway PostgreSQL with OIDC mode, host allow-list, HSTS/CSP and docs disabled.

## 14. Gaps and fallback checklist

Use this section to check the implementation against the plan. "Verify" says how to confirm the current state; "Next
step" says where to build the missing piece. The full phase-by-phase mapping is in `docs/IMPLEMENTATION_STATUS.md`.
The approved work plan that closes these gaps (stages S0, P0-P3, with acceptance checks and status) is in
`docs/IMPLEMENTATION_PLAN.md`; update its Status column and the matching row here together.

### 14.1 Blockers before real production use

| # | Gap | Why it blocks | Verify | Next step |
|---|---|---|---|---|
| B1 | ~~Web app has no OIDC login~~ **Resolved in code:** Authorization Code + PKCE sign-in (section 8.6). Still to do: run it once against the real tenant | the web app can only be trusted in production after a real sign-in | `frontend/src/auth/oidc.ts`, `just up-oidc`, `just verify-oidc` | apply `infra/auth0/tenant.yaml`, scripted check and a browser sign-in on the production host (`infra/auth0/README.md`) |
| B2 | Auth0 selected as the identity provider; **tenant as code, claim Action, joiner/leaver process and organisation mapping are written and tested; applied to the dev tenant (owner-reported), run not yet recorded** | `OIDC_*` values and who may hold `CLINICIAN` come from the tenant | `infra/auth0/`, `test_identity.py`, section 8.5 | create the tenant, agree who is assigned which role, record the run |
| B3 | ~~No TLS/WAF/rate limiting layer in the repo~~ **Resolved in code:** layered rate limits, timeouts, nginx limits, WAF policy (9.7). TLS termination stays a platform duty | brute force and abuse protection | `test_rate_limit.py`, `infra/azure/frontdoor-waf.bicep` | deploy the WAF policy, tune thresholds with the load tests (P2.9) |
| B4 | No metrics, tracing or alerts | cannot detect outages or stuck workers | section 11 | **Resolved in code:** OpenTelemetry traces and metrics, worker heartbeat, outbox lag, `GET /operations/status` and Prometheus alert rules with a runbook (P2.3 to P2.5). Dashboards, Alertmanager or Azure action-group wiring and a deployed collector remain |
| B5 | Real data not permitted by design | `SYN-` validation and prototype scope | `application/commands.py` `SyntheticId` | privacy, clinical-safety and retention review before any change |
| B6 | ~~Database hardening not automated~~ **Resolved in code:** roles, grants, row-level security, backups, restore drill (9.4, 9.9). Still to do: run the drill on the production server | least privilege, backups, restore tests | `infra/postgres/`, `docs/RESTORE_DRILL.md` | create the roles on the server, enable managed backups, repeat the drill there |
| B7 | ~~No secret store integration~~ **Resolved in code:** Key Vault through the managed identity, plain secrets refused in production (9.6). Still to do: try it against a real vault | secrets must not sit in manifests | `security/secrets.py`, `test_secrets.py` | grant the managed identity `get` on the named secrets |

### 14.2 Plan coverage at a glance

| Plan phase | State | Missing pieces and where to add them |
|---|---|---|
| 0 Foundation | mostly | ADR folder and threat model are done (`docs/adr/`, `docs/THREAT_MODEL.md`); Fluent UI / TanStack Query / Zod / generated API client (web uses plain React) |
| 1 Workflow core | mostly | published definitions are data and cases are pinned to a version (done); `role`/`user_role`/`approval_*` tables (`outbox_event` is built, P2.1), generic `POST /transitions`, `GET /cases/{id}/tasks` (tasks are in case detail); definitions can be listed but publishing a version is a migration |
| 2 Intake and timeline | done | free-text search on the case list (filters: queue, status, owner only) |
| 3 Queues and escalation | mostly | multi-level escalation and the ownership history table are done; more queue categories (due soon, human review, integration failure), worker dashboard |
| 4 AI | partial | real model provider (Foundry or other `ModelGateway`), versioned prompt catalogue, timeouts and bounded retries, referral follow-up / escalation / handoff drafts, evaluation set |
| 5 HITL | mostly | states `REVISION_REQUIRED`, `EXPIRED`, `EXECUTION_PENDING`, `EXECUTION_FAILED`; approval expiry; reviewer edits stored separately from the original draft |
| 6 Referral and outcomes | done | appointment entity, rebooking and attempt cap, information requests and alternative provider are built (8.3) |
| 7 Closure | done | closure record, authorised override with two-person approval, reopen, `requiredApprovalRole` and `workflowVersion` (6.2) |
| 8 MCP | not built | tool allow-list, policy gate and audit would live in `agents/` |
| 9 Security hardening | done in code | application scoping and PostgreSQL row-level security (8.7), permission matrix and team scope (6.3), consent (8.9), tamper-evident audit (8.1), least-privilege roles (9.4), rate limits (9.7), Key Vault secrets (9.6), log redaction (9.8), identity mapping and leavers (8.5); open: apply Auth0 and Key Vault in a real environment, deploy the WAF policy |
| 10 Observability | mostly | traces, metrics and alerts are built (P2.4, P2.5); dashboards and a deployed collector are not (B4) |
| 11 CI/CD | mostly | dependency, SAST, secret and image scans, SBOMs (bandit, Semgrep) and Dependabot ran on GitHub Actions (Semgrep locally only so far); frontend lint and unit tests, automated deploy to a real environment |
| 12 Rollout | mostly | per-organisation feature flags and shadow mode are built (P2.6, P2.7); staged enablement per team and a pilot report page are not |
| 13 Rollback | mostly | restore procedure tested locally (`docs/RESTORE_DRILL.md`; not yet on the production server), flags for more features |
| 14 MVP scenario | done on synthetic data | covered by `test_lifecycle_api.py`, `test_journey_v2.py` and the 22 seeded cases (`docs/EDGE_CASES.md`); the AI step uses the template gateway |

### 14.3 Quick self-check commands

| Question | Command |
|---|---|
| Does the code pass its own gate? | `just ci` |
| Is a deployment healthy? | `just check` / `just prod-check <host>` |
| Would production start with this env file? | `just prod-config` |
| Does the schema match the models? | `cd backend && uv run pytest tests/contract -q` |
| Does everything pass with row-level security on? | `just test-pg` |
| Does the previous release still work on the new schema? | `just rollback-check` |
| How does it perform, and does the restore drill pass on loaded data? | `just load-baseline` (results in `docs/perf/`) |
| Is the audit trail intact? | `just audit-verify` or `POST /api/v1/audit/verify` |
| Is the web contract still served? | same contract tests |
| Which routes exist? | `curl -s localhost:8080/openapi.json` (non-production) |
| What changed in a case, by whom? | `GET /api/v1/cases/{id}/timeline` and `/audit` (auditor/admin) |

### 14.4 Traceability to the requirement documents

Checked against `docs/Jeevora_Architecture_and_Delivery.md` and `docs/pitch.md`. **Covered** = in code and tested or
verified; **Partial** = present with a stated limit; **Gap** = absent. The MVP boundary in both documents is covered;
several later-phase and optional items are not.

The delivery document now specifies Python 3.12 and FastAPI (D-008), matching this build. Equivalents to the earlier
Java direction: `security/oidc.py` and `api/deps.py` for Spring Security, pydantic for Bean Validation, Alembic for
Flyway.

#### Architecture, Security and Delivery document

| Requirement | State | Note |
|---|---|---|
| Components: frontend, API, workflow, PostgreSQL, AI interface, scheduler | Covered | sections 3-4 |
| Microsoft Foundry, MCP, Key Vault, Azure Monitor | Partial | Key Vault secrets are loaded through the managed identity (9.6); Foundry, MCP and Azure Monitor remain optional or TBD in the source; seams exist for the gateway |
| Schema: case, event, task, referral, communication, audit | Covered | plus `evidence`, `referral_event`, `app_user`, organisation, team and workflow-definition tables; table names differ from the proposal |
| Schema controls: constraints, idempotency keys, indexes, optimistic locking, evidence as references | Covered | section 7 |
| Tenant key | Covered | `org_id` on every tenant table, enforced by session scoping and PostgreSQL row-level security (8.7) |
| Separate audit store | Partial | audit shares PostgreSQL but is tamper-evident (hash chain, triggers, role privileges, verification: 8.1); a physically separate store is not built |
| API: cases, timeline, tasks, ai-summary, draft-communication, approve, closure-check, close, analytics | Covered | every listed route exists; edit and reject added |
| API cross-cutting: auth on writes, role checks, validation, audit, idempotency, correlation, stable errors, OpenAPI | Covered | OpenAPI is off in production |
| API: case/team-scoped authorisation | Covered | permission matrix plus team scope (6.3) |
| API: pagination on every collection, versioning | Covered | `/api/v1` prefix (the unversioned `/api` alias is deprecated and answers with `Deprecation`/`Link` headers; `JEEVORA_LEGACY_API_ALIAS=false` removes it); cases, timeline, audit, drafts and users all return the `page`/`size`/`total` envelope with a size cap |
| Authentication flow with token validation and denial audit | Covered | 403 audited; 401 is logged, not stored, to avoid unauthenticated writes |
| Token acquisition (OAuth2) for users and services | Covered | section 8.6; not yet run against a real Auth0 tenant |
| AI invocation flow, minimised context, schema validation, grounding, fallback | Covered | template gateway only |
| HITL flow including edit, reject, revalidation, blocked execution audit | Covered | |
| MCP tool execution flow | Gap | optional |
| Due-date and exception processing, idempotent, correlation | Covered | |
| State model | Covered | 27 states in version 2 (19 in version 1); `REFERRAL_PENDING` from the longer plan list is not used |
| Late and out-of-order events | Covered | recorded, not applied; seeded late event and catalogue test |
| Sensitive data at rest and in transit controls | Partial | credentials from Key Vault (9.6); TLS and encryption at rest are platform duties (the Bicep file enforces TLS 1.2 and private access) |
| Log and telemetry hygiene | Covered | redaction filter and canary tests (9.8); traces and metrics carry no patient data (`RedactingSpanProcessor`, tested) |
| Background resilience: retry limits, dead letter, outbox | Built | outbox with idempotency key, backoff with jitter, dead-letter queue with audited replay or discard, stale-claim recovery (P2.1, P2.2); section 8.2a |
| WAF, rate limiting | Covered | API budgets, nginx limits and a Front Door WAF policy (`infra/azure/frontdoor-waf.bicep`: compiles, not deployed); 9.7 |
| Deployment, rollback, CI/CD controls | Partial | images, migrations, rollback, scans, SBOMs and DAST are in place and ran green on GitHub Actions; Snyk is not used (the source named it, equivalents are Trivy, pip-audit, bandit and Semgrep) |
| Environment URLs, Snyk references | n/a | not supplied in the source |
| Threat model TM-01 to TM-18 | Covered | every row is Mitigated, Accepted with a reopen trigger or Not applicable now; none is Partial: `docs/THREAT_MODEL.md` |
| Synthetic dataset covering the listed edge cases | Covered | `docs/EDGE_CASES.md`; the unsupported AI statement is a test, not seed data |
| Observability: metrics, traces, alerts | Built | OpenTelemetry, Prometheus rules and runbook (section 11, `infra/monitoring/`); dashboards not built |
| Rollout phases and shadow mode | Partial | shadow mode and feature flags are built (section 8.2b); the phases themselves are a process, not code |

#### Pitch document

| Pillar or requirement | State | Note |
|---|---|---|
| 1 End-to-end visibility, unified timeline | Covered | timeline and missing-step view; confirmatory testing, patient-to-clinician and clinician-to-clinician consultation and a documented care decision are workflow steps (6.1) |
| 2 Ownership, due dates, service levels | Covered | named owner, due dates, SLAs, overdue and unassigned queues |
| 2 Responsible team, escalation destination and ladder, cross-organisation handoff record | Covered | teams, team queues, escalation ladder with destinations, `ownership_history` including referral hand-offs (8.7a); handoff between two Jeevora organisations is not built |
| 3 Communication: prepared, approved, sent, delivered, failed, acknowledged | Covered | one simulated channel |
| 3 Patient understanding, request for support, human outreach, channel choice, multilingual | Gap | multilingual is post-MVP in the pitch |
| 4 Referral sent, accepted, rejected, stalled; appointment booked, attended, missed; outcome | Covered | stalled and rejected return to a queue with an owner |
| 4 Consultation tracking, referral prepared or received, additional information, alternative provider | Covered | 6.1 and 8.3 |
| 5 AI: summary, history, missing information, patient draft | Covered | |
| 5 AI: referral follow-up, escalation and handoff drafts, ambiguity flags | Gap | |
| 5 AI cannot diagnose, change owner, send or close | Covered | enforced by structure, not only prompts |
| 6 Evidence-gated closure with blocked reasons and authorised confirmation | Covered | |
| 6 Closure by "evidence or authorised decision" | Covered | authorised override with reason and two-person approval, recorded as `CLOSED_WITH_OVERRIDE` (6.2) |
| 6 Metrics: time to notification, acknowledgement, decision, referral acceptance, closure | Partial | five medians plus counts and referral rates |
| 6 Metrics: time to appointment, delay reasons, drop-off, ownership coverage, closure completeness, patient-centred measures, baseline comparison | Gap | |
| Foundation: role-based access, minimisation, audit, explainable alerts, approvals recorded, safe fallback | Covered | flag reasons are deterministic and listed per case |
| Foundation: consent-aware processes | Covered | consent records enforced for notification and model use (8.9); no consent management UI |
| Dashboard filters by team, stage, date | Partial | queue, status, owner |
| Configurable workflows, SLAs, templates, closure rules per programme | Partial | workflow, SLA, evidence and escalation rules are versioned data (new versions by migration, per-organisation SLA overrides); templates and an editing UI are not built |
| Tenancy | Partial | organisations, teams and `org_id` scoping exist; row-level security, consent and cross-organisation sharing rules are later items |
| FHIR and production integrations | Gap | later phases in the pitch (shadow mode is built, section 8.2b) |
| MVP demonstration steps 1-13 | Covered | `tests/end_to_end/test_lifecycle_api.py` and the 14 seeded cases |

Positioning and non-goals in the pitch (no diagnosis, no autonomous contact, no replacement of source systems) are
consistent with the design; nothing in the code makes clinical decisions.

## 15. Design decisions

| Decision | Reason | Consequence |
|---|---|---|
| Python/FastAPI replaces the earlier Java/Spring Boot build | follows the plan's proposed stack for agent and model SDK integration | the Java code has been removed from the repository |
| API versioned as `/api/v1/...` (camelCase), `/api/...` kept as a deprecated alias | clients can migrate before the alias is removed | the plan's endpoint names (for example `POST /transitions`) are still not used |
| Sync SQLAlchemy 2 with threadpool endpoints | simple transactional model, one session per request | async DB drivers are a later optimisation |
| One transaction per request, function-scoped dependencies | commit must precede the response | all aliases in `api/deps.py` carry `scope="function"` |
| Named actions instead of a generic transition endpoint | each step has its own role, state and evidence rules | the plan's `POST /transitions` is not provided |
| `app_user` table instead of a fixed in-memory directory | owner assignment must work with real IdP users | users are provisioned on first sign-in (OIDC) or at startup (demo) |
| `communication` table doubles as approval record | smallest model that satisfies HITL | separate approval tables are a gap (14.2) |
| Table names from the earlier build kept | straight port | differs from the plan's names (`care_case`, ...) |
| Worker is a separate entrypoint with an advisory lock | no duplicate escalation across replicas | PostgreSQL required for the lock; SQLite runs unguarded (dev only) |
| Production fails fast on unsafe config | prototype shortcuts must not reach production | misconfigured deploys stop at `prod-config` or at startup |
| Row-level security keyed on a per-transaction setting, no bypass; the application never owns tables | a missed filter or injection cannot cross organisations | ADR 0001 and 0003; platform jobs iterate organisations; operations create organisations |
| Audit hash chain sealed at commit, HMAC key outside the database | tamper evidence without a deadlock between a request's transactions | ADR 0002; writers of one organisation serialise at commit |
| Secrets via the managed identity with the standard library | no SDK to patch, small attack surface | ADR 0004; tested with a simulated vault |
| Layered rate limits, in-process budgets per identity | no extra broker (D2); the API knows the identity | ADR 0005; per-process counters, the edge holds the global limit |
| Redaction by allowlist then pattern | free text cannot be recognised by pattern | ADR 0006; canary tests are the guard |

## 16. Repository layout

```
backend/
  pyproject.toml, uv.lock, alembic.ini, Dockerfile
  src/jeevora/{api,application,domain,infrastructure,workflows,agents,integrations,security,observability}
  src/jeevora/{config,runtime,main,worker,seed,camel}.py
  tests/{unit,integration,contract,end_to_end,security}
frontend/            React + TypeScript (Vite), nginx image (rate limits, forwarded headers)
docs/                ARCHITECTURE.md, IMPLEMENTATION_PLAN.md, IMPLEMENTATION_STATUS.md, THREAT_MODEL.md, RESTORE_DRILL.md,
                     EDGE_CASES.md, adr/ (decision records)
infra/               postgres/ (roles, backup, restore drill), azure/ (WAF, PostgreSQL), auth0/, gateway/, monitoring/ (collector, alerts, runbook)
scripts/             verify_oidc.py
docker-compose.yml   local demo stack
docker-compose.prod.yml, .env.production.example   production reference topology
justfile             development, release, deployment, security and operations commands
.github/workflows/   ci.yml; .github/dependabot.yml; .zap/ (DAST triage)
```
