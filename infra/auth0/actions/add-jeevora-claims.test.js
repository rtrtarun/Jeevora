// Run with: node --test infra/auth0/actions/add-jeevora-claims.test.js
const test = require('node:test');
const assert = require('node:assert');
const action = require('./add-jeevora-claims.js');

function harness(event) {
  const claims = {};
  let denied = null;
  const api = {
    accessToken: { setCustomClaim: (k, v) => { claims[k] = v; } },
    access: { deny: (...args) => { denied = args; } },
  };
  return { api, claims, denied: () => denied, event: { secrets: { NAMESPACE: 'https://j.example/' }, ...event } };
}

test('a user with an organisation and a role gets the three claims', async () => {
  const h = harness({
    user: { email: 'Dr.Lee@Example.org', user_id: 'auth0|1', email_verified: true, app_metadata: { jeevora_org: 'Org-B' } },
    authorization: { roles: ['clinician', 'some-other-role'] },
  });
  await action.onExecutePostLogin(h.event, h.api);
  assert.equal(h.denied(), null);
  assert.deepEqual(h.claims, {
    'https://j.example/username': 'Dr.Lee@Example.org',
    'https://j.example/roles': ['CLINICIAN'],
    'https://j.example/org': 'org-b',
  });
});

test('a user without an organisation, without a Jeevora role, or unverified cannot sign in', async () => {
  const cases = [
    { user: { email: 'a@b.c', app_metadata: {} }, authorization: { roles: ['admin'] } },
    { user: { email: 'a@b.c', app_metadata: { jeevora_org: 'x' } }, authorization: { roles: ['unknown'] } },
    { user: { email: 'a@b.c', email_verified: false, app_metadata: { jeevora_org: 'x' } }, authorization: { roles: ['admin'] } },
  ];
  for (const c of cases) {
    const h = harness(c);
    await action.onExecutePostLogin(h.event, h.api);
    assert.ok(h.denied(), JSON.stringify(c));
    assert.deepEqual(h.claims, {});
  }
});

test('a service client is bound to the organisation and role in its metadata', async () => {
  const h = harness({ client: { client_id: 'feed-1', metadata: { jeevora_org: 'default', jeevora_roles: 'integration' } } });
  await action.onExecuteCredentialsExchange(h.event, h.api);
  assert.equal(h.denied(), null);
  assert.deepEqual(h.claims, {
    'https://j.example/username': 'feed-1',
    'https://j.example/roles': ['INTEGRATION'],
    'https://j.example/org': 'default',
  });
});

test('a service client without Jeevora metadata gets no token', async () => {
  const h = harness({ client: { client_id: 'stray', metadata: {} } });
  await action.onExecuteCredentialsExchange(h.event, h.api);
  assert.ok(h.denied());
});

test('a token for another API (e.g. the Management API) is left alone', async () => {
  const h = harness({ client: { client_id: 'deploy', metadata: {} }, resource_server: { identifier: 'https://t.auth0.com/api/v2/' } });
  h.event.secrets.API_IDENTIFIER = 'http://localhost:8080';
  await action.onExecuteCredentialsExchange(h.event, h.api);
  assert.equal(h.denied(), null);
  assert.deepEqual(h.claims, {});
});
