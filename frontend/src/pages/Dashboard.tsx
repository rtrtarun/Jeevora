import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client';
import type { Analytics, CaseFilters, CaseView, Me, OperationsStatus, Queue, Team } from '../api/types';
import { ErrorNote, StatusBadge, label, messageOf, relative } from '../components/ui';

const QUEUES: { key: Queue; title: string }[] = [
  { key: 'OPEN', title: 'All open' },
  { key: 'UNASSIGNED', title: 'Unassigned' },
  { key: 'OVERDUE', title: 'Overdue' },
  { key: 'DUE_SOON', title: 'Due soon' },
  { key: 'EXCEPTION', title: 'Failed / rejected / stalled' },
  { key: 'APPOINTMENT_MISSED', title: 'Appointment missed' },
  { key: 'HUMAN_REVIEW', title: 'Human review' },
  { key: 'BLOCKED_FROM_CLOSURE', title: 'Blocked from closure' },
  { key: 'INTEGRATION_FAILURE', title: 'Integration failure' },
  { key: 'OUTREACH', title: 'Needs outreach' },
  { key: 'ESCALATED', title: 'Escalated' },
  { key: 'ALL', title: 'Everything' },
];

interface SavedView { name: string; queue: Queue; filters: CaseFilters }
const VIEWS_KEY = 'jeevora.savedViews';

function loadViews(): SavedView[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(VIEWS_KEY) ?? '[]');
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

export function Dashboard({ me }: { me: Me }) {
  const [queue, setQueue] = useState<Queue>('OPEN');
  const [filters, setFilters] = useState<CaseFilters>({ sort: 'due' });
  const [teams, setTeams] = useState<Team[]>([]);
  const [views, setViews] = useState<SavedView[]>(loadViews);
  const [viewName, setViewName] = useState('');
  const [ops, setOps] = useState<OperationsStatus | null>(null);
  const [cases, setCases] = useState<CaseView[]>([]);
  const [stats, setStats] = useState<Analytics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [patientId, setPatientId] = useState('');

  const canCreate = me.roles.includes('COORDINATOR') || me.roles.includes('ADMIN');
  const isAdmin = me.roles.includes('ADMIN');

  const load = useCallback(async () => {
    try {
      const [page, summary] = await Promise.all([api.listCases(queue, 0, 50, filters), api.analytics()]);
      setCases(page.items);
      setStats(summary);
      setError(null);
    } catch (e) {
      setError(messageOf(e));
    }
  }, [queue, filters]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => { api.teams().then(setTeams).catch(() => setTeams([])); }, []);
  useEffect(() => {
    if (isAdmin) api.operationsStatus().then(setOps).catch(() => setOps(null));
  }, [isAdmin]);

  function setFilter<K extends keyof CaseFilters>(key: K, value: CaseFilters[K]) {
    setFilters((f) => ({ ...f, [key]: value || undefined }));
  }

  function saveView(e: React.FormEvent) {
    e.preventDefault();
    const name = viewName.trim();
    if (!name) return;
    const next = [...views.filter((v) => v.name !== name), { name, queue, filters }].slice(-10);
    setViews(next);
    localStorage.setItem(VIEWS_KEY, JSON.stringify(next));
    setViewName('');
  }

  function applyView(name: string) {
    const v = views.find((x) => x.name === name);
    if (v) { setQueue(v.queue); setFilters(v.filters); }
  }

  function deleteView(name: string) {
    const next = views.filter((v) => v.name !== name);
    setViews(next);
    localStorage.setItem(VIEWS_KEY, JSON.stringify(next));
  }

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

      <div className="card inline" role="search">
        <label>Search<input value={filters.q ?? ''} maxLength={60} onChange={(e) => setFilter('q', e.target.value)} placeholder="patient, category, source" /></label>
        <label>Team
          <select value={filters.team ?? ''} onChange={(e) => setFilter('team', e.target.value)}>
            <option value="">Any</option>
            {teams.map((t) => <option key={t.code} value={t.code}>{t.name}</option>)}
          </select>
        </label>
        <label>Received from<input type="date" onChange={(e) => setFilter('receivedFrom', e.target.value ? `${e.target.value}T00:00:00Z` : undefined)} /></label>
        <label>Received to<input type="date" onChange={(e) => setFilter('receivedTo', e.target.value ? `${e.target.value}T23:59:59Z` : undefined)} /></label>
        <label>Order
          <select value={filters.sort ?? 'due'} onChange={(e) => setFilter('sort', e.target.value as CaseFilters['sort'])}>
            <option value="due">Soonest due</option>
            <option value="priority">Priority (escalated first)</option>
          </select>
        </label>
      </div>

      <form className="card inline" onSubmit={saveView}>
        <label>Saved views
          <select value="" onChange={(e) => applyView(e.target.value)}>
            <option value="">Choose…</option>
            {views.map((v) => <option key={v.name} value={v.name}>{v.name}</option>)}
          </select>
        </label>
        <label>Save current as<input value={viewName} maxLength={40} onChange={(e) => setViewName(e.target.value)} /></label>
        <button>Save view</button>
        {views.map((v) => <button type="button" key={v.name} aria-label={`Delete view ${v.name}`} onClick={() => deleteView(v.name)}>Delete {v.name}</button>)}
      </form>

      {isAdmin && ops && (
        <div className="card">
          <strong>Workers and escalations</strong>
          <p className="muted small">
            {ops.healthy ? 'Healthy' : 'Needs attention'}: {ops.workers.length} worker(s), {ops.deadLetters} dead-lettered event(s)
            {ops.problems.length > 0 && ` — ${ops.problems.join('; ')}`}
          </p>
          <ul>
            {ops.workers.map((w) => <li key={w.workerId}>{w.workerId}: {w.stale ? 'stalled' : 'alive'}, last beat {Math.round(w.secondsSinceBeat)} s ago, {w.loops} loops</li>)}
          </ul>
          <button onClick={() => setQueue('ESCALATED')}>Show escalated cases</button>
        </div>
      )}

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
