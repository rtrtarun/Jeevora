import logging
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from jeevora.application.audit import write_standalone
from jeevora.domain.errors import ApiError
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.observability.correlation import error_payload
from jeevora.observability.metrics import instruments
from jeevora.runtime import Runtime

log = logging.getLogger(__name__)


def _respond(
    status: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(status_code=status, content=error_payload(code, message, details), headers=headers)


def register_error_handlers(app: FastAPI) -> None:
    """Stable, non-sensitive error bodies. Internal details are logged, never returned."""

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        if exc.status in (401, 403):
            instruments().access_denied.add(1, {"status": str(exc.status)})
        if exc.status == 403:
            await run_in_threadpool(_audit_denial, request)
        elif exc.status == 401:
            log.info("Authentication failed: %s %s", request.method, request.url.path)
        return _respond(exc.status, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        if any(e["type"] == "json_invalid" for e in errors):
            return _respond(400, "MALFORMED_REQUEST", "Malformed request")
        fields = {".".join(str(p) for p in e["loc"][1:]) or str(e["loc"][0]): e["msg"] for e in errors}
        return _respond(400, "VALIDATION_FAILED", "Request validation failed", fields)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "ERROR")
        return _respond(exc.status_code, code, "Not found" if exc.status_code == 404 else "Request not allowed")

    @app.exception_handler(StaleDataError)
    async def stale(request: Request, exc: StaleDataError) -> JSONResponse:
        return _respond(409, "STALE_VERSION", "The case changed since it was loaded; refresh and retry")

    @app.exception_handler(IntegrityError)
    async def integrity(request: Request, exc: IntegrityError) -> JSONResponse:
        log.warning("Data integrity violation: %s", type(exc.orig).__name__)
        return _respond(409, "CONFLICT", "The request conflicts with existing data")


def _audit_denial(request: Request) -> None:
    rt: Runtime = request.app.state.runtime
    actor = getattr(request.state, "actor", None)
    raw_case = request.path_params.get("case_id")
    try:
        case_id = uuid.UUID(str(raw_case)) if raw_case else None
    except ValueError:
        case_id = None
    try:
        write_standalone(
            rt,
            case_id,
            actor.id if actor else "anonymous",
            "ACCESS_DENIED",
            f"{request.method} {request.url.path}",
            actor.org_id if actor else DEFAULT_ORG_ID,
        )
    except Exception:
        log.warning("Could not record access denial", exc_info=True)
