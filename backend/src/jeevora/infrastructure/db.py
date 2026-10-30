import json
import uuid
from datetime import UTC, date, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, Engine, TypeDecorator, create_engine, event
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Session, sessionmaker

from jeevora.config import Settings

if TYPE_CHECKING:
    from jeevora.infrastructure.audit_chain import AuditChainSealer


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes on every backend (SQLite drops the offset)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime is not allowed")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, set | frozenset):
        return sorted(value)
    raise TypeError(f"Cannot serialise {type(value).__name__}")


def json_dumps(value: Any) -> str:
    return json.dumps(value, default=json_default)


def create_db_engine(settings: Settings, url: str | None = None) -> Engine:
    """Engine for `url` (default: the API's database URL). The worker and the migration step pass their own."""
    url = url or settings.database_url
    if url.startswith("sqlite"):
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 15},
            json_serializer=json_dumps,
        )

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

        return engine
    connect_args: dict[str, Any] = {}
    if settings.db_statement_timeout_ms:
        connect_args["options"] = f"-c statement_timeout={int(settings.db_statement_timeout_ms)}"
    return create_engine(
        url,
        json_serializer=json_dumps,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        connect_args=connect_args,
    )


def create_session_factory(engine: Engine, sealer: "AuditChainSealer | None" = None) -> sessionmaker[Session]:
    from jeevora.infrastructure.tenancy import install_tenant_scoping

    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=True)
    install_tenant_scoping(factory)
    if sealer is not None:
        sealer.attach(factory)
    return factory
