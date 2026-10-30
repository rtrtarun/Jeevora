import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client';
import type {
  AiSummary, AuditView, CareDecision, CaseDetail as Detail, CaseStatus, ConsultationKind, DemoUser, EventView, Me,
  OwnershipEntry, Pathway, Team,
} from '../api/types';
import { ErrorNote, StatusBadge, fmt, label, messageOf, relative } from '../components/ui';

const RESUME_TARGETS: CaseStatus[] = [
  'NOTIFICATION_PENDING', 'ACKNOWLEDGEMENT_PENDING', 'CLINICAL_REVIEW_PENDING', 'APPOINTMENT_PENDING',
  'FOLLOW_UP_REQUIRED', 'CLOSURE_REVIEW_PENDING', 'CARE_DECISION_PENDING',
];
const REFERRAL_EVENTS = ['RECEIVED', 'INFO_REQUESTED', 'ACCEPTED', 'REJECTED', 'OUTCOME_RECEIVED'];
const CARE_DECISIONS: CareDecision[] = ['TREATMENT_PLAN', 'SURVEILLANCE_PLAN', 'NO_FURTHER_ACTION'];
const CONSULTATIONS: ConsultationKind[] = ['PATIENT_TO_CLINICIAN', 'CLINICIAN_TO_CLINICIAN'];

