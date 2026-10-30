# 0003. Four database roles; the application never owns tables

Status: accepted (plan items P1.1 and P1.11).

## Context
One database login for everything means a SQL injection or a stolen credential can change the schema, read every
organisation and rewrite history. Row-level security also only constrains roles that do not own the tables.

## Decision
`jeevora_migrator` owns the schema and runs `jeevora-migrate`; `jeevora_app` serves the API; `jeevora_worker` runs
escalation and audit verification with narrow write access; `jeevora_audit_reader` reads the audit tables across
organisations. None is a superuser or has `BYPASSRLS`. `jeevora-migrate` re-applies the grants after every migration
(`infrastructure/roles.py`), so a new table is never left open. The API and the worker refuse to start in production
as a role that bypasses row-level security. Each service gets its own connection secret from Key Vault; the API never
receives the migrator's or the worker's credentials. Roles are created by infrastructure (`infra/postgres/roles.sql`).

## Consequences
* A compromised API process cannot alter or delete history, change workflow definitions, or touch the schema.
* Backups must run as the schema owner (a dump as the application role fails loudly rather than being incomplete).
* Creating an organisation is an operations task, not an API feature.
* In local and demo setups with a single superuser role the database layer is inactive; production enforces it.
