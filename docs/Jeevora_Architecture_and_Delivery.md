# Jeevora — Architecture, Security, and Delivery Design

> **Document status:** Proposed architecture and implementation guide.  
> **Implementation status:** Not confirmed. This document does not claim that a prototype, environment, integration, security control, scan, deployment, or production capability already exists.  
> **Data boundary:** Synthetic patient data only unless a separately approved secure data arrangement is established.  
> **Decision labels:** **Documented direction** = stated in the supplied source material; **Proposed** = recommended design requiring confirmation; **Optional** = adopt only if it adds justified value; **TBD** = not supplied or not yet decided.

## 1. System Overview

Jeevora is a **workflow-first, cross-provider care-loop orchestration and accountability platform for actionable screening results**. It is intended to sit above and between laboratories, screening programs, electronic health records, referral-management systems, healthcare providers, and communication channels without replacing them.

The platform maintains a shared case journey from result receipt through communication, acknowledgement, clinical review, confirmation, consultation, referral, appointment, follow-up, and documented closure. Its core operating questions are:

- What happened?
- What must happen next?
- Who owns the next action?
- When is it due?
- What evidence demonstrates completion?
- Who is authorized to close the case?

### Architectural principles

1. **Workflow before autonomy:** Deterministic rules control case state, ownership, due dates, service levels, escalation, required evidence, authorization, and closure eligibility.
2. **Human-governed AI:** AI may summarize authorized case facts, identify missing information, and draft communications or handoffs. It must not independently diagnose, interpret clinical significance, select or recommend treatment, change ownership, send consequential communication, or close a case.
3. **Evidence-gated closure:** A case remains open until configured evidence is present and an authorized human confirms closure.
4. **Exception-first operations:** Overdue, failed, rejected, stalled, and unassigned cases return to visible work queues with a named owner and next action.
5. **Cross-provider continuity:** Referral submission is not treated as completed care. Receipt, acceptance, rejection, appointment, attendance, outcome, and further follow-up remain independently visible.
6. **Synthetic-data boundary:** The prototype and demonstration use fictional records and synthetic identifiers. Real patient data is out of scope unless separately approved.
7. **Auditable decisions:** Significant transitions, approvals, rejections, modifications, and closure decisions produce traceable audit events.
8. **Graceful AI degradation:** Core workflow processing must remain usable when AI is unavailable; a safe template or non-AI fallback is proposed.

### Logical solution components

| Component | Responsibility | Status |
|---|---|---|
| React + TypeScript frontend | Operations dashboard, case timeline, human-review workspace, analytics, and optional communication preview | Documented direction; implementation TBD |
| Python 3.12 + FastAPI API | REST interface, pydantic validation, authorization enforcement, orchestration, and audit integration | Documented direction (Python); implementation TBD |
| Workflow/policy service | Deterministic state transitions, ownership, due dates, escalation, and closure rules | Documented direction; implementation TBD |
| PostgreSQL | Cases, case events, tasks, referrals, communications, and audit records | Documented direction; schema finalization TBD |
| AI orchestration service | Isolated interface for summaries and draft generation grounded in authorized case data | Proposed; provider not committed |
| Microsoft Foundry | Potential model/agent provider for AI assistance | Optional; availability and provisioning TBD |
| MCP integration | Standardized access to approved tools when a concrete use case justifies it | Optional; tools and controls TBD |
| Azure Key Vault | Secret and credential storage | Documented direction; provisioning TBD |
| Scheduler or queue | Due-time checks, retries, and asynchronous workflow processing | Proposed choice; technology TBD |
| Azure Monitor / Application Insights | Telemetry and operational monitoring | Optional approach; availability and configuration TBD |

### Scope boundaries

**In scope for the proposed MVP**

- Synthetic case intake.
- Unified case timeline.
- Deterministic workflow-state management.
- Owner and due-date tracking.
- Missing, overdue, rejected, stalled, and unassigned-case detection.
- AI-assisted summaries and draft communications grounded in supplied case facts.
- Human review and approval for consequential actions.
- Referral-status tracking.
- Evidence-based closure controls.
- Audit history and operational metrics.

**Not claimed or out of scope for the initial prototype**

- Autonomous diagnosis, symptom triage, treatment selection, or treatment recommendation.
- Direct access to real patient records.
- Autonomous patient or clinician contact.
- Production EHR, FHIR, referral, provider-directory, scheduling, or communication-service integrations.
- Proven clinical-outcome improvement.
- Production multi-region deployment or production-grade tenant isolation.

## 2. Data Flow Diagrams (DFD)

All DFDs below are **logical and proposed**, not as-built diagrams.

### 2.1 DFD Level 0 — System Context

```mermaid
flowchart LR
    Lab[Lab or Screening Program\nSynthetic result source]
    Staff[Coordinator or Care Navigator]
    Clinician[Authorized Clinician or Reviewer]
    Provider[External Provider or Referral System\nSimulated or future integration]
    Comm[Communication Channel\nSimulated or future approved service]
    Admin[Program Administrator or Operations Leader]

    subgraph TB1[Trust Boundary 1: Jeevora Platform]
        Jeevora((Jeevora\nCare-Loop Orchestration))
    end

    Lab -->|Validated synthetic result event| Jeevora
    Staff -->|Case review, task updates, draft decisions| Jeevora
    Clinician -->|Clinical decision, approval, closure authorization| Jeevora
    Jeevora -->|Referral or handoff request| Provider
    Provider -->|Receipt, acceptance, rejection, appointment, outcome| Jeevora
    Jeevora -->|Approved message or simulated delivery| Comm
    Comm -->|Delivery, failure, acknowledgement status| Jeevora
    Admin -->|Workflow configuration and reporting request| Jeevora
    Jeevora -->|Queues, timelines, evidence, metrics, audit views| Staff
    Jeevora -->|Case context and required decision| Clinician
    Jeevora -->|Operational metrics and exceptions| Admin
```

### 2.2 DFD Level 1 — Component Data Flows with Trust Boundaries

```mermaid
flowchart LR
    User[Authorized User]
    Source[Synthetic Result Source]
    ExtProvider[External Provider or Referral System\nOptional or simulated]
    ExtComm[Communication Service\nOptional or simulated]
    IdP[Identity Provider\nTBD]
    AIProvider[Microsoft Foundry or Other Approved Model\nOptional]
    MCPTool[Approved MCP Tool\nOptional and TBD]

    subgraph TB0[External and User Trust Boundary]
        User
        Source
        ExtProvider
        ExtComm
        IdP
        AIProvider
        MCPTool
    end

    subgraph TB1[Client Trust Boundary]
        UI[React + TypeScript Frontend]
    end

    subgraph TB2[Application Trust Boundary]
        API[FastAPI REST API]
        AuthZ[Authentication and Authorization Enforcement]
        Intake[Case Intake and Validation]
        Workflow[Deterministic Workflow and Policy Service]
        Gap[Gap and Exception Detection]
        AIOrch[AI Orchestration Interface]
        HITL[Human Review and Approval Service]
        Closure[Deterministic Closure Validator]
        Worker[Scheduler or Queue Worker\nTechnology TBD]
        MCPAdapter[MCP Adapter and Policy Gate\nOptional]
    end

    subgraph TB3[Data Trust Boundary]
        PG[(PostgreSQL)]
        Audit[(Audit Records)]
        Secrets[(Azure Key Vault)]
        Telemetry[(Telemetry Backend\nOptional Azure Monitor or Application Insights)]
    end

    User <-->|Session and UI data| UI
    UI -->|Bearer token and validated request| API
    API --> AuthZ
    AuthZ <-->|Identity validation| IdP
    Source -->|Synthetic result event| Intake
    API --> Intake
    Intake -->|Validated case and event| Workflow
    Workflow <-->|Case, event, task, referral state| PG
    Workflow -->|Significant transition| Audit
    Worker -->|Due-time and retry trigger| Gap
    Gap <-->|Workflow facts| PG
    Gap -->|Exception task or queue item| Workflow
    API -->|Authorized case context| AIOrch
    AIOrch -->|Prompt with minimized authorized facts| AIProvider
    AIProvider -->|Structured summary or draft| AIOrch
    AIOrch -->|Schema-validated draft and source references| HITL
    HITL -->|Edit, approve, or reject| Workflow
    Workflow -->|Approved permitted action| ExtComm
    Workflow -->|Approved referral action| ExtProvider
    ExtComm -->|Delivery or acknowledgement event| Intake
    ExtProvider -->|Referral, appointment, or outcome event| Intake
    Workflow --> Closure
    Closure <-->|Required evidence and authorization| PG
    Closure -->|Closure allowed or blocked with reasons| Workflow
    AIOrch -.->|Tool request| MCPAdapter
    MCPAdapter <-->|Allowed tool call and bounded result| MCPTool
    API -.->|Read secret at runtime| Secrets
    Worker -.->|Read secret at runtime| Secrets
    API -->|Sanitized logs, metrics, traces| Telemetry
    Worker -->|Sanitized logs, metrics, traces| Telemetry
```

