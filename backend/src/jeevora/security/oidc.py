from typing import Any

import jwt
from jwt import PyJWKClient, PyJWKClientConnectionError, PyJWTError

from jeevora.config import Settings
from jeevora.domain.enums import Role
from jeevora.domain.errors import ApiError


class OidcVerifier:
    """Validates bearer access tokens issued by the configured OIDC identity provider.

    Signature, issuer, audience and expiry are always checked; only asymmetric algorithms are accepted.
    """

    def __init__(self, settings: Settings) -> None:
        assert settings.oidc_jwks_url and settings.oidc_issuer and settings.oidc_audience
        self._issuers = [settings.oidc_issuer.rstrip("/"), settings.oidc_issuer.rstrip("/") + "/"]  # Auth0 adds a slash
        self._audience = settings.oidc_audience
        self._algorithms = settings.oidc_algorithms
        self._roles_claim = settings.oidc_roles_claim
        self._username_claim = settings.oidc_username_claim
        self._org_claim = settings.oidc_org_claim
        self._jwks = PyJWKClient(settings.oidc_jwks_url, cache_keys=True, lifespan=3600, timeout=5)

    def verify(self, token: str) -> dict[str, Any]:
        try:
            key = self._jwks.get_signing_key_from_jwt(token).key
            return jwt.decode(
                token,
                key,
                algorithms=self._algorithms,
                audience=self._audience,
                issuer=self._issuers,
                leeway=30,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except PyJWKClientConnectionError as e:
            raise ApiError(503, "IDENTITY_PROVIDER_UNAVAILABLE", "Identity provider unavailable") from e
        except PyJWTError as e:
            raise ApiError(401, "UNAUTHENTICATED", "Authentication required") from e

    def identity(self, claims: dict[str, Any]) -> tuple[str, str, frozenset[Role]]:
        username = str(claims.get(self._username_claim) or claims["sub"])
        display = str(claims.get("name") or username)
        raw = claims.get(self._roles_claim) or []
        values = [raw] if isinstance(raw, str) else list(raw)
        roles = frozenset(Role(v.upper()) for v in values if isinstance(v, str) and v.upper() in Role.__members__)
        return username, display, roles

    @property
    def maps_organisations(self) -> bool:
        return self._org_claim is not None

    def organisation_code(self, claims: dict[str, Any]) -> str | None:
        """The organisation code the token names (`oidc_org_claim`), or None when the claim is absent or malformed."""
        if self._org_claim is None:
            return None
        value = claims.get(self._org_claim)
        return value.strip().lower() if isinstance(value, str) and value.strip() else None
