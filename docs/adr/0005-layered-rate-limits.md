# 0005. Rate limits in three layers with per-identity budgets in the API

Status: accepted (plan item P1.5). Addresses TM-14.

## Context
The API needs protection from floods, brute force and runaway callers, and the model endpoints cost money. Decision
D2 rules out an extra broker, so shared counters (for example in Redis) are not available.

## Decision
The edge (WAF) enforces the global per-address ceiling, the web container's nginx a coarse per-address one, and the API
enforces budgets that need to know who is calling: signed-in users, integrations, the model endpoints on top, a
per-address ceiling before authentication and a brake on failed sign-ins that refuses a client before its credentials
are checked. Budgets are in-process token buckets. Every layer answers 429; the API's answer has a stable code and a
`Retry-After` header. The API also bounds request time (504) and the database bounds statement time.

## Consequences
* With several API replicas the effective per-identity limit is the budget times the replica count; the edge limit is
  the true global one. Moving the counters into PostgreSQL or a cache is possible later if this is not tight enough.
* The API trusts `X-Forwarded-For` only from the web container, which overwrites it, so clients cannot pick their address.
* Defaults are generous (tests and demos must not hit them); tune against real traffic and the load tests (P2.9).
