import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from jeevora.api import auth, cases, drafts, health, integrations, mcp, operations, platform
from jeevora.api.errors import register_error_handlers
from jeevora.api.middleware import (
    BodySizeLimitMiddleware,
    ProbeFriendlyTrustedHost,
    RateLimitMiddleware,
    RequestTimeoutMiddleware,
    SecurityHeadersMiddleware,
)
from jeevora.api.versioning import API_PREFIX, LEGACY_PREFIX, LegacyApiDeprecationMiddleware
from jeevora.config import Settings, load_settings
from jeevora.infrastructure.db import create_db_engine
from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.infrastructure.roles import check_database_role
from jeevora.observability.correlation import CorrelationIdMiddleware
from jeevora.observability.logging import configure_logging
from jeevora.observability.telemetry import configure_telemetry
from jeevora.runtime import Runtime, build_runtime
from jeevora.security.users import UserDirectory
from jeevora.seed import SyntheticDataSeeder
from jeevora.workflows.scheduler import gap_detection_worker

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, runtime: Runtime | None = None) -> FastAPI:
    rt = runtime or build_runtime(settings or load_settings())
    rt.settings.validate_for_environment()
    s = rt.settings
    configure_logging(s.log_level, s.effective_log_format, s.environment)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if s.auto_migrate:
            if s.migrate_database_url:
                owner = create_db_engine(s, s.migrate_database_url)
                try:
                    upgrade_schema(owner)
                finally:
                    owner.dispose()
            else:
                upgrade_schema(rt.engine)
        check_database_role(rt.engine, s)
        if s.auth_mode == "demo":
            with rt.session_factory() as session:
                UserDirectory(session).ensure_demo_users(rt.clock.now())
                session.commit()
        if s.seed_enabled:
            await asyncio.to_thread(SyntheticDataSeeder(rt).run)
        worker = asyncio.create_task(gap_detection_worker(rt)) if s.gap_enabled else None
        try:
            yield
        finally:
            if worker is not None:
                worker.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await worker
            if (telemetry := getattr(app.state, "telemetry", None)) is not None:
                telemetry.shutdown()
            rt.engine.dispose()

    docs = s.docs_on
    app = FastAPI(
        title="Jeevora API",
        version="0.2.0",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.runtime = rt
    register_error_handlers(app)
    app.include_router(health.router)
    api_routers = (
        auth.router,
        cases.router,
        drafts.router,
        drafts.communications_router,
        platform.router,
        operations.router,
        integrations.router,
        mcp.router,
    )
    for router in api_routers:
        app.include_router(router, prefix=API_PREFIX)
    if s.legacy_api_alias:
        for router in api_routers:
            app.include_router(router, prefix=LEGACY_PREFIX, include_in_schema=False)

    # Added last = outermost. Order: host check, CORS, correlation ID, headers, address rate limit, timeout,
    # deprecation, body limit, then the app.
    app.add_middleware(LegacyApiDeprecationMiddleware)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=s.max_request_bytes)
    app.add_middleware(RequestTimeoutMiddleware, seconds=s.request_timeout_seconds)
    app.add_middleware(RateLimitMiddleware, limiter=rt.limiter)
    app.add_middleware(SecurityHeadersMiddleware, production=s.is_production)
    app.add_middleware(CorrelationIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_allowed_origins,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Correlation-Id"],
        expose_headers=["X-Correlation-Id"],
    )
    if s.trusted_hosts:
        app.add_middleware(ProbeFriendlyTrustedHost, allowed_hosts=s.trusted_hosts)
    app.state.telemetry = configure_telemetry(s, app=app, engine=rt.engine)  # None unless JEEVORA_OTEL_ENABLED
    return app
