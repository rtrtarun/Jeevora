import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client';
import type { Analytics, CaseView, Me, Queue } from '../api/types';
import { ErrorNote, StatusBadge, label, messageOf, relative } from '../components/ui';

const QUEUES: { key: Queue; title: string }[] = [
  { key: 'OPEN', title: 'All open' },
  { key: 'UNASSIGNED', title: 'Unassigned' },
  { key: 'OVERDUE', title: 'Overdue' },
  { key: 'EXCEPTION', title: 'Failed / rejected / stalled' },
  { key: 'ALL', title: 'Everything' },
];

export function Dashboard({ me }: { me: Me }) {
  const [queue, setQueue] = useState<Queue>('OPEN');
  const [cases, setCases] = useState<CaseView[]>([]);
  const [stats, setStats] = useState<Analytics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [patientId, setPatientId] = useState('');

  const canCreate = me.roles.includes('COORDINATOR') || me.roles.includes('ADMIN');
  const isAdmin = me.roles.includes('ADMIN');

  const load = useCallback(async () => {
    try {
      const [page, summary] = await Promise.all([api.listCases(queue), api.analytics()]);
      setCases(page.items);
      setStats(summary);
      setError(null);
    } catch (e) {
      setError(messageOf(e));
    }
  }, [queue]);

  useEffect(() => { void load(); }, [load]);

  async function createCase(e: React.FormEvent) {
    e.preventDefault();
    try {
      const created = await api.createCase(patientId.trim().toUpperCase(), 'ACTIONABLE_RESULT_A');
      window.location.hash = `#/cases/${created.id}`;
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function runGap() {
    try {
      const r = await api.runGapDetection();
      setNote(`Gap detection: ${r.evaluated} evaluated, ${r.stateChanges} escalated, ${r.raised} raised, ${r.resolved} resolved.`);
      await load();
    } catch (err) {
      setError(messageOf(err));
    }
  }

  return (
    <section>
      <div className="row between">
        <h2>Operations dashboard</h2>
        {isAdmin && <button onClick={runGap}>Run gap detection now</button>}
      </div>
      <ErrorNote error={error} />
      {note && <div className="alert info">{note}</div>}

      {stats && (
        <div className="tiles">
          <Tile title="Open cases" value={stats.openCases} />
          <Tile title="Overdue" value={stats.overdue} tone={stats.overdue ? 'bad' : ''} />
          <Tile title="Unassigned" value={stats.unassigned} tone={stats.unassigned ? 'bad' : ''} />
          <Tile title="Failed / rejected / stalled" value={stats.exceptions} tone={stats.exceptions ? 'bad' : ''} />
          <Tile title="Closed" value={stats.closedCases} />
        </div>
      )}

      {canCreate && (
        <form className="card inline" onSubmit={createCase}>
          <label>
            New synthetic result
            <input value={patientId} onChange={(e) => setPatientId(e.target.value)} placeholder="SYN-2001" pattern="SYN-[A-Za-z0-9-]{3,40}" required />
          </label>
          <button className="primary">Create case</button>
        </form>
      )}

      <div className="tabs" role="tablist">
        {QUEUES.map((q) => (
          <button key={q.key} role="tab" aria-selected={queue === q.key} className={queue === q.key ? 'active' : ''} onClick={() => setQueue(q.key)}>
            {q.title}
          </button>
        ))}
      </div>

      <table>
        <thead>
          <tr><th>Case</th><th>Status</th><th>Owner</th><th>Next action</th><th>Due</th><th>Flags</th></tr>
        </thead>
        <tbody>
          {cases.map((c) => (
            <tr key={c.id} className={c.overdue ? 'overdue' : ''}>
              <td><a href={`#/cases/${c.id}`}>{c.syntheticPatientId}</a></td>
              <td><StatusBadge status={c.status} /></td>
              <td>{c.ownerId ?? <em>unassigned</em>}</td>
              <td>{c.nextActionType ? label(c.nextActionType) : '—'}</td>
              <td>{c.closureStatus === 'CLOSED' ? '—' : relative(c.nextActionDueAt)}</td>
              <td>{c.flagReasons.map((f) => <span key={f} className="flag">{f}</span>)}</td>
            </tr>
          ))}
          {cases.length === 0 && <tr><td colSpan={6} className="muted">No cases in this queue.</td></tr>}
        </tbody>
      </table>
    </section>
  );
}

function Tile({ title, value, tone = '' }: { title: string; value: number; tone?: string }) {
  return (
    <div className={`tile ${tone}`}>
      <div className="value">{value}</div>
      <div className="muted small">{title}</div>
    </div>
  );
}
