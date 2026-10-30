import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from jeevora.config import ConfigurationError, Settings, plain_secret_sources
from jeevora.security.secrets import ManagedIdentityKeyVault, resolve_keyvault_secrets
from tests.support.production import production_settings

VAULT = "https://jeevora-kv.vault.azure.net"


class FakeResponse:
    def __init__(self, body: object) -> None:
        self._body = json.dumps(body).encode()

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self, *_: object) -> bytes:
        return self._body


class FakePlatform:
    """Answers the identity endpoint and Key Vault, and records every request."""

    def __init__(self, secrets: dict[str, str], token: str = "tok-123", expires_in: int = 3600) -> None:
        self.secrets, self.token, self.expires_in = secrets, token, expires_in
        self.requests: list[Any] = []

    def __call__(self, request: Any, timeout: float) -> FakeResponse:
        self.requests.append(request)
        url = request.full_url
        if "/secrets/" in url:
            assert request.get_header("Authorization") == f"Bearer {self.token}"
            name = url.split("/secrets/")[1].split("?")[0]
            if name not in self.secrets:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)  # type: ignore[arg-type]
            return FakeResponse({"value": self.secrets[name]})
        return FakeResponse({"access_token": self.token, "expires_in": self.expires_in})


APP_SERVICE_ENV = {"IDENTITY_ENDPOINT": "http://127.0.0.1:41234/msi/token", "IDENTITY_HEADER": "hdr-secret"}


def test_secrets_are_read_with_the_app_service_managed_identity() -> None:
    platform = FakePlatform({"db-url": "postgresql+psycopg://app:pw@db/jeevora"})
    vault = ManagedIdentityKeyVault(VAULT, platform, APP_SERVICE_ENV)
    assert vault("db-url") == "postgresql+psycopg://app:pw@db/jeevora"
    token_request, secret_request = platform.requests
    assert token_request.full_url.startswith("http://127.0.0.1:41234/msi/token?")
    assert "resource=https%3A%2F%2Fvault.azure.net" in token_request.full_url
    assert token_request.get_header("X-identity-header") == "hdr-secret"
    assert secret_request.full_url == f"{VAULT}/secrets/db-url?api-version=7.4"


def test_the_virtual_machine_endpoint_and_a_user_assigned_identity_are_supported() -> None:
    platform = FakePlatform({"k": "v"})
    vault = ManagedIdentityKeyVault(VAULT, platform, {"AZURE_CLIENT_ID": "1111-2222"})
    assert vault("k") == "v"
    request = platform.requests[0]
    assert request.full_url.startswith("http://169.254.169.254/metadata/identity/oauth2/token?")
    assert request.get_header("Metadata") == "true" and "client_id=1111-2222" in request.full_url


def test_the_token_is_reused_until_it_is_about_to_expire() -> None:
    platform = FakePlatform({"a": "1", "b": "2"})
    vault = ManagedIdentityKeyVault(VAULT, platform, APP_SERVICE_ENV)
    vault("a")
    vault("b")
    assert sum("/secrets/" not in r.full_url for r in platform.requests) == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://jeevora-kv.vault.azure.net",
        "https://evil.example.com",
        "https://jeevora-kv.vault.azure.net.evil.com",
        "https://evil.com/jeevora-kv.vault.azure.net",
        "https://vault.azure.net",
        "https://jeevora-kv.vault.azure.net:8443",
        "https://jeevora-kv.vault.azure.net/secrets",
        "https://user@jeevora-kv.vault.azure.net@evil.com",
        "",
    ],
)
def test_a_vault_url_that_is_not_a_key_vault_never_receives_a_token(url: str) -> None:
    with pytest.raises(ConfigurationError, match="KEYVAULT_URL"):
        ManagedIdentityKeyVault(url, FakePlatform({}), APP_SERVICE_ENV)