#### Key Inter-Component Data Flows

| # | Source | Destination | Data | Required controls | Status |
|---|---|---|---|---|---|
| F1 | Synthetic result source / staff | Case Intake API | Result category, permitted metadata, timestamp, source, synthetic patient ID | Authentication where applicable, schema validation, data minimization, idempotency, correlation ID | Proposed |
| F2 | Case Intake | Workflow service | Validated case-creation command and initial event | Authorized workflow selection, deterministic initial state | Proposed |
| F3 | Workflow service | PostgreSQL | Case state, task, referral, communication, and evidence references | Transaction boundaries, optimistic locking or equivalent TBD, least-privilege DB access | Proposed |
| F4 | Scheduler/queue worker | Gap detector | Due-time trigger and case/workflow reference | Idempotency, retry policy, duplicate suppression | Proposed; mechanism TBD |
| F5 | Gap detector | Work queue | Triggered rule, missing step, due time, owner, queue category | Deterministic rules, explainable reason, audit event | Documented direction |
| F6 | API | AI orchestration | Minimized authorized case facts and source-event references | Authorization, prompt minimization, untrusted-input treatment, correlation ID | Proposed |
| F7 | AI provider | AI orchestration | Structured summary or draft | Output schema validation, factual grounding check, unsupported-statement handling | Proposed; provider optional |
| F8 | AI orchestration | Human-review workspace | Draft, supporting facts, missing information, AI indicator | No automatic consequential action; record reviewer decision | Documented direction |
| F9 | Human reviewer | Workflow service | Edit, approval, or rejection | Role/permission check, reason capture as required, audit event | Documented direction |
| F10 | Workflow service | Provider/communication adapter | Authorized referral, handoff, or communication | Allowlisted action, idempotency, delivery tracking, no AI-direct execution | Future or simulated |
| F11 | Integration adapter | Intake/workflow | Delivery, acknowledgement, referral, appointment, or outcome event | Signature/authentication TBD, replay protection, schema validation, late-event handling | Future or simulated |
| F12 | Closure validator | Workflow service | Eligibility decision and missing-evidence list | Deterministic evidence rules and authorized human confirmation | Documented direction |
| F13 | Application services | Audit store | Actor, action, before/after state, reason, correlation ID | Append-oriented handling, access restriction, retention policy TBD | Proposed |
| F14 | Application services | Telemetry backend | Sanitized logs, metrics, and traces | No secrets; minimize case data; retention/access TBD | Proposed |

### 2.3 Database Schema Overview

The following schema is a **logical starting point**. Data types, indexes, constraints, retention, partitioning, encryption configuration, and tenancy keys require confirmation.

```mermaid
erDiagram
    CASE_RECORD ||--o{ CASE_EVENT : has
    CASE_RECORD ||--o{ TASK : has
    CASE_RECORD ||--o{ REFERRAL : has
    CASE_RECORD ||--o{ COMMUNICATION : has
    CASE_RECORD ||--o{ AUDIT_EVENT : audited_by

    CASE_RECORD {
        uuid case_id PK
        string synthetic_patient_id
        string source_system
        string result_category
        datetime received_at
        string current_status
        string current_owner_id
        string next_action_type
        datetime next_action_due_at
        string closure_status
        datetime created_at
        datetime updated_at
    }

    CASE_EVENT {
        uuid event_id PK
        uuid case_id FK
        string event_type
        datetime event_timestamp
        string actor_id
        string source
        json structured_details
        string correlation_id
    }

    TASK {
        uuid task_id PK
        uuid case_id FK
        string task_type
        string assigned_owner_id
        datetime due_at
        string status
        datetime created_at
        datetime completed_at
        string completion_evidence_reference
    }

    REFERRAL {
        uuid referral_id PK
        uuid case_id FK
        string sending_provider_id
        string receiving_provider_id
        datetime sent_at
        string acceptance_status
        datetime accepted_at
        string appointment_status
        string outcome_status
    }

    COMMUNICATION {
        uuid communication_id PK
        uuid case_id FK
        string channel
        string template_id
        string approval_status
        string approved_by
        datetime sent_at
        string delivery_status
        string acknowledgement_status
    }

    AUDIT_EVENT {
        uuid audit_id PK
        uuid case_id FK
        string actor_id
        string action
        datetime timestamp
        json before_state
        json after_state
        string reason
        string correlation_id
    }
```

#### Proposed schema controls

- Use synthetic identifiers and fictional records for the prototype.
- Add foreign keys and status check constraints or equivalent application-enforced enumerations.
- Add unique/idempotency constraints for externally supplied event identifiers; exact keys are TBD.
- Index case status, owner, due date, closure status, event timestamp, and referral status for operational queues.
- Define concurrency behavior for competing transitions; optimistic locking is proposed but not decided.
- Decide whether audit records share PostgreSQL or use a separate append-oriented store.
- Add a tenant or organization key only after the tenancy model is decided.
- Store evidence as references and metadata unless storage of evidence payloads is explicitly approved.

### 2.4 Key API Endpoints by Category

All endpoints are **proposed API ideas**, not confirmed implemented routes.

#### Case intake and retrieval

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/cases` | Create a case from a validated synthetic screening event. |
| `GET` | `/api/cases` | List cases using status, owner, overdue, and source filters. |
| `GET` | `/api/cases/{caseId}` | Return case details and current state. |
| `GET` | `/api/cases/{caseId}/timeline` | Return ordered case events. |

#### Task and workflow operations

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/cases/{caseId}/tasks` | Create a follow-up task. |
| `PATCH` | `/api/tasks/{taskId}` | Update task status or owner after authorization checks. |

#### AI assistance and human approval

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/cases/{caseId}/ai-summary` | Generate an AI-assisted summary from authorized case context. |
| `POST` | `/api/cases/{caseId}/draft-communication` | Generate a draft for human review; do not send automatically. |
| `POST` | `/api/drafts/{draftId}/approve` | Record authorized approval and trigger only the permitted action. |

> **TBD:** Separate edit/reject endpoints, approval reason requirements, AI-response versioning, and draft expiry semantics.

#### Closure and analytics

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/cases/{caseId}/closure-check` | Run deterministic closure validation. |
| `POST` | `/api/cases/{caseId}/close` | Close only when required evidence and authorized approval are present. |
| `GET` | `/api/analytics/summary` | Return operational metrics. |

#### Cross-cutting API requirements

- Authenticate all write operations.
- Authorize by role and case/team scope; exact policy model is TBD.
- Validate requests using pydantic models and FastAPI request validation.
- Audit significant writes and approval decisions.
- Use idempotency where duplicate events or requests are possible.
- Return correlation IDs and stable, non-sensitive error structures.
- Publish an OpenAPI definition when routes and payloads are confirmed.
- Apply pagination and bounded filters to collection endpoints.
- Define versioning and deprecation policy before external integration.

## 3. Sequence Diagrams

### 3.1 Authentication Flow

