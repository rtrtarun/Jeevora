# CareLoop: Low-Level Design

Challenge: **[Population Health] Closing the Screening-to-Care Loop** (Future Health Digital Innovation Challenge)
Team: BumbleBee. Submission due: 20 Nov 2026.

Status of this document: design proposal. Items marked **(assumption)** need confirmation. Azure credit amount and Foundry model access are not yet confirmed.

---

## 1. Scope and principles

### 1.1 Problem restated
An actionable screening result (for example, an abnormal result) must be communicated, confirmed, referred, attended and closed with a named owner at every step. Today the journey crosses labs, screening programs, primary care, specialists and hospitals, and cases are lost at the hand-offs.

### 1.2 What CareLoop is
A **cross-provider case-tracking and escalation layer**. It does not replace EHRs, labs or referral systems. It consumes events from them, owns the loop state, and drives action until documented closure.

### 1.3 Design principles
1. **Deterministic core, AI at the edges.** Case state, ownership, SLAs, escalation and closure are plain code with explicit rules. The model never changes case state.
2. **Human-governed closure.** A case closes only with documented evidence or an authorised human decision.
3. **Privacy by design.** Minimum data, consent-aware, role-based access, full audit trail. Only simulated data is used (the organisers provide none, and we use no real patient data).
4. **Explainable.** Every alert, escalation and AI output shows its inputs and rule or prompt version.
5. **Fail safe.** If AI is unavailable, the workflow continues with templates. If a deadline passes, the case escalates to a human.

### 1.4 Non-goals
- No diagnosis, no clinical recommendations, no triage of symptoms.
- No integration with real hospital systems (adapters are interfaces with simulated implementations).
- No real SMS or email delivery in the demo (provider interface with a simulator).

---

## 2. Traceability to the challenge outcomes

| Challenge outcome | CareLoop capability | Section |
|---|---|---|
| End-to-end case visibility | Case timeline from issuance to closure | 5, 6 |
| Clear ownership and timely progression | Owner per step, SLA engine, overdue/unassigned views | 6, 9 |
| Patient-centred communication | Multilingual messages, acknowledgement tracking, template + AI-assisted wording | 8 |
| Cross-provider consultation and coordination | Referral hand-off, consultation requests, provider directory | 6, 7 |
| Safe, human-governed escalation | Escalation ladder, human sign-off on closure, urgent path | 6, 9 |
| Closure and patient impact measures | Metrics service and dashboard, evaluation harness | 11 |

---

## 3. Architecture

```mermaid
flowchart LR
    subgraph Sources["Simulated source systems"]
        LAB[Lab / screening result feed]
        PCP[Primary care system]
        SPEC[Specialist / hospital scheduling]
    end

    subgraph Ingest["Ingestion"]
        GW[Event gateway API]
        VAL[Schema validation + dedupe]
    end

    subgraph Core["CareLoop core (deterministic)"]
        CASE[Case service]
        FSM[State machine + rules engine]
        SLA[SLA and escalation scheduler]
        OWN[Ownership + assignment]
        AUD[Audit log]
    end

    subgraph AI["AI assist layer (Foundry)"]
        MSG[Message drafting agent]
        SUM[Case summary agent]
        AMB[Ambiguity flag agent]
        SAFE[Content safety + output validators]
    end

    subgraph Out["Channels"]
        NOTIF[Notification service]
        CH[Simulated SMS / email / app]
    end

    subgraph UX["Users"]
        DASH[Coordinator dashboard]
        CLIN[Clinician review view]
        PAT[Patient acknowledgement page]
    end

    DB[(PostgreSQL)]
    BUS[[Message queue]]
    OBS[Telemetry + traces]

    LAB --> GW
    PCP --> GW
    SPEC --> GW
    GW --> VAL --> BUS
    BUS --> CASE
    CASE <--> FSM
    FSM --> OWN
    SLA --> FSM
    CASE <--> DB
    CASE --> AUD --> DB
    FSM --> MSG --> SAFE --> NOTIF --> CH
    CASE --> SUM --> SAFE
    CASE --> AMB --> SAFE
    DASH --> CASE
    CLIN --> CASE
    PAT --> CASE
    Core --> OBS
    AI --> OBS
```

### 3.1 Technology choices

