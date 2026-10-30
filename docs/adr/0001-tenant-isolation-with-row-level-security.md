# 0001. Tenant isolation: application scoping plus PostgreSQL row-level security

Status: accepted (plan items S0.4 and P1.1). Decision D-018 in the delivery document.

## Context
Several organisations share one deployment. Application-level scoping (an `org_id` filter added to every ORM
statement) is easy to get wrong in ways tests miss; it already leaked once: the `total` of paginated lists counted
other organisations' rows because a count wrapped in a subquery was not filtered, and `select(func.count())` over a
tenant table had no mapped entity to filter.

## Decision
Keep the application filter and add a database layer behind it. Every transaction of a scoped session starts with
`set_config('app.org_id', <org>, true)` (`SET LOCAL`: it ends with the transaction and cannot leak through the
connection pool). Every tenant table has one policy `org_id = app_current_org()` with the same `WITH CHECK`, so reads
and writes are limited to the caller's organisation and a missing setting shows no rows. There is no bypass: platform
jobs (gap detection, audit verification) list organisations, which is not tenant data, and open one scoped session
per organisation. An `unscoped` session therefore sees nothing on PostgreSQL.

`FORCE ROW LEVEL SECURITY` is not used, so the schema owner can still run data migrations. The consequence is that the
application must not connect as the owner, a superuser or a `BYPASSRLS` role; production refuses to start if it does
(ADR 0003). `app_user` has no policy because sign-in must find the user before the organisation is known.

## Consequences
* A forgotten filter, a raw `text()` query or an ORM bug cannot cross organisations on PostgreSQL
  (`tests/integration/test_rls.py` removes the ORM filter and shows the API still isolates).
* Every new tenant table must enable the policy in its migration (`infrastructure/rls.py`); a test fails otherwise.
* SQLite (local and unit tests) has no row-level security: only the application layer applies there.
* One extra statement per transaction.
