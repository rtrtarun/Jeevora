# 0002. Tamper-evident audit: per-organisation HMAC hash chain sealed at commit

Status: accepted (plan item P1.4).

## Context
Audit rows were insert-only by convention. The risk (TM-10) is an insider or an attacker with database access editing
or deleting history without anyone noticing.

## Decision
* Each organisation has a chain: `row_hash = HMAC-SHA256(key, canonical(row, seq, prev_hash))`. The key is outside the
  database (Key Vault in production), so database access alone cannot recompute a valid chain.
* Database triggers refuse UPDATE, DELETE and TRUNCATE of `audit_event` for every role, and an insert without a chain
  position. Application roles also have no such privilege.
* Rows are **sealed when the transaction commits**, not when created: they queue in the session and a `before_commit`
  hook takes the organisation's `audit_chain_head` row `FOR UPDATE`, assigns the next positions and inserts them. A
  request that records a denial in its own short transaction while its main transaction is open therefore cannot wait
  on itself.
* Verification (`jeevora-audit-verify`, hourly in the worker, `POST /api/v1/audit/verify`) recomputes the chain and
  stores the result; a break is logged at CRITICAL (`AUDIT_CHAIN_BROKEN`) for alerting and every run logs the head.

## Consequences
* Detected: edited, removed, inserted, reordered rows; a removed tail with an intact head; a wrong key.
* Not detected: a rewrite by someone who holds the key and database access, and removal of the tail together with the
  head row, unless the logged head hashes are kept somewhere else (the log pipeline's retention covers that).
* Writers of one organisation serialise at commit (a short lock); concurrent writes were tested (8 threads).
* Rows from before the chain have no position and are reported as legacy; new rows can never be unsealed.
* The key has no rotation scheme yet; rotating it means re-chaining or starting a new chain epoch.