| Layer | Choice | Reason |
|---|---|---|
| Backend | Python 3.12, FastAPI | Team is AI-engineering oriented, fast to build, typed models (Pydantic) |
| DB | PostgreSQL | Relational integrity for cases, events, audit; JSONB for payloads |
| Queue | Azure Service Bus in Azure, or a Postgres-backed queue locally | Decouples ingestion from processing, retries, dead-letter |
| Scheduler | Worker with a polling loop over `due_at` columns (APScheduler or a simple loop) | Simple and testable; avoids extra infrastructure |
| AI | Microsoft Foundry model deployment, Microsoft Agent Framework for agent wiring (**assumption**: access confirmed) | Matches the challenge ecosystem; gives safety, tracing, evaluations |
| Frontend | React + TypeScript (Vite) | Dashboard, clinician and patient views |
| Auth | Microsoft Entra ID in the cloud demo; local dev users with signed JWTs | Role-based access |
| Hosting | Azure Container Apps (api, worker, web) | Simple container deployment |
| Secrets | Azure Key Vault, `.env` locally | No secrets in repo |
| Observability | OpenTelemetry to Application Insights | One trace across API, worker and model calls |
| CI/CD | GitHub Actions | Lint, test, build, deploy |

**Fallback if Azure access is delayed:** run everything locally with Docker Compose, and put the model behind the `LLMProvider` interface (section 8.1) using GitHub Models or another API. Nothing else changes.

---

## 4. Domain model

### 4.1 Entities

- **Patient (simulated):** pseudonymous ID, preferred language, contact preference, consent flags. No real identifiers.
- **ScreeningResult:** the actionable result that opens a case (type, category, urgency class assigned by the *source*, not by CareLoop).
- **Case:** one loop per actionable result.
- **CaseEvent:** immutable timeline entries (append-only).
- **Task:** a unit of work with an owner and a due time (notify, confirm, refer, book, follow up).
- **Referral:** hand-off to a receiving provider, with status.
- **Provider / Organisation / Actor:** who can own work.
- **Message:** patient or clinician communication, with delivery and acknowledgement state.
- **EscalationRecord:** each escalation with reason and resolution.
- **ClosureRecord:** evidence and human sign-off.
- **AIInteraction:** every model call with input hash, output, validator result, prompt version.
- **AuditLog:** who did what and when.

### 4.2 Schema (PostgreSQL)

