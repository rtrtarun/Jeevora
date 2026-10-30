from fastapi import APIRouter, Request

from jeevora.camel import CamelModel
from jeevora.runtime import Runtime

router = APIRouter(prefix="/auth", tags=["auth"])


class AuthConfig(CamelModel):
    mode: str
    issuer: str | None = None
    audience: str | None = None
    client_id: str | None = None
    scopes: str | None = None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    end_session_endpoint: str | None = None


@router.get("/config", response_model=AuthConfig, response_model_exclude_none=True)
def auth_config(request: Request) -> AuthConfig:
    """Public sign-in settings for the web app. Contains no secrets: a browser client is a public client."""
    rt: Runtime = request.app.state.runtime
    cfg = rt.settings
    if cfg.auth_mode != "oidc":
        return AuthConfig(mode="demo")
    return AuthConfig(
        mode="oidc",
        issuer=cfg.oidc_issuer,
        audience=cfg.oidc_audience,
        client_id=cfg.oidc_client_id,
        scopes=cfg.oidc_scopes,
        authorization_endpoint=cfg.oidc_authorization_endpoint,
        token_endpoint=cfg.oidc_token_endpoint,
        end_session_endpoint=cfg.oidc_end_session_endpoint,
    )
