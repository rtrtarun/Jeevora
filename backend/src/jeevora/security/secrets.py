"""Secrets from Azure Key Vault using the workload's managed identity (plan item P1.6).

No SDK and no stored credential: the process asks the platform's identity endpoint for a token and reads each secret
named in `JEEVORA_KEYVAULT_SECRETS` over HTTPS. Production refuses secrets that arrive as plain environment variables
(`Settings.validate_for_environment`), so a database password or audit key cannot sit in a deployment manifest.

The vault host is checked against the known Key Vault domains before any token is sent, so a mistyped or malicious
`JEEVORA_KEYVAULT_URL` cannot collect a token for another site.
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import SecretStr

from jeevora.config import SECRET_FIELDS, ConfigurationError, Settings

SecretFetcher = Callable[[str], str]

# vault host suffix -> token resource
_VAULT_CLOUDS = {
    ".vault.azure.net": "https://vault.azure.net",
    ".vault.azure.cn": "https://vault.azure.net",
    ".vault.usgovcloudapi.net": "https://vault.azure.net",
    ".vault.microsoftazure.de": "https://vault.azure.net",
}
_SECRET_NAME = re.compile(r"^[0-9A-Za-z-]{1,127}$")
_TIMEOUT_SECONDS = 5
_IMDS_URL = "http://169.254.169.254/metadata/identity/oauth2/token"

Opener = Callable[..., Any]


def _checked_vault_url(url: str) -> tuple[str, str]:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    resource = next((r for suffix, r in _VAULT_CLOUDS.items() if host.endswith(suffix) and host != suffix[1:]), None)
    if parsed.scheme != "https" or resource is None or parsed.port not in (None, 443) or parsed.path not in ("", "/"):
        raise ConfigurationError("JEEVORA_KEYVAULT_URL must be https://<vault-name>.vault.azure.net")
    return f"https://{host}", resource


class ManagedIdentityKeyVault:
    """Reads secrets with a managed-identity token (App Service, Container Apps and Functions, or the VM endpoint)."""

    def __init__(
        self, vault_url: str, opener: Opener = urllib.request.urlopen, env: Mapping[str, str] | None = None
    ) -> None:
        self._vault, self._resource = _checked_vault_url(vault_url)
        self._open = opener
        self._env = os.environ if env is None else env
        self._token: tuple[str, float] | None = None

    def __call__(self, name: str) -> str:
        if not _SECRET_NAME.match(name):
            raise ConfigurationError("A Key Vault secret name may only contain letters, digits and hyphens")
        request = urllib.request.Request(
            f"{self._vault}/secrets/{name}?api-version=7.4", headers={"Authorization": f"Bearer {self._access_token()}"}
        )
        value = self._get_json(request, f"read Key Vault secret '{name}'").get("value")
        if not isinstance(value, str) or not value:
            raise ConfigurationError(f"Key Vault secret '{name}' has no value")
        return value

    def _access_token(self) -> str:
        if self._token is not None and self._token[1] - time.monotonic() > 60:
            return self._token[0]
        client = self._env.get("AZURE_CLIENT_ID")  # selects a user-assigned identity when there is more than one
        endpoint, header = self._env.get("IDENTITY_ENDPOINT"), self._env.get("IDENTITY_HEADER")
        if endpoint and header:
            query = {"resource": self._resource, "api-version": "2019-08-01"}
            headers = {"X-IDENTITY-HEADER": header}
            base = endpoint
        else:
            query = {"resource": self._resource, "api-version": "2018-02-01"}
            headers = {"Metadata": "true"}
            base = _IMDS_URL
        if client:
            query["client_id"] = client
        request = urllib.request.Request(f"{base}?{urllib.parse.urlencode(query)}", headers=headers)
        body = self._get_json(request, "get a managed-identity token")
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise ConfigurationError("The managed-identity endpoint returned no access token")
        self._token = (token, time.monotonic() + float(body.get("expires_in", 300)))
        return token

    def _get_json(self, request: urllib.request.Request, what: str) -> dict[str, Any]:
        try:
            with self._open(request, timeout=_TIMEOUT_SECONDS) as response:
                body = json.load(response)
        except (urllib.error.URLError, OSError, ValueError) as e:
            # The cause is named by type only: URLs and bodies in the message could carry a token.
            raise ConfigurationError(f"Could not {what}: {type(e).__name__}") from None
        if not isinstance(body, dict):
            raise ConfigurationError(f"Could not {what}: unexpected response")
        return body


def resolve_keyvault_secrets(settings: Settings, fetcher: SecretFetcher | None = None) -> Settings:
    """Returns the settings with every secret listed in `keyvault_secrets` replaced by its Key Vault value."""
    mapping = settings.keyvault_secrets
    if not mapping:
        return settings
    unknown = sorted(set(mapping) - set(SECRET_FIELDS))
    if unknown:
        raise ConfigurationError(f"JEEVORA_KEYVAULT_SECRETS names unknown settings: {', '.join(unknown)}")
    if fetcher is None:
        if not settings.keyvault_url:
            raise ConfigurationError("JEEVORA_KEYVAULT_SECRETS needs JEEVORA_KEYVAULT_URL")
        fetcher = ManagedIdentityKeyVault(settings.keyvault_url)
    resolved: dict[str, Any] = {}
    for field, secret_name in mapping.items():
        value = fetcher(secret_name)
        resolved[field] = SecretStr(value) if field in ("audit_chain_key", "ai_api_key") else value
    return settings.model_copy(update={**resolved, "keyvault_resolved": frozenset(resolved)})