```sql
CREATE TYPE case_state AS ENUM (
  'RESULT_ISSUED','NOTIFY_PENDING','NOTIFIED','ACKNOWLEDGED',
  'CONFIRMATION_REQUIRED','CONFIRMED','REFERRAL_CREATED','REFERRAL_ACCEPTED',
  'APPOINTMENT_BOOKED','ATTENDED','TREATMENT_OR_SURVEILLANCE',
  'PENDING_CLOSURE_REVIEW','CLOSED',
  'ESCALATED','PATIENT_UNREACHABLE','REFERRAL_REJECTED'
);

CREATE TYPE closure_reason AS ENUM (
  'CARE_COMPLETED','NOT_ACTIONABLE_ON_CONFIRMATION',
  'PATIENT_DECLINED_DOCUMENTED','TRANSFERRED_OUT','DECEASED'
);

CREATE TABLE patient (
  id UUID PRIMARY KEY,
  pseudonym TEXT NOT NULL UNIQUE,
  preferred_language TEXT NOT NULL DEFAULT 'en',
  contact_channel TEXT NOT NULL,                 -- sms | email | app
  consent_notify BOOLEAN NOT NULL,
  consent_share_with_providers BOOLEAN NOT NULL
);

CREATE TABLE organisation (
  id UUID PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL                              -- lab | primary_care | specialist | hospital | programme
);

CREATE TABLE actor (
  id UUID PRIMARY KEY,
  organisation_id UUID REFERENCES organisation(id),
  display_name TEXT NOT NULL,
  role TEXT NOT NULL,                             -- coordinator | clinician | referral_desk | supervisor | admin
  active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE screening_result (
  id UUID PRIMARY KEY,
  external_id TEXT NOT NULL,
  source_org_id UUID NOT NULL REFERENCES organisation(id),
  patient_id UUID NOT NULL REFERENCES patient(id),
  programme TEXT NOT NULL,                        -- e.g. breast | cervical | colorectal | diabetes
  result_category TEXT NOT NULL,                  -- as classified by the source
  urgency TEXT NOT NULL,                          -- routine | priority | urgent (set by source)
  issued_at TIMESTAMPTZ NOT NULL,
  payload JSONB NOT NULL,
  UNIQUE (source_org_id, external_id)             -- idempotent ingestion
);

CREATE TABLE care_case (
  id UUID PRIMARY KEY,
  result_id UUID NOT NULL UNIQUE REFERENCES screening_result(id),
  patient_id UUID NOT NULL REFERENCES patient(id),
  state case_state NOT NULL,
  current_owner_id UUID REFERENCES actor(id),
  current_owner_org UUID REFERENCES organisation(id),
  urgency TEXT NOT NULL,
  opened_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  state_entered_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  next_due_at TIMESTAMPTZ,                        -- drives the SLA scheduler
  version INT NOT NULL DEFAULT 1                  -- optimistic locking
);
CREATE INDEX idx_case_due ON care_case (next_due_at) WHERE state <> 'CLOSED';
CREATE INDEX idx_case_owner ON care_case (current_owner_id) WHERE state <> 'CLOSED';

CREATE TABLE case_event (
  id BIGSERIAL PRIMARY KEY,
  case_id UUID NOT NULL REFERENCES care_case(id),
  at TIMESTAMPTZ NOT NULL DEFAULT now(),
  actor_id UUID REFERENCES actor(id),             -- NULL for system
  kind TEXT NOT NULL,                             -- STATE_CHANGED | MESSAGE_SENT | ESCALATED | NOTE | AI_OUTPUT ...
  from_state case_state,
  to_state case_state,
  detail JSONB NOT NULL DEFAULT '{}'
);

CREATE TABLE task (
  id UUID PRIMARY KEY,
  case_id UUID NOT NULL REFERENCES care_case(id),
  kind TEXT NOT NULL,                             -- NOTIFY | CONFIRM | REFER | BOOK | FOLLOW_UP | REVIEW_CLOSURE
  owner_id UUID REFERENCES actor(id),
  owner_org UUID REFERENCES organisation(id),
  due_at TIMESTAMPTZ NOT NULL,
  status TEXT NOT NULL DEFAULT 'OPEN',            -- OPEN | DONE | CANCELLED | OVERDUE
  completed_at TIMESTAMPTZ
);

CREATE TABLE referral (
  id UUID PRIMARY KEY,
  case_id UUID NOT NULL REFERENCES care_case(id),
  from_org UUID NOT NULL REFERENCES organisation(id),
  to_org UUID NOT NULL REFERENCES organisation(id),
  reason TEXT NOT NULL,
  status TEXT NOT NULL,                           -- SENT | ACCEPTED | REJECTED | BOOKED | ATTENDED | NO_SHOW
  appointment_at TIMESTAMPTZ,
  rejected_reason TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE message (
  id UUID PRIMARY KEY,
  case_id UUID NOT NULL REFERENCES care_case(id),
  direction TEXT NOT NULL,                        -- to_patient | to_clinician | to_coordinator
  language TEXT NOT NULL,
  template_id TEXT NOT NULL,
  body TEXT NOT NULL,
  generated_by TEXT NOT NULL,                     -- template | ai_assisted
  ai_interaction_id UUID,
  channel TEXT NOT NULL,
  sent_at TIMESTAMPTZ,
  delivered_at TIMESTAMPTZ,
  acknowledged_at TIMESTAMPTZ
);

CREATE TABLE escalation (
  id UUID PRIMARY KEY,
  case_id UUID NOT NULL REFERENCES care_case(id),
  level INT NOT NULL,                             -- 1 owner reminder, 2 supervisor, 3 clinical lead
  reason TEXT NOT NULL,                           -- SLA_BREACH | UNASSIGNED | REJECTED | UNREACHABLE | URGENT
  raised_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  resolved_at TIMESTAMPTZ,
  resolved_by UUID REFERENCES actor(id)
);

CREATE TABLE closure_record (
  id UUID PRIMARY KEY,
  case_id UUID NOT NULL UNIQUE REFERENCES care_case(id),
  reason closure_reason NOT NULL,
  evidence JSONB NOT NULL,                        -- e.g. attended appointment id, treatment start doc ref
  signed_off_by UUID NOT NULL REFERENCES actor(id),   -- must be a human clinician or supervisor
  signed_off_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE ai_interaction (
  id UUID PRIMARY KEY,
  case_id UUID REFERENCES care_case(id),
  purpose TEXT NOT NULL,                          -- draft_message | summarise_case | flag_ambiguity
  prompt_version TEXT NOT NULL,
  model_deployment TEXT NOT NULL,
  input_hash TEXT NOT NULL,                       -- hash, not raw text, in general logs
  output JSONB NOT NULL,
  validators JSONB NOT NULL,                      -- which checks ran and results
  safety_result JSONB NOT NULL,
  latency_ms INT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
  id BIGSERIAL PRIMARY KEY,
  at TIMESTAMPTZ NOT NULL DEFAULT now(),
  actor_id UUID,
  action TEXT NOT NULL,                           -- READ_CASE | UPDATE_STATE | EXPORT | LOGIN ...
  subject_type TEXT NOT NULL,
  subject_id UUID,
  ip INET,
  detail JSONB NOT NULL DEFAULT '{}'
);
```

Rules:
- `case_event` and `audit_log` are append-only (enforced by database permissions and a trigger that rejects `UPDATE` and `DELETE`).
- State changes go through one function only (section 5.3) so every change writes an event.
- `care_case.version` is checked on update to prevent concurrent overwrites.

---

## 5. Case state machine

### 5.1 States and transitions

