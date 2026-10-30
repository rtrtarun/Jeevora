import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client';
import type { CaseView, CommunicationView } from '../api/types';
import { ErrorNote, fmt, messageOf } from '../components/ui';

/** Human-in-the-loop workspace: nothing is sent until a reviewer approves. */
export function ReviewWorkspace() {
  const [drafts, setDrafts] = useState<CommunicationView[]>([]);
  const [cases, setCases] = useState<Record<string, CaseView>>({});
  const [selected, setSelected] = useState<string | null>(null);
  const [text, setText] = useState('');
  const [delivery, setDelivery] = useState<'DELIVERED' | 'FAILED'>('DELIVERED');
  const [reason, setReason] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const list = await api.drafts();
      setDrafts(list);
      const entries = await Promise.all(list.map(async (d) => [d.caseId, (await api.getCase(d.caseId)).caseView] as const));
      setCases(Object.fromEntries(entries));
      setError(null);
    } catch (e) {
      setError(messageOf(e));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const current = drafts.find((d) => d.id === selected) ?? null;
  useEffect(() => { if (current) setText(current.draftText); }, [current?.id, current?.draftText]); // eslint-disable-line react-hooks/exhaustive-deps

  async function run(fn: () => Promise<unknown>, success: string) {
    try {
      await fn();
      setNotice(success);
      setError(null);
      setSelected(null);
      setReason('');
      await load();
    } catch (e) {
      setNotice(null);
      setError(messageOf(e));
      await load();
    }
  }

  return (
    <section>
      <h2>Human review workspace</h2>
      <p className="muted">AI may draft; a person decides. Approving is the only way a message is sent, and the case state is re-checked at that moment.</p>
      <ErrorNote error={error} />
      {notice && <div className="alert info">{notice}</div>}

      <div className="grid review">
        <div className="card">
          <h3>Pending drafts ({drafts.length})</h3>
          {drafts.length === 0 && <p className="muted small">No drafts waiting. Generate one from a case in “Notification pending”.</p>}
          <ul className="list">
            {drafts.map((d) => (
              <li key={d.id}>
                <button className={`link ${selected === d.id ? 'active' : ''}`} onClick={() => setSelected(d.id)}>
                  {cases[d.caseId]?.syntheticPatientId ?? d.caseId.slice(0, 8)} · {d.approvalStatus.toLowerCase()}
                </button>
                <div className="muted small">{fmt(d.createdAt)}</div>
              </li>
            ))}
          </ul>
        </div>

        <div className="card">
          {!current && <p className="muted">Select a draft to review.</p>}
          {current && (
            <>
              <div className="row between">
                <h3>{cases[current.caseId]?.syntheticPatientId}</h3>
                <a href={`#/cases/${current.caseId}`}>Open case →</a>
              </div>
              <p className="badge info">AI-assisted · {current.generatedBy} · channel {current.channel} (simulated)</p>
              <label>
                Message text (edit before approving)
                <textarea rows={6} value={text} maxLength={2000} onChange={(e) => setText(e.target.value)} />
              </label>

              <h4>Supporting facts</h4>
              <ul>{current.supportingFacts.map((f, i) => <li key={i}>{f.text} <span className="muted small">(source event {f.sourceEventId?.slice(0, 8)})</span></li>)}</ul>
              {current.missingInformation.length > 0 && (
                <>
                  <h4>Missing information &amp; notices</h4>
                  <ul>{current.missingInformation.map((m) => <li key={m}>{m}</li>)}</ul>
                </>
              )}

              <div className="row wrap">
                <button disabled={text === current.draftText || !text.trim()} onClick={() => run(() => api.editDraft(current.id, text), 'Edit saved. Still needs approval.')}>Save edit</button>
                <label className="inline-label">Simulate delivery
                  <select value={delivery} onChange={(e) => setDelivery(e.target.value as 'DELIVERED' | 'FAILED')}>
                    <option value="DELIVERED">Delivered</option>
                    <option value="FAILED">Fails</option>
                  </select>
                </label>
                <button className="primary" disabled={text !== current.draftText} onClick={() => run(() => api.approveDraft(current.id, delivery), 'Approved and processed (simulated delivery).')}>
                  Approve &amp; send
                </button>
              </div>
              {text !== current.draftText && <p className="muted small">Save your edit before approving.</p>}
              <div className="row wrap">
                <input placeholder="Reason for rejecting" value={reason} onChange={(e) => setReason(e.target.value)} />
                <button disabled={!reason.trim()} onClick={() => run(() => api.rejectDraft(current.id, reason), 'Draft rejected; nothing was sent.')}>Reject</button>
              </div>
            </>
          )}
        </div>
      </div>
    </section>
  );
}