export function CaseDetail({ id, me }: { id: string; me: Me }) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [timeline, setTimeline] = useState<EventView[]>([]);
  const [audit, setAudit] = useState<AuditView[] | null>(null);
  const [users, setUsers] = useState<DemoUser[]>([]);
  const [summary, setSummary] = useState<AiSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [reference, setReference] = useState('');
  const [note, setNote] = useState('');
  const [decision, setDecision] = useState<Pathway>('REFERRAL');
  const [target, setTarget] = useState<CaseStatus>('CLINICAL_REVIEW_PENDING');
  const [provider, setProvider] = useState('PROVIDER-NORTH');
  const [owner, setOwner] = useState('');
  const [teamCode, setTeamCode] = useState('');
  const [teams, setTeams] = useState<Team[]>([]);
  const [history, setHistory] = useState<OwnershipEntry[]>([]);
  const [careDecision, setCareDecision] = useState<CareDecision>('SURVEILLANCE_PLAN');
  const [consultation, setConsultation] = useState<ConsultationKind>('CLINICIAN_TO_CLINICIAN');
  const [when, setWhen] = useState('');
  const [overrideReason, setOverrideReason] = useState('');

  const canAudit = me.roles.includes('AUDITOR') || me.roles.includes('ADMIN');
  const isStaff = me.roles.includes('COORDINATOR') || me.roles.includes('CLINICIAN');

  const load = useCallback(async () => {
    try {
      const [d, t, h] = await Promise.all([api.getCase(id), api.timeline(id), api.ownershipHistory(id)]);
      setDetail(d);
      setTimeline(t);
      setHistory(h);
      if (canAudit) setAudit(await api.audit(id));
      setError(null);
    } catch (e) {
      setError(messageOf(e));
    }
  }, [id, canAudit]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    api.users().then(setUsers).catch(() => setUsers([]));
    api.teams().then(setTeams).catch(() => setTeams([]));
  }, []);

  async function run(fn: () => Promise<unknown>, success?: string) {
    setNotice(null);
    try {
      await fn();
      if (success) setNotice(success);
      setError(null);
      setReference('');
      setNote('');
      await load();
    } catch (e) {
      setError(messageOf(e));
      await load();
    }
  }

  if (!detail) return <section><ErrorNote error={error} />{!error && <p>Loading…</p>}</section>;

  const c = detail.caseView;
  const v = c.version;
  const can = (a: string) => c.availableActions.includes(a);
  const act = (action: string, extra: object = {}) =>
    run(() => api.act(id, { action, expectedVersion: v, ...extra }), `${label(action)} recorded.`);

  return (
    <section>
      <p><a href="#/">← Dashboard</a></p>
      <div className="row between">
        <h2>{c.syntheticPatientId} <StatusBadge status={c.status} />{c.closureOutcome === 'CLOSED_WITH_OVERRIDE' && <span className="badge bad">Closed with override</span>}</h2>
        <span className="muted small">v{c.version} · {c.resultCategory} · {c.sourceSystem}</span>
      </div>
      <ErrorNote error={error} />
      {notice && <div className="alert info">{notice}</div>}

      <div className="grid">
        <div className="card">
          <h3>Accountability</h3>
          <dl>
            <dt>Owner</dt><dd>{c.ownerId ?? (c.ownerTeam ? <em>team queue</em> : <em>unassigned</em>)}</dd>
            <dt>Team</dt><dd>{c.ownerTeam ?? '—'}</dd>
            {c.escalationLevel > 0 && (<><dt>Escalation</dt><dd className="bad-text">Level {c.escalationLevel}</dd></>)}
            <dt>Next action</dt><dd>{c.nextActionType ? label(c.nextActionType) : '—'}</dd>
            <dt>Due</dt><dd className={c.overdue ? 'bad-text' : ''}>{c.closureStatus === 'CLOSED' ? '—' : `${fmt(c.nextActionDueAt)} (${relative(c.nextActionDueAt)})`}</dd>
            <dt>Pathway</dt><dd>{c.pathway ? label(c.pathway) : 'Not yet decided'}</dd>
          </dl>
          <h4>Patient consent</h4>
          {detail.consents.length === 0
            ? <p className="muted small">No consent recorded: notifications are blocked until it is.</p>
            : <ul>{detail.consents.map((k) => <li key={k.id}>{label(k.purpose)}{k.channel ? ` (${k.channel})` : ''}: <strong>{label(k.status)}</strong> <span className="muted small">— {k.source}</span></li>)}</ul>}
          {c.flagReasons.map((f) => <div key={f} className="flag">{f}</div>)}
        </div>

        <div className="card">
          <h3>Closure evidence</h3>
          <ul className="checks">
            {detail.closure.requiredEvidence.map((t) => {
              const have = detail.evidence.some((e) => e.type === t);
              return <li key={t} className={have ? 'ok' : 'missing'}>{have ? '✔' : '✖'} {label(t)}</li>;
            })}
          </ul>
          {detail.closure.blockingReasons.map((r) => <div key={r} className="muted small">{r}</div>)}
          {(can('CLOSE') || can('CHECK_CLOSURE')) && (
            <div className="row">
              <button onClick={() => run(async () => {
                const k = await api.closureCheck(id);
                setNotice(k.eligible ? 'Eligible for closure.' : `Not eligible: ${k.blockingReasons.join('; ')}`);
              })}>Check closure</button>
              {me.roles.includes('CLINICIAN') && (
                <button className="primary" onClick={() => run(async () => {
                  const r = await api.close(id, note || 'Closure confirmed by clinician', v);
                  setNotice(r.closed ? 'Case closed.' : `Closure blocked: ${r.check.blockingReasons.join('; ')}. Returned to the exception queue.`);
                })}>Confirm closure</button>
              )}
            </div>
          )}
        </div>
      </div>

      {isStaff && c.closureStatus !== 'CLOSED' && (
        <div className="card">
          <h3>Next step</h3>
          <div className="stack">
            {can('DRAFT_COMMUNICATION') && (
              <div className="row">
                <button className="primary" onClick={() => run(() => api.draft(id), 'Draft created. Open the Review workspace to edit and approve.')}>Generate AI-assisted draft</button>
                <a href="#/review">Open review workspace →</a>
              </div>
            )}
            {(can('RECORD_ACKNOWLEDGEMENT') || can('RECORD_CONFIRMATION') || can('RECORD_FOLLOW_UP')) && (
              <div className="row">
                <input placeholder="Evidence reference (e.g. call-log id)" value={reference} onChange={(e) => setReference(e.target.value)} />
                {can('RECORD_ACKNOWLEDGEMENT') && <button disabled={!reference} onClick={() => act('RECORD_ACKNOWLEDGEMENT', { reference })}>Record acknowledgement</button>}
                {can('RECORD_CONFIRMATION') && <button disabled={!reference} onClick={() => act('RECORD_CONFIRMATION', { reference })}>Record patient confirmation</button>}
                {can('RECORD_FOLLOW_UP') && <button disabled={!reference} onClick={() => act('RECORD_FOLLOW_UP', { reference })}>Record follow-up</button>}
              </div>
            )}
            {can('RECORD_CLINICAL_DECISION') && (
              <div className="row">
                {me.roles.includes('CLINICIAN') ? (
                  <>
                    <select value={decision} onChange={(e) => setDecision(e.target.value as Pathway)}>
                      <option value="REFERRAL">Refer to another provider</option>
                      <option value="CONFIRMATION">Confirm and follow up</option>
                    </select>
                    <input placeholder="Decision note (required)" value={note} onChange={(e) => setNote(e.target.value)} />
                    <button className="primary" disabled={!note} onClick={() => act('RECORD_CLINICAL_DECISION', { decision, note })}>Record clinical decision</button>
                  </>
                ) : <span className="muted">Awaiting a clinician’s decision. Coordinators cannot record it.</span>}
              </div>
            )}
            {can('CREATE_REFERRAL') && (
              <div className="row">
                <input value={provider} onChange={(e) => setProvider(e.target.value.toUpperCase())} />
                <button className="primary" onClick={() => run(() => api.createReferral(id, provider, v), 'Referral sent (simulated).')}>Send referral</button>
              </div>
            )}
            {me.roles.includes('CLINICIAN') && can('ORDER_CONFIRMATORY_TEST') && (
              <div className="row">
                <input placeholder="Reason for confirmatory test (required)" value={note} onChange={(e) => setNote(e.target.value)} />
                <button disabled={!note} onClick={() => act('ORDER_CONFIRMATORY_TEST', { note })}>Order confirmatory test</button>
              </div>
            )}
            {can('REQUEST_CONSULTATION') && (
              <div className="row">
                <select value={consultation} onChange={(e) => setConsultation(e.target.value as ConsultationKind)}>
                  {CONSULTATIONS.map((k) => <option key={k} value={k}>{label(k)}</option>)}
                </select>
                <input placeholder="Consultation note (required)" value={note} onChange={(e) => setNote(e.target.value)} />
                <button disabled={!note} onClick={() => act('REQUEST_CONSULTATION', { consultationKind: consultation, note })}>Request consultation</button>
              </div>
            )}
            {(can('RECORD_CONFIRMATORY_RESULT') || can('RECORD_CONSULTATION_OUTCOME') || can('RESPOND_INFO_REQUEST')) && (
              <div className="row">
                <input placeholder="Reference (result, note or document id)" value={reference} onChange={(e) => setReference(e.target.value)} />
                {can('RECORD_CONFIRMATORY_RESULT') && <button disabled={!reference} onClick={() => act('RECORD_CONFIRMATORY_RESULT', { reference })}>Record confirmatory result</button>}
                {can('RECORD_CONSULTATION_OUTCOME') && me.roles.includes('CLINICIAN') && <button disabled={!reference} onClick={() => act('RECORD_CONSULTATION_OUTCOME', { reference })}>Record consultation outcome</button>}
                {can('RESPOND_INFO_REQUEST') && <button disabled={!reference} onClick={() => act('RESPOND_INFO_REQUEST', { reference })}>Send requested information</button>}
              </div>
            )}
            {can('RECORD_CARE_DECISION') && (
              <div className="row">
                {me.roles.includes('CLINICIAN') ? (
                  <>
                    <select value={careDecision} onChange={(e) => setCareDecision(e.target.value as CareDecision)}>
                      {CARE_DECISIONS.map((d) => <option key={d} value={d}>{label(d)}</option>)}
                    </select>
                    <input placeholder="Document reference (required)" value={reference} onChange={(e) => setReference(e.target.value)} />
                    <button className="primary" disabled={!reference} onClick={() => act('RECORD_CARE_DECISION', { careDecision, reference })}>Document care decision</button>
                  </>
                ) : <span className="muted">Awaiting a clinician to document the care decision.</span>}
              </div>
            )}
            {c.availableActions.includes('BOOK_APPOINTMENT') && detail.referrals.length > 0 && (
              <div className="row">
                <input type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} />
                <button disabled={!when} onClick={() => run(
                  () => api.bookAppointment(detail.referrals[detail.referrals.length - 1].id, new Date(when).toISOString()),
                  'Appointment booked.',
                )}>Book appointment</button>
              </div>
            )}
            {can('RETRY_NOTIFICATION') && <button onClick={() => act('RETRY_NOTIFICATION')}>Retry notification</button>}
            {can('RESUME') && (
              <div className="row">
                <select value={target} onChange={(e) => setTarget(e.target.value as CaseStatus)}>
                  {RESUME_TARGETS.map((s) => <option key={s} value={s}>{label(s)}</option>)}
                </select>
                <input placeholder="Reason for resuming (required)" value={note} onChange={(e) => setNote(e.target.value)} />
                <button disabled={!note} onClick={() => act('RESUME', { targetStatus: target, note })}>Resume case</button>
              </div>
            )}
            {can('ASSIGN') && (me.roles.includes('COORDINATOR') || me.roles.includes('ADMIN')) && (
              <div className="row">
                <select value={owner} onChange={(e) => setOwner(e.target.value)}>
                  <option value="">Assign owner…</option>
                  {users.map((u) => <option key={u.username} value={u.username}>{u.username} ({u.roles.join(', ').toLowerCase()})</option>)}
                </select>
                <button disabled={!owner} onClick={() => run(() => api.assign(id, owner, v), 'Owner updated.')}>Assign</button>
                <select value={teamCode} onChange={(e) => setTeamCode(e.target.value)}>
                  <option value="">Hand to team queue…</option>
                  {teams.map((tm) => <option key={tm.code} value={tm.code}>{tm.name}</option>)}
                </select>
                <button disabled={!teamCode} onClick={() => run(() => api.assign(id, undefined, v, teamCode, note || undefined), 'Handed to the team queue.')}>Hand to team</button>
              </div>
            )}
          </div>
        </div>
      )}

      {detail.referrals.length > 0 && (
        <div className="card">
          <h3>Referrals</h3>
          <p className="muted small">Each stage is tracked separately: sending a referral is not completed care.</p>
          {detail.referrals.map((r) => (
            <div key={r.id} className="referral">
              <strong>{r.receivingProviderId}</strong> — sent {fmt(r.sentAt)}
              <div className="steps">
                <span className="badge">Received: {r.receivedAt ? fmt(r.receivedAt) : 'not yet'}</span>
                {r.supersedesReferralId && <span className="badge warn">Replaces an earlier referral</span>}
                <span className="badge">Acceptance: {label(r.acceptanceStatus)}</span>
                <span className="badge">Appointment: {label(r.appointmentStatus)}</span>
                <span className="badge">Outcome: {label(r.outcomeStatus)}</span>
              </div>
              {c.closureStatus !== 'CLOSED' && (
                <div className="row wrap">
                  <span className="muted small">Simulate external event:</span>
                  {REFERRAL_EVENTS.map((t) => (
                    <button key={t} className="small" onClick={() => run(async () => {
                      const res = await api.referralEvent(r.id, t);
                      setNotice(`${label(t)}: ${res.message}`);
                    })}>{label(t)}</button>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {detail.appointments.length > 0 && (
        <div className="card">
          <h3>Appointments</h3>
          <ul>
            {detail.appointments.map((a) => (
              <li key={a.id}>
                Attempt {a.attempt}: {fmt(a.scheduledAt)} <span className="badge">{label(a.status)}</span>
                {isStaff && (a.status === 'BOOKED' || a.status === 'CONFIRMED') && c.closureStatus !== 'CLOSED' && (
                  <span className="row wrap">
                    {['CONFIRMED', 'ATTENDED', 'MISSED', 'CANCELLED'].map((s) => (
                      <button key={s} className="small" onClick={() => run(() => api.updateAppointment(a.id, s), `Appointment ${label(s).toLowerCase()}.`)}>{label(s)}</button>
                    ))}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {c.closureStatus !== 'CLOSED' && detail.closure.overridePossible && (
        <div className="card">
          <h3>Closure override</h3>
          <p className="muted small">Only evidence is missing. A clinician may ask to waive it with a reason; a different person (an administrator) must approve. It is recorded and counted as an override.</p>
          {detail.overrideRequests.map((o) => (
            <div key={o.id} className="referral">
              <strong>{label(o.status)}</strong> — requested by {o.requestedBy}: {o.reason}
              {me.roles.includes('ADMIN') && o.status === 'PENDING' && o.requestedBy !== me.username && (
                <div className="row">
                  <button className="primary" onClick={() => run(() => api.decideOverride(o.id, true), 'Override approved.')}>Approve</button>
                  <button onClick={() => run(() => api.decideOverride(o.id, false), 'Override rejected.')}>Reject</button>
                </div>
              )}
              {me.roles.includes('CLINICIAN') && o.status === 'APPROVED' && (
                <button className="primary" onClick={() => run(async () => {
                  const r = await api.close(id, note || 'Closed on approved override', v, o.id);
                  setNotice(r.closed ? 'Case closed with an approved override.' : `Closure blocked: ${r.check.blockingReasons.join('; ')}`);
                })}>Close with this override</button>
              )}
            </div>
          ))}
          {me.roles.includes('CLINICIAN') && (
            <div className="row">
              <input placeholder="Why is the evidence being waived? (20+ characters)" value={overrideReason} onChange={(e) => setOverrideReason(e.target.value)} />
              <button disabled={overrideReason.length < 20} onClick={() => run(() => api.requestOverride(id, v, overrideReason, detail.closure.missingEvidence), 'Override requested.')}>Request override</button>
            </div>
          )}
        </div>
      )}

      {detail.closureHistory.length > 0 && (
        <div className="card">
          <h3>Closure record</h3>
          {detail.closureHistory.map((r) => (
            <div key={r.id} className="referral">
              <strong>{label(r.outcome)}</strong> — {fmt(r.closedAt)} by {r.closedBy} ({r.workflowVersion})
              {r.waivedEvidence.length > 0 && <div className="muted small">Waived: {r.waivedEvidence.map(label).join(', ')} — {r.overrideReason} (approved by {r.approvedBy})</div>}
              {r.reopenedAt && <div className="muted small">Reopened {fmt(r.reopenedAt)} by {r.reopenedBy}: {r.reopenReason}</div>}
            </div>
          ))}
        </div>
      )}

      {c.closureStatus === 'CLOSED' && (me.roles.includes('CLINICIAN') || me.roles.includes('ADMIN')) && (
        <div className="card">
          <h3>Reopen case</h3>
          <div className="row">
            <input placeholder="Reason for reopening (required)" value={note} onChange={(e) => setNote(e.target.value)} />
            <button disabled={!note} onClick={() => run(() => api.reopen(id, v, note), 'Case reopened.')}>Reopen</button>
          </div>
        </div>
      )}

      {isStaff && (
        <div className="card">
          <div className="row between">
            <h3>AI-assisted summary</h3>
            <button onClick={() => run(async () => setSummary(await api.aiSummary(id)))}>Generate summary</button>
          </div>
          {summary ? (
            <>
              <p className="badge info">AI-assisted · {summary.generatedBy}{summary.fallback ? ' (fallback)' : ''} · advisory only</p>
              <ul>{summary.facts.map((f, i) => <li key={i}>{f.text} <span className="muted small">(source event {f.sourceEventId?.slice(0, 8)})</span></li>)}</ul>
              {summary.missingInformation.length > 0 && (
                <><strong>Missing information</strong><ul>{summary.missingInformation.map((m) => <li key={m}>{m}</li>)}</ul></>
              )}
              {summary.validationWarnings.map((w) => <div key={w} className="alert warn">{w}</div>)}
            </>
          ) : <p className="muted small">Summaries only restate recorded facts with their sources. They never diagnose, advise treatment, change ownership or close a case.</p>}
        </div>
      )}

      <div className="grid">
        <div className="card">
          <h3>Journey timeline</h3>
          <ol className="timeline">
            {timeline.map((e) => (
              <li key={e.id}>
                <span className="muted small">{fmt(e.eventTimestamp)}</span>
                <div><strong>{label(e.eventType)}</strong>{e.details?.to ? <> → {label(String(e.details.to))}</> : null}</div>
                <div className="muted small">{e.actorId}{e.details?.reason ? ` · ${String(e.details.reason)}` : ''}</div>
              </li>
            ))}
          </ol>
        </div>
        <div>
          <div className="card">
            <h3>Evidence recorded</h3>
            {detail.evidence.length === 0 && <p className="muted small">None yet.</p>}
            <ul>{detail.evidence.map((e) => <li key={e.id}>{label(e.type)} <span className="muted small">— {e.reference} · {e.recordedBy}</span></li>)}</ul>
          </div>
          <div className="card">
            <h3>Tasks &amp; exceptions</h3>
            {detail.tasks.length === 0 && <p className="muted small">None.</p>}
            <ul>{detail.tasks.map((t) => <li key={t.id}>{t.status === 'OPEN' ? '● ' : '○ '}{t.description} <span className="muted small">({label(t.taskType)}, {t.status.toLowerCase()})</span></li>)}</ul>
          </div>
          <div className="card">
            <h3>Ownership &amp; hand-offs</h3>
            {history.length === 0 && <p className="muted small">None recorded.</p>}
            <ul>
              {history.map((h) => (
                <li key={h.id}>
                  <span className="muted small">{fmt(h.occurredAt)}</span> {label(h.basis)}: {h.fromOwnerId ?? '—'} → {h.toOwnerId ?? '(team queue)'}
                  {h.toTeam ? ` · ${h.toTeam}` : ''}{h.externalParty ? ` · to ${h.externalParty}` : ''}
                  {h.reason ? <span className="muted small"> — {h.reason}</span> : null}
                </li>
              ))}
            </ul>
          </div>
          {audit && (
            <div className="card">
              <h3>Audit trail</h3>
              <ul className="audit">{audit.map((a) => <li key={a.id}><span className="muted small">{fmt(a.occurredAt)}</span> {a.action} <span className="muted small">by {a.actorId}</span></li>)}</ul>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