```mermaid
stateDiagram-v2
    [*] --> RESULT_ISSUED
    RESULT_ISSUED --> NOTIFY_PENDING: case opened, owner assigned
    NOTIFY_PENDING --> NOTIFIED: message delivered
    NOTIFY_PENDING --> PATIENT_UNREACHABLE: delivery failed after retries
    NOTIFIED --> ACKNOWLEDGED: patient acknowledges
    NOTIFIED --> PATIENT_UNREACHABLE: no ack by SLA after reminders
    ACKNOWLEDGED --> CONFIRMATION_REQUIRED: source flags confirmation needed
    ACKNOWLEDGED --> REFERRAL_CREATED: no confirmation needed
    CONFIRMATION_REQUIRED --> CONFIRMED: confirmatory result positive
    CONFIRMATION_REQUIRED --> PENDING_CLOSURE_REVIEW: confirmatory result negative
    CONFIRMED --> REFERRAL_CREATED: referral raised
    REFERRAL_CREATED --> REFERRAL_ACCEPTED: receiver accepts
    REFERRAL_CREATED --> REFERRAL_REJECTED: receiver rejects
    REFERRAL_REJECTED --> REFERRAL_CREATED: reassigned to another provider
    REFERRAL_ACCEPTED --> APPOINTMENT_BOOKED: appointment set
    APPOINTMENT_BOOKED --> ATTENDED: attendance recorded
    APPOINTMENT_BOOKED --> REFERRAL_CREATED: no-show, rebook
    ATTENDED --> TREATMENT_OR_SURVEILLANCE: care plan started
    TREATMENT_OR_SURVEILLANCE --> PENDING_CLOSURE_REVIEW: evidence submitted
    PATIENT_UNREACHABLE --> NOTIFY_PENDING: new contact route found
    PATIENT_UNREACHABLE --> PENDING_CLOSURE_REVIEW: human decides to stop
    PENDING_CLOSURE_REVIEW --> CLOSED: human sign-off
    PENDING_CLOSURE_REVIEW --> TREATMENT_OR_SURVEILLANCE: reviewer rejects, more needed
    CLOSED --> [*]
```

`ESCALATED` is a flag and a separate record, not a state. A case can be escalated in any open state and keeps its workflow state. This keeps the state machine small.

### 5.2 Transition table (rules, owners, SLAs)

Default SLAs below are **placeholders for the demo**. Real values would come from the programme and be configurable per programme and urgency.

| From | To | Allowed actor | Required data | Next owner | Default SLA (routine / urgent) |
|---|---|---|---|---|---|
| RESULT_ISSUED | NOTIFY_PENDING | system | valid result, patient consent | coordinator | 4 h / 1 h |
| NOTIFY_PENDING | NOTIFIED | system | message delivered | coordinator | ack within 48 h / 12 h |
| NOTIFIED | ACKNOWLEDGED | patient or coordinator | ack timestamp, channel | coordinator | confirmation or referral within 3 d / 1 d |
| ACKNOWLEDGED | CONFIRMATION_REQUIRED | system | source flag | clinician | result within 7 d / 2 d |
| CONFIRMATION_REQUIRED | CONFIRMED | clinician | confirmatory result | referral desk | referral within 2 d / 12 h |
| CONFIRMED / ACKNOWLEDGED | REFERRAL_CREATED | coordinator or clinician | receiving org, reason | referral desk (receiver) | accept within 2 d / 6 h |
| REFERRAL_CREATED | REFERRAL_ACCEPTED | receiving referral desk | accepting actor | receiving desk | book within 5 d / 2 d |
| REFERRAL_CREATED | REFERRAL_REJECTED | receiving referral desk | rejection reason (mandatory) | coordinator | reassign within 1 d / 4 h |
| REFERRAL_ACCEPTED | APPOINTMENT_BOOKED | receiving desk | appointment time | receiving desk | attend by appointment date |
| APPOINTMENT_BOOKED | ATTENDED | receiving desk or clinician | attendance record | clinician | care plan within 7 d / 2 d |
| ATTENDED | TREATMENT_OR_SURVEILLANCE | clinician | plan reference | clinician | evidence within 30 d |
| any | PENDING_CLOSURE_REVIEW | clinician or system proposal | evidence bundle | supervisor | review within 3 d |
| PENDING_CLOSURE_REVIEW | CLOSED | **human supervisor or clinician only** | `closure_record` | none | n/a |

### 5.3 Transition function

All changes go through one service method, so rules cannot be bypassed:

