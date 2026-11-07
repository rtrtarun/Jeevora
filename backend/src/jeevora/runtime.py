from dataclasses import dataclass, field

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from jeevora.agents.factory import build_llm_gateway
from jeevora.agents.gateway import ModelGateway
from jeevora.agents.template import TemplateGateway
from jeevora.config import Settings
from jeevora.infrastructure.audit_chain import AuditChainSealer
from jeevora.infrastructure.clock import AdjustableClock
from jeevora.infrastructure.db import create_db_engine, create_session_factory
from jeevora.integrations.communication import CommunicationAdapter, SimulatedCommunicationAdapter
from jeevora.security.oidc import OidcVerifier
from jeevora.security.ratelimit import RateLimiter
from jeevora.workflows.policy import WorkflowPolicy
from jeevora.workflows.registry import PolicyRegistry


@dataclass
class Runtime:
    """Process-wide singletons shared by requests, the worker and the seeder."""

    settings: Settings
    engine: Engine
    session_factory: sessionmaker[Session]
    clock: AdjustableClock
    policies: PolicyRegistry
    template: TemplateGateway
    communication: CommunicationAdapter
    audit_sealer: AuditChainSealer
    oidc: OidcVerifier | None = None
    limiter: RateLimiter | None = None
    gateways: dict[str, ModelGateway] = field(default_factory=dict)

    @property
    def policy(self) -> WorkflowPolicy:
        """The current published pathway: what a newly created case starts under."""
        return self.policies.current()


def _build_limiter(settings: Settings) -> RateLimiter | None:
    if not settings.rate_limit_enabled:
        return None
    return RateLimiter(
        {
            "user": settings.rate_limit_user_per_minute,
            "integration": settings.rate_limit_integration_per_minute,
            "ai": settings.rate_limit_ai_per_minute,
            "anonymous": settings.rate_limit_anonymous_per_minute,
            "auth_fail": settings.rate_limit_auth_failures_per_minute,
        }
    )


def build_runtime(settings: Settings, database_url: str | None = None) -> Runtime:
    """`database_url` overrides the API's connection, e.g. the worker's own restricted role."""
    engine = create_db_engine(settings, database_url)
    template = TemplateGateway()
    sealer = AuditChainSealer(settings.audit_key_bytes)
    session_factory = create_session_factory(engine, sealer)
    gateways: dict[str, ModelGateway] = {template.name: template}
    if (llm := build_llm_gateway(settings)) is not None:
        gateways[llm.name] = llm
    return Runtime(
        settings=settings,
        engine=engine,
        session_factory=session_factory,
        clock=AdjustableClock(),
        policies=PolicyRegistry(session_factory, settings.sla_hours),
        template=template,
        communication=SimulatedCommunicationAdapter(),
        audit_sealer=sealer,
        oidc=OidcVerifier(settings) if settings.auth_mode == "oidc" else None,
        limiter=_build_limiter(settings),
        gateways=gateways,
    )
