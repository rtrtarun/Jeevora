"""PostgreSQL row-level security helpers (plan item P1.1).

Every tenant table (`OrgScoped`) gets one policy that compares its `org_id` with the `app.org_id` setting the session
layer sets for each transaction (`infrastructure/tenancy.py`). Rules:

* No setting, or an unknown organisation, means no rows: the policy fails closed.
* `WITH CHECK` makes the same test on writes, so a row can only be written for the caller's own organisation.
* `FORCE ROW LEVEL SECURITY` is not used: the table owner (the migrating role) bypasses the policies so data
  migrations keep working. The application must therefore connect as a different role; start-up checks that
  (`assert_restricted_role`).

Migrations call `enable_tenant_rls` for each table they create; `tests/integration/test_rls.py` fails when a tenant
table has no policy.
"""

from sqlalchemy import Connection, text

from jeevora.config import ConfigurationError

POLICY_NAME = "tenant_isolation"
CURRENT_ORG_FUNCTION = "app_current_org"

# Tenant tables as of migration 0008. Later migrations enable their own tables with `enable_tenant_rls`.
TENANT_TABLES_0008 = (
    "team",
    "team_member",
    "sla_rule",
    "case_record",
    "case_event",
    "task_item",
    "referral",
    "appointment",
    "referral_event",
    "communication",
    "evidence",
    "audit_event",
    "ownership_history",
    "closure_record",
    "closure_override_request",
    "consent",
)


def create_current_org_function(conn: Connection) -> None:
    conn.execute(
        text(
            f"""
            CREATE OR REPLACE FUNCTION {CURRENT_ORG_FUNCTION}() RETURNS uuid
            LANGUAGE sql STABLE
            AS $$ SELECT nullif(current_setting('app.org_id', true), '')::uuid $$
            """
        )
    )


def enable_tenant_rls(conn: Connection, table: str) -> None:
    conn.execute(text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
    conn.execute(text(f'DROP POLICY IF EXISTS {POLICY_NAME} ON "{table}"'))
    conn.execute(
        text(
            f'CREATE POLICY {POLICY_NAME} ON "{table}" '
            f"USING (org_id = {CURRENT_ORG_FUNCTION}()) WITH CHECK (org_id = {CURRENT_ORG_FUNCTION}())"
        )
    )


def disable_tenant_rls(conn: Connection, table: str) -> None:
    conn.execute(text(f'DROP POLICY IF EXISTS {POLICY_NAME} ON "{table}"'))
    conn.execute(text(f'ALTER TABLE "{table}" DISABLE ROW LEVEL SECURITY'))


def tables_without_policy(conn: Connection, tables: list[str]) -> list[str]:
    """Tenant tables that do not have row-level security enabled together with the tenant policy."""
    rows = conn.execute(
        text(
            """
            SELECT c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = current_schema()
            WHERE c.relkind = 'r' AND c.relrowsecurity
              AND EXISTS (SELECT 1 FROM pg_policies p
                          WHERE p.schemaname = n.nspname AND p.tablename = c.relname AND p.policyname = :policy)
            """
        ),
        {"policy": POLICY_NAME},
    )
    protected = {r[0] for r in rows}
    return sorted(t for t in tables if t not in protected)


def assert_restricted_role(conn: Connection, tenant_tables: list[str]) -> None:
    """Refuses to run as a role that bypasses row-level security (superuser, BYPASSRLS, or table owner)."""
    problems: list[str] = []
    role = conn.execute(text("SELECT rolsuper, rolbypassrls, current_user FROM pg_roles WHERE rolname = current_user"))
    row = role.one()
    if row.rolsuper:
        problems.append(f"role {row.current_user} is a superuser")
    if row.rolbypassrls:
        problems.append(f"role {row.current_user} has BYPASSRLS")
    owned = conn.execute(
        text(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() "
            "AND tableowner = current_user AND tablename = ANY(:names)"
        ),
        {"names": tenant_tables},
    ).all()
    if owned:
        problems.append(f"role {row.current_user} owns tenant tables ({owned[0][0]}, ...)")
    if problems:
        raise ConfigurationError(
            "The application database role bypasses row-level security: "
            + "; ".join(problems)
            + ". Connect as the restricted application role (infra/postgres/roles.sql)."
        )