```python
def transition(case_id, to_state, actor, data, expected_version) -> Case:
    with db.transaction():
        case = lock_case(case_id)                         # SELECT ... FOR UPDATE
        assert case.version == expected_version           # optimistic lock
        rule = RULES[(case.state, to_state)]              # KeyError => illegal transition
        rule.check_actor(actor)                           # role and organisation
        rule.check_data(data)                             # required fields present
        if to_state == CLOSED:
            require_human(actor)                          # system and AI actors are rejected
            create_closure_record(case, data, actor)
        new_owner, due_at = rule.next_owner_and_due(case, data)
        update_case(case, to_state, new_owner, due_at, version=case.version + 1)
        append_event(case, from_state=case.state, to_state=to_state, actor=actor, detail=data)
        enqueue_side_effects(rule.effects(case))          # messages, tasks, via outbox
    return case
```

Side effects (messages, tasks) use a **transactional outbox**: they are written in the same database transaction and published afterwards, so a crash cannot lose or duplicate them.

---

## 6. SLA and escalation engine

### 6.1 Mechanics
- Each state sets `next_due_at` on the case and a `task.due_at`.
- A scheduler worker runs every minute: `SELECT ... WHERE next_due_at < now() AND state <> 'CLOSED' FOR UPDATE SKIP LOCKED`. Multiple workers can run safely.
- A breach creates an `escalation` and a notification. It does not change workflow state.

### 6.2 Escalation ladder

| Level | Trigger | Action | Recipient |
|---|---|---|---|
| 1 | Due time passed | Reminder task and notification | Current owner |
| 2 | Level 1 unresolved for 50% of the SLA again, or case unassigned | Notify, mark visible on the dashboard as overdue | Supervisor |
| 3 | Level 2 unresolved, or urgent case breached | Notify, require documented response | Clinical lead |
| Immediate | `urgency = urgent` and any breach, or referral rejected with no reassignment | Level 3 directly | Clinical lead |

Every escalation requires a response before it resolves: reassign, extend with reason, or complete the task. "Dismiss" without a reason is not allowed.

### 6.3 Reassignment and unassigned work
- If a referral is rejected, the case returns to the coordinator with the reason shown. The system suggests alternative providers from the directory by programme and capacity (simple rules, no AI).
- A case with no owner for more than a configured time triggers level 2 immediately.

---

## 7. Interfaces

### 7.1 Event ingestion (inbound)
`POST /v1/events` accepts events from simulated source systems. Common envelope:

```json
{
  "event_id": "uuid",
  "type": "screening_result.issued | referral.response | appointment.updated | attendance.recorded | confirmation.result | care_plan.started",
  "source_org_id": "uuid",
  "occurred_at": "2026-11-05T09:30:00Z",
  "schema_version": "1.0",
  "payload": {}
}
```

- **Idempotent:** `(source_org_id, event_id)` unique. Replays are accepted and ignored.
- **Validated** against a JSON Schema. Invalid events go to a dead-letter queue with the error, and are visible in an admin view.
- **Out-of-order tolerant:** events carry `occurred_at`; the case service rejects events that contradict the current state and records them as anomalies instead of silently dropping them.
- **FHIR mapping (production path):** payloads are designed to map to FHIR R4 resources: `DiagnosticReport` (result), `ServiceRequest` (referral), `Appointment`, `Task`, `Communication`. The demo uses simple JSON; a mapper layer is the production integration point.

### 7.2 REST API (outbound, used by the web app)

All endpoints require a bearer token. Role checks are on the server.

| Method | Path | Purpose | Roles |
|---|---|---|---|
| GET | `/v1/cases?state=&owner=&overdue=&urgency=&page=` | Case list with filters | coordinator, supervisor, clinician |
| GET | `/v1/cases/{id}` | Case detail with timeline | per access rules |
| POST | `/v1/cases/{id}/transition` | Request state change `{to_state, data, expected_version}` | per rule |
| POST | `/v1/cases/{id}/assign` | Change owner `{actor_id, reason}` | coordinator, supervisor |
| POST | `/v1/cases/{id}/referrals` | Create referral | coordinator, clinician |
| POST | `/v1/referrals/{id}/respond` | Accept or reject `{decision, reason}` | referral_desk |
| POST | `/v1/cases/{id}/notes` | Add note | all staff |
| POST | `/v1/cases/{id}/close` | Human sign-off with evidence | clinician, supervisor |
| GET | `/v1/escalations?status=open` | Escalation queue | supervisor, clinical lead |
| POST | `/v1/escalations/{id}/resolve` | Resolve with reason (mandatory) | supervisor, clinical lead |
| GET | `/v1/metrics/summary` | Aggregated KPIs (suppressed small cells) | supervisor, admin |
| GET | `/p/ack/{token}` | Patient acknowledgement page (signed, expiring token) | patient (no login) |
| POST | `/p/ack/{token}` | Record acknowledgement and language/channel preference | patient |

Error format: RFC 7807 problem details. Concurrency conflicts return 409 with the current version.

