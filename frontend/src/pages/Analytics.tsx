import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { Analytics as Stats } from '../api/types';
import { ErrorNote, label, messageOf } from '../components/ui';

export function Analytics() {
  const [s, setS] = useState<Stats | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.analytics().then(setS).catch((e) => setError(messageOf(e)));
  }, []);

  if (!s) return <section><ErrorNote error={error} />{!error && <p>Loading…</p>}</section>;
  const max = Math.max(1, ...Object.values(s.byStatus));

  return (
    <section>
      <h2>Analytics &amp; closure report</h2>
      <div className="alert warn">{s.note}</div>

      <div className="tiles">
        <div className="tile"><div className="value">{s.totalCases}</div><div className="muted small">Cases</div></div>
        <div className="tile"><div className="value">{s.closedCases - s.closedWithOverride}</div><div className="muted small">Closed with evidence</div></div>
        <div className="tile"><div className="value">{s.closedWithOverride}</div><div className="muted small">Closed with override</div></div>
        <div className="tile"><div className="value">{s.closureBlockedAttempts}</div><div className="muted small">Closures blocked</div></div>
        <div className="tile"><div className="value">{s.referrals.acceptanceRate ?? '—'}{s.referrals.acceptanceRate != null && '%'}</div><div className="muted small">Referral acceptance</div></div>
      </div>

      <div className="grid">
        <div className="card">
          <h3>Cases by stage</h3>
          {Object.entries(s.byStatus).filter(([, n]) => n > 0).map(([k, n]) => (
            <div key={k} className="bar-row">
              <span className="bar-label">{label(k)}</span>
              <span className="bar" style={{ width: `${(n / max) * 100}%` }} />
              <span className="small">{n}</span>
            </div>
          ))}
        </div>
        <div>
          <div className="card">
            <h3>Referral loop</h3>
            <dl>
              <dt>Sent</dt><dd>{s.referrals.sent}</dd>
              <dt>Accepted</dt><dd>{s.referrals.accepted}</dd>
              <dt>Rejected</dt><dd>{s.referrals.rejected}</dd>
              <dt>Appointments attended</dt><dd>{s.referrals.appointmentsAttended}</dd>
              <dt>Outcomes received</dt><dd>{s.referrals.outcomesReceived}</dd>
            </dl>
          </div>
          <div className="card">
            <h3>Median hours from result received</h3>
            <dl>
              {Object.entries(s.medianHoursFromResult).map(([k, h]) => (<><dt key={`k${k}`}>{label(k)}</dt><dd key={`v${k}`}>{h} h</dd></>))}
            </dl>
          </div>
        </div>
      </div>
    </section>
  );
}
