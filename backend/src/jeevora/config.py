import os
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Settings that are credentials or keys. In production they come from Key Vault (security/secrets.py), not from a
# plain environment variable or .env file.
SECRET_FIELDS = ("database_url", "migrate_database_url", "worker_database_url", "audit_chain_key", "ai_api_key")
AI_PROVIDERS = ("openai", "azure_openai", "anthropic")


class ConfigurationError(RuntimeError):
    """Raised at startup when the configuration is unsafe for the selected environment."""


class Settings(BaseSettings):
    """Environment-driven configuration (prefix JEEVORA_). Secrets must come from the environment."""

    model_config = SettingsConfigDict(env_prefix="JEEVORA_", env_file=".env", extra="ignore")

    environment: Literal["local", "test", "production"] = "local"

    # SQLite keeps local runs zero-setup; production requires PostgreSQL (postgresql+psycopg://...).
    database_url: str = "sqlite:///./jeevora-dev.db"
    db_pool_size: int = 10
    db_max_overflow: int = 10
    # PostgreSQL only: statements running longer are cancelled by the server (0 disables).
    db_statement_timeout_ms: int = Field(default=15_000, ge=0)
    # Least-privilege access (plan item P1.11). The API connects as `database_url`'s role, the worker as
    # `worker_database_url` if set, and `jeevora-migrate` as `migrate_database_url` if set (the schema owner).
    migrate_database_url: str | None = None
    worker_database_url: str | None = None
    db_role_app: str = "jeevora_app"
    db_role_worker: str = "jeevora_worker"
    db_role_audit_reader: str = "jeevora_audit_reader"
    # `jeevora-migrate` re-applies table grants for those roles on PostgreSQL after the migrations.
    apply_db_grants: bool = True
    # Refuse to start as a role that bypasses row-level security (superuser, BYPASSRLS, schema owner).
    # Default: required in production, not enforced elsewhere (the demo stack uses the database's only role).
    db_require_restricted_role: bool | None = None
    # Local convenience only. Production applies migrations with `jeevora-migrate` before rolling out the API.
    auto_migrate: bool = True
    # Rollback: when the database is at a revision this build does not know (a newer release migrated it), stay ready.
    # Safe because migrations are expand-and-contract (docs/ARCHITECTURE.md 12.3, checked in CI by `rollback-check`).
    allow_newer_schema: bool = True

    auth_mode: Literal["demo", "oidc"] = "demo"
    demo_password: str = "jeevora-demo"
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    oidc_algorithms: list[str] = Field(default_factory=lambda: ["RS256"])
    oidc_roles_claim: str = "roles"
    oidc_username_claim: str = "preferred_username"
    # Public-client settings handed to the web app (Authorization Code + PKCE). Endpoints default to discovery.
    oidc_client_id: str | None = None
    oidc_scopes: str = "openid profile"
    oidc_authorization_endpoint: str | None = None
    oidc_token_endpoint: str | None = None
    oidc_end_session_endpoint: str | None = None
    # Token claim naming the organisation (`organization.code`) a signed-in user belongs to (plan item P1.10).
    # Unset: every OIDC user joins the default organisation. Set: a token without a known organisation is refused.
    oidc_org_claim: str | None = None

    seed_enabled: bool = True
    # In-process deadline worker. Production runs `jeevora-worker` as its own deployment instead.
    gap_enabled: bool = True
    gap_interval_seconds: float = 60

    # Outbox (plan P2.1-P2.3). The dispatcher runs in `jeevora-worker`; `outbox_inline_dispatch` also drains the events
    # an API request just queued, so the reviewer sees the outcome at once (the worker still retries and recovers).
    outbox_inline_dispatch: bool = True
    outbox_batch_size: int = Field(default=25, ge=1, le=500)
    outbox_max_attempts: int = Field(default=5, ge=1, le=20)
    outbox_backoff_base_seconds: float = Field(default=30, ge=0)
    outbox_backoff_max_seconds: float = Field(default=3600, ge=0)
    outbox_lock_seconds: float = Field(default=120, gt=0)  # a claim older than this is treated as a crashed worker
    outbox_interval_seconds: float = Field(default=5, gt=0)
    outbox_hold_seconds: float = Field(default=60, gt=0)  # how often a send held by a feature flag is looked at again
    worker_stale_seconds: float = Field(default=180, gt=0)  # a heartbeat older than this means the worker has stalled
    worker_run_timeout_seconds: float = Field(default=300, gt=0)  # one gap-detection run may not exceed this budget
    worker_case_timeout_ms: int = Field(default=15_000, ge=0)  # PostgreSQL statement timeout per evaluated case

    # `enforce`: no patient contact without recorded consent, and no model provider without AI-assistance consent.
    consent_mode: Literal["off", "enforce"] = "enforce"

    # Who may change (and optionally read) a case: `off`, `write` (team members, owners, org-wide roles) or
    # `read_write` (reads are team-scoped too). Reading is shared by default so everyone sees the same journey.
    team_scoping: Literal["off", "write", "read_write"] = "write"

    # Missed appointments after which a case is escalated to a person instead of being rebooked again.
    appointment_max_attempts: int = Field(default=3, ge=1)

    # Closing without all required evidence needs a reason, a clinician's request and (by default) a second person.
    closure_override_enabled: bool = True
    closure_override_two_person: bool = True
    closure_override_min_reason: int = Field(default=20, ge=1)

    # Audit hash chain (plan item P1.4). The key must be secret and stable; production refuses the built-in dev key.
    audit_chain_key: SecretStr | None = None
    audit_verify_interval_seconds: float = Field(default=3600, gt=0)

    # Request budgets per minute (plan item P1.5), per process. The gateway or WAF enforces the global limit.
    rate_limit_enabled: bool = True
    rate_limit_user_per_minute: int = Field(default=240, ge=1)
    rate_limit_integration_per_minute: int = Field(default=1200, ge=1)
    rate_limit_ai_per_minute: int = Field(default=30, ge=1)
    rate_limit_anonymous_per_minute: int = Field(default=600, ge=1)  # per client address, before authentication
    rate_limit_auth_failures_per_minute: int = Field(default=20, ge=1)  # failed sign-ins per client address
    request_timeout_seconds: float = Field(default=30, gt=0)

    # Secrets (plan item P1.6): `keyvault_secrets` maps a setting to the name of its Key Vault secret, e.g.
    # {"database_url": "jeevora-database-url"}. They are fetched with the managed identity at start-up.
    keyvault_url: str | None = None
    keyvault_secrets: dict[str, str] = Field(default_factory=dict)
    # Break-glass for platforms that inject Key Vault values as environment variables themselves.
    allow_env_secrets: bool = False
    # Setting names filled from Key Vault (set by the loader, never by configuration).
    keyvault_resolved: frozenset[str] = frozenset()

    # FHIR inbound endpoints and the integration ports (plan P3.6). Off by default: the endpoints answer 404.
    integrations_enabled: bool = False

    # Read-only MCP tool endpoint for external agents (plan Phase 8). Off by default: the endpoint answers 404.
    mcp_enabled: bool = False

    ai_enabled: bool = True
    # `template` (no model), `openai`, `azure_openai` or `anthropic`. Any provider failure falls back to the template.
    ai_provider: str = "template"
    ai_model: str | None = None  # model name; for azure_openai the deployment name
    ai_api_key: SecretStr | None = None
    ai_endpoint: str | None = None  # required for azure_openai; optional gateway URL for the others
    ai_api_version: str = "2024-10-21"  # azure_openai only
    ai_max_output_tokens: int = Field(default=600, ge=50, le=4000)
    ai_timeout_seconds: float = Field(default=10, gt=0)
    ai_max_retries: int = Field(default=2, ge=0, le=5)
    ai_breaker_threshold: int = Field(default=5, ge=1)
    ai_breaker_reset_seconds: float = Field(default=60, gt=0)

    cors_allowed_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    trusted_hosts: list[str] = Field(default_factory=list)
    max_request_bytes: int = 1_000_000
    docs_enabled: bool | None = None  # default: on outside production
    # Deprecated unversioned `/api/...` alias for one release; switch off once clients use `/api/v1`.
    legacy_api_alias: bool = True
    # Optional SLA overrides in hours, e.g. {"NOTIFICATION_PENDING": 12}
    sla_hours: dict[str, int] = Field(default_factory=dict)

    log_format: Literal["text", "json"] | None = None  # default: json in production
    log_level: str = "INFO"

    # OpenTelemetry (plan P2.4). Off by default: nothing is exported and the instruments are no-ops. The endpoint is an
    # OTLP/HTTP collector base URL (e.g. http://otel-collector:4318); the standard OTEL_EXPORTER_OTLP_* variables
    # still apply when it is not set.
    otel_enabled: bool = False
    otel_endpoint: str | None = None
    otel_service_name: str = "jeevora-api"
    otel_traces_sample_ratio: float = Field(default=1.0, ge=0, le=1)
    otel_metric_interval_seconds: float = Field(default=15, gt=0)
    metrics_collect_seconds: float = Field(default=30, gt=0)  # how often the worker refreshes queue and overdue gauges

    @property
    def audit_key_bytes(self) -> bytes:
        from jeevora.infrastructure.audit_chain import DEV_KEY

        return self.audit_chain_key.get_secret_value().encode() if self.audit_chain_key else DEV_KEY

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def docs_on(self) -> bool:
        return (not self.is_production) if self.docs_enabled is None else self.docs_enabled

    @property
    def effective_log_format(self) -> str:
        return self.log_format or ("json" if self.is_production else "text")

    def validate_for_environment(self) -> None:
        """Fails fast instead of starting a production process with prototype shortcuts."""
        if self.auth_mode == "oidc":
            missing = [n for n in ("oidc_issuer", "oidc_audience", "oidc_jwks_url") if not getattr(self, n)]
            if missing:
                names = ", ".join("JEEVORA_" + m.upper() for m in missing)
                raise ConfigurationError(f"auth_mode=oidc requires: {names}")
            if any(a.lower() == "none" or a.upper().startswith("HS") for a in self.oidc_algorithms):
                raise ConfigurationError("JEEVORA_OIDC_ALGORITHMS must be asymmetric (e.g. RS256, ES256)")
        if self.ai_provider != "template":
            ai_problems = self._ai_problems()
            if ai_problems:
                raise ConfigurationError("Invalid AI configuration: " + "; ".join(ai_problems))
        if not self.is_production:
            return
        problems: list[str] = []
        problems += self._secret_problems()
        if self.auth_mode != "oidc":
            problems.append("JEEVORA_AUTH_MODE must be 'oidc' (demo credentials are prototype-only)")
        elif not self.oidc_client_id:
            problems.append("JEEVORA_OIDC_CLIENT_ID is required so the web app can sign in")
        if not self.database_url.startswith("postgresql") and not self._from_vault_later("database_url"):
            problems.append("JEEVORA_DATABASE_URL must be a PostgreSQL URL")
        if self.seed_enabled:
            problems.append("JEEVORA_SEED_ENABLED must be false (synthetic seed data)")
        if self.auto_migrate:
            problems.append("JEEVORA_AUTO_MIGRATE must be false; run `jeevora-migrate` as a release step")
        if self.consent_mode != "enforce":
            problems.append("JEEVORA_CONSENT_MODE must be 'enforce'")
        if not self._from_vault_later("audit_chain_key") and (
            self.audit_chain_key is None or len(self.audit_chain_key.get_secret_value()) < 32
        ):
            problems.append("JEEVORA_AUDIT_CHAIN_KEY is required (at least 32 characters, from Key Vault)")
        if not self.rate_limit_enabled:
            problems.append("JEEVORA_RATE_LIMIT_ENABLED must be true")
        if not self.trusted_hosts:
            problems.append("JEEVORA_TRUSTED_HOSTS must list the public host names")
        if not self.cors_allowed_origins or any(
            o == "*" or not o.startswith("https://") for o in self.cors_allowed_origins
        ):
            problems.append("JEEVORA_CORS_ALLOWED_ORIGINS must be an explicit list of https:// origins")
        if problems:
            raise ConfigurationError("Unsafe production configuration: " + "; ".join(problems))

    def _ai_problems(self) -> list[str]:
        problems: list[str] = []
        if self.ai_provider not in AI_PROVIDERS:
            return [f"JEEVORA_AI_PROVIDER must be one of {', '.join(AI_PROVIDERS)}"]
        if not self.ai_model:
            problems.append("JEEVORA_AI_MODEL is required")
        if self.ai_api_key is None and not self._from_vault_later("ai_api_key"):
            problems.append("JEEVORA_AI_API_KEY is required")
        if self.ai_provider == "azure_openai" and not self.ai_endpoint:
            problems.append("JEEVORA_AI_ENDPOINT is required for azure_openai")
        if self.is_production and self.ai_endpoint and not self.ai_endpoint.startswith("https://"):
            problems.append("JEEVORA_AI_ENDPOINT must be https:// in production")
        return problems

    def _from_vault_later(self, name: str) -> bool:
        """A secret that is configured to come from Key Vault but has not been fetched yet (`just prod-config`)."""
        return name in self.keyvault_secrets and name not in self.keyvault_resolved

    def _secret_problems(self) -> list[str]:
        """Production secrets must come from Key Vault, not from plain environment variables or a .env file."""
        if self.allow_env_secrets:
            return []
        plain = plain_secret_sources(self.model_config.get("env_file"))
        offending = [f"JEEVORA_{n.upper()}" for n in SECRET_FIELDS if n in plain and n not in self.keyvault_resolved]
        if not offending:
            return []
        return [
            f"{', '.join(offending)} come from a plain environment variable; load them from Key Vault "
            "(JEEVORA_KEYVAULT_URL and JEEVORA_KEYVAULT_SECRETS) or set JEEVORA_ALLOW_ENV_SECRETS=true "
            "if the platform injects Key Vault references as environment variables"
        ]


def plain_secret_sources(env_file: object = ".env") -> set[str]:
    """Names of secret settings supplied by the process environment or a .env file."""
    found = {n for n in SECRET_FIELDS if os.environ.get(f"JEEVORA_{n.upper()}")}
    if isinstance(env_file, str | Path) and Path(env_file).is_file():
        values = dotenv_values(env_file)
        found |= {n for n in SECRET_FIELDS if values.get(f"JEEVORA_{n.upper()}")}
    return found


def load_settings() -> Settings:
    """Settings for a real process: environment first, then secrets fetched from Key Vault when configured."""
    from jeevora.security.secrets import resolve_keyvault_secrets

    return resolve_keyvault_secrets(Settings())
