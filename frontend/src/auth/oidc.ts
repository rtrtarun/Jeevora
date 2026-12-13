// OAuth2 Authorization Code + PKCE for a public (browser) client. No client secret and no refresh token in the
// browser: the access token lives in memory only, and an expired session simply asks the user to sign in again.

export interface AuthConfig {
  mode: 'demo' | 'oidc';
  issuer?: string;
  audience?: string;
  clientId?: string;
  scopes?: string;
  authorizationEndpoint?: string;
  tokenEndpoint?: string;
  endSessionEndpoint?: string;
}

interface Endpoints { authorization: string; token: string; endSession?: string }
interface Pending { verifier: string; state: string }

const PENDING_KEY = 'jeevora.oauth.pending';

export async function loadAuthConfig(): Promise<AuthConfig> {
  if (import.meta.env.VITE_DEMO === 'true') return { mode: 'demo' };
  const res = await fetch('/api/v1/auth/config');
  if (!res.ok) throw new Error('Could not load sign-in configuration');
  return (await res.json()) as AuthConfig;
}

async function endpoints(cfg: AuthConfig): Promise<Endpoints> {
  if (cfg.authorizationEndpoint && cfg.tokenEndpoint) {
    return { authorization: cfg.authorizationEndpoint, token: cfg.tokenEndpoint, endSession: cfg.endSessionEndpoint };
  }
  if (!cfg.issuer) throw new Error('Sign-in is not configured');
  const res = await fetch(`${cfg.issuer.replace(/\/$/, '')}/.well-known/openid-configuration`);
  if (!res.ok) throw new Error('Identity provider discovery failed');
  const d = await res.json();
  return {
    authorization: cfg.authorizationEndpoint ?? d.authorization_endpoint,
    token: cfg.tokenEndpoint ?? d.token_endpoint,
    endSession: cfg.endSessionEndpoint ?? d.end_session_endpoint,
  };
}

function base64Url(bytes: Uint8Array): string {
  let s = '';
  bytes.forEach((b) => { s += String.fromCharCode(b); });
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function randomString(byteLength: number): string {
  return base64Url(crypto.getRandomValues(new Uint8Array(byteLength)));
}

async function challengeFor(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}

const redirectUri = () => `${window.location.origin}/`;

/** Redirects to the identity provider. The PKCE verifier stays in this tab's sessionStorage until the callback. */
export async function beginLogin(cfg: AuthConfig): Promise<void> {
  if (!cfg.clientId) throw new Error('Sign-in is not configured (client id missing)');
  const ep = await endpoints(cfg);
  const pending: Pending = { verifier: randomString(48), state: randomString(24) };
  sessionStorage.setItem(PENDING_KEY, JSON.stringify(pending));
  const url = new URL(ep.authorization);
  const params: Record<string, string> = {
    response_type: 'code',
    client_id: cfg.clientId,
    redirect_uri: redirectUri(),
    scope: cfg.scopes ?? 'openid profile',
    state: pending.state,
    code_challenge: await challengeFor(pending.verifier),
    code_challenge_method: 'S256',
  };
  // Auth0 and similar providers only issue a JWT access token for the API when the audience is requested.
  if (cfg.audience) params.audience = cfg.audience;
  url.search = new URLSearchParams(params).toString();
  window.location.assign(url.toString());
}

export interface Session { accessToken: string; expiresAt: number }

let callbackInFlight: Promise<Session | null> | null = null;

/** If the URL carries an authorization response, exchanges the code once and returns the session. */
export function completeLoginIfCallback(cfg: AuthConfig): Promise<Session | null> {
  const params = new URLSearchParams(window.location.search);
  if (!params.has('code') && !params.has('error')) return Promise.resolve(null);
  // React StrictMode runs effects twice in development; a code may only be redeemed once.
  callbackInFlight ??= redeem(cfg, params).finally(() => {
    window.history.replaceState({}, '', `${window.location.pathname}${window.location.hash}`);
  });
  return callbackInFlight;
}

async function redeem(cfg: AuthConfig, params: URLSearchParams): Promise<Session | null> {
  const raw = sessionStorage.getItem(PENDING_KEY);
  sessionStorage.removeItem(PENDING_KEY);
  if (params.get('error')) throw new Error(params.get('error_description') ?? params.get('error') ?? 'Sign-in failed');
  const pending = raw ? (JSON.parse(raw) as Pending) : null;
  if (!pending || params.get('state') !== pending.state) throw new Error('Sign-in response did not match the request');
  if (!cfg.clientId) throw new Error('Sign-in is not configured (client id missing)');
  const ep = await endpoints(cfg);
  const res = await fetch(ep.token, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      grant_type: 'authorization_code',
      code: params.get('code') ?? '',
      redirect_uri: redirectUri(),
      client_id: cfg.clientId,
      code_verifier: pending.verifier,
    }),
  });
  if (!res.ok) throw new Error('The identity provider rejected the sign-in');
  const body = await res.json();
  if (!body.access_token) throw new Error('The identity provider returned no access token');
  return { accessToken: body.access_token, expiresAt: Date.now() + (Number(body.expires_in) || 300) * 1000 };
}

/** Ends the local session; also ends the provider session when it advertises an end-session endpoint. */
export async function endSession(cfg: AuthConfig): Promise<void> {
  if (cfg.mode !== 'oidc') return;
  try {
    const ep = await endpoints(cfg);
    if (ep.endSession && cfg.clientId) {
      const url = new URL(ep.endSession);
      url.search = new URLSearchParams({ client_id: cfg.clientId, post_logout_redirect_uri: redirectUri() }).toString();
      window.location.assign(url.toString());
    }
  } catch {
    // Local sign-out has already happened; provider sign-out is best effort.
  }
}
