# Auth0 identity setup (plan item P1.10)

Configuration as code for the Auth0 tenant, the claim-adding Action and the joiner/leaver process. **Status:** the
Action is unit-tested (`node --test infra/auth0/actions/add-jeevora-claims.test.js`), `scripts/verify_oidc.py` is proven
against the repository's local dev identity provider, and the API side (claim-to-organisation mapping, user
deactivation) is covered by `backend/tests/integration/test_identity.py`. **It is applied to the development tenant
`rtrtarun.us.auth0.com` (reported by the owner); the `verify_oidc.py` report and the browser sign-in result are not
recorded yet**: the remaining step is the run in [Closing B1 and B2](#closing-b1-and-b2).

## What is configured

| Piece | Where | Notes |
|---|---|---|
| API (resource server) | `tenant.yaml` | RS256, 5-minute access tokens |
| Web app (SPA) | `tenant.yaml` | Authorization Code + PKCE, no secret, no refresh token |
| Roles | `tenant.yaml` | `coordinator`, `clinician`, `admin`, `auditor`, `integration` |
| Claims | `actions/add-jeevora-claims.js` | `<ns>username`, `<ns>roles`, `<ns>org` on the access token |
| Machine clients | `tenant.yaml` | one per source system; organisation and role fixed in client metadata |

API settings that match: `JEEVORA_OIDC_ROLES_CLAIM=<ns>roles`, `JEEVORA_OIDC_USERNAME_CLAIM=<ns>username`,
`JEEVORA_OIDC_ORG_CLAIM=<ns>org`. With the organisation claim set, a token without a known organisation is refused
(`403 UNKNOWN_ORGANISATION`) and a token can never move an existing user to another organisation
(`403 ORGANISATION_MISMATCH`).

## Test accounts (local development tenant)

Dummy accounts for trying the sign-in locally against the development tenant `rtrtarun.us.auth0.com`
(API `http://localhost:8080`, web `http://localhost:5173`). Synthetic data only. Passwords are not kept in the
repository: set them in the Auth0 dashboard (Users) and keep them in your password manager.

| E-mail | Role | Expected result |
|---|---|---|
| `coordinator@jeevora.test` | coordinator | signs in; `GET /api/v1/me` shows `COORDINATOR` |
| `clinician@jeevora.test` | clinician | signs in as `CLINICIAN` |
| `admin@jeevora.test` | admin | signs in as `ADMIN` (teams, users, deactivation) |
| `norole@jeevora.test` | none | refused: "This account has no Jeevora role" |

To try it: start the stack in OIDC mode against the tenant (the API settings are listed under *What is configured*
and in step 4 below), open `http://localhost:5173`, click **Sign in** and enter an account on the Auth0 screen. On the
"Jeevora web" application make sure the **Username-Password-Authentication** connection is enabled.

## Joiner

1. In Auth0, create the user (or let them self-register if enabled) and **verify the e-mail address**.
2. Set `app_metadata.jeevora_org` to the organisation code (`organization.code`, e.g. `default`).
3. Assign one or more Auth0 Roles. The Action refuses sign-in for a user without an organisation or a Jeevora role.
4. First sign-in provisions the Jeevora user in that organisation. Add them to teams (`POST /api/v1/teams/{code}/members`).

## Leaver (same day)

1. **Auth0:** block the user (stops new tokens; existing access tokens last at most 5 minutes).
2. **Jeevora:** an administrator calls `POST /api/v1/users/{username}/deactivate`. From that moment the API refuses the
   user's still-valid tokens (`403 ACCOUNT_DISABLED`) and a later sign-in does not bring the account back. The response
   says how many open cases the user still owns.
3. **Reassign** those cases (`POST /api/v1/cases/{id}/assign`). Until then the worker raises each of them as
   *unassigned* (`R-UNASSIGNED`, "Owner is no longer active"), so nothing stalls silently.
4. Rotate any secret the person handled (machine clients, Key Vault access).

Mover: change the Auth0 Roles and, if the organisation changes, create a new account: a token cannot change an
existing user's organisation.

## Closing B1 and B2: step by step

Run these in order and send the output of steps 7 and 8 back so it can be recorded in
`docs/Jeevora_Architecture_and_Delivery.md` section 8 (sign-in evidence). Do not paste secrets anywhere.

**You need:** an Auth0 tenant, Node 18+ (`npm i -g auth0-deploy-cli`), a deployed API (`https://<host>`), and the API
configured as in `.env.production.example`.

1. **Deploy CLI credentials.** In the Auth0 dashboard create a *Machine to Machine* application "Jeevora deploy" and
   authorise it for the **Auth0 Management API** with these scopes: `read:clients create:clients update:clients`,
   `read:client_grants create:client_grants update:client_grants`, `read:resource_servers create:resource_servers
   update:resource_servers`, `read:roles create:roles update:roles`, `read:actions create:actions update:actions`,
   `read:triggers update:triggers`, `read:tenant_settings update:tenant_settings`. Export its credentials in your shell
   (not in a file): `export AUTH0_CLIENT_ID=... AUTH0_CLIENT_SECRET=...`.
2. **Configuration file.** `cp infra/auth0/config.example.json infra/auth0/config.json` and set `AUTH0_DOMAIN` and the
   three `AUTH0_KEYWORD_REPLACE_MAPPINGS` values: `API_IDENTIFIER` (the API audience, = `JEEVORA_OIDC_AUDIENCE`),
   `WEB_ORIGIN` (the public site), `ACTION_NAMESPACE` (= the prefix of the claim names, with a trailing slash).
   Leave `AUTH0_ALLOW_DELETE` false: the import then never removes anything it does not describe.
3. **Back up, then apply.**
   ```
   a0deploy export --config_file infra/auth0/config.json --format yaml --output_folder auth0-backup
   a0deploy import --config_file infra/auth0/config.json --input_file infra/auth0/tenant.yaml
   ```
   This file has not been applied to a real tenant before. If the import reports a schema error, fix the named key in
   `tenant.yaml` (Auth0 changes field names between CLI versions) and send me the error text; then run
   `a0deploy export` again and diff against `tenant.yaml`.
4. **API settings.** In the production environment set `JEEVORA_OIDC_ISSUER=https://<tenant>/`, `..._AUDIENCE`,
   `..._JWKS_URL=https://<tenant>/.well-known/jwks.json`, `..._CLIENT_ID` (the "Jeevora web" client id),
   `JEEVORA_OIDC_ROLES_CLAIM=<ns>roles`, `..._USERNAME_CLAIM=<ns>username`, `..._ORG_CLAIM=<ns>org`. Make sure an
   organisation row with the code you use exists (`default` does).
5. **Machine client secret and test users.** In the dashboard open "Jeevora result feed (example)" and copy its secret
   to your shell only. Create two test users, set `app_metadata` to `{"jeevora_org": "default"}`, verify their e-mail,
   assign the roles `coordinator` and `clinician`. Create a third user with an organisation but **no role**.
6. **Apply the secrets path** (see `infra/azure/README.md`) and run `just prod-config` on the host: it must print
   `configuration OK`.
7. **Scripted check of the machine identity** (never prints a token):
   ```
   OIDC_ISSUER=https://<tenant>/ OIDC_AUDIENCE=<API identifier> API_URL=https://<host> \
   CLIENT_ID=<result feed client id> CLIENT_SECRET=<its secret> \
   ORG_CLAIM=<ns>org EXPECT_ORG=default python3 scripts/verify_oidc.py
   ```
   Every line must say `ok`; send me the JSON report it prints.
8. **Browser check** (`B1`), on the production host: sign in as the coordinator; in the browser's network tab
   `GET /api/v1/me` must show `COORDINATOR`; sign in as the user with no role and confirm Auth0 refuses the login with
   "This account has no Jeevora role"; sign in as a user of another organisation (create a second organisation first)
   and confirm you cannot see the first organisation's cases; sign out. Tell me the date and what you saw.
9. **Leaver check.** Block a test user in Auth0 and call `POST /api/v1/users/<username>/deactivate` as an
   administrator; confirm their old token now gets `403 ACCOUNT_DISABLED`.

If a step fails, send me the error text (without secrets) and I will fix the configuration or the code.