def test_failures_name_the_cause_but_never_a_token_or_a_value() -> None:
    platform = FakePlatform({}, token="super-secret-token")
    vault = ManagedIdentityKeyVault(VAULT, platform, APP_SERVICE_ENV)
    with pytest.raises(ConfigurationError) as missing:
        vault("absent")
    assert "super-secret-token" not in str(missing.value) and "absent" in str(missing.value)
    with pytest.raises(ConfigurationError, match="secret name"):
        vault("../../etc/passwd")


def test_settings_are_filled_from_the_vault_and_remember_it() -> None:
    settings = Settings(
        _env_file=None,
        environment="production",
        keyvault_url=VAULT,
        keyvault_secrets={"database_url": "db-url", "audit_chain_key": "audit-key"},
    )
    values = {"db-url": "postgresql+psycopg://app:pw@db/jeevora", "audit-key": "a" * 48}
    resolved = resolve_keyvault_secrets(settings, values.__getitem__)
    assert resolved.database_url == values["db-url"]
    assert isinstance(resolved.audit_chain_key, SecretStr) and resolved.audit_chain_key.get_secret_value() == "a" * 48
    assert resolved.keyvault_resolved == {"database_url", "audit_chain_key"}
    assert "a" * 48 not in repr(resolved)


def test_only_known_secret_settings_can_come_from_the_vault() -> None:
    settings = Settings(_env_file=None, keyvault_url=VAULT, keyvault_secrets={"oidc_issuer": "x"})
    with pytest.raises(ConfigurationError, match="unknown settings"):
        resolve_keyvault_secrets(settings, lambda _: "v")
    needs_url = Settings(_env_file=None, keyvault_secrets={"database_url": "x"})
    with pytest.raises(ConfigurationError, match="KEYVAULT_URL"):
        resolve_keyvault_secrets(needs_url)
    assert resolve_keyvault_secrets(Settings(_env_file=None)).keyvault_resolved == frozenset()


def test_production_refuses_a_secret_from_a_plain_environment_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    production_settings().validate_for_environment()  # control: fine without it
    monkeypatch.setenv("JEEVORA_DATABASE_URL", "postgresql+psycopg://app:pw@db/jeevora")
    with pytest.raises(ConfigurationError, match="JEEVORA_DATABASE_URL.*plain environment variable"):
        production_settings().validate_for_environment()


def test_a_plain_secret_is_accepted_when_it_came_from_the_vault_or_is_explicitly_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JEEVORA_DATABASE_URL", "postgresql+psycopg://app:pw@db/jeevora")
    production_settings(keyvault_resolved=frozenset({"database_url"})).validate_for_environment()
    production_settings(allow_env_secrets=True).validate_for_environment()


def test_a_secret_in_a_dotenv_file_counts_as_plain(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("JEEVORA_AUDIT_CHAIN_KEY=" + "k" * 40 + "\nJEEVORA_LOG_LEVEL=INFO\n")
    assert plain_secret_sources(env) == {"audit_chain_key"}
    assert plain_secret_sources(tmp_path / "missing.env") == set()


@pytest.mark.parametrize("key", [None, "short"])
def test_production_needs_a_real_audit_chain_key(key: str | None) -> None:
    with pytest.raises(ConfigurationError, match="AUDIT_CHAIN_KEY"):
        production_settings(audit_chain_key=key).validate_for_environment()


def test_the_development_audit_key_is_used_only_outside_production() -> None:
    from jeevora.infrastructure.audit_chain import DEV_KEY

    assert Settings(_env_file=None).audit_key_bytes == DEV_KEY
    assert production_settings().audit_key_bytes == b"k" * 40


def test_a_configuration_check_before_the_vault_is_reachable_accepts_pending_secrets() -> None:
    """`just prod-config` runs without the managed identity: secrets named for the vault count as provided."""
    pending = production_settings(
        database_url="sqlite:///./placeholder.db",
        audit_chain_key=None,
        keyvault_url=VAULT,
        keyvault_secrets={"database_url": "db-url", "audit_chain_key": "audit-key"},
    )
    pending.validate_for_environment()
    with pytest.raises(ConfigurationError, match="PostgreSQL"):
        production_settings(database_url="sqlite:///./placeholder.db").validate_for_environment()
