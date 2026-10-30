"""Running the test suite against PostgreSQL as the restricted application role.

Set `JEEVORA_TEST_POSTGRES_URL` to a superuser URL, e.g. postgresql+psycopg://postgres:secret@127.0.0.1:5432/postgres.
The first test migrates a template database as the owner and applies the role grants; every test then gets its own
database cloned from it and connects as `jeevora_app`, so row-level security is exercised by the whole suite.
Unset, everything runs on SQLite and the PostgreSQL-only tests skip.
"""

import os
import uuid

import sqlalchemy as sa
from sqlalchemy.engine import Engine, make_url

from jeevora.config import Settings
from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.infrastructure.roles import apply_role_grants

ADMIN_URL = os.environ.get("JEEVORA_TEST_POSTGRES_URL")
ROLE_PASSWORD = "jeevora-test-role-password"
ROLES = ("jeevora_app", "jeevora_worker", "jeevora_audit_reader")
_TEMPLATE = f"jeevora_tpl_{os.getpid()}"
_created: list[str] = []


def enabled() -> bool:
    return ADMIN_URL is not None


def _url(database: str, user: str | None = None) -> str:
    assert ADMIN_URL is not None
    url = make_url(ADMIN_URL).set(database=database)
    if user is not None:
        url = url.set(username=user, password=ROLE_PASSWORD)
    return url.render_as_string(hide_password=False)


def admin_engine(database: str = "postgres") -> Engine:
    return sa.create_engine(_url(database), isolation_level="AUTOCOMMIT")


def admin_url(database: str) -> str:
    return _url(database)


def role_url(role: str, database: str) -> str:
    return _url(database, role)


def _ensure_roles(conn: sa.Connection) -> None:
    for role in ROLES:
        conn.execute(
            sa.text(
                f"""DO $$ BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
                        CREATE ROLE {role} LOGIN PASSWORD '{ROLE_PASSWORD}' NOSUPERUSER NOBYPASSRLS;
                    END IF; END $$"""
            )
        )


def build_template() -> None:
    admin = admin_engine()
    with admin.connect() as conn:
        _ensure_roles(conn)
        conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{_TEMPLATE}" WITH (FORCE)'))
        conn.execute(sa.text(f'CREATE DATABASE "{_TEMPLATE}"'))
    owner = admin_engine(_TEMPLATE)
    try:
        upgrade_schema(owner)
        apply_role_grants(owner, Settings(_env_file=None, environment="test"))
    finally:
        owner.dispose()
        admin.dispose()


def new_database() -> str:
    """A fresh database cloned from the migrated template; returns its name."""
    name = f"jeevora_t_{uuid.uuid4().hex[:12]}"
    admin = admin_engine()
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}" TEMPLATE "{_TEMPLATE}"'))
    finally:
        admin.dispose()
    _created.append(name)
    return name


def drop_all() -> None:
    admin = admin_engine()
    try:
        with admin.connect() as conn:
            for name in [*_created, _TEMPLATE]:
                conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()
    _created.clear()


def drop_created_since(count: int) -> None:
    """Drops the databases a finished test created (connections still open are terminated)."""
    fresh = _created[count:]
    if not fresh:
        return
    admin = admin_engine()
    try:
        with admin.connect() as conn:
            for name in fresh:
                conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()
    del _created[count:]


def created_count() -> int:
    return len(_created)
