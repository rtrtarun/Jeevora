import uuid

import sqlalchemy as sa

from jeevora.runtime import Runtime
from tests.support import pg

ORG_B = uuid.UUID("00000000-0000-0000-0000-00000000000b")


def add_organization(rt: Runtime, org_id: uuid.UUID, code: str, name: str) -> None:
    """Provisions an organisation. In production that is an operations task, so the application role cannot do it."""
    now = rt.clock.now()
    values = {"id": org_id, "code": code, "name": name, "active": True, "created_at": now}
    if pg.enabled():
        engine = pg.admin_engine(str(rt.engine.url.database))
        try:
            with engine.connect() as conn:
                conn.execute(
                    sa.text(
                        "INSERT INTO organization (id, code, name, active, created_at) "
                        "VALUES (:id, :code, :name, :active, :created_at)"
                    ),
                    values,
                )
        finally:
            engine.dispose()
        return
    from jeevora.infrastructure.models import Organization

    with rt.session_factory() as s:
        s.add(Organization(**values))
        s.commit()
