from importlib.metadata import PackageNotFoundError, version

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from jeevora.infrastructure.migrate import alembic_config
from jeevora.runtime import Runtime

router = APIRouter(tags=["ops"])


def _app_version() -> str:
    try:
        return version("jeevora-api")
    except PackageNotFoundError:
        return "0.0.0"


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness: the process is up. Does not touch dependencies."""
    return {"status": "UP"}


@router.get("/ready")
def ready(request: Request) -> JSONResponse:
    """Readiness: the database answers and the schema is at the migration this build expects.

    A schema that is *newer* than this build is accepted (`allow_newer_schema`): that is what a rollback to the previous
    image looks like, and expand-and-contract migrations keep the previous release working on it.
    """
    rt: Runtime = request.app.state.runtime
    try:
        with rt.engine.connect() as conn:
            conn.execute(text("select 1"))
            current = MigrationContext.configure(conn).get_current_revision()
        cfg: Config = alembic_config()
        scripts = ScriptDirectory.from_config(cfg)
        head = scripts.get_current_head()
        known = {s.revision for s in scripts.walk_revisions()}
    except Exception:
        return JSONResponse({"status": "DOWN", "reason": "database unavailable"}, status_code=503)
    if current == head:
        return JSONResponse({"status": "UP"})
    if current is not None and current not in known and rt.settings.allow_newer_schema:
        return JSONResponse({"status": "UP", "schema": "newer than this build"})
    return JSONResponse({"status": "DOWN", "reason": "schema not at expected migration"}, status_code=503)


@router.get("/version")
def get_version(request: Request) -> dict[str, str]:
    rt: Runtime = request.app.state.runtime
    return {"service": "jeevora-api", "version": _app_version(), "workflowVersion": rt.policy.version}
