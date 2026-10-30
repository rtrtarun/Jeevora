"""PostgreSQL row-level security on every tenant table (plan item P1.1).

Revision ID: 0008
Revises: 0007

PostgreSQL only; SQLite has no row-level security, so there the application-layer scoping stays the only guard.
"""

from alembic import op

from jeevora.infrastructure.rls import (
    CURRENT_ORG_FUNCTION,
    TENANT_TABLES_0008,
    create_current_org_function,
    disable_tenant_rls,
    enable_tenant_rls,
)

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        return
    create_current_org_function(conn)
    for table in TENANT_TABLES_0008:
        enable_tenant_rls(conn, table)


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        return
    for table in reversed(TENANT_TABLES_0008):
        disable_tenant_rls(conn, table)
    conn.exec_driver_sql(f"DROP FUNCTION IF EXISTS {CURRENT_ORG_FUNCTION}()")
