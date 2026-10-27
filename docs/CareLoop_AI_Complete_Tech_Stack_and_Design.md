# CareLoop AI --- Complete End-to-End Technology Stack & Design Blueprint

**Challenge:** Population Health --- Closing the Screening-to-Care Loop\
**Application:** React frontend · Python backend · PostgreSQL ·
Microsoft Foundry agents · Langfuse observability\
**Purpose:** Hackathon MVP blueprint with an upgrade path.\
**Important:** This is a proposed architecture. Build and verify each
component before claiming it is implemented.

------------------------------------------------------------------------

## 1. Executive recommendation

Build CareLoop AI as a **workflow-first care-coordination application
with AI assistance**.

The system tracks an actionable screening result through notification,
acknowledgement, clinical review, referral, follow-up, and documented
closure. Deterministic application code controls state transitions,
permissions, due dates, and closure requirements. AI helps summarize
case history and prepare drafts for authorized staff review.

### Core architecture decisions

-   Use a modular Python monolith rather than many microservices for the
    MVP.
-   Use PostgreSQL as the source of truth.
-   Use Microsoft Foundry for model/agent capabilities.
-   Instrument backend agent execution with Langfuse.
-   Keep clinical decisions and consequential communications under
    authorized human control.
-   Use synthetic patient records for hackathon development and demos.
-   Add new technologies only when a specific requirement justifies
    them.

------------------------------------------------------------------------

## 2. Complete technology inventory

Priority labels: - **MVP:** Needed to build the first credible
end-to-end prototype. - **Recommended:** Strong engineering addition;
include when practical. - **Later:** Add only if the use case requires
it.

### 2.1 Frontend

  -----------------------------------------------------------------------
  Technology              Purpose                 Priority
  ----------------------- ----------------------- -----------------------
  React                   UI framework            MVP

  TypeScript              Type-safe UI code       MVP

  Vite                    Development server and  MVP
                          build tooling           

  Tailwind CSS **or**     Styling/design system;  MVP
  Microsoft Fluent UI     choose one primary      
                          approach                

  React Router            Page navigation         MVP

  TanStack Query          API state, caching,     Recommended
                          retries, loading/error  
                          states                  

  React Hook Form         Form state and          Recommended
                          submission              

  Zod                     Client-side schema      Recommended
                          validation              

  Recharts or another     Dashboard metrics       Recommended
  maintained chart                                
  library                                         

  Vitest                  Frontend unit tests     Recommended

  React Testing Library   UI behavior tests       Recommended

  Playwright              End-to-end browser      Recommended
                          tests                   

  ESLint + Prettier       Linting and consistent  Recommended
                          formatting              

  Storybook               Isolated component      Later
                          development and visual  
                          review                  
  -----------------------------------------------------------------------

**Frontend pages to design** 1. Operations dashboard. 2. Case list and
filters. 3. Case detail with timeline. 4. Human review workspace for
AI-generated drafts. 5. Referral and hand-off status. 6. Closure
checklist and evidence. 7. Analytics and audit history. 8.
Sign-in/access-denied states.

**Design tools** - Figma: wireframes and clickable UI prototype. -
diagrams.net (draw.io): architecture and process diagrams. - Mermaid:
diagrams embedded in Markdown and repository documentation. - React +
selected UI library: implement the actual product UI.

### 2.2 Python backend

  -----------------------------------------------------------------------
  Technology              Purpose                 Priority
  ----------------------- ----------------------- -----------------------
  Python                  Backend language        MVP

  FastAPI                 REST API framework      MVP

  Uvicorn                 ASGI server             MVP

  Pydantic +              Input/output schemas    MVP
  pydantic-settings       and configuration       

  SQLAlchemy              ORM and database access MVP

  Alembic                 Database migrations     MVP

  asyncpg                 Async PostgreSQL        Choose if needed
                          driver, if using async  
                          SQLAlchemy              

  HTTPX                   Async HTTP client and   Recommended
                          API tests               

  Pytest                  Unit and integration    MVP
                          testing                 

  Ruff                    Linting and formatting  Recommended

  Mypy or Pyright         Static type checking    Recommended

  Tenacity                Bounded retries for     Recommended
                          appropriate transient   
                          failures                

  structlog or standard   Consistent logs         Recommended
  structured logging                              

  `python-multipart`      File upload support,    Later
                          only if needed          
  -----------------------------------------------------------------------

