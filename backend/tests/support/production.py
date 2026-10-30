from jeevora.config import Settings


def production_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "production",
        "auth_mode": "oidc",
        "oidc_issuer": "https://idp.example",
        "oidc_audience": "jeevora",
        "oidc_jwks_url": "https://idp.example/jwks",
        "oidc_client_id": "jeevora-web",
        "database_url": "postgresql+psycopg://u:p@db/jeevora",
        "seed_enabled": False,
        "auto_migrate": False,
        "trusted_hosts": ["api.example.org"],
        "cors_allowed_origins": ["https://app.example.org"],
        "audit_chain_key": "k" * 40,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]
