import { useState } from 'react';
import { api, setCredentials } from '../api/client';
import type { Me } from '../api/types';
import { beginLogin, type AuthConfig } from '../auth/oidc';
import { ErrorNote } from '../components/ui';

interface TestAccount { email: string; password: string; role: string }

// Local test accounts come from frontend/.env.local (gitignored); nothing is shown when it is absent.
function loadTestAccounts(): TestAccount[] {
  try {
    return JSON.parse(import.meta.env.VITE_TEST_ACCOUNTS ?? '[]') as TestAccount[];
  } catch {
    return [];
  }
}
const TEST_ACCOUNTS = loadTestAccounts();

const DEMO_USERS: { username: string; hint: string }[] = [
  { username: 'coordinator1', hint: 'Coordinator — works queues, drafts, referrals' },
  { username: 'clinician1', hint: 'Clinician — records decisions, closes cases' },
  { username: 'admin1', hint: 'Administrator — assigns, runs gap detection' },
  { username: 'auditor1', hint: 'Auditor — read-only incl. audit trail' },
];

export function Login({ cfg, notice, onLogin }: { cfg: AuthConfig | null; notice: string | null; onLogin: (me: Me) => void }) {
  const [username, setUsername] = useState('coordinator1');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(notice);
  const [busy, setBusy] = useState(false);

  async function startOAuth() {
    if (!cfg) return;
    setBusy(true);
    setError(null);
    try {
      await beginLogin(cfg);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start sign-in');
      setBusy(false);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setCredentials(username, password);
      onLogin(await api.me());
    } catch {
      setError('Sign-in failed. Check the username and password.');
    } finally {
      setBusy(false);
    }
  }

  if (cfg?.mode === 'oidc') {
    return (
      <main className="login">
        <h1>Jeevora</h1>
        <p className="muted">Care-loop orchestration for actionable screening results.</p>
        <div className="alert warn">Synthetic data only. No real patient data.</div>
        <section className="card">
          <p>Sign in with your organisation account.</p>
          <ErrorNote error={error} />
          <button className="primary" disabled={busy} onClick={startOAuth}>{busy ? 'Redirecting…' : 'Sign in'}</button>
        </section>
        {TEST_ACCOUNTS.length > 0 && (
          <section className="card">
            <p><strong>Test accounts</strong> <span className="muted small">(local only, enter them on the next screen)</span></p>
            <ul>
              {TEST_ACCOUNTS.map((a) => (
                <li key={a.email}>
                  <code>{a.email}</code> / <code>{a.password}</code> <span className="muted small">{a.role}</span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </main>
    );
  }

  return (
    <main className="login">
      <h1>Jeevora</h1>
      <p className="muted">Care-loop orchestration for actionable screening results.</p>
      <div className="alert warn">
        Prototype with <strong>synthetic data only</strong>. No real patient data. Sign-in is a placeholder, not the
        production identity provider.
      </div>
      <form onSubmit={submit} className="card">
        <label>
          Demo user
          <select value={username} onChange={(e) => setUsername(e.target.value)}>
            {DEMO_USERS.map((u) => (
              <option key={u.username} value={u.username}>{u.username} — {u.hint}</option>
            ))}
          </select>
        </label>
        <label>
          Password
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
        </label>
        <p className="muted small">The demo password is set by <code>JEEVORA_DEMO_PASSWORD</code> (default in the README).</p>
        <ErrorNote error={error} />
        <button className="primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
      </form>
    </main>
  );
}