Use one consistent database access pattern. Do not mix synchronous and
asynchronous database sessions without a clear reason.

### 2.3 Database and data management

  -----------------------------------------------------------------------
  Technology              Purpose                 Priority
  ----------------------- ----------------------- -----------------------
  PostgreSQL              Cases, tasks,           MVP
                          referrals, events,      
                          audit records           

  SQLAlchemy              Database models and     MVP
                          queries                 

  Alembic                 Schema versioning       MVP

  pgAdmin or another SQL  Inspect local database  Recommended
  client                  during development      

  PostgreSQL full-text    Basic search over       Later
  search                  permitted case text     

  Azure Database for      Managed                 Deployment choice
  PostgreSQL              production/hackathon    
                          deployment              

  Object/blob storage     Store approved          Later
                          non-sensitive           
                          documents, if required  

  pgvector                Vector search in        Later
                          PostgreSQL, only if a   
                          proven need exists      
  -----------------------------------------------------------------------

Do not add a separate vector database just because the project uses AI.
For the MVP, structured data plus a small set of approved reference
documents may be enough.

### 2.4 Microsoft AI and agent stack

  -----------------------------------------------------------------------
  Technology              Purpose                 Priority
  ----------------------- ----------------------- -----------------------
  Microsoft Foundry       Access deployed models, MVP for chosen platform
  project/resource        agent capabilities, and 
                          tools                   

  Current Microsoft       Connect to the selected MVP
  Foundry Python SDK      Foundry endpoint and    
                          capabilities            

  Deployed model          Summarization and       MVP
  available in your Azure drafting                
  region                                          

  Microsoft Agent         Python agent            Optional; choose based
  Framework               orchestration where     on execution model
                          appropriate             

  Function/tool calling   Expose limited, typed   Recommended
                          backend operations to   
                          agents                  

  Pydantic response       Validate model/agent    MVP
  schemas                 outputs                 

  Azure AI Search         Ground answers in       Later/conditional
                          approved documents when 
                          needed                  

  MCP                     Standardized tool       Later/conditional
                          integration where it    
                          adds value              

  Prompt versioning and   Test changes to         Recommended
  evaluation datasets     instructions/models     
  -----------------------------------------------------------------------

**SDK selection warning:** Foundry SDK, hosted Foundry Agent Service,
and Microsoft Agent Framework are related but not interchangeable.
Select the current SDK and runtime for the specific agent type you plan
to create and host. Confirm service availability, API version,
permissions, and region in your Azure environment before committing to
the design.

### 2.5 Agent design

Start with one orchestrated workflow and a small number of bounded AI
capabilities.

  -----------------------------------------------------------------------
  Component               Responsibilities        Should AI control it?
  ----------------------- ----------------------- -----------------------
  Workflow/policy engine  Required steps, due     No; deterministic code
                          dates, owner            
                          assignment, allowed     
                          state changes           

  Gap detection           Find missing or overdue Prefer deterministic
                          steps                   rules

  Case summary agent      Summarize the timeline  Yes, with validation
                          using supplied facts    

  Coordination agent      Draft a reminder or     Yes, but human approval
                          referral follow-up      before consequential
                                                  action

  Closure validation      Check required evidence No; deterministic code
                          and approvals           

  Analytics               Calculate operational   No; database queries or
                          metrics                 tested code
  -----------------------------------------------------------------------

Do not create an agent for every small operation. Add another agent only
when it provides a measurable capability that a normal function or
workflow step cannot provide as simply.

### 2.6 Langfuse and observability

  -----------------------------------------------------------------------
  Technology              Purpose                 Priority
  ----------------------- ----------------------- -----------------------
  Langfuse Python SDK     LLM/agent traces,       MVP for chosen
                          prompts, latency,       telemetry
                          errors, evaluation      

  Langfuse prompt         Version and manage      Recommended
  management              prompts                 

  Langfuse                Regression-test model   Recommended
  datasets/experiments    and prompt changes      

  OpenTelemetry           Standardized            Recommended
                          distributed traces and  
                          instrumentation         

  Azure Monitor           Azure resource metrics, Deployment
                          logs, alerts            

  Application Insights    API latency,            Deployment
                          exceptions,             
                          dependencies            

  Python structured logs  Backend events and      MVP
                          errors                  

  Correlation/request IDs Connect API requests,   MVP
                          workflow events, and    
                          agent traces            
  -----------------------------------------------------------------------