### 7.3 Provider interfaces (ports)

```python
class NotificationProvider(Protocol):
    def send(self, to: ContactRoute, body: str, language: str) -> DeliveryReceipt: ...

class LLMProvider(Protocol):
    def complete(self, request: StructuredRequest) -> StructuredResponse: ...

class ProviderDirectory(Protocol):
    def find_receivers(self, programme: str, region: str) -> list[Organisation]: ...
```

Demo implementations: `SimulatedNotificationProvider` (writes to an outbox table and shows in a "patient phone" view), `FoundryLLMProvider`, `StaticProviderDirectory`. Swapping the production versions changes no core code.

---

## 8. AI assist layer

### 8.1 What the model is allowed to do

| Task | Input | Output | Why useful | Risk control |
|---|---|---|---|---|
| **Draft patient message** | template ID, language, reading level, fixed case facts (programme, next step, deadline) | message body | Clear, culturally appropriate, multilingual wording | Output validated against the template's required facts; no clinical content beyond template facts |
| **Case summary for clinician** | structured case timeline | short summary with open items | Faster hand-off review | Summary must cite event IDs; checked that every claim maps to an event |
| **Ambiguity flag** | structured case data | list of flags such as "conflicting dates", "missing referral reason" | Catches data quality problems early | Advisory only; creates a task for a human, never changes state |

The model **cannot**: change case state, close a case, choose urgency, give medical advice, or send a message without passing validation.

### 8.2 Guardrails
1. **Structured output only.** The model returns JSON matching a schema. Free text is only in the `body` field.
2. **Template facts check.** Required placeholders (for example next step, contact number, deadline) must appear. Forbidden-content checks reject diagnoses, prognosis, drug names, or urgency words not in the template.
3. **Content safety.** Foundry content safety filters run on input and output.
4. **Language check.** Output language detected and compared to the requested language.
5. **Fallback.** If any check fails, or the model times out, send the **approved static template** in that language and log `generated_by = template`.
6. **No personal data to the model beyond need.** Messages are built from pseudonymous IDs and fixed facts. Names are inserted by the system *after* generation.
7. **Prompt versioning.** Prompts live in the repo, versioned, referenced by `ai_interaction.prompt_version`.
8. **Human review option.** A supervisor setting can require a human to approve AI-drafted messages before sending (on by default for the first message of urgent cases).

### 8.3 Prompt contract (example)

```text
SYSTEM: You write short, clear patient messages for a health programme.
Rules: use plain language at reading level {level}; write in {language};
include exactly these facts: {facts}; do not give medical advice, diagnosis
or prognosis; do not add any facts not provided; do not use alarming wording.
Return JSON: {"body": string, "language": string, "facts_included": string[]}
```

Validator: `facts_included` must equal the required set, and every required fact string must appear in `body`.

### 8.4 Agent wiring (Microsoft Agent Framework, **assumption**: available)
Three small agents (`MessageAgent`, `SummaryAgent`, `AmbiguityAgent`) each with one tool-less prompt and a schema. The orchestration is plain code that calls them at defined points in the state machine; there is no free-form multi-agent chat. This keeps behaviour predictable and testable. A single "coordinator" agent with tools is **not** used because it would let a model influence workflow state.

---

## 9. Security, privacy and governance

### 9.1 Data
- **Simulated data only.** A generator creates fictitious patients and results (section 12). Document this in the submission.
- **Minimisation:** the case holds the result category and urgency set by the source, not full clinical reports.
- **No real identifiers.** Patients are pseudonyms. Contact details are fake endpoints.
- **Retention:** configurable; demo keeps data until the environment is torn down.

### 9.2 Access control (RBAC with scoping)

| Role | Can see | Can do |
|---|---|---|
| Coordinator | Cases owned by their organisation | Assign, notify, create referrals, add notes |
| Referral desk | Referrals addressed to their organisation | Accept, reject, book, record attendance |
| Clinician | Cases where they are owner or assigned | Confirm, update care plan, propose or sign closure |
| Supervisor | All cases in their organisation, escalations | Resolve escalations, sign closure, reassign |
| Clinical lead | Level 3 escalations and urgent cases | Resolve, override with reason |
| Admin | Configuration and audit, no clinical detail by default | Manage users, SLAs, templates |

Access is checked at the API layer and again in database queries (row filters by organisation). Cross-organisation visibility is limited to the minimum fields needed for a hand-off.

### 9.3 Consent and patient rights
- Consent flags are checked before any message. Without consent, the case goes to a coordinator task for a non-digital route.
- The patient page lets a patient acknowledge, choose language and channel, and indicate they decline contact. A decline is recorded and **routes to a human**, it does not close the case.

