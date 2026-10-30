#!/usr/bin/env python3
"""End-to-end identity check against a real tenant and a deployed API (plan item P1.10).

Run it from any machine that can reach both; standard library only. It records WHAT was proven, never a token or a
secret, so its output can be attached to the delivery document as the sign-in evidence.

    OIDC_ISSUER=https://TENANT.eu.auth0.com/ \
    OIDC_AUDIENCE=https://api.jeevora.example.org \
    API_URL=https://jeevora.example.org \
    CLIENT_ID=... CLIENT_SECRET=... \
    [OIDC_TOKEN_URL=...] [EXPECT_ROLE=INTEGRATION] [ORG_CLAIM=https://jeevora.example.org/org] [EXPECT_ORG=default] \
    python3 scripts/verify_oidc.py

What it checks:
  1. discovery document and JWKS are reachable and publish an RS256 signing key
  2. the client-credentials exchange returns an access token for the API audience
  3. the token's issuer, audience, expiry and (if configured) organisation claim are what the API expects
  4. the API accepts the token (`/api/v1/me`) and reports the expected role
  5. the API refuses a missing token, a corrupted signature and a token for a different audience

The interactive web sign-in (Authorization Code with PKCE) cannot be scripted against Auth0 and is verified by hand:
see docs/ARCHITECTURE.md section 8.6. Exit status 0 only if every check passed.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if not value:
        sys.exit(f"Set {name}")
    return value


def _request(url: str, *, data: dict[str, str] | None = None, headers: dict[str, str] | None = None) -> tuple[int, Any]:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw) if raw else None
        except ValueError:
            return e.code, None


def _claims(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    return dict(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))))


def main() -> int:
    issuer = _env("OIDC_ISSUER").rstrip("/") + "/"
    audience = _env("OIDC_AUDIENCE")
    api = _env("API_URL").rstrip("/")
    client_id, client_secret = _env("CLIENT_ID"), _env("CLIENT_SECRET")
    expect_role = os.environ.get("EXPECT_ROLE", "INTEGRATION")
    org_claim, expect_org = os.environ.get("ORG_CLAIM"), os.environ.get("EXPECT_ORG")
    results: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str = "") -> bool:
        results.append({"check": name, "ok": ok, "detail": detail})
        print(f"{'ok  ' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}")
        return ok

    status, discovery = _request(issuer + ".well-known/openid-configuration")
    check("discovery document", status == 200 and discovery.get("issuer", "").rstrip("/") == issuer.rstrip("/"))
    jwks_uri = (discovery or {}).get("jwks_uri", issuer + ".well-known/jwks.json")
    status, jwks = _request(jwks_uri)
    algs = {k.get("alg") for k in (jwks or {}).get("keys", [])}
    check("JWKS publishes an RS256 key", status == 200 and "RS256" in algs, f"algorithms={sorted(a for a in algs if a)}")

    token_url = os.environ.get("OIDC_TOKEN_URL") or (discovery or {}).get("token_endpoint") or issuer + "oauth/token"
    form = {
        "grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret,
        "audience": audience,
    }  # fmt: skip
    status, tokens = _request(token_url, data=form)
    token = (tokens or {}).get("access_token", "")
    if not check("client-credentials exchange", status == 200 and bool(token), f"HTTP {status}"):
        return _finish(results, issuer, audience, api)

    claims = _claims(token)
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    check("token issuer", str(claims.get("iss", "")).rstrip("/") == issuer.rstrip("/"))
    check("token audience", audience in audiences)
    left = int(claims.get("exp", 0) - time.time())
    check("token is short-lived", 0 < left <= 3600, f"{left}s left")
    if org_claim:
        check("organisation claim", claims.get(org_claim) == expect_org, f"{org_claim}={claims.get(org_claim)!r}")

    auth = {"Authorization": f"Bearer {token}"}
    status, me = _request(api + "/api/v1/me", headers=auth)
    check("API accepts the token", status == 200, f"HTTP {status}")
    check("API reports the expected role", expect_role in ((me or {}).get("roles") or []), f"roles={(me or {}).get('roles')}")
    status, _ = _request(api + "/api/v1/me")
    check("API refuses a request without a token", status == 401, f"HTTP {status}")
    head, payload, signature = token.split(".")
    corrupted = ".".join([head, payload, signature[:-4] + ("AAAA" if not signature.endswith("AAAA") else "BBBB")])
    status, _ = _request(api + "/api/v1/me", headers={"Authorization": f"Bearer {corrupted}"})
    check("API refuses a corrupted signature", status == 401, f"HTTP {status}")
    other = {**claims, "aud": "https://someone-else.example"}
    forged = ".".join([head, base64.urlsafe_b64encode(json.dumps(other).encode()).rstrip(b"=").decode(), signature])
    status, _ = _request(api + "/api/v1/me", headers={"Authorization": f"Bearer {forged}"})
    check("API refuses a token edited for another audience", status == 401, f"HTTP {status}")
    return _finish(results, issuer, audience, api)


def _finish(results: list[dict[str, Any]], issuer: str, audience: str, api: str) -> int:
    ok = all(r["ok"] for r in results)
    print(
        json.dumps(
            {
                "verifiedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "issuer": issuer, "audience": audience,
                "api": api, "passed": ok, "checks": results,
            },
            indent=2,
        )  # fmt: skip
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
