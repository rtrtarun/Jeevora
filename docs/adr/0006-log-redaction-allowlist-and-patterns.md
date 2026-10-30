# 0006. Log and trace redaction: allowlist first, patterns second

Status: accepted (plan item P1.7). Addresses TM-08 and TM-13.

## Context
Case notes, prompts, tokens and patient identifiers must never reach logs or traces. Pattern matching alone misses
free text (a note has no recognisable shape).

## Decision
Layered: (1) convention, application code logs identifiers and outcomes, never content; (2) an allowlist: the JSON
formatter emits fixed fields, a filter drops every other record attribute, records of libraries that print parameters
or URLs (`sqlalchemy.engine`, `httpx`) are dropped below WARNING, and exception messages are replaced by the
exception type; (3) pattern redaction of the remaining text: credentials, JWTs, URL passwords, `password=` style
assignments, e-mail addresses, synthetic patient identifiers and query strings. The filter is installed on every
handler, including uvicorn's. `sanitize_attributes` applies the same allowlist to trace spans (used when P2.4 lands).
Canary tests push known values through a full journey and fail if any appears in the output.

## Consequences
* A note that a developer logs deliberately is not caught by patterns; the canary tests and review are the guard.
* Failures stay debuggable (frames, type, correlation ID) but exception messages are not in the log.
* Real patient identifiers need their own pattern (`extra_patterns`) when the synthetic-data rule is lifted.
