/**
 * Auth0 post-login and client-credentials Action for Jeevora (plan item P1.10).
 *
 * Adds the namespaced claims the API reads from the ACCESS token (Auth0 drops un-namespaced custom claims):
 *   <namespace>username   who the person is (the e-mail address, or the client id for a service)
 *   <namespace>roles      Jeevora roles from the user's Auth0 roles: COORDINATOR, CLINICIAN, ADMIN, AUDITOR, INTEGRATION
 *   <namespace>org        the organisation code the user belongs to (organization.code in Jeevora)
 *
 * The namespace is configured as the Action secret NAMESPACE (e.g. https://jeevora.example.org/) and must match
 * JEEVORA_OIDC_ROLES_CLAIM / JEEVORA_OIDC_USERNAME_CLAIM / JEEVORA_OIDC_ORG_CLAIM on the API.
 *
 * Joiner/leaver control lives here and in Auth0 itself:
 *   - joiner: the user gets roles from the Auth0 Roles assigned by an administrator, and an organisation from
 *     `app_metadata.jeevora_org`. A user with no organisation or no role cannot sign in at all.
 *   - leaver: block the user in Auth0 (no new tokens) and call POST /api/v1/users/{username}/deactivate (the API
 *     then refuses the user's still-valid tokens at once). See infra/auth0/README.md.
 */

const KNOWN_ROLES = new Set(['COORDINATOR', 'CLINICIAN', 'ADMIN', 'AUDITOR', 'INTEGRATION']);

function jeevoraRoles(names) {
  return (names || []).map((r) => String(r).toUpperCase()).filter((r) => KNOWN_ROLES.has(r));
}

exports.onExecutePostLogin = async (event, api) => {
  const ns = event.secrets.NAMESPACE;
  const org = event.user.app_metadata && event.user.app_metadata.jeevora_org;
  const roles = jeevoraRoles(event.authorization && event.authorization.roles);

  if (!org) {
    api.access.deny('This account has not been assigned to an organisation. Ask your administrator.');
    return;
  }
  if (roles.length === 0) {
    api.access.deny('This account has no Jeevora role. Ask your administrator.');
    return;
  }
  // Synthetic-data prototype: refuse accounts that have not verified their e-mail address.
  if (event.user.email_verified === false) {
    api.access.deny('Verify your e-mail address before signing in.');
    return;
  }

  api.accessToken.setCustomClaim(`${ns}username`, event.user.email || event.user.user_id);
  api.accessToken.setCustomClaim(`${ns}roles`, roles);
  api.accessToken.setCustomClaim(`${ns}org`, String(org).toLowerCase());
};

/**
 * Machine-to-machine tokens (result feeds, referral systems). The organisation and role are fixed on the Auth0
 * client's metadata (jeevora_org, jeevora_roles), so a service can only ever act for the organisation it was set up for.
 */
exports.onExecuteCredentialsExchange = async (event, api) => {
  const ns = event.secrets.NAMESPACE;
  // Tokens for any other API (notably the Auth0 Management API used by the deploy CLI) are none of our business.
  const audience = event.secrets.API_IDENTIFIER;
  const requested = event.resource_server && event.resource_server.identifier;
  if (audience && requested && requested !== audience) {
    return;
  }
  const meta = (event.client && event.client.metadata) || {};
  const org = meta.jeevora_org;
  const roles = jeevoraRoles(String(meta.jeevora_roles || '').split(','));
  if (!org || roles.length === 0) {
    api.access.deny('invalid_client', 'This client is not configured for Jeevora.');
    return;
  }
  api.accessToken.setCustomClaim(`${ns}username`, event.client.client_id);
  api.accessToken.setCustomClaim(`${ns}roles`, roles);
  api.accessToken.setCustomClaim(`${ns}org`, String(org).toLowerCase());
};