Instrument the backend path that calls the model or agent. Do not put
Langfuse secret credentials in React. Avoid sending patient identifiers
or sensitive case notes to telemetry; mask or omit them.

**Version freshness:** Langfuse has released major SDK changes. Check
its current official SDK guide and migration notes before copying sample
code. Do not use deprecated trace/span APIs from old tutorials.

### 2.7 Workflow, scheduling, and messaging

  -----------------------------------------------------------------------
  Technology              Purpose                 Priority
  ----------------------- ----------------------- -----------------------
  Simple scheduled worker Check overdue cases on  MVP
  or platform job         a schedule              

  APScheduler             In-process scheduled    Option
                          work for a small        
                          prototype               

  Redis + Celery          Background queue,       Add if required
                          retries, asynchronous   
                          tasks                   

  Azure Service Bus       Managed queues/topics   Later
                          and decoupled services  

  Dead-letter handling    Investigate repeatedly  Before production
                          failing messages        

  Idempotency keys        Prevent duplicate       MVP for important
                          effects when            writes
                          requests/events repeat  

  Transactional outbox    Reliably publish events Later/when event-driven
  pattern                 after database commits  delivery is introduced
  -----------------------------------------------------------------------

Pick one scheduling/queue approach initially. Avoid installing
APScheduler, Celery, Redis, and Service Bus together without a defined
design.

### 2.8 Security and privacy

  -----------------------------------------------------------------------
  Technology/control      Purpose                 Priority
  ----------------------- ----------------------- -----------------------
  Microsoft Entra ID      Staff authentication,   Recommended
                          if available in the     
                          environment             

  Role-based              Limit permissions by    MVP
  authorization           role and action         

  Azure Key Vault         Store deployed secrets  Deployment

  TLS/HTTPS               Protect data in transit Deployment

  CORS allowlist          Restrict browser        Deployment
                          origins                 

  Rate limiting           Limit abuse and         Recommended
                          excessive requests      

  Pydantic validation     Validate requests and   MVP
                          tool arguments          

  Audit trail             Record state changes,   MVP
                          approvals, and closure  

  Data minimization       Store only what the     MVP
                          workflow needs          

  Redaction/masking       Keep sensitive data out MVP
                          of logs and traces      

  Human approval gates    Prevent unauthorized    MVP
                          consequential actions   

  Backup and restore test Validate recovery       Before production

  Dependency and secret   Identify vulnerable     Recommended
  scanning                packages and exposed    
                          credentials             
  -----------------------------------------------------------------------

Use synthetic data during the hackathon. This blueprint is not a
substitute for a formal privacy, security, clinical safety, or
regulatory review before real-world deployment.

### 2.9 Testing and quality engineering

  -----------------------------------------------------------------------
  Technology              Purpose                 Priority
  ----------------------- ----------------------- -----------------------
  Pytest                  Backend tests           MVP

  HTTPX                   FastAPI endpoint tests  Recommended

  Test PostgreSQL /       Database integration    Recommended
  Testcontainers          tests                   

  Vitest                  Frontend unit tests     Recommended

  React Testing Library   Component interaction   Recommended
                          tests                   

  Playwright              End-to-end browser      Recommended
                          journey                 

  Ruff                    Python lint/format      Recommended

  Mypy/Pyright            Static typing           Recommended

  ESLint + Prettier       Frontend code quality   Recommended

  Langfuse evaluation     Agent quality and       Recommended
  dataset                 regression checks       

  Dependency scanning     Detect vulnerable       Recommended
                          dependencies            
  -----------------------------------------------------------------------

Test more than successful requests. Include failed notifications,
rejected referrals, missing owners, duplicate events, stale data,
unauthorized actions, model hallucinations, and closure attempts with
missing evidence.