The identity provider, token format, login pattern, session duration, and role-claim model are **TBD**. The diagram shows a proposed standards-based flow compatible with FastAPI security dependencies (JWT validation against the provider's JWKS).

```mermaid
sequenceDiagram
    autonumber
    actor User as Authorized User
    participant UI as React Frontend
    participant IdP as Identity Provider (TBD)
    participant API as FastAPI API
    participant Sec as FastAPI Auth Dependency
    participant AuthZ as Authorization Policy
    participant Audit as Audit Store

    User->>UI: Open Jeevora
    UI->>IdP: Start authentication
    IdP-->>UI: Return token/session artifact
    UI->>API: API request with token
    API->>Sec: Validate token, issuer, audience, expiry
    Sec->>IdP: Retrieve or use cached validation metadata (if applicable)
    IdP-->>Sec: Validation metadata/result
    Sec->>AuthZ: Evaluate role and resource scope
    alt Authorized
        AuthZ-->>API: Permit
        API-->>UI: Requested resource
    else Unauthorized or forbidden
        AuthZ-->>API: Deny
        API->>Audit: Record security-relevant denial without sensitive payload
        API-->>UI: 401 or 403 response
    end
```

### 3.2 Invocation Flow

This flow covers AI-assisted summary or draft generation. AI is isolated behind an interface; Microsoft Foundry is optional.

```mermaid
sequenceDiagram
    autonumber
    actor User as Authorized Staff User
    participant UI as React Frontend
    participant API as FastAPI API
    participant AuthZ as Authorization Layer
    participant Cases as Case Service
    participant PG as PostgreSQL
    participant AI as AI Orchestration Service
    participant Model as Approved Model Provider (Optional)
    participant Audit as Audit Store

    User->>UI: Request case summary or draft
    UI->>API: POST AI-assistance request
    API->>AuthZ: Verify role and case scope
    AuthZ-->>API: Permit or deny
    API->>Cases: Load authorized case context
    Cases->>PG: Read case timeline and permitted facts
    PG-->>Cases: Case facts and source references
    Cases-->>API: Minimized authorized context
    API->>AI: Invoke structured capability
    AI->>AI: Treat notes as untrusted input and build bounded request
    alt AI provider available and approved
        AI->>Model: Submit minimized prompt/context
        Model-->>AI: Structured response
        AI->>AI: Validate schema and grounding references
    else AI unavailable
        AI->>AI: Use safe template/non-AI fallback (proposed)
    end
    AI-->>API: Draft/summary, sources, missing information, status
    API->>Audit: Record invocation metadata without sensitive prompt leakage
    API-->>UI: Return reviewable output; no consequential action executed
```

### 3.4 HITL (Human-in-the-Loop) Approval Flow

```mermaid
sequenceDiagram
    autonumber
    actor Reviewer as Authorized Reviewer
    participant UI as Human Review Workspace
    participant API as FastAPI API
    participant AuthZ as Authorization Layer
    participant Draft as Draft Service
    participant Workflow as Deterministic Workflow Service
    participant Adapter as Action Adapter
    participant Audit as Audit Store

    UI->>API: Load draft with supporting facts
    API->>AuthZ: Verify read permission
    AuthZ-->>API: Permit
    API-->>UI: Draft, AI indicator, facts, missing information
    Reviewer->>UI: Edit, approve, or reject
    UI->>API: Submit reviewer decision
    API->>AuthZ: Verify consequential-action permission
    alt Rejected
        API->>Draft: Mark rejected
        API->>Audit: Record reviewer, time, and decision
        API-->>UI: Rejection recorded; no action executed
    else Edited but not approved
        API->>Draft: Save reviewed version
        API->>Audit: Record modification
        API-->>UI: Await explicit approval
    else Approved
        API->>Workflow: Revalidate case state and permitted action
        Workflow->>Workflow: Check deterministic preconditions and idempotency
        alt Preconditions satisfied
            Workflow->>Adapter: Execute only the approved bounded action
            Adapter-->>Workflow: Accepted, delivered, failed, or pending
            Workflow->>Audit: Record approval and execution outcome
            Workflow-->>API: Updated case/action status
            API-->>UI: Display outcome and next action
        else Preconditions changed or failed
            Workflow->>Audit: Record blocked execution and reason
            Workflow-->>API: Conflict or validation failure
            API-->>UI: Require refresh or further review
        end
    end
```

### 3.6 MCP Tool Execution Flow

MCP is **optional** and should be introduced only for a concrete, approved tool-integration use case. Tool inventory, host, authentication, and allowed operations are TBD.

```mermaid
sequenceDiagram
    autonumber
    actor Reviewer as Authorized Reviewer
    participant API as FastAPI API
    participant AI as AI Orchestrator
    participant Gate as MCP Policy Gate
    participant MCP as MCP Client/Host (Optional)
    participant Tool as Approved Tool
    participant Audit as Audit Store

    API->>AI: Request bounded assistance
    AI->>Gate: Propose tool name and structured arguments
    Gate->>Gate: Verify allowlist, user scope, case scope, schema, and action class
    alt Read-only allowed call
        Gate->>MCP: Invoke approved tool
        MCP->>Tool: Execute bounded request
        Tool-->>MCP: Bounded result
        MCP-->>Gate: Tool result
        Gate->>Gate: Validate and minimize result
        Gate->>Audit: Record tool, actor, purpose, and outcome
        Gate-->>AI: Sanitized result
        AI-->>API: Grounded assistance
    else Consequential or write action requested
        Gate-->>API: Human approval required
        Reviewer->>API: Explicitly approve or reject exact action
        API->>Gate: Submit authorized action with approval reference
        Gate->>Gate: Revalidate preconditions and idempotency
        Gate->>MCP: Invoke approved bounded action
        MCP->>Tool: Execute
        Tool-->>MCP: Outcome
        MCP-->>Gate: Outcome
        Gate->>Audit: Record approval and execution outcome
        Gate-->>API: Final status
    else Disallowed or invalid
        Gate->>Audit: Record denial without sensitive arguments
        Gate-->>AI: Tool call denied
        AI-->>API: Safe failure or non-tool fallback
    end
```

### 3.7 High-level Design

```mermaid
flowchart TB
    subgraph Experience[Experience Layer]
        Dashboard[Operations Dashboard]
        Journey[Case Journey and Timeline]
        Review[Human Review Workspace]
        Analytics[Analytics and Closure Report]
    end

    subgraph APIApp[Python and FastAPI Application]
        REST[REST API and Validation]
        Security[OIDC Token Verification and Authorization]
        CaseSvc[Case and Event Service]
        Workflow[Deterministic Workflow and Policy Engine]
        Queue[Work Queue and Gap Detection]
        Closure[Closure Validation]
        AI[AI Orchestration Interface]
        Integration[Integration Adapters]
    end

    subgraph Data[Data Layer]
        PG[(PostgreSQL)]
        Audit[(Audit History)]
        Fixtures[Synthetic Data Fixtures]
    end

    subgraph Optional[Optional or Future Services]
        Foundry[Microsoft Foundry or Approved Model]
        MCP[MCP Tools]
        FHIR[FHIR or EHR Adapter]
        Referral[Referral and Scheduling Systems]
        Messaging[Approved Communication Service]
    end

    subgraph Platform[Platform Controls]
        KV[Azure Key Vault]
        Obs[Azure Monitor or Application Insights\nOptional]
        Worker[Scheduler or Queue\nTBD]
    end

    Dashboard --> REST
    Journey --> REST
    Review --> REST
    Analytics --> REST
    REST --> Security
    REST --> CaseSvc
    CaseSvc --> Workflow
    Workflow --> Queue
    Workflow --> Closure
    CaseSvc --> AI
    Workflow --> Integration
    CaseSvc --> PG
    Workflow --> PG
    Queue --> PG
    Closure --> PG
    CaseSvc --> Audit
    Workflow --> Audit
    Fixtures --> CaseSvc
    AI -.-> Foundry
    AI -.-> MCP
    Integration -.-> FHIR
    Integration -.-> Referral
    Integration -.-> Messaging
    REST -.-> KV
    Worker --> Queue
    REST --> Obs
    Worker --> Obs
```

### 3.8 System Sequence Diagrams

#### End-to-end case lifecycle

```mermaid
sequenceDiagram
    autonumber
    participant Source as Synthetic Result Source
    participant Intake as Case Intake API
    participant WF as Workflow Service
    participant DB as PostgreSQL
    participant Queue as Gap Detector/Work Queue
    participant AI as AI Assistance
    actor Human as Authorized Human
    participant Referral as Referral Adapter
    participant Close as Closure Validator

    Source->>Intake: Submit validated synthetic result
    Intake->>WF: Create case and start configured pathway
    WF->>DB: Persist case and RESULT_RECEIVED event
    WF->>DB: Create next action, owner, and due date
    Queue->>DB: Evaluate missing and overdue steps
    Queue-->>Human: Surface exception with rule and reason
    Human->>AI: Request summary or follow-up draft
    AI-->>Human: Grounded output with supporting facts
    Human->>WF: Approve permitted action
    WF->>Referral: Submit simulated or approved referral
    Referral-->>WF: Accepted, rejected, stalled, or outcome status
    WF->>DB: Persist status, next action, and audit event
    Human->>Close: Request closure
    Close->>DB: Check required evidence and authorization
    alt Evidence incomplete
        Close-->>Human: Block closure and list missing requirements
        WF->>DB: Keep OPEN_ACTION_REQUIRED
    else Evidence complete and human authorized
        Close->>WF: Permit closure
        WF->>DB: Persist CLOSED event and evidence references
        WF-->>Human: Confirm documented closure
    end
```

#### Due-date and exception processing

```mermaid
sequenceDiagram
    autonumber
    participant Trigger as Scheduler or Queue Trigger
    participant Gap as Gap Detection Component
    participant DB as PostgreSQL
    participant WF as Workflow Service
    participant Audit as Audit Store
    actor Owner as Assigned Owner or Queue

    Trigger->>Gap: Evaluate due workflow items
    Gap->>DB: Read open cases, tasks, deadlines, and statuses
    DB-->>Gap: Candidate items
    Gap->>Gap: Apply deterministic rules
    alt Missing, overdue, rejected, stalled, or unassigned
        Gap->>WF: Create or update exception task idempotently
        WF->>DB: Persist queue item and next action
        WF->>Audit: Record triggered rule and correlation ID
        WF-->>Owner: Surface actionable exception
    else No exception
        Gap->>Audit: Record aggregate run status only, if required
    end
```

### 3.9 Data Model Diagrams

#### Case state model

This is illustrative. Actual states and transition guards must be approved for the selected screening pathway.

```mermaid
stateDiagram-v2
    [*] --> RESULT_RECEIVED
    RESULT_RECEIVED --> NOTIFICATION_PENDING
    NOTIFICATION_PENDING --> NOTIFICATION_SENT: Approved and sent
    NOTIFICATION_PENDING --> NOTIFICATION_FAILED: Delivery failure
    NOTIFICATION_FAILED --> NOTIFICATION_PENDING: Retry or human action
    NOTIFICATION_SENT --> ACKNOWLEDGEMENT_PENDING
    ACKNOWLEDGEMENT_PENDING --> ACKNOWLEDGED: Acknowledgement recorded
    ACKNOWLEDGEMENT_PENDING --> OPEN_ACTION_REQUIRED: Due time exceeded
    ACKNOWLEDGED --> CLINICAL_REVIEW_PENDING
    CLINICAL_REVIEW_PENDING --> ACTION_DEFINED: Qualified human records decision
    ACTION_DEFINED --> CONFIRMATION_PENDING
    ACTION_DEFINED --> REFERRAL_SENT
    REFERRAL_SENT --> REFERRAL_ACCEPTED
    REFERRAL_SENT --> REFERRAL_REJECTED
    REFERRAL_SENT --> REFERRAL_STALLED
    REFERRAL_REJECTED --> OPEN_ACTION_REQUIRED
    REFERRAL_STALLED --> OPEN_ACTION_REQUIRED
    REFERRAL_ACCEPTED --> APPOINTMENT_PENDING
    APPOINTMENT_PENDING --> APPOINTMENT_COMPLETED
    APPOINTMENT_PENDING --> FOLLOW_UP_REQUIRED: Missed or unconfirmed
    CONFIRMATION_PENDING --> FOLLOW_UP_REQUIRED
    APPOINTMENT_COMPLETED --> CLOSURE_REVIEW_PENDING
    FOLLOW_UP_REQUIRED --> CLOSURE_REVIEW_PENDING
    OPEN_ACTION_REQUIRED --> NOTIFICATION_PENDING: Corrective path varies
    OPEN_ACTION_REQUIRED --> REFERRAL_SENT: Corrective path varies
    CLOSURE_REVIEW_PENDING --> OPEN_ACTION_REQUIRED: Evidence missing
    CLOSURE_REVIEW_PENDING --> CLOSED: Evidence complete and authorized
    CLOSED --> [*]
```

### 3.10 Data Flow & Dependency Diagrams

```mermaid
flowchart LR
    Synthetic[Synthetic Data Fixtures]
    Intake[Case Intake]
    State[Deterministic State Machine]
    Events[Case Event Timeline]
    Tasks[Tasks, Owners, and Due Dates]
    Gaps[Gap and Exception Detection]
    AICtx[Authorized AI Context Builder]
    Review[Human Review]
    Action[Approved Action Adapter]
    Evidence[Evidence References]
    Closure[Closure Validator]
    Metrics[Operational Metrics]
    Audit[Audit History]

    Synthetic --> Intake
    Intake --> State
    State --> Events
    State --> Tasks
    Events --> Gaps
    Tasks --> Gaps
    Events --> AICtx
    Tasks --> AICtx
    AICtx -. optional .-> Review
    Gaps --> Review
    Review --> Action
    Action --> Events
    Action --> Evidence
    Events --> Closure
    Tasks --> Closure
    Evidence --> Closure
    Closure --> State
    Events --> Metrics
    Tasks --> Metrics
    Closure --> Metrics
    State --> Audit
    Review --> Audit
    Action --> Audit
    Closure --> Audit
```

#### Dependency rules

- Workflow-state transitions must not depend on an LLM response.
- AI assistance depends on authorized, minimized case facts and source references.
- Consequential actions depend on explicit human authorization and deterministic preconditions.
- Closure depends on configured evidence and an authorized human decision.
- Metrics depend on recorded events and timestamps; synthetic results must be labeled as illustrative.
- Integrations depend on approved adapters, credentials, retries, and event-validation rules that are not yet defined.

### 3.11 API Impacts

| Impact area | Proposed requirement | Status / open decision |
|---|---|---|
| Authentication | Validate a trusted identity artifact (OIDC JWT) in a FastAPI dependency | Identity provider and flow TBD |
| Authorization | Apply role and resource-scope checks to reads, writes, approvals, and closure | Policy model and role matrix TBD |
| Validation | Validate payloads, enumerations, timestamps, and state-transition commands | Proposed |
| Idempotency | Protect case intake, event ingestion, approval execution, and external actions from duplicates | Header/key strategy TBD |
| Concurrency | Prevent stale approval or closure after case state changes | Versioning/locking strategy TBD |
| Auditability | Record actor, action, before/after state, reason, and correlation ID for significant writes | Proposed |
| Error handling | Return stable error codes without sensitive internal details | Error taxonomy TBD |
| Pagination | Bound case, timeline, task, and audit queries | Limits and cursor strategy TBD |
| AI endpoints | Return model-independent structured outputs, source references, missing information, and validation status | Contract TBD |
| Integration events | Validate external source identity, event schema, replay, and late-event behavior | Future; contract TBD |
| Versioning | Establish API versioning and deprecation before external adoption | TBD |
| OpenAPI | Publish validated contracts and examples once routes stabilize | Proposed |

## 4. Sensitive Data Map

The prototype boundary is **synthetic patient data only**. Even synthetic records should be handled carefully because logs, credentials, user identities, prompts, and operational metadata may still be sensitive.

### 4.1 Data at Rest

| Store | Data | Sensitivity | Required/proposed controls | Status |
|---|---|---|---|---|
| PostgreSQL | Synthetic case identifiers, result category, workflow state, owners, due dates, events, tasks, referrals, communications, and evidence references | Internal/synthetic; user identity data may be sensitive | Least-privilege DB access, encryption at rest through hosting platform, backups, access logging, retention policy | Hosting and configuration TBD |
| Audit records | Actor ID, action, time, before/after state, reason, correlation ID | Security and accountability sensitive | Restricted read access, tamper-evident or append-oriented design, retention policy, minimized payloads | Design TBD |
| Azure Key Vault | DB credentials, AI credentials, integration secrets, signing material | Highly sensitive | Managed identity where available, no source-control storage, rotation, access logging, least privilege | Proposed; provisioning TBD |
| Synthetic fixtures | Fictional cases and edge-case datasets | Synthetic but should remain clearly labeled | Repository review, no copied real data, automated checks where practical | Proposed |
| Optional reference storage | Approved non-sensitive reference documents | Depends on content | Allowlist, access control, classification, retention, retrieval filtering | Optional; TBD |
| Build and scan artifacts | Packages, reports, SBOMs, scan outputs | Internal; may expose dependency and vulnerability details | Restricted artifact access, retention, integrity checks | CI/CD design TBD |

> Real patient names, contact details, clinical records, or production PHI are not part of the prototype scope. Introducing them requires separate privacy, security, consent, legal, tenancy, retention, and operational approval.

### 4.2 Data in Transit

| Flow | Data | Primary risks | Required/proposed controls | Status |
|---|---|---|---|---|
| Browser ↔ API | Tokens, case views, task updates, drafts, approvals | Token theft, unauthorized access, tampering, data exposure | TLS, secure token handling, CORS policy, authorization on every API, no secrets in frontend | Exact configuration TBD |
| Source ↔ Intake API | Synthetic result event and metadata | Spoofing, replay, malformed input, duplicates | TLS, source authentication TBD, schema validation, idempotency, replay controls | Proposed |
| API ↔ PostgreSQL | Case and audit data | Credential exposure, interception, over-privileged access | Encrypted connection, Key Vault secret retrieval, least-privilege account, network restriction | Deployment TBD |
| API ↔ AI provider | Minimized authorized case facts and prompts | Prompt injection, data leakage, unsupported output | TLS, approved endpoint, input minimization, untrusted-input handling, schema validation, grounding checks | Provider optional; controls proposed |
| API ↔ external provider/referral service | Referral and status events | Spoofing, replay, misrouting, duplicate actions | Mutual or signed authentication TBD, idempotency, allowlisting, audit, retry policy | Future/TBD |
| API ↔ communication service | Approved message and delivery state | Unauthorized sending, wrong recipient, duplicate delivery | HITL approval, template controls, recipient validation, idempotency, audit | Future or simulated |
| MCP adapter ↔ tool | Tool arguments and results | Excessive permission, tool injection, sensitive result leakage | Tool allowlist, argument schema, scoped credentials, human approval for writes, result filtering | Optional/TBD |
| Services ↔ telemetry | Logs, metrics, traces, correlation IDs | Accidental case or secret leakage | Sanitization, structured logging, prompt/body exclusion by default, restricted telemetry access | Proposed |

## 5. Security-Relevant Architecture Observations

### 5.1 Authentication & Authorization

- OIDC token verification in FastAPI dependencies is the documented backend direction, but the identity provider, token format, federation model, login flow, session lifetime, and logout behavior are TBD.
- Define a role/permission matrix for coordinators, clinicians, administrators, auditors, integration identities, and background workers.
- Distinguish authentication from authorization: a valid identity must not imply permission to view a case, approve a communication, change ownership, or close a case.
- Apply server-side authorization to every resource and consequential action; UI hiding is not a control.
- Revalidate authorization and case preconditions at approval execution time, not only when a draft is created.
- Record security-relevant denials without storing sensitive request bodies.

### 5.2 Multi-tenancy & Isolation

- The supplied content describes cross-provider continuity but does not define a tenant model.
- **Decided (D-018):** multiple organizations in one deployment, each isolated by `org_id`. The points below still apply to the remaining work (row-level security, provider-to-provider sharing rules, offboarding and export).
- Before production multi-tenancy, decide tenant identifiers, organization-to-case relationships, row-level filtering, provider-to-provider sharing rules, delegated access, audit separation, encryption boundaries, and offboarding/export behavior.
- Do not add a tenant column and assume isolation is solved; authorization queries, background jobs, caches, exports, telemetry, and AI context assembly must all preserve the chosen boundary.
- A single-program prototype using synthetic data is the lowest-complexity initial boundary.

### 5.3 Autonomy & Governance

- Deterministic code controls state, owner, due date, service level, escalation, evidence, authorization, and closure eligibility.
- AI output is advisory and must identify missing information instead of inventing it.
- Consequential communication, clinical decisions, ownership changes, and closure require authorized human action.
- Show supporting facts and mark AI-generated content visibly.
- Record approval, rejection, and modification with actor and timestamp.
- Provide a safe non-AI fallback when the AI provider is unavailable.
- Establish an evaluation set for unsupported statements, prompt injection, ambiguous notes, and missing data.

### 5.4 Credential Management

- Store secrets in Azure Key Vault; do not place API keys or secrets in frontend code, source control, images, or static configuration.
- Prefer workload identity or managed identity where the selected hosting platform supports it; exact identity design is TBD.
- Separate credentials by environment and service responsibility.
- Define rotation, revocation, expiry, break-glass access, and audit procedures before deployment.
- MCP tools and external adapters must receive only the narrow credentials needed for their approved functions.

### 5.5 Background Processing & Resilience

- Due-time checks may use a Python worker process (async loop, APScheduler) or a queue/event mechanism (for example Celery, Arq or a managed queue); the choice is TBD.
- Jobs must be idempotent because retries and duplicate triggers are expected.
- Define retry limits, exponential backoff, dead-letter handling, poison-event handling, timeout, and operator recovery.
- Handle late events and out-of-order updates explicitly; do not silently advance or overwrite a newer case state.
- Preserve correlation IDs across API, worker, integration, and audit flows.
- Define transactional boundaries between state updates, audit writes, and external actions. An outbox pattern is a proposed option requiring confirmation.
- AI failure must not block deterministic queueing, evidence checks, or manual case handling.

### 5.6 WAF & Input Safety

- A WAF or API gateway is **not specified** in the supplied content; selection and deployment are TBD.
- Validate request size, content type, schema, strings, enumerations, timestamps, and identifiers at the API boundary.
- Apply rate limits appropriate to user, integration, and AI endpoints; exact policies are TBD.
- Treat case notes, retrieved documents, external events, model output, and MCP results as untrusted input.
- Prevent prompt or tool instructions embedded in notes from overriding system policy.
- Allowlist MCP tools and action schemas; deny arbitrary tool names or unconstrained arguments.
- Encode output in the UI and avoid rendering untrusted HTML.
- Keep stack traces, SQL details, prompts, tokens, and secrets out of client errors and logs.

## 6. Deployment Architecture

The following is a **proposed logical deployment**, not evidence of provisioned infrastructure.

```mermaid
flowchart TB
    User[Authorized User Browser]
    Edge[Approved Edge, WAF, or Gateway\nTBD]

    subgraph AzureOrApproved[Azure or Other Approved Hosting Boundary - TBD]
        FE[React Static Hosting or Web App\nTBD]
        API[FastAPI API Hosting (container)\nAzure App Service or Container Apps is an option]
        Worker[Scheduler or Queue Worker\nTBD]
        DB[(Managed PostgreSQL or Approved PostgreSQL\nTBD)]
        KV[Azure Key Vault]
        AI[Microsoft Foundry or Approved Model Endpoint\nOptional]
        Obs[Azure Monitor / Application Insights\nOptional]
    end

    Ext[External Integrations\nSimulated initially; production future]

    User -->|TLS| Edge
    Edge --> FE
    FE -->|TLS API calls| API
    API --> DB
    Worker --> DB
    API -.-> KV
    Worker -.-> KV
    API -. optional .-> AI
    API -. future .-> Ext
    API --> Obs
    Worker --> Obs
```

### Deployment notes

- Azure App Service is a suggested hosting option, not a committed service.
- Network topology, private endpoints, firewall rules, DNS, certificates, regions, availability zones, backup, disaster recovery, and scaling are TBD.
- Start with synthetic fixtures and simulated external actions.
- Add cloud services incrementally only after provisioning and verification.
- Do not represent the logical diagram as a deployed environment.

## 7. Environment URL

| Environment | URL | Status |
|---|---|---|
| Local development | `TBD` | Not supplied |
| Shared development | `TBD` | Not supplied / not confirmed deployed |
| Test or QA | `TBD` | Not supplied / not confirmed deployed |
| Demo | `TBD` | Not supplied / not confirmed deployed |
| Production | `TBD` | Out of current prototype scope unless separately approved |

## 8. Snyk Scan References

No Snyk project, organization, scan URL, report, issue list, or baseline was supplied.

| Scan area | Reference | Status |
|---|---|---|
| Frontend dependencies | CI job `security (node)`: `npm audit`, CycloneDX SBOM artifact | Configured. Local run 2026-10-30: 0 vulnerabilities in production dependencies; dev-only `vite`/`esbuild` advisories need a major bump. Not yet run on a CI runner |
| Backend dependencies | CI job `security (python)`: `pip-audit` on the locked set, CycloneDX SBOM artifact | Configured. Local run: no vulnerabilities in 124 packages. Not yet run on a runner |
| Container image | CI jobs `trivy-image` (API, web), `trivy-fs` | Configured. Local run: API image clean; web image was 3 critical and 57 high on `nginx:1.27-alpine`, now rebuilt on `nginx-unprivileged` with `apk upgrade`, clean and non-root |
| Infrastructure as code | `trivy config` (non-blocking), `az bicep build` | Bicep files compile; Trivy configuration scan reported only the (now fixed) missing `USER` |
| Code analysis | `bandit` (fails on medium and high), Semgrep (Python, TypeScript), gitleaks (full history) | Configured. Local run: bandit 0 medium or high, gitleaks clean after two narrow allowlists. CI run 41054669361 on GitHub: all jobs green. Semgrep: 0 findings locally with three DDL false-positive rules excluded |
| DAST | CI job `dast`: OWASP ZAP API scan and web baseline, triage in `.zap/rules.tsv` | Run locally against SQLite (passive); findings fixed or triaged. Not yet run on a runner against the compose stack |
| SBOM | CycloneDX JSON for backend and frontend, uploaded as workflow artifacts | Generated locally (48 and 5 components); publication location is the CI artifact store |

> No Snyk project was supplied; Trivy, pip-audit, bandit, Semgrep and gitleaks are used instead. These are local results,
> not links to published reports: add the CI run URLs here after the first run on GitHub.

> Add links only after scans exist and access is confirmed. Do not state that scans passed or vulnerabilities were resolved without the actual reports.

## 9. Threat Modeling

Threat status below reflects design review only; it does not claim testing or mitigation completion.

| ID | Threat scenario | Affected area | Proposed controls | Residual/open item |
|---|---|---|---|---|
| TM-01 | Unauthorized user reads or changes a case | UI/API/database | Strong authentication, server-side resource authorization, least privilege, audit | Identity and policy model TBD |
| TM-02 | User approves communication or closure outside their role | HITL/closure | Consequential-action permissions, revalidation at execution, actor/time audit | Role matrix TBD |
| TM-03 | Duplicate or replayed event creates repeated tasks or actions | Intake/integrations | Idempotency keys, unique constraints, replay window, correlation ID | Exact key strategy TBD |
| TM-04 | Stale reviewer approves an action after case state changes | HITL/workflow | Version check, deterministic precondition revalidation, conflict response | Locking/versioning TBD |
| TM-05 | Prompt injection in notes or retrieved content influences AI/tool use | AI/MCP | Treat content as untrusted, bounded prompt, tool policy gate, allowlist, schema validation | Red-team cases TBD |
| TM-06 | Model invents clinical facts or urgency | AI output | Grounding references, structured output, missing-data field, factuality tests, mandatory review | Acceptance thresholds TBD |
| TM-07 | AI directly sends a message, changes owner, or closes a case | AI/workflow | No direct mutation permission, HITL, deterministic workflow and closure gates | Interface enforcement to be designed |
| TM-08 | Secret is exposed in frontend, repository, image, or log | Credentials/telemetry | Key Vault, workload identity where possible, secret scanning, log redaction, rotation | CI/CD and identity design TBD |
| TM-09 | Cross-provider or cross-tenant data leakage | Authorization/data | Explicit organization model, scoped queries, isolation tests, minimized AI context | Tenant model TBD |
| TM-10 | Audit history is altered or incomplete | Audit | Restricted access, append-oriented design, transactional capture, retention | Store and tamper-evidence TBD |
| TM-11 | Case is prematurely closed without evidence | Closure | Deterministic evidence checklist, authorized human confirmation, audit | Pathway-specific evidence rules TBD |
| TM-12 | Referral rejection, failure, or timeout is silently lost | Integration/worker | Explicit exception states, retries, dead-letter/recovery, visible queue, named owner | Integration technology TBD |
| TM-13 | Sensitive case data enters logs, traces, or model prompts | Observability/AI | Data minimization, field allowlist, prompt/body exclusion, access control | Logging policy TBD |
| TM-14 | Malformed or oversized input causes denial of service | Edge/API | Request limits, validation, rate limiting, timeouts, WAF/gateway where approved | Edge service and thresholds TBD |
| TM-15 | Background job processes the same case concurrently | Worker/workflow | Idempotency, locking/versioning, transactional state changes | Concurrency pattern TBD |
| TM-16 | Tool or external provider returns malicious content | MCP/integrations/UI | Validate result schema, sanitize display, minimize result, no implicit instructions | Tool contracts TBD |
| TM-17 | AI or external service becomes unavailable | AI/integration | Safe template fallback, retry with bounds, manual workflow, visible degraded state | Service-level targets TBD |
| TM-18 | Synthetic dataset accidentally contains copied real patient data | Test data | Controlled generator, review, provenance, automated pattern checks where practical | Dataset governance TBD |

### Required security validation before broader use

- Authorization tests for every role and resource scope.
- State-transition and closure-bypass tests.
- Duplicate, replay, late-event, and concurrency tests.
- Prompt-injection and unsupported-statement tests.
- Secret-scanning and dependency/container/IaC scans once those assets exist.
- Log and telemetry inspection for sensitive fields.
- Backup/restore, recovery, and credential-revocation tests after infrastructure is selected.

## 10. Decision Log

The status records design intent, not implementation completion.

| ID | Decision | Rationale | Status |
|---|---|---|---|
| D-001 | Use **Jeevora** as the project name. | Aligns the architecture with the supplied vision and positioning. | Documented direction |
| D-002 | Position Jeevora as a workflow-first, cross-provider care-loop orchestration and accountability platform. | The value is continuity and accountability across systems, not replacement of EHR or referral systems. | Documented direction |
| D-003 | Restrict prototype data to synthetic patient records. | Avoids unsupported handling of real patient data and keeps the prototype boundary explicit. | Documented direction |
| D-004 | Keep state, ownership, deadlines, escalation, evidence, and closure deterministic. | These are safety- and accountability-relevant controls. | Documented direction |
| D-005 | Use AI only for grounded summaries, missing-information identification, and drafts. | Reduces coordination effort without assigning clinical authority to AI. | Documented direction |
| D-006 | Require HITL approval for consequential communication and actions. | Preserves qualified human authority and auditability. | Documented direction |
| D-007 | Gate closure on required evidence and authorized confirmation. | Prevents silent drop-off and premature completion. | Documented direction |
| D-008 | Use React + TypeScript for the frontend and Python 3.12 + FastAPI for the backend. | Python fits the AI/agent and model SDK ecosystem; supersedes the earlier Java + Spring Boot direction. | Documented direction (Python); implemented in `backend/` |
| D-009 | Use PostgreSQL for case, task, event, referral, communication, and audit data. | Supports the proposed relational workflow model. | Documented direction; detailed design TBD |
| D-010 | Isolate AI behind an application interface. | Allows provider substitution, validation, and safe fallback. | Proposed |
| D-011 | Treat Microsoft Foundry as optional. | Service/region availability and provisioning are not confirmed. | Optional/TBD |
| D-012 | Adopt MCP only for a justified approved tool use case. | Avoids adding tool autonomy and security surface without measurable value. | Optional/TBD |
| D-013 | Use Azure Key Vault for secrets. | Prevents secret placement in frontend code or source control. | Documented direction; provisioning TBD |
| D-014 | Use a scheduler or queue for due-time checks. | Supports background evaluation of missing and overdue actions. | Choice TBD |
| D-015 | Start with one screening pathway and meaningful exception handling. | A complete end-to-end path is stronger than many incomplete features. | Documented direction |
| D-016 | Start rollout in read-only shadow mode before controlled active coordination. | Allows rule and operational-value validation before actions are enabled. | Documented direction for future rollout |
| D-017 | Select identity provider, tenant model, hosting topology, and production integrations. | These details were not provided and materially affect security. | TBD |
| D-018 | Tenant model: multiple organisations in one deployment, scoped by an `org_id` on every tenant table; workflow definitions shared and versioned; PostgreSQL row-level security as the database layer. | Resolves the tenancy part of D-017 (see section 5.2). Application-layer scoping and PostgreSQL row-level security are both implemented (docs/adr/0001). | Implemented (docs/IMPLEMENTATION_PLAN.md S0.3, S0.4, P1.1) |
| D-019 | Identity provider: Auth0. Hosting: Azure with Key Vault. Queue: PostgreSQL-backed outbox. Model provider: Azure AI Foundry behind the AI interface with the template fallback kept. | Resolves the remaining D-017 items for the production-grade plan. | Decided; implementation per docs/IMPLEMENTATION_PLAN.md |
| D-020 | Public API is versioned as `/api/v1`; every collection is paginated with a size cap; the unversioned `/api` alias is deprecated. | Meets the section 2.4 requirements for pagination and a versioning policy before external integration. | Implemented |
| D-021 | Audit is a per-organisation HMAC hash chain sealed at commit, with database triggers and revoked privileges; the key lives in Key Vault. | Resolves TM-10 without a separate audit store; sealing at commit avoids a self-deadlock between a request's transactions (docs/adr/0002). | Implemented (P1.4) |
| D-022 | Four database roles (migrator, app, worker, audit reader); the application never owns tables; production refuses a role that bypasses row-level security. | Limits what a compromised API can do and makes row-level security effective (docs/adr/0003). | Implemented (P1.11); roles are created by infrastructure |
| D-023 | Secrets come from Key Vault through the managed identity using the standard library; plain environment secrets are refused in production. | Implements D-013 without a new dependency (docs/adr/0004). | Implemented (P1.6); not yet tried against a real vault |
| D-024 | Rate limits in three layers: WAF, nginx, and per-identity budgets in the API (in-process). | D2 rules out a shared counter store; the API alone knows the identity (docs/adr/0005). | Implemented (P1.5); WAF policy not yet deployed |
| D-025 | Log redaction is allowlist first, patterns second, with canary tests. | Free text cannot be recognised by pattern (docs/adr/0006). | Implemented (P1.7) |
| D-026 | The token carries the organisation; leavers are deactivated in Jeevora as well as blocked in Auth0. | Resolves the open claim-to-organisation question; a still-valid token must stop working at once (`infra/auth0/README.md`). | Implemented in code (P1.10); tenant not yet configured |
| D-027 | Feature flags are per-organisation overrides in the database (no row means the default); shadow mode is one of them. In shadow mode intake and detection run, but approving a send is refused (409 `SHADOW_MODE`), automatic owner assignment and escalation are not done, and each is recorded once as a "would have done" row for the pilot report. A deployment-level `JEEVORA_AI_ENABLED=false` cannot be overridden by a flag. | Implements D-016 and lets operators switch a failing integration or the model off without a deploy. | Implemented (P2.6, P2.7); not yet tried in a pilot |
| D-028 | A rollback runs the previous image on the new schema and never downgrades the database, so migrations only expand until a later release declares a contract step; stored enum values must be readable by the previous release; `/ready` accepts a newer schema. | Makes "re-deploy the previous image" a tested procedure instead of a hope; found and fixed a real incompatibility (`QUEUED`). | Implemented (P2.10); CI job not yet run on GitHub |
| D-029 | Telemetry is OpenTelemetry over OTLP to a collector; alerts are Prometheus-format rules (portable to Azure Monitor managed Prometheus) kept in the repository, unit-tested with promtool and drilled live; spans and metrics never carry patient data. | Meets the observability requirements without tying the code to one vendor; alert rules become reviewable, testable code. | Implemented (P2.4, P2.5); no collector deployed to Azure yet |

## 11. Implementation Details

Everything in this section is **proposed implementation guidance** unless marked otherwise.

### Frontend

- Build four primary views:
  1. Operations dashboard.
  2. Case detail and journey timeline.
  3. Human-review workspace.
  4. Analytics and closure report.
- An optional fifth view may preview patient communication without sending it.
- Display current state, owner, next action, due date, flag reason, missing steps, evidence references, and audit history.
- Mark AI-generated content clearly and show supporting case facts and missing information.
- Do not place credentials or privileged authorization logic in the browser.
- Fluent UI is optional; the component library decision is TBD.

### Backend

Suggested Python package boundaries (the implemented layout under `backend/src/jeevora/`; see ARCHITECTURE.md section 4):

```text
jeevora
├── api                 # FastAPI routers, dependencies, error mapping, middleware
├── security            # OIDC token verification and user directory
├── domain              # Enums, actor, errors (standard library only)
├── workflows           # State machine, policy, due date, gap detection, scheduler
├── application         # Use cases: cases, actions, referrals, drafts, closure, evidence, audit, analytics
├── agents              # Provider-independent AI gateway protocol, contracts, template fallback
├── integrations        # External adapters and event ingestion
├── infrastructure      # SQLAlchemy models, sessions, Alembic migrations, clock
├── observability       # Correlation, structured logs (metrics and traces to be added)
└── mcp                 # Optional MCP policy gate and adapter (not built)
```

Package names reflect the current implementation; `mcp` is optional.

### Deterministic workflow controls

- Define states, allowed transitions, guards, required roles, side effects, and exception paths as explicit configuration or code.
- Persist every accepted transition as a case event and update the case projection transactionally where practical.
- Require an expected version or equivalent concurrency check on state-changing commands.
- Calculate due dates from approved workflow configuration, not model output.
- Return rejected, stalled, failed, overdue, and unassigned cases to explicit queues.
- Re-run closure validation immediately before the final close command.

### AI orchestration

- Expose provider-independent operations such as `summarizeCase` and `draftCommunication`; exact interfaces are TBD.
- Build AI context from an allowlist of authorized fields and source-event references.
- Request structured output containing confirmed facts, missing information, source references, and draft text where applicable.
- Validate output against a schema and compare asserted facts with source data where practical.
- Reject or flag unsupported claims rather than silently presenting them.
- Store model metadata and validation outcome only to the extent approved by the logging and retention policy.
- Use a template or manual fallback when AI is unavailable.

### Persistence and consistency

- Use database constraints for identifiers and relationships.
- Decide whether workflow configuration is code, versioned database configuration, or a separate configuration service.
- Version workflow definitions so existing cases have defined behavior after rule changes.
- Use an outbox/event-publication pattern if reliable external actions are required; this is proposed, not decided.
- Keep external integration outcomes separate from the request to act: for example, referral sent, received, accepted, rejected, appointment booked, attended, and outcome received.

### Synthetic test data

- Create a labeled dataset with successful and exception pathways.
- Include failed communication, missing acknowledgement, no owner, rejected/stalled referral, missed appointment, unknown outcome, missing closure evidence, duplicate result, unauthorized closure, rule change, unsupported AI statement, and late event.
- Keep every metric and screenshot labeled as synthetic or illustrative.

## 12. Observability

Azure Monitor / Application Insights is an optional documented approach. The final backend, dashboard, alerting, retention, and access model are TBD.

### Proposed telemetry

| Signal | Examples | Safety constraint |
|---|---|---|
| Logs | Request outcome, transition result, triggered rule, integration status, worker run status | Do not log secrets, tokens, full prompts, full case notes, or unnecessary synthetic/person fields |
| Metrics | Open cases, overdue cases, unassigned cases, referral acceptance/completion, appointment completion, closure completeness, transition latency, worker failures, AI validation failures | Label synthetic results; avoid unsupported clinical claims |
| Traces | Browser-to-API request, workflow transition, DB calls, AI invocation, external adapter call, background job | Use correlation IDs; apply attribute allowlists and sampling policy |
| Audit events | Approval, rejection, modification, ownership change, closure check, closure decision | Audit is not a substitute for operational logs; restrict access |

### Proposed operational metrics

- Open actionable cases.
- Overdue cases by workflow stage.
- Unassigned cases and ownership coverage.
- Referral acceptance and completion.
- Appointment completion.
- Closure completeness.
- Time to notification, acknowledgement, clinical review, referral acceptance, appointment, and documented closure.
- Delay reasons and drop-off points.
- AI output schema-validation and factuality-test results.
- Background-job success, retries, dead-letter count, and processing latency after a queue is selected.

### Correlation and alerting

- Generate or propagate a correlation ID across API, workflow, worker, AI, adapter, and audit flows.
- Alert on sustained worker failure, growing overdue queue, failed external delivery, repeated authorization denials, closure-validation errors, and AI-provider degradation; thresholds are TBD.
- Define service-level indicators and objectives only after an environment and expected workload are confirmed.

## 13. Delivery

### Rollout Plan and Considerations

#### Phase 1 — Define the care loop

- Select one fictional screening pathway.
- Approve the state model, ownership matrix, service levels, escalation ladder, closure-evidence checklist, and synthetic dataset.
- Identify which roles may perform each consequential action.

#### Phase 2 — Build the deterministic core

- Implement synthetic case intake, timeline, task ownership, due dates, deterministic transitions, gap detection, closure evidence, and audit history.
- Demonstrate overdue and unassigned work before adding AI.

#### Phase 3 — Deliver coordinator and clinician experience

- Build the React + TypeScript dashboard, case journey, human-review workspace, and closure report.
- Validate usability with synthetic scenarios.

#### Phase 4 — Add safe AI assistance

- Add structured summaries and communication/referral drafts through an isolated interface.
- Validate grounding, schema conformance, unsupported statements, and safe fallback.
- Keep all consequential actions under human approval.

#### Phase 5 — Close the referral and care loop

- Simulate or integrate referral handoffs.
- Track acceptance, rejection, appointment, attendance, outcome, and further action separately.
- Demonstrate blocked closure followed by authorized evidence-based closure.

#### Phase 6 — Measure operational performance

- Report measured synthetic results for workflow progression, delays, exceptions, ownership, and closure completeness.
- Do not claim clinical-outcome improvement from synthetic testing.

#### Phase 7 — Integrate and scale

- Add approved FHIR/EHR, provider-directory, referral, scheduling, and communication adapters.
- Start in read-only shadow mode, validate rules, then enable controlled active coordination.
- Strengthen tenancy, consent, governance, reliability, and disaster-recovery controls before wider adoption.

### CI/CD Considerations

No repository, pipeline, registry, branch model, environment, or release configuration was supplied. The following controls are proposed:

- Separate frontend and backend build/test jobs with reproducible dependency locking.
- Run unit, integration, API-contract, authorization, workflow-transition, concurrency, and migration tests.
- Run linting, type checking, dependency scanning, static analysis, secret scanning, and—if containers or IaC exist—container and IaC scanning.
- Generate an SBOM; format and storage are TBD.
- Prevent promotion when critical policy-defined findings remain unresolved; policy thresholds are TBD.
- Use environment-specific identities and Key Vault references rather than pipeline-embedded secrets.
- Apply database migrations as versioned artifacts with forward and rollback/compensating plans.
- Require approval for deployment to shared or higher environments.
- Preserve build provenance, artifact integrity, deployment history, and scan references.
- Use feature flags for optional AI, MCP, and external actions where appropriate.

### Rollback Plan and Considerations

Because no deployment exists, this is a proposed rollback framework:

1. Disable consequential external actions and return to read-only/manual coordination.
2. Disable AI or MCP features independently through configuration or feature flags.
3. Roll back the application to the last verified artifact.
4. Prefer backward-compatible database changes; use compensating migrations when destructive rollback is unsafe.
5. Pause workers before rollback when duplicate processing or incompatible message formats are possible.
6. Preserve audit records and case history during rollback.
7. Reconcile partially completed external actions before re-enabling workers.
8. Validate authentication, authorization, case reads, transition rules, closure checks, and telemetry after rollback.
9. Document rollback owner, trigger thresholds, recovery-time objective, and communication plan before deployment; all are TBD.

## 14. Considerations

### Compromises

| Compromise | Benefit | Limitation / risk |
|---|---|---|
| Start with one screening pathway | Makes deterministic rules and closure criteria testable | Does not demonstrate all clinical pathways |
| Use synthetic data | Reduces privacy and compliance exposure | Does not validate real-world data quality or integration behavior |
| Simulate external systems first | Keeps focus on the care-loop workflow | Does not prove production interoperability |
| Use a small number of bounded AI capabilities | Easier to test, govern, and replace | Less autonomous than a multi-agent demonstration |
| Keep AI out of workflow decisions | Improves safety and predictability | Requires more explicit rules and human work |
| Use one application with clear modules initially | Faster initial delivery and simpler transactions | May require later decomposition for scale or organizational boundaries |
| Optional Foundry and MCP | Avoids blocking the deterministic core | Final provider/tool integration remains unproven |
| Suggested App Service deployment | Simpler initial hosting option | Final scalability, network, and compliance architecture remains TBD |

### Open Questions

1. Which screening pathway is the initial reference workflow?
2. Which roles may view, assign, approve, escalate, and close each case?
3. What exact evidence is mandatory for closure in the selected pathway?
4. What identity provider, token model, and session pattern will be used?
5. Is the first deployment single-organization, cross-organization, or multi-tenant?
6. How is cross-provider access granted, limited, revoked, and audited?
7. What scheduler or queue technology will perform due-time checks and retries?
8. What consistency model will protect concurrent transitions and stale approvals?
9. Which AI provider/model, region, data-handling terms, and retention settings are approved?
10. What output schema and factuality threshold must AI assistance meet?
11. Is MCP needed for a concrete tool, and which operations are read-only versus consequential?
12. Which external integrations are simulated, and which are planned for production?
13. What are the API versioning, idempotency, rate-limit, and error-contract standards?
14. Where will audit records reside, and what retention/tamper-evidence controls are required?
15. Which hosting region, network controls, backup, disaster recovery, and availability targets apply?
16. What telemetry fields, retention periods, dashboards, alerts, and access policies are approved?
17. What Snyk projects and scan types will be created, and what release thresholds apply?
18. What environment URLs and deployment stages will be used?
19. What consent, privacy, legal, and clinical-safety review is required before using non-synthetic data?
20. What measurable success criteria distinguish a successful prototype from readiness for a controlled pilot?