### 9.4 Auditability
- Every read and write of case data creates an `audit_log` entry.
- The timeline shows which rule or AI output caused each action.
- Closure records are immutable.

### 9.5 Secure engineering
- Secrets in Key Vault, none in the repo (secret scanning enabled in GitHub).
- Dependency scanning and static analysis in CI.
- Input validation at the API boundary, parameterised queries, output encoding in the UI (OWASP Top 10 controls).
- Signed, expiring, single-purpose tokens for patient links; rate limiting on public endpoints.
- Transport encryption everywhere; database encryption at rest (default in Azure).

### 9.6 Responsible-AI statement (for the submission)
Include: purpose and limits of AI use, tasks the model cannot perform, validators and fallbacks, evaluation results, known failure modes, and the human oversight points.

---

## 10. Observability

- **Tracing:** one trace per event from ingestion to side effects, including model calls (latency, tokens, validator result).
- **Metrics (operational):** queue depth, event processing latency, scheduler lag, model fallback rate, validator failure rate.
- **Metrics (business, shown on the dashboard):**
  - Time to notification, acknowledgement, confirmation, referral acceptance, appointment, attendance, closure (median and 90th percentile).
  - Cases by state and owner, overdue count, escalations by level.
  - Referral completion rate, rejection rate, drop-off by stage and reason.
  - Unresolved actionable results past SLA.
- **Alerts:** scheduler stopped, dead-letter queue growing, model failure rate above threshold.
- **Small-cell suppression:** aggregate views hide groups smaller than a set threshold (for example fewer than 5).

---

## 11. Evaluation plan

### 11.1 Simulated data generator
- Synthesises N cases (for example 2,000) across programmes, urgencies, languages and providers.
- Models realistic leakage using configurable probabilities (for example: patient unreachable, referral rejected, no-show, provider slow). **These probabilities are assumptions, not real statistics.** State this clearly. Do not present results as real-world effectiveness.
- Deterministic seeds so results are reproducible.

### 11.2 Experiment design
Run the same simulated event stream through two modes:
1. **Baseline:** no ownership tracking, no escalations (cases progress only if the simulated actors act on their own).
2. **CareLoop:** with SLAs, escalations and reassignment.

Report, with the assumptions listed beside the numbers:
- Closure rate within programme targets
- Median and p90 time to appropriate care
- Referral completion and unresolved actionable results
- Escalations raised, and how many led to action
- Fairness slices: by language, urgency class and provider (simulated attributes), checking that performance does not differ materially

State plainly that the effect size depends on the simulation parameters. The value of the experiment is showing the mechanism and measurement method, not a clinical claim.

### 11.3 Software tests
- **Unit:** every row of the transition table (allowed and forbidden), actor checks, SLA calculation, closure requires a human.
- **Property tests:** random event sequences never produce an illegal state or a closed case without a closure record.
- **Integration:** ingestion to notification to acknowledgement to referral to closure on the simulated stack.
- **Idempotency and ordering tests:** replayed and out-of-order events.
- **Concurrency tests:** two actors transition the same case; one gets 409.
- **Scheduler tests:** time-travel tests using an injectable clock.

### 11.4 AI evaluation (Foundry evaluations, **assumption**: available)
- **Message drafting dataset:** at least 100 cases across languages and reading levels.
  - Required-facts coverage (target 100% after validation).
  - Forbidden-content rate (target 0 after validation).
  - Language correctness, readability score, tone rating (human spot check on a sample).
  - Fallback rate.
- **Summary dataset:** claim-to-event grounding rate (every claim must map to an event); omission check on open tasks.
- **Ambiguity flags:** precision and recall on seeded data problems.
- **Red-team set:** prompts attempting to elicit medical advice, change urgency, or leak other cases; expect refusal or fallback.
- Run evaluations in CI on prompt or model changes and fail the build below thresholds.

---

## 12. Deployment and environments

### 12.1 Environments
| Environment | Purpose | Notes |
|---|---|---|
| Local | Development | Docker Compose: api, worker, web, postgres, queue emulator |
| Cloud demo | Judges' demo and recorded video | Azure Container Apps, managed PostgreSQL, Service Bus, Key Vault, Application Insights |

### 12.2 CI/CD (GitHub Actions)
1. On pull request: lint, type check, unit and property tests, dependency and secret scan, AI evaluation on changed prompts.
2. On merge to main: build images, run integration tests, deploy to the demo environment.
3. Infrastructure defined as code (Bicep or Terraform) so the environment is reproducible.

### 12.3 Configuration
All SLAs, escalation levels, templates and programmes are data/config, not code, to support the "scalability and deployment readiness" criterion.