### 2.10 Deployment and DevOps

  -----------------------------------------------------------------------
  Technology              Purpose                 Priority
  ----------------------- ----------------------- -----------------------
  Git + GitHub or Azure   Version control         MVP
  Repos                                           

  Docker                  Consistent backend      Recommended
                          packaging               

  Docker Compose          Local multi-service     Recommended
                          development             

  GitHub Actions or Azure CI/CD                   Recommended
  Pipelines                                       

  Azure Container Apps    Host backend and        Recommended
                          optional workers        

  Azure Static Web Apps   Host React frontend     Choose one
  or equivalent                                   

  Azure Database for      Managed database        Deployment
  PostgreSQL                                      

  Azure Container         Store container images  Conditional
  Registry                if needed               

  Azure Key Vault         Manage secrets          Deployment

  Azure Monitor /         Production monitoring   Deployment
  Application Insights                            

  Infrastructure as Code  Repeatable cloud        Later
  (Bicep or Terraform)    infrastructure          

  Staging environment     Validate before         Recommended
                          deployment              
  -----------------------------------------------------------------------

Kubernetes/AKS is not necessary for the first version unless the
challenge or deployment environment explicitly requires it.

------------------------------------------------------------------------

## 3. End-to-end architecture diagram

``` mermaid
flowchart TD
    UI[React + TypeScript UI]
    API[FastAPI backend]
    AUTH[Authentication and authorization]
    WF[Deterministic workflow engine]
    DB[(PostgreSQL)]
    JOB[Scheduled worker / queue]
    AG[Microsoft Foundry agent/model]
    LF[Langfuse traces and evaluation]
    HUM[Human review and approval]
    AUD[Audit events and closure validation]
    MON[Azure Monitor / Application Insights]

    UI --> API
    API --> AUTH
    AUTH --> WF
    WF <--> DB
    JOB --> WF
    WF --> AG
    AG --> LF
    AG --> HUM
    HUM --> WF
    WF --> AUD
    AUD --> DB
    API --> MON
    JOB --> MON
```

**Design rule:** The workflow engine decides whether an action is
permitted. The AI provides assistance. The audit trail records what
actually happened.

------------------------------------------------------------------------

## 4. End-to-end use case

Example: a fictional screening case requires a clinician-defined
follow-up.

1.  A screening event enters the FastAPI endpoint.
2.  Pydantic validates the event.
3.  The backend creates a case and event record in PostgreSQL.
4.  The workflow engine determines the next required step, owner, and
    due date from configured rules.
5.  A scheduled worker checks for overdue or unassigned actions.
6.  The gap detection logic identifies a missing acknowledgement or
    stalled referral.
7.  The case summary agent receives only the necessary, authorized
    context.
8.  The agent returns a structured summary and draft action.
9.  Pydantic and business rules validate the output.
10. An authorized staff member edits, approves, or rejects the draft.
11. The backend records the decision and executes only the permitted
    action.
12. Referral, appointment, and follow-up events update the timeline.
13. Closure validation checks required evidence and approval.
14. The system blocks closure if requirements are missing.
15. The dashboard displays the updated status and operational metrics.
16. Langfuse captures appropriate AI telemetry; Azure monitoring
    captures application health.

Use simulated notifications/referrals and synthetic records for the demo
unless approved integrations are available.

------------------------------------------------------------------------

## 5. Suggested database entities

  -----------------------------------------------------------------------
  Entity                              Key fields
  ----------------------------------- -----------------------------------
  `cases`                             `case_id`, `synthetic_patient_id`,
                                      `source_system`, `status`,
                                      `owner_id`, `next_action`,
                                      `due_at`, timestamps

  `case_events`                       `event_id`, `case_id`,
                                      `event_type`, `event_time`,
                                      `actor_id`, `details`,
                                      `correlation_id`

  `tasks`                             `task_id`, `case_id`, `task_type`,
                                      `owner_id`, `due_at`, `status`,
                                      `completion_evidence`

  `referrals`                         `referral_id`, `case_id`,
                                      sender/receiver IDs, `sent_at`,
                                      acceptance and outcome statuses

  `communications`                    `communication_id`, `case_id`,
                                      channel, approval, delivery,
                                      acknowledgement status

  `audit_events`                      actor, action, timestamp,
                                      before/after state, reason,
                                      correlation ID

  `closure_checks`                    `case_id`, required evidence
                                      status, missing requirements,
                                      reviewer, decision timestamp
  -----------------------------------------------------------------------

Add indexes for case status, owner, due time, and event lookup. Use
migrations instead of manually changing shared database schemas.

------------------------------------------------------------------------

