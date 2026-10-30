# 0007. The whole test suite also runs on PostgreSQL as the restricted role

Status: accepted.

## Context
SQLite hides everything PostgreSQL-specific: row-level security, grants, triggers, locking, JSON types. Testing only
the PostgreSQL-specific features in isolation would miss every code path that quietly breaks under them.

## Decision
`JEEVORA_TEST_POSTGRES_URL` (a superuser URL) switches the suite: a template database is migrated once as the owner
with the grants applied; each test gets a clone and connects as `jeevora_app`. Organisations are provisioned through
the owner (the application role cannot create them), as in production. `just test-pg` starts a throwaway container.
Tests marked `postgres` cover what only PostgreSQL can show (policies, role privileges, concurrency, reversibility).
CI runs both modes.

## Consequences
* Any query that is not scoped, any write the role may not make and any trigger conflict fails a test, not production.
* The PostgreSQL run takes about a minute longer than SQLite (a database per test).
