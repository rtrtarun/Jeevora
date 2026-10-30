# Threat model status (TM-01 to TM-18)

The threats are defined in [Jeevora_Architecture_and_Delivery.md](Jeevora_Architecture_and_Delivery.md) section 9. This
page records, for each one, what mitigates it in this repository, the test that shows it, and what is left. It is the
P1 exit check: **no row is "Partial"**. A row is *Mitigated*, *Accepted* (a named residual risk with the event that
reopens it) or *Not applicable now* (the feature does not exist yet). Update it with every security change.

Last reviewed: 2026-10-30, at the end of plan stage P1. Data boundary: synthetic data only.

| ID | Threat | Status | Mitigation in this repository | Evidence | Residual or reopen when |
|---|---|---|---|---|---|
| TM-01 | Unauthorised read or change of a case | Mitigated | OIDC validation; one permission matrix checked at route and service; team scope (task updates and referral events included, after the P1.9 abuse tests found them missing); organisation scoping plus PostgreSQL row-level security; denials audited | `test_permission_matrix.py`, `test_team_scoping.py`, `test_tenancy.py`, `test_rls.py`, `tests/security/` | IdP must restrict who gets each role (Auth0 runbook) |
| TM-02 | Approval or closure outside a role | Mitigated | matrix incl. clinician-only closure, two-person override, approval revalidated at execution | `test_closure_override.py`, `test_lifecycle_api.py`, `tests/security/` | none known |
| TM-03 | Duplicate or replayed event | Mitigated | unique `(org, source system, external event id)`; one open task per case and rule; repeat approval `409` | `test_lifecycle_api.py`, `tests/security/` | none known |
| TM-04 | Stale reviewer acts after the case changed | Mitigated | version column and `expectedVersion` (`409 STALE_VERSION`), draft revalidation (`STALE_DRAFT`) | `test_lifecycle_api.py` | none known |
| TM-05 | Prompt injection through notes or content | Mitigated by design | free text never reaches the model; output validated against the source events; no write access | `test_ai_orchestration.py`, `tests/security/` | re-review when a real provider is added (P3.3) |
| TM-06 | Model invents clinical facts | Mitigated | grounding validation, clinical-wording rejection, deterministic fallback, mandatory human review | `test_ai_orchestration.py` | factuality threshold set when a real provider exists (P3.3) |
| TM-07 | AI sends, assigns or closes | Mitigated | the gateway has no workflow access; every consequential action is a human, role-checked step | `test_ai_orchestration.py` | none known |
| TM-08 | Secret exposed in frontend, repository, image or log | Mitigated | secrets from Key Vault, plain environment secrets refused in production, per-service secrets, log redaction, secret and dependency scanning in CI, no secret in images | `test_secrets.py`, `test_log_redaction.py`, CI `security` job | Key Vault flow tested with a simulation, not Azure; rotation = restart |
| TM-09 | Cross-provider or cross-tenant leakage | Mitigated | application scoping, row-level security, token-claim organisation mapping, minimised AI context, counts scoped | `test_tenancy.py`, `test_rls.py`, `test_identity.py` | SQLite has no database layer (local only) |
| TM-10 | Audit history altered or incomplete | Mitigated | HMAC hash chain, triggers refuse update, delete and truncate, application roles cannot, hourly verification with CRITICAL alert, restore drill verifies the chain | `test_audit_chain.py`, `test_rls.py`, `RESTORE_DRILL.md` | **Accepted:** a holder of the audit key with database access can rewrite; tail truncation needs the logged head hashes retained elsewhere |
| TM-11 | Premature closure | Mitigated | evidence checklist, clinician-only close, audited override | `test_closure_override.py`, `tests/security/` | pathway-specific rules need clinical sign-off |
| TM-12 | Referral failure or timeout silently lost | Accepted | explicit exception states, a named owner, the exception queue, retry of failed notifications, escalation | `test_ownership_escalation.py`, `test_journey_v2.py` | **Accepted until P2.1 and P2.2:** no outbox, backoff or dead letter. Integrations are simulated, so no real delivery can be lost today. Reopen when a real integration connects |
| TM-13 | Sensitive data in logs, traces or prompts | Mitigated | minimised AI context, redaction filter on every handler, canary tests, no prompt or body logging | `test_log_redaction.py`, `test_ai_orchestration.py` | traces do not exist yet; `sanitize_attributes` is ready for them (P2.4) |
| TM-14 | Oversized or abusive input, denial of service | Mitigated | body cap, validation, per-identity and per-address budgets, failed-sign-in brake, request and statement timeouts, nginx and WAF limits | `test_rate_limit.py`, `test_security.py` | **Accepted:** thresholds untuned until the load tests (P2.9); counters are per process |
| TM-15 | Concurrent processing of the same case | Mitigated | advisory lock, open-task keys, version column, one transaction per case, locked audit chain head | `test_gap_detection.py`, `test_audit_chain.py` (8 concurrent writers) | none known |
| TM-16 | Malicious tool or provider content | Not applicable now | no tool use (MCP not built); simulated referral events are schema-validated | `test_api_contract.py` | reopen with any MCP or real integration (P3.3, P3.6) |
| TM-17 | AI or external service unavailable | Mitigated | template fallback, `AI_ENABLED` flag, drafts never block the care loop | `test_ai_orchestration.py` | a visible degraded state and service-level targets arrive with P2.4 to P2.6 |
| TM-18 | Real patient data in the synthetic dataset | Mitigated | `SYN-` identifiers enforced at the API boundary, controlled seeder, redaction of `SYN-` values in logs | `test_seeder_smoke.py`, `test_edge_case_catalogue.py` | only the identifier pattern is checked; no content scan |

Accepted risks are owned by the engineering lead and reviewed at each stage exit.