## 6. Suggested API endpoints

  --------------------------------------------------------------------------------------------
  Method                  Endpoint                                     Purpose
  ----------------------- -------------------------------------------- -----------------------
  `POST`                  `/api/cases`                                 Create case

  `GET`                   `/api/cases`                                 Filter/list cases

  `GET`                   `/api/cases/{case_id}`                       Read case

  `GET`                   `/api/cases/{case_id}/timeline`              View case events

  `POST`                  `/api/cases/{case_id}/tasks`                 Create task

  `PATCH`                 `/api/tasks/{task_id}`                       Update task
                                                                       status/owner

  `POST`                  `/api/cases/{case_id}/ai-summary`            Generate a validated AI
                                                                       summary

  `POST`                  `/api/cases/{case_id}/draft-communication`   Prepare draft for human
                                                                       review

  `POST`                  `/api/drafts/{draft_id}/approve`             Record authorized
                                                                       approval

  `POST`                  `/api/cases/{case_id}/closure-check`         Validate closure
                                                                       requirements

  `POST`                  `/api/cases/{case_id}/close`                 Close only if
                                                                       requirements and
                                                                       permissions pass

  `GET`                   `/api/analytics/summary`                     Return dashboard
                                                                       metrics

  `GET`                   `/health/live`                               Liveness check

  `GET`                   `/health/ready`                              Readiness check
                                                                       including required
                                                                       dependencies
  --------------------------------------------------------------------------------------------

Protect write endpoints with authentication, authorization, validation,
audit records, and idempotency where duplicate requests could cause side
effects.

------------------------------------------------------------------------

## 7. Repository structure

``` text
careloop-ai/
├── frontend/
│   ├── src/
│   │   ├── components/
│   │   ├── pages/
│   │   ├── features/
│   │   ├── api/
│   │   ├── hooks/
│   │   └── types/
│   ├── tests/
│   └── package.json
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── models/
│   │   ├── schemas/
│   │   ├── repositories/
│   │   ├── services/
│   │   ├── workflows/
│   │   ├── agents/
│   │   ├── telemetry/
│   │   └── main.py
│   ├── migrations/
│   ├── tests/
│   └── pyproject.toml
├── infra/
│   ├── docker/
│   └── deployment/
├── docs/
│   ├── architecture.md
│   ├── workflow.md
│   └── api-contract.md
├── docker-compose.yml
├── .env.example
└── README.md
```

Keep the backend modular but deploy it as one application initially.
Separate workers into their own process only when needed.

------------------------------------------------------------------------

## 8. Environment variables and secrets

Example variable names only---do not commit real values.

``` dotenv
APP_ENV=development
DATABASE_URL=postgresql+asyncpg://USER:PASSWORD@HOST:PORT/DBNAME

# Microsoft identity and Foundry configuration
AZURE_TENANT_ID=
AZURE_CLIENT_ID=
AZURE_CLIENT_SECRET=
FOUNDRY_PROJECT_ENDPOINT=
FOUNDRY_MODEL_OR_AGENT_ID=

# Langfuse — backend only
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_BASE_URL=

# Frontend configuration
FRONTEND_ORIGIN=http://localhost:5173
```

Use the authentication method supported by your Azure environment.
Prefer managed identity or another supported identity-based approach in
deployment where possible. Never place a Langfuse secret, database
password, or Azure client secret in frontend variables or a committed
file.

------------------------------------------------------------------------

## 9. UI design checklist

### Operations dashboard

-   Open cases, overdue actions, unassigned cases.
-   Referrals awaiting acceptance.
-   Cases blocked from closure.
-   Filters by status, owner, date, and stage.
-   Explainable priority reasons.

### Case detail

-   Case ID and current status.
-   Full event timeline.
-   Owner and next action.
-   Due date and reason for flagging.
-   Referral and appointment status.
-   Evidence and audit history.

### Human review

-   AI-generated summary and supporting facts.
-   Missing information and uncertainty.
-   Draft message/task.
-   Edit, approve, reject.
-   Clear record of reviewer and decision.

### Analytics

-   Time between workflow stages.
-   Overdue cases by stage.
-   Ownership coverage.
-   Referral completion.
-   Closure evidence completeness.
-   Delay/drop-off reasons.

Use Figma for wireframes and a clickable prototype, then implement with
React. Label synthetic data clearly in screenshots and demos.

