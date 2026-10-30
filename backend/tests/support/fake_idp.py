"""A tiny OAuth2 / OIDC provider for tests and local development. Never ship or deploy this.

Implements discovery, JWKS, the authorization endpoint (auto-approves, or lists users to pick from), and the token
endpoint for `authorization_code` with PKCE (S256) and `client_credentials`. Tokens are RS256 JWTs.
"""

import base64
import hashlib
import html
import os
import secrets
import time
import uuid
from typing import Any
from urllib.parse import urlencode

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from jwt.algorithms import RSAAlgorithm

DEMO_USERS: dict[str, list[str]] = {
    "coordinator1": ["COORDINATOR"],
    "coordinator2": ["COORDINATOR"],
    "clinician1": ["CLINICIAN"],
    "clinician2": ["CLINICIAN"],
    "admin1": ["ADMIN"],
    "auditor1": ["AUDITOR"],
}

WEB_CLIENT = "jeevora-web"
SERVICE_CLIENT = "integration1"
SERVICE_SECRET = "integration-secret"  # noqa: S105 - test/dev credential


def create_idp(
    issuer: str,
    audience: str = "jeevora-api",
    redirect_uris: tuple[str, ...] = ("http://localhost:5173/",),
    token_ttl: int = 300,
) -> FastAPI:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    kid = "dev-key-1"
    jwk: dict[str, Any] = {
        **RSAAlgorithm.to_jwk(key.public_key(), as_dict=True),
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
    }
    codes: dict[str, dict[str, Any]] = {}
    app = FastAPI(title="fake idp", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    app.state.issued = []

    def mint(sub: str, username: str, roles: list[str], ttl: int | None = None) -> str:
        now = int(time.time())
        claims = {
            "iss": issuer, "aud": audience, "sub": sub, "preferred_username": username, "name": username,
            "roles": roles, "iat": now, "exp": now + (token_ttl if ttl is None else ttl), "jti": str(uuid.uuid4()),
        }  # fmt: skip
        app.state.issued.append(claims)
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})

    app.state.mint = mint

    @app.get("/.well-known/openid-configuration")
    def discovery() -> dict[str, Any]:
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "jwks_uri": f"{issuer}/jwks.json",
            "end_session_endpoint": f"{issuer}/logout",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "client_credentials"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_basic", "client_secret_post"],
            "id_token_signing_alg_values_supported": ["RS256"],
        }

    @app.get("/jwks.json")
    def jwks() -> dict[str, Any]:
        return {"keys": [jwk]}

    @app.get("/authorize", response_model=None)
    def authorize(
        client_id: str,
        redirect_uri: str,
        response_type: str,
        state: str = "",
        code_challenge: str = "",
        code_challenge_method: str = "",
        login_hint: str = "",
        scope: str = "",
    ) -> Response:
        if client_id != WEB_CLIENT or redirect_uri not in redirect_uris or response_type != "code":
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        if not code_challenge or code_challenge_method != "S256":
            return JSONResponse(
                {"error": "invalid_request", "error_description": "PKCE S256 required"}, status_code=400
            )
        if login_hint not in DEMO_USERS:
            base = {
                "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "state": state,
                "code_challenge": code_challenge, "code_challenge_method": "S256", "scope": scope,
            }  # fmt: skip
            links = "".join(
                f'<li><a href="/authorize?{html.escape(urlencode({**base, "login_hint": u}))}">{u}</a>'
                f" ({', '.join(r)})</li>"
                for u, r in DEMO_USERS.items()
            )
            return HTMLResponse(f"<h1>Dev identity provider</h1><p>Sign in as:</p><ul>{links}</ul>")
        code = secrets.token_urlsafe(24)
        codes[code] = {
            "user": login_hint, "challenge": code_challenge, "redirect_uri": redirect_uri, "client_id": client_id,
            "exp": time.time() + 60,
        }  # fmt: skip
        return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=302)

    @app.post("/token")
    async def token(
        request: Request,
        grant_type: str = Form(...),
        code: str = Form(""),
        redirect_uri: str = Form(""),
        client_id: str = Form(""),
        code_verifier: str = Form(""),
        client_secret: str = Form(""),
    ) -> JSONResponse:
        if grant_type == "authorization_code":
            entry = codes.pop(code, None)  # single use
            if entry is None or entry["exp"] < time.time():
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            digest = hashlib.sha256(code_verifier.encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if (
                not secrets.compare_digest(challenge, entry["challenge"])
                or redirect_uri != entry["redirect_uri"]
                or client_id != entry["client_id"]
            ):
                return JSONResponse(
                    {"error": "invalid_grant", "error_description": "PKCE or redirect mismatch"}, status_code=400
                )
            user = entry["user"]
            access = mint(user, user, DEMO_USERS[user])
            return JSONResponse({"access_token": access, "token_type": "Bearer", "expires_in": token_ttl})
        if grant_type == "client_credentials":
            cid, secret = client_id, client_secret
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("basic "):
                cid, _, secret = base64.b64decode(auth[6:]).decode().partition(":")
            if cid != SERVICE_CLIENT or not secrets.compare_digest(secret, SERVICE_SECRET):
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            access = mint(cid, cid, ["INTEGRATION"])
            return JSONResponse({"access_token": access, "token_type": "Bearer", "expires_in": token_ttl})
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

    @app.get("/logout", response_model=None)
    def logout(post_logout_redirect_uri: str = "") -> Response:
        if post_logout_redirect_uri in redirect_uris:
            return RedirectResponse(post_logout_redirect_uri, status_code=302)
        return HTMLResponse("<p>Signed out.</p>")

    return app


def main() -> None:
    """`just dev-idp`: serves http://localhost:9000 for the web app and API running in local OIDC mode.

    Binds to 127.0.0.1 unless IDP_HOST says otherwise (a containerised API needs 0.0.0.0; it signs in anyone
    who can reach the port, so use that only on a trusted network).
    """
    issuer = "http://localhost:9000"
    uvicorn.run(create_idp(issuer), host=os.environ.get("IDP_HOST", "127.0.0.1"), port=9000, log_level="info")


if __name__ == "__main__":
    main()
