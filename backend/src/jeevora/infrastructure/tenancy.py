"""Organisation scoping for ORM sessions (plan item S0.4).

Every session that touches tenant data must declare which organisation it acts for, or explicitly opt out:

    session.info["org_id"] = <uuid>      # normal request, worker run, seeder
    session.info["unscoped"] = True      # platform tasks that span organisations (listing cases to evaluate)

With an organisation set, every ORM SELECT, UPDATE and DELETE on a tenant table (`OrgScoped`) gets
`org_id = :org` added automatically, and new tenant rows are stamped with it (or rejected if they name another
organisation). A session with neither setting that touches a tenant table fails loudly instead of leaking rows.

This is the application layer of tenant isolation. PostgreSQL row-level security (plan item P1.1) is the database
layer behind it: every transaction of a scoped session starts with `set_config('app.org_id', <org>, true)`
(`SET LOCAL`, so it ends with the transaction and never leaks through the connection pool), and the policies created by
migration 0008 only show rows whose `org_id` equals it. A session with no organisation sees nothing. An `unscoped`
session does not bypass the database layer: on PostgreSQL it sees no tenant rows, so platform jobs list organisations
(a table without row-level security) and open one scoped session per organisation instead.
"""

import uuid
from typing import Any, cast

from sqlalchemy import ClauseElement, Table, event
from sqlalchemy.engine import Connection
from sqlalchemy.orm import ORMExecuteState, Session, SessionTransaction, sessionmaker, with_loader_criteria
from sqlalchemy.sql import visitors

from jeevora.infrastructure.models import OrgScoped

RLS_SETTING = "app.org_id"


class TenantScopeError(RuntimeError):
    """A session touched tenant data without an organisation scope, or wrote across organisations."""


def _scope(session: Session) -> tuple[uuid.UUID | None, bool]:
    org = session.info.get("org_id")
    if org is not None and not isinstance(org, uuid.UUID):
        raise TenantScopeError("session.info['org_id'] must be a UUID")
    return org, bool(session.info.get("unscoped"))


def _tenant_tables() -> frozenset[Table]:
    return frozenset(c.__table__ for c in OrgScoped.__subclasses__())  # type: ignore[attr-defined]


def _touches_tenant_data(state: ORMExecuteState) -> bool:
    """True for a statement that selects, joins or counts tenant data.

    `all_mappers` only lists the selected entities, so `select(func.count()).select_from(Case)` has none: tables in
    the FROM clause are checked too, otherwise a count would span organisations.
    """
    if any(isinstance(m.class_, type) and issubclass(m.class_, OrgScoped) for m in state.all_mappers):
        return True
    tenant = _tenant_tables()
    return any(
        isinstance(node, Table) and node in tenant for node in visitors.iterate(cast(ClauseElement, state.statement))
    )


def _on_execute(state: ORMExecuteState) -> None:
    if not _touches_tenant_data(state):
        return
    org, unscoped = _scope(state.session)
    if org is None:
        if unscoped:
            return
        raise TenantScopeError("Tenant data accessed by a session with no organisation scope")
    if state.is_column_load or state.is_relationship_load:
        return
    state.statement = state.statement.options(
        with_loader_criteria(
            OrgScoped, lambda cls: cls.org_id == org, include_aliases=True, track_closure_variables=False
        )
    )


def _before_flush(session: Session, _ctx: Any, _instances: Any) -> None:
    org, unscoped = _scope(session)
    for obj in session.new:
        if not isinstance(obj, OrgScoped):
            continue
        current = getattr(obj, "org_id", None)
        if current is None:
            if org is None:
                raise TenantScopeError(f"New {type(obj).__name__} has no organisation and the session has no scope")
            obj.org_id = org
        elif org is not None and current != org:
            raise TenantScopeError(f"New {type(obj).__name__} belongs to another organisation than the session")
    if org is None and not unscoped:
        for obj in session.dirty:
            if isinstance(obj, OrgScoped):
                raise TenantScopeError("Tenant data modified by a session with no organisation scope")


def _set_database_scope(connection: Connection, org: uuid.UUID | None) -> None:
    """Hands the organisation to PostgreSQL for the rest of the current transaction (no-op elsewhere)."""
    if connection.dialect.name != "postgresql":
        return
    connection.exec_driver_sql("SELECT set_config(%s, %s, true)", (RLS_SETTING, "" if org is None else str(org)))


def _after_begin(session: Session, _transaction: SessionTransaction, connection: Connection) -> None:
    org, _ = _scope(session)
    if org is not None:
        _set_database_scope(connection, org)


def install_tenant_scoping(factory: sessionmaker[Session]) -> None:
    event.listen(factory, "do_orm_execute", _on_execute)
    event.listen(factory, "before_flush", _before_flush)
    event.listen(factory, "after_begin", _after_begin)


def scope_session(session: Session, org_id: uuid.UUID) -> Session:
    """Declares which organisation the session acts for, in the application and (on PostgreSQL) in the database."""
    session.info["org_id"] = org_id
    if session.in_transaction():
        # Authentication reads the user before the organisation is known, so the transaction may already be open.
        _set_database_scope(session.connection(), org_id)
    return session