------------------------------------------------------------------------

## 10. Build plan

### Phase 1 --- Foundation

-   Set up Git repository, React app, FastAPI app, PostgreSQL, and
    migrations.
-   Create synthetic sample records.
-   Implement case creation, timeline, task assignment, and status
    transitions.

### Phase 2 --- Workflow

-   Add due-date rules and overdue queue.
-   Add owner assignment and explicit exception states.
-   Add closure evidence checks and audit events.

### Phase 3 --- AI

-   Provision the Foundry project/model/agent.
-   Connect the backend using the current supported SDK.
-   Add one summary/draft capability.
-   Validate structured output and require human approval.

### Phase 4 --- Observability and evaluation

-   Instrument model/agent execution with Langfuse.
-   Record latency, failures, prompt version, and evaluation results.
-   Mask sensitive values.
-   Create test cases and regression checks.

### Phase 5 --- Security and reliability

-   Implement role-based permissions.
-   Add idempotency for side-effecting operations.
-   Test duplicate events and transient failures.
-   Add health checks and safe error handling.

### Phase 6 --- Deployment and demo

-   Containerize the backend.
-   Deploy the frontend, backend, and database using available Azure
    services.
-   Configure secrets and monitoring.
-   Test the complete journey.
-   Record a demo under three minutes.
-   Complete the official hackathon slide template.

------------------------------------------------------------------------

## 11. Evaluation checklist

Use synthetic cases covering: - Successful end-to-end closure. - Failed
notification delivery. - Missing acknowledgement. - No assigned owner. -
Rejected or stalled referral. - Missed appointment. - Missing closure
evidence. - Duplicate event. - Unauthorized approval attempt. - AI
summary with unsupported claims. - Model/API timeout. - Database
unavailable.

Measure actual test results: - Gap-detection precision and recall. -
Open-case ownership coverage. - Referral completion in the synthetic
dataset. - Closure evidence completeness. - API and workflow processing
latency. - AI summary factuality against the case record. - Number of
unauthorized actions successfully blocked.

Do not claim clinical outcome improvements based only on a synthetic
prototype.

------------------------------------------------------------------------

## 12. Official references to verify before implementation

Use official documentation for current SDK names, versions, service
availability, and deployment options. These change frequently.

-   Microsoft Foundry SDK overview:
    https://learn.microsoft.com/en-us/azure/foundry/how-to/develop/sdk-overview
-   Microsoft Foundry training:
    https://learn.microsoft.com/en-us/training/azure/ai-foundry
-   Langfuse documentation: https://langfuse.com/docs
-   Langfuse Python SDK: https://python.reference.langfuse.com/
-   Azure Container Apps:
    https://learn.microsoft.com/en-us/azure/container-apps/
-   Azure Database for PostgreSQL:
    https://learn.microsoft.com/en-us/azure/postgresql/
-   FastAPI: https://fastapi.tiangolo.com/
-   PostgreSQL: https://www.postgresql.org/docs/
-   React: https://react.dev/
-   Playwright: https://playwright.dev/docs/intro
-   OpenTelemetry: https://opentelemetry.io/docs/

------------------------------------------------------------------------

## 13. Final stack decision

### Build now

-   React + TypeScript + Vite.
-   Tailwind CSS or Fluent UI.
-   Python + FastAPI + Pydantic.
-   PostgreSQL + SQLAlchemy + Alembic.
-   Microsoft Foundry + current compatible Python SDK.
-   Langfuse Python SDK.
-   Deterministic workflow and closure engine.
-   Pytest and basic frontend tests.
-   Git and local development configuration.

### Add for a robust demo

-   TanStack Query, React Hook Form, Zod.
-   Playwright.
-   Docker and Docker Compose.
-   Structured logs, correlation IDs, health checks.
-   Azure Monitor/Application Insights when deployed.
-   Entra ID and Key Vault where available.

### Add only when justified

-   Redis + Celery or Azure Service Bus.
-   Azure AI Search.
-   MCP.
-   pgvector.
-   Kubernetes/AKS.
-   Multiple independent agents.
-   FHIR integration.
-   Infrastructure as Code.

**Final principle:** A complete, reliable screening-to-care workflow
with one well-instrumented AI capability is stronger than a complex
stack of technologies that has not been integrated and tested end to
end.