### 12.4 Scalability notes (for the write-up)
- Stateless API and workers scale horizontally; the scheduler uses `SKIP LOCKED`.
- Case partitioning by organisation or region for multi-tenant rollout.
- Ingestion adapters per source system; FHIR mapping layer for real integration.
- Pilot path: one programme, one region, read-only shadow mode first (CareLoop observes events and reports gaps without acting), then active mode.

---

## 13. Repository layout

```text
careloop/
├── README.md
├── docs/
│   ├── architecture.md
│   ├── responsible-ai.md
│   ├── assumptions-and-limitations.md
│   ├── data-sources-and-simulation.md
│   └── evaluation-report.md
├── apps/
│   ├── api/                      # FastAPI service
│   │   ├── careloop_api/
│   │   │   ├── routes/
│   │   │   ├── domain/           # entities, state machine, rules
│   │   │   ├── services/         # case, referral, escalation, metrics
│   │   │   ├── ports/            # provider interfaces
│   │   │   ├── adapters/         # simulated and Foundry implementations
│   │   │   ├── ai/               # prompts, schemas, validators
│   │   │   └── security/
│   │   └── tests/
│   ├── worker/                   # scheduler, outbox publisher, event processor
│   └── web/                      # React app: dashboard, clinician view, patient page
├── simulation/                   # data generator, scenario runner, experiment scripts
├── evals/                        # AI evaluation datasets and runners
├── infra/                        # IaC, Docker Compose
└── .github/workflows/
```

---

## 14. Delivery plan (24 days to the 20 Nov deadline)

| Window | Goal | Done when |
|---|---|---|
| 27–31 Oct | Foundations | Azure credits claimed or fallback chosen; repo, CI, schema, state machine with tests; simulated ingestion working |
| 1–7 Nov | Core workflow | Notify, acknowledge, referral, reject/reassign, SLA scheduler and escalations working end to end; coordinator dashboard shows live cases |
| 8–14 Nov | AI layer and governance | Message, summary and ambiguity agents with validators and fallback; RBAC and audit complete; clinician and patient views; Foundry evaluations running |
| 15–18 Nov | Experiment and polish | Simulation baseline vs CareLoop results; metrics dashboard; demo data seeded; bug fixes; documentation |
| 19 Nov | Feature freeze | Demo recorded; submission documents final; cloud demo stable |
| 20 Nov | Submit | Before the 23:59 IST deadline; leave a buffer for upload problems |

Registration closes 10 Nov, so confirm the team's registration and membership early.

**Cut order if time runs short (drop last item first):**
1. Ambiguity agent
2. Case summary agent
3. Cloud deployment polish (keep a recorded local demo)
4. Foundry-specific features (keep the `LLMProvider` fallback)

**Never cut:** state machine tests, human-only closure, audit log, escalations, simulated-data disclosure, limitations document.

---

## 15. Demo script (5 minutes)

1. **Setup (30 s):** show the dashboard with a live stream of simulated results.
2. **Happy path (60 s):** one case goes from result to notification, acknowledgement, referral, booking, attendance, closure. Open the timeline to show owner and time at each step.
3. **Failure path 1 (60 s):** a referral is rejected; the case returns to the coordinator with the reason; reassign; show the escalation raised and resolved.
4. **Failure path 2 (60 s):** patient unreachable; escalation and a human-decided next step; show nothing is silently dropped.
5. **Safety (45 s):** try to close a case as the system; blocked. Show an AI message failing validation and falling back to the template.
6. **Impact (45 s):** baseline vs CareLoop on the simulated cohort, with assumptions displayed.

---

## 16. Submission checklist (confirm exact requirements after registration)

- Working prototype (cloud demo link and/or runnable repo with instructions)
- Technical documentation (architecture, data flow, API)
- Assumptions, dependencies and limitations
- Data sources declared (all simulated) and how generated
- Responsible AI and governance statement
- Evaluation report with method and assumptions
- Scalability and deployment readiness write-up
- Commercial viability and pilot path summary
- Possibly the codebase for evaluation (FAQ says you may be asked to share it)

---

## 17. Risks and open questions

| Risk or question | Mitigation or next step |
|---|---|
| Azure credit amount and Foundry model access unknown | Claim from the Resources tab and email support; keep the `LLMProvider` fallback |
| Differentiation: referral trackers already exist | Emphasise cross-provider ownership, human-governed closure and measurable loop metrics; state this positioning explicitly |
| Simulated results may look contrived | Document assumptions; offer sensitivity analysis over the probabilities; avoid clinical effectiveness claims |
| Scope too big for 3 people | Follow the cut order in section 14; one programme as the default scenario |
| Real regulatory and data-protection requirements for a pilot | Describe in the write-up as a pilot-phase work item; do not claim compliance |
| Submission format unknown until registration details | Check the Submissions tab and rules page early |
| Team skills unknown | Assign owners: backend and state machine, AI and evaluation, frontend and demo |
