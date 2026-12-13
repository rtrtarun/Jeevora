import { useEffect, useState } from 'react';
import { DEMO, api, clearCredentials, onUnauthorized, setBearerToken } from './api/client';
import type { Me } from './api/types';
import { completeLoginIfCallback, endSession, loadAuthConfig, type AuthConfig } from './auth/oidc';
import { Analytics } from './pages/Analytics';
import { CaseDetail } from './pages/CaseDetail';
import { Dashboard } from './pages/Dashboard';
import { Login } from './pages/Login';
import { ReviewWorkspace } from './pages/ReviewWorkspace';

function useHash(): string {
  const [hash, setHash] = useState(window.location.hash || '#/');
  useEffect(() => {
    const on = () => setHash(window.location.hash || '#/');
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  return hash;
}

export default function App() {
  const [cfg, setCfg] = useState<AuthConfig | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [booting, setBooting] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const hash = useHash();

  useEffect(() => {
    onUnauthorized(() => {
      setMe(null);
      setNotice('Your session has ended. Sign in again.');
    });
    (async () => {
      try {
        const c = await loadAuthConfig();
        setCfg(c);
        if (c.mode === 'oidc') {
          const session = await completeLoginIfCallback(c);
          if (session) {
            setBearerToken(session.accessToken, session.expiresAt);
            setMe(await api.me());
          }
        }
      } catch (e) {
        clearCredentials();
        setNotice(e instanceof Error ? e.message : 'Sign-in failed');
      } finally {
        setBooting(false);
      }
    })();
  }, []);

  if (booting) return <main className="login"><p className="muted">Loading…</p></main>;
  if (!me) return <Login cfg={cfg} notice={notice} onLogin={setMe} />;

  const caseMatch = hash.match(/^#\/cases\/([0-9a-f-]{36})$/i);
  const canReview = me.roles.includes('COORDINATOR') || me.roles.includes('CLINICIAN');

  let page;
  if (caseMatch) page = <CaseDetail key={caseMatch[1]} id={caseMatch[1]} me={me} />;
  else if (hash === '#/review' && canReview) page = <ReviewWorkspace />;
  else if (hash === '#/analytics') page = <Analytics />;
  else page = <Dashboard me={me} />;

  return (
    <>
      {DEMO && <div className="demo-banner">Static demo: synthetic data kept in your browser, nothing is sent anywhere. Reloading resets it.</div>}
      <header className="topbar">
        <strong className="brand">Jeevora</strong>
        <nav>
          <a href="#/">Dashboard</a>
          {canReview && <a href="#/review">Review</a>}
          <a href="#/analytics">Analytics</a>
        </nav>
        <span className="spacer" />
        <span className="banner">SYNTHETIC DATA ONLY</span>
        <span className="muted small">{me.username} ({me.roles.join(', ').toLowerCase()})</span>
        <button className="small" onClick={() => { clearCredentials(); setMe(null); window.location.hash = '#/'; if (cfg) void endSession(cfg); }}>Sign out</button>
      </header>
      <main className="content">{page}</main>
    </>
  );
}
