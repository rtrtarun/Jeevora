// In-browser stand-in for the API, used only by the static GitHub Pages build (VITE_DEMO=true).
// It keeps synthetic cases in memory, so a reload resets the demo. It mirrors the real workflow in a simplified form:
// it is a way to click through the screens, not a second implementation of the rules in backend/.
import type {
  AppointmentView, AuditView, CaseDetail, CaseStatus, CaseView, ClosureCheck, ClosureRecord, CommunicationView,
  EventView, EvidenceView, OverrideRequest, OwnershipEntry, ReferralView, Role, TaskView,
} from './types';

export class DemoError extends Error {
  constructor(public status: number, public code: string, message: string, public body?: unknown) {
    super(message);
  }
}

const HOUR = 3_600_000;
const iso = (offsetHours: number) => new Date(Date.now() + offsetHours * HOUR).toISOString();
let seq = 1000;
const uid = () => {
  seq += 1;
  return `00000000-0000-4000-8000-${String(seq).padStart(12, '0')}`;
};

const USERS: { username: string; displayName: string; roles: Role[] }[] = [
  { username: 'coordinator1', displayName: 'Coordinator One', roles: ['COORDINATOR'] },
  { username: 'coordinator2', displayName: 'Coordinator Two', roles: ['COORDINATOR'] },
  { username: 'clinician1', displayName: 'Clinician One', roles: ['CLINICIAN'] },
  { username: 'clinician2', displayName: 'Clinician Two', roles: ['CLINICIAN'] },
  { username: 'admin1', displayName: 'Administrator One', roles: ['ADMIN'] },
  { username: 'auditor1', displayName: 'Auditor One', roles: ['AUDITOR'] },
];

const TEAMS = [
  { id: 't1', code: 'SCREENING', name: 'Screening team', handlesRole: 'COORDINATOR', members: ['coordinator1', 'coordinator2'], leads: ['coordinator1'] },
  { id: 't2', code: 'CLINICAL', name: 'Clinical review', handlesRole: 'CLINICIAN', members: ['clinician1', 'clinician2'], leads: ['clinician1'] },
];

interface Rec {
  c: CaseView;
  evidence: EvidenceView[];
  referrals: ReferralView[];
  appointments: AppointmentView[];
  tasks: TaskView[];
  comms: CommunicationView[];
  closureHistory: ClosureRecord[];
  overrides: OverrideRequest[];
  events: EventView[];
  audit: AuditView[];
  ownership: OwnershipEntry[];
}

const db: Rec[] = [];
let actor = 'coordinator1';

const EVIDENCE_NEEDED = ['ACKNOWLEDGEMENT', 'CLINICAL_DECISION', 'PATHWAY_COMPLETION'];

function addEvent(r: Rec, eventType: string, details: Record<string, unknown> = {}) {
  r.events.push({ id: uid(), eventType, eventTimestamp: iso(0), actorId: actor, source: 'DEMO', details, correlationId: uid() });
  r.audit.push({ id: uid(), actorId: actor, action: eventType, occurredAt: iso(0), correlationId: uid() });
}

function addEvidence(r: Rec, type: string, reference: string) {
  r.evidence.push({ id: uid(), type, reference, recordedBy: actor, recordedAt: iso(0) });
}

function actionsFor(r: Rec): string[] {
  const s = r.c.status;
  const a: string[] = ['ASSIGN'];
  if (s === 'ACKNOWLEDGEMENT_PENDING') a.push('RECORD_ACKNOWLEDGEMENT');
  if (s === 'NOTIFICATION_FAILED') a.push('RETRY_NOTIFICATION');
  if (s === 'CLINICAL_REVIEW_PENDING') a.push('RECORD_CLINICAL_DECISION', 'ORDER_CONFIRMATORY_TEST', 'REQUEST_CONSULTATION');
  if (s === 'CONFIRMATORY_TEST_PENDING') a.push('RECORD_CONFIRMATORY_RESULT');
  if (s === 'CONSULTATION_PENDING') a.push('RECORD_CONSULTATION_OUTCOME');
  if (s === 'REFERRAL_INFO_REQUESTED') a.push('RESPOND_INFO_REQUEST');
  if (s === 'CONFIRMATION_PENDING') a.push('RECORD_CONFIRMATION');
  if (s === 'FOLLOW_UP_REQUIRED') a.push('RECORD_FOLLOW_UP');
  if (s === 'REFERRAL_ACCEPTED' || s === 'APPOINTMENT_MISSED') a.push('BOOK_APPOINTMENT');
  if (['REFERRAL_REJECTED', 'REFERRAL_STALLED', 'ALTERNATIVE_PROVIDER_REQUIRED', 'OPEN_ACTION_REQUIRED'].includes(s)) a.push('RESUME');
  return a;
}

function closureCheck(r: Rec): ClosureCheck {
  const have = new Set(r.evidence.map((e) => e.type));
  const missing = EVIDENCE_NEEDED.filter((e) => !have.has(e));
  return {
    eligible: missing.length === 0 && r.c.status === 'CLOSURE_REVIEW_PENDING',
    requiredEvidence: EVIDENCE_NEEDED,
    missingEvidence: missing,
    blockingReasons: r.c.status === 'CLOSURE_REVIEW_PENDING' ? [] : ['The case is not in closure review.'],
    requiredApprovalRole: 'CLINICIAN',
    workflowVersion: 'v2',
    overridePossible: missing.length > 0,
  };
}

function refresh(r: Rec) {
  r.c.availableActions = actionsFor(r);
  r.c.updatedAt = iso(0);
  r.c.version += 1;
  r.c.overdue = !!r.c.nextActionDueAt && new Date(r.c.nextActionDueAt).getTime() < Date.now() && r.c.status !== 'CLOSED';
}

function setStatus(r: Rec, status: CaseStatus, next?: string, dueInHours = 48) {
  r.c.status = status;
  r.c.nextActionType = status === 'CLOSED' ? undefined : next;
  r.c.nextActionDueAt = status === 'CLOSED' ? undefined : iso(dueInHours);
  r.c.exceptionReason = ['NOTIFICATION_FAILED', 'REFERRAL_REJECTED', 'REFERRAL_STALLED'].includes(status) ? label(status) : undefined;
  if (status === 'CLOSED') r.c.closureStatus = 'CLOSED';
  else if (status === 'CLOSURE_REVIEW_PENDING') r.c.closureStatus = 'IN_REVIEW';
  refresh(r);
}

const label = (s: string) => s.toLowerCase().replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());

function make(patient: string, category: string, status: CaseStatus, opts: Partial<CaseView> & { due?: number; evidence?: string[]; pathway?: 'REFERRAL' | 'CONFIRMATION' } = {}): Rec {
  const { due = 24, evidence = [], pathway, ...rest } = opts;
  const r: Rec = {
    c: {
      id: uid(), syntheticPatientId: patient, sourceSystem: 'DEMO-LAB', resultCategory: category, status,
      escalationLevel: 0, nextActionType: 'REVIEW', nextActionDueAt: iso(due), overdue: false, pathway,
      closureStatus: 'OPEN', flagReasons: [], availableActions: [], version: 1, receivedAt: iso(-72), updatedAt: iso(-2), ...rest,
    },
    evidence: [], referrals: [], appointments: [], tasks: [], comms: [], closureHistory: [], overrides: [], events: [], audit: [], ownership: [],
  };
  addEvent(r, 'RESULT_RECEIVED', { category });
  evidence.forEach((e) => addEvidence(r, e, 'demo-seed'));
  if (r.c.ownerId) r.ownership.push({ id: uid(), toOwnerId: r.c.ownerId, basis: 'ASSIGNED', actorId: 'admin1', occurredAt: iso(-60) });
  refresh(r);
  r.c.version = 1;
  return r;
}

function referral(r: Rec, accepted: 'PENDING' | 'ACCEPTED' | 'REJECTED', appointment: ReferralView['appointmentStatus'] = 'NONE'): ReferralView {
  const ref: ReferralView = {
    id: uid(), sendingProviderId: 'PROV-SCREEN', receivingProviderId: 'PROV-CARDIO', sentAt: iso(-48),
    acceptanceStatus: accepted, appointmentStatus: appointment, outcomeStatus: 'PENDING',
  };
  r.referrals.push(ref);
  return ref;
}

function seed() {
  if (db.length) return;
  db.push(
    make('SYN-1001', 'Abnormal lipid panel', 'RESULT_RECEIVED', { nextActionType: 'ASSIGN OWNER', due: -3 }),
    make('SYN-1002', 'Elevated HbA1c', 'NOTIFICATION_PENDING', { ownerId: 'coordinator1', ownerTeam: 'SCREENING', nextActionType: 'APPROVE DRAFT', due: 6 }),
    make('SYN-1003', 'Abnormal ECG', 'NOTIFICATION_FAILED', { ownerId: 'coordinator1', ownerTeam: 'SCREENING', nextActionType: 'RETRY NOTIFICATION', due: -8, flagReasons: ['Delivery failed'] }),
    make('SYN-1004', 'Positive FIT test', 'REFERRAL_STALLED', { ownerId: 'coordinator2', ownerTeam: 'SCREENING', pathway: 'REFERRAL', due: -30, escalationLevel: 1, flagReasons: ['No acceptance after 48 h'] }),
    make('SYN-1005', 'Elevated PSA', 'ACKNOWLEDGEMENT_PENDING', { ownerId: 'coordinator1', ownerTeam: 'SCREENING', nextActionType: 'RECORD ACKNOWLEDGEMENT', due: 20 }),
    make('SYN-1006', 'Low eGFR', 'CLINICAL_REVIEW_PENDING', { ownerId: 'clinician1', ownerTeam: 'CLINICAL', nextActionType: 'CLINICAL DECISION', due: 12, evidence: ['ACKNOWLEDGEMENT'] }),
    make('SYN-1007', 'Abnormal mammogram', 'REFERRAL_SENT', { ownerId: 'coordinator2', ownerTeam: 'SCREENING', pathway: 'REFERRAL', nextActionType: 'AWAIT ACCEPTANCE', due: 30, evidence: ['ACKNOWLEDGEMENT', 'CLINICAL_DECISION'] }),
    make('SYN-1008', 'Abnormal Pap smear', 'REFERRAL_REJECTED', { ownerId: 'coordinator1', ownerTeam: 'SCREENING', pathway: 'REFERRAL', due: -5, flagReasons: ['Referral rejected'], evidence: ['ACKNOWLEDGEMENT', 'CLINICAL_DECISION'] }),
    make('SYN-1009', 'Elevated BP series', 'CONFIRMATION_PENDING', { ownerId: 'coordinator1', ownerTeam: 'SCREENING', pathway: 'CONFIRMATION', nextActionType: 'PATIENT CONFIRMATION', due: 40, evidence: ['ACKNOWLEDGEMENT', 'CLINICAL_DECISION'] }),
    make('SYN-1011', 'Abnormal chest X-ray', 'CLOSURE_REVIEW_PENDING', { ownerId: 'clinician1', ownerTeam: 'CLINICAL', pathway: 'REFERRAL', nextActionType: 'CONFIRM CLOSURE', due: 8, evidence: ['ACKNOWLEDGEMENT', 'CLINICAL_DECISION'], flagReasons: ['Outcome not received'] }),
    make('SYN-1012', 'Abnormal thyroid panel', 'CLOSURE_REVIEW_PENDING', { ownerId: 'clinician1', ownerTeam: 'CLINICAL', pathway: 'CONFIRMATION', nextActionType: 'CONFIRM CLOSURE', due: 8, evidence: ['ACKNOWLEDGEMENT', 'CLINICAL_DECISION', 'PATHWAY_COMPLETION'] }),
    make('SYN-1015', 'Abnormal colonoscopy', 'APPOINTMENT_MISSED', { ownerId: 'coordinator2', ownerTeam: 'SCREENING', pathway: 'REFERRAL', due: -12, flagReasons: ['Appointment missed'], evidence: ['ACKNOWLEDGEMENT', 'CLINICAL_DECISION'] }),
    make('SYN-1020', 'Elevated calcium', 'CLOSED', { ownerId: 'clinician2', ownerTeam: 'CLINICAL', closureStatus: 'CLOSED', closureOutcome: 'COMPLETED', evidence: ['ACKNOWLEDGEMENT', 'CLINICAL_DECISION', 'PATHWAY_COMPLETION'] }),
  );
  const byP = (p: string) => db.find((r) => r.c.syntheticPatientId === p)!;
  referral(byP('SYN-1004'), 'PENDING');
  referral(byP('SYN-1007'), 'PENDING');
  referral(byP('SYN-1008'), 'REJECTED');
  const r11 = referral(byP('SYN-1011'), 'ACCEPTED', 'ATTENDED');
  const r15 = referral(byP('SYN-1015'), 'ACCEPTED', 'MISSED');
  byP('SYN-1015').appointments.push({ id: uid(), caseId: byP('SYN-1015').c.id, referralId: r15.id, attempt: 1, scheduledAt: iso(-20), status: 'MISSED' });
  byP('SYN-1011').appointments.push({ id: uid(), caseId: byP('SYN-1011').c.id, referralId: r11.id, attempt: 1, scheduledAt: iso(-30), status: 'ATTENDED' });
  byP('SYN-1020').closureHistory.push({ id: uid(), outcome: 'COMPLETED', evidencePresent: EVIDENCE_NEEDED, waivedEvidence: [], closedBy: 'clinician2', workflowVersion: 'v2', closedAt: iso(-10) });
  for (const p of ['SYN-1002', 'SYN-1005']) {
    const r = byP(p);
    r.comms.push(draftFor(r));
  }
  const gap = byP('SYN-1004');
  gap.tasks.push({ id: uid(), taskType: 'EXCEPTION', ruleId: 'REFERRAL_STALLED', description: 'Referral has had no acceptance for 48 hours', assignedOwnerId: 'coordinator2', dueAt: iso(-1), status: 'OPEN' });
}

function draftFor(r: Rec): CommunicationView {
  return {
    id: uid(), caseId: r.c.id, channel: 'SMS', approvalStatus: 'DRAFT', deliveryStatus: 'NOT_SENT', aiGenerated: true,
    generatedBy: 'template-fallback', createdBy: actor, createdAt: iso(0),
    draftText: `Hello, your recent ${r.c.resultCategory.toLowerCase()} result needs a follow-up conversation with your care team. Please reply or call the clinic to arrange a time. This message is part of a synthetic demo.`,
    supportingFacts: [{ text: `Result category: ${r.c.resultCategory}` }, { text: `Received ${new Date(r.c.receivedAt).toLocaleDateString()}` }],
    missingInformation: ['Preferred contact time'],
  };
}

const find = (id: string): Rec => {
  const r = db.find((x) => x.c.id === id);
  if (!r) throw new DemoError(404, 'NOT_FOUND', 'Case not found');
  return r;
};

function page<T>(items: T[], p = 0, size = 50) {
  return { items: items.slice(p * size, p * size + size), page: p, size, total: items.length };
}

function inQueue(c: CaseView, q: string): boolean {
  const open = c.status !== 'CLOSED';
  switch (q) {
    case 'OPEN': return open;
    case 'UNASSIGNED': return open && !c.ownerId;
    case 'OVERDUE': return open && c.overdue;
    case 'DUE_SOON': return open && !c.overdue && !!c.nextActionDueAt && new Date(c.nextActionDueAt).getTime() - Date.now() < 24 * HOUR;
    case 'EXCEPTION': return ['NOTIFICATION_FAILED', 'REFERRAL_REJECTED', 'REFERRAL_STALLED'].includes(c.status);
    case 'APPOINTMENT_MISSED': return c.status === 'APPOINTMENT_MISSED';
    case 'HUMAN_REVIEW': return ['CLINICAL_REVIEW_PENDING', 'CARE_DECISION_PENDING'].includes(c.status);
    case 'BLOCKED_FROM_CLOSURE': return c.status === 'CLOSURE_REVIEW_PENDING' && closureCheck(find(c.id)).missingEvidence.length > 0;
    case 'INTEGRATION_FAILURE': return c.status === 'NOTIFICATION_FAILED';
    case 'ESCALATED': return open && c.escalationLevel > 0;
    case 'OUTREACH': return ['ACKNOWLEDGEMENT_PENDING', 'NOTIFICATION_SENT'].includes(c.status);
    default: return true;
  }
}

function analytics() {
  const all = db.map((r) => r.c);
  const byStatus: Record<string, number> = {};
  all.forEach((c) => { byStatus[c.status] = (byStatus[c.status] ?? 0) + 1; });
  const refs = db.flatMap((r) => r.referrals);
  const accepted = refs.filter((x) => x.acceptanceStatus === 'ACCEPTED').length;
  return {
    synthetic: true, note: 'Synthetic demo data held in your browser. Reloading resets it.',
    totalCases: all.length, openCases: all.filter((c) => c.status !== 'CLOSED').length,
    closedCases: all.filter((c) => c.status === 'CLOSED').length, closedWithOverride: 0,
    overdue: all.filter((c) => c.overdue).length, unassigned: all.filter((c) => !c.ownerId && c.status !== 'CLOSED').length,
    exceptions: all.filter((c) => inQueue(c, 'EXCEPTION')).length, byStatus,
    referrals: {
      sent: refs.length, accepted, rejected: refs.filter((x) => x.acceptanceStatus === 'REJECTED').length,
      appointmentsAttended: refs.filter((x) => x.appointmentStatus === 'ATTENDED').length,
      outcomesReceived: refs.filter((x) => x.outcomeStatus === 'RECEIVED').length,
      acceptanceRate: refs.length ? accepted / refs.length : undefined,
    },
    closureBlockedAttempts: 0, medianHoursFromResult: { ACKNOWLEDGEMENT: 18, CLINICAL_DECISION: 41 },
  };
}

function detail(r: Rec): CaseDetail {
  return {
    caseView: r.c, evidence: r.evidence, referrals: r.referrals, appointments: r.appointments, tasks: r.tasks,
    communications: r.comms, closure: closureCheck(r), closureHistory: r.closureHistory, consents: [{
      id: uid(), syntheticPatientId: r.c.syntheticPatientId, purpose: 'CARE_COORDINATION', channel: 'SMS', status: 'GRANTED',
      source: 'DEMO', recordedBy: 'admin1', recordedAt: iso(-100),
    }], overrideRequests: r.overrides,
  };
}

function act(r: Rec, b: Record<string, unknown>): CaseView {
  const action = String(b.action);
  const ref = (b.reference as string) ?? (b.note as string) ?? 'demo';
  if (!r.c.availableActions.includes(action)) throw new DemoError(409, 'ACTION_NOT_ALLOWED', `${label(action)} is not available in ${label(r.c.status)}.`);
  switch (action) {
    case 'RECORD_ACKNOWLEDGEMENT': addEvidence(r, 'ACKNOWLEDGEMENT', ref); setStatus(r, 'CLINICAL_REVIEW_PENDING', 'CLINICAL DECISION', 24); break;
    case 'RETRY_NOTIFICATION': setStatus(r, 'NOTIFICATION_PENDING', 'APPROVE DRAFT', 6); break;
    case 'RECORD_CLINICAL_DECISION': {
      addEvidence(r, 'CLINICAL_DECISION', String(b.note ?? ref));
      r.c.pathway = b.decision === 'CONFIRMATION' ? 'CONFIRMATION' : 'REFERRAL';
      if (r.c.pathway === 'CONFIRMATION') setStatus(r, 'CONFIRMATION_PENDING', 'PATIENT CONFIRMATION', 48);
      else setStatus(r, 'ACTION_DEFINED', 'SEND REFERRAL', 24);
      break;
    }
    case 'ORDER_CONFIRMATORY_TEST': setStatus(r, 'CONFIRMATORY_TEST_PENDING', 'AWAIT TEST RESULT', 72); break;
    case 'REQUEST_CONSULTATION': setStatus(r, 'CONSULTATION_PENDING', 'AWAIT CONSULTATION', 72); break;
    case 'RECORD_CONFIRMATORY_RESULT': case 'RECORD_CONSULTATION_OUTCOME': setStatus(r, 'CLINICAL_REVIEW_PENDING', 'CLINICAL DECISION', 24); break;
    case 'RESPOND_INFO_REQUEST': setStatus(r, 'REFERRAL_SENT', 'AWAIT ACCEPTANCE', 48); break;
    case 'RECORD_CONFIRMATION': setStatus(r, 'FOLLOW_UP_REQUIRED', 'RECORD FOLLOW-UP', 72); break;
    case 'RECORD_FOLLOW_UP': addEvidence(r, 'PATHWAY_COMPLETION', ref); setStatus(r, 'CLOSURE_REVIEW_PENDING', 'CONFIRM CLOSURE', 24); break;
    case 'RESUME': setStatus(r, (b.targetStatus as CaseStatus) ?? 'OPEN_ACTION_REQUIRED', 'REVIEW', 24); r.c.flagReasons = []; break;
    default: refresh(r);
  }
  addEvent(r, action, { note: b.note, reference: b.reference });
  return r.c;
}

function route(method: string, path: string, body: Record<string, unknown> = {}): unknown {
  seed();
  const [pathname, qs = ''] = path.split('?');
  const q = new URLSearchParams(qs);
  const seg = pathname.split('/').filter(Boolean);
  const key = `${method} /${seg.map((s, i) => (i % 2 === 1 && seg[0] !== 'me' && /^[0-9a-f-]{8,}$/i.test(s) ? ':id' : s)).join('/')}`;

  if (key === 'GET /me') return { username: actor, roles: USERS.find((u) => u.username === actor)?.roles ?? [] };
  if (key === 'GET /users') return page(USERS);
  if (key === 'GET /teams') return page(TEAMS);
  if (key === 'GET /analytics/summary') return analytics();
  if (key === 'GET /operations/status') {
    return { healthy: true, workers: [{ workerId: 'demo-worker', lastBeatAt: iso(0), secondsSinceBeat: 4, stale: false, loops: 128 }], outboxCounts: { DONE: 12, PENDING: 0 }, deadLetters: 0, problems: [] };
  }
  if (key === 'POST /admin/gap-detection/run') {
    let n = 0;
    db.forEach((r) => { if (r.c.overdue && r.c.escalationLevel === 0) { r.c.escalationLevel = 1; n += 1; refresh(r); } });
    return { escalated: n, stalledReferrals: 0, tasksCreated: 0 };
  }
  if (key === 'GET /cases') {
    const queue = q.get('queue') ?? 'OPEN';
    const text = (q.get('q') ?? '').toLowerCase();
    const team = q.get('team');
    let list = db.map((r) => r.c).filter((c) => inQueue(c, queue));
    if (team) list = list.filter((c) => c.ownerTeam === team);
    if (text) list = list.filter((c) => `${c.syntheticPatientId} ${c.resultCategory}`.toLowerCase().includes(text));
    list.sort((a, b) => (new Date(a.nextActionDueAt ?? '2999').getTime()) - (new Date(b.nextActionDueAt ?? '2999').getTime()));
    return page(list, Number(q.get('page') ?? 0), Number(q.get('size') ?? 50));
  }
  if (key === 'POST /cases') {
    const r = make(String(body.syntheticPatientId), String(body.resultCategory), 'RESULT_RECEIVED', { nextActionType: 'ASSIGN OWNER', due: 24 });
    if (!/^SYN-/.test(r.c.syntheticPatientId)) throw new DemoError(422, 'VALIDATION', 'Patient identifier must start with SYN-');
    db.unshift(r);
    return r.c;
  }
  if (key === 'GET /drafts') {
    return page(db.flatMap((r) => r.comms).filter((c) => c.approvalStatus === 'DRAFT' || c.approvalStatus === 'EDITED'));
  }

  const draft = db.flatMap((r) => r.comms.map((c) => ({ r, c }))).find((x) => seg[0] === 'drafts' && x.c.id === seg[1]);
  if (draft) {
    const { r, c } = draft;
    if (method === 'PATCH') { c.draftText = String(body.text); c.approvalStatus = 'EDITED'; return c; }
    if (seg[2] === 'reject') { c.approvalStatus = 'REJECTED'; addEvent(r, 'DRAFT_REJECTED', { reason: body.reason }); return c; }
    if (seg[2] === 'approve') {
      c.approvalStatus = 'APPROVED'; c.approvedBy = actor; c.deliveryStatus = body.simulatedDelivery === 'FAILED' ? 'FAILED' : 'DELIVERED';
      if (c.deliveryStatus === 'DELIVERED') setStatus(r, 'ACKNOWLEDGEMENT_PENDING', 'RECORD ACKNOWLEDGEMENT', 48);
      else { setStatus(r, 'NOTIFICATION_FAILED', 'RETRY NOTIFICATION', 4); r.c.flagReasons = ['Delivery failed']; }
      addEvent(r, 'DRAFT_APPROVED', { delivery: c.deliveryStatus });
      return c;
    }
  }

  if (seg[0] === 'referrals' || seg[0] === 'appointments') {
    const owner = db.find((r) => r.referrals.some((x) => x.id === seg[1]) || r.appointments.some((x) => x.id === seg[1]));
    if (!owner) throw new DemoError(404, 'NOT_FOUND', 'Not found');
    if (seg[0] === 'referrals' && seg[2] === 'events') {
      const ref = owner.referrals.find((x) => x.id === seg[1])!;
      const type = String(body.type);
      if (type === 'ACCEPTED') { ref.acceptanceStatus = 'ACCEPTED'; ref.acceptedAt = iso(0); setStatus(owner, 'REFERRAL_ACCEPTED', 'BOOK APPOINTMENT', 48); }
      else if (type === 'REJECTED') { ref.acceptanceStatus = 'REJECTED'; setStatus(owner, 'REFERRAL_REJECTED', 'ALTERNATIVE PROVIDER', 12); }
      else if (type === 'INFO_REQUESTED') setStatus(owner, 'REFERRAL_INFO_REQUESTED', 'SEND INFORMATION', 24);
      else if (type === 'OUTCOME_RECEIVED') {
        if (ref.appointmentStatus !== 'ATTENDED') return { applied: false, duplicate: false, message: 'Outcome received before the appointment was attended: refused as out of order.' };
        ref.outcomeStatus = 'RECEIVED'; addEvidence(owner, 'PATHWAY_COMPLETION', 'outcome letter'); setStatus(owner, 'CLOSURE_REVIEW_PENDING', 'CONFIRM CLOSURE', 24);
      }
      addEvent(owner, `REFERRAL_${type}`);
      return { applied: true, duplicate: false, message: `${label(type)} applied.` };
    }
    if (seg[0] === 'referrals' && seg[2] === 'appointments') {
      const a: AppointmentView = { id: uid(), caseId: owner.c.id, referralId: seg[1], attempt: owner.appointments.length + 1, scheduledAt: String(body.scheduledAt), status: 'BOOKED' };
      owner.appointments.push(a);
      owner.referrals.find((x) => x.id === seg[1])!.appointmentStatus = 'BOOKED';
      setStatus(owner, 'APPOINTMENT_PENDING', 'ATTEND APPOINTMENT', 72);
      return a;
    }
    if (seg[0] === 'appointments') {
      const a = owner.appointments.find((x) => x.id === seg[1])!;
      a.status = body.status as AppointmentView['status'];
      const ref = owner.referrals.find((x) => x.id === a.referralId)!;
      ref.appointmentStatus = a.status;
      if (a.status === 'ATTENDED') setStatus(owner, 'APPOINTMENT_COMPLETED', 'AWAIT OUTCOME', 72);
      if (a.status === 'MISSED') { setStatus(owner, 'APPOINTMENT_MISSED', 'REBOOK', 12); owner.c.flagReasons = ['Appointment missed']; }
      return a;
    }
  }

  if (seg[0] === 'closure-override-requests' && seg[2] === 'decision') {
    const owner = db.find((r) => r.overrides.some((o) => o.id === seg[1]));
    const o = owner?.overrides.find((x) => x.id === seg[1]);
    if (!o) throw new DemoError(404, 'NOT_FOUND', 'Not found');
    o.status = body.approve ? 'APPROVED' : 'REJECTED'; o.decidedBy = actor;
    return o;
  }

  if (seg[0] === 'cases' && seg[1]) {
    const r = find(seg[1]);
    const sub = seg[2];
    if (!sub && method === 'GET') return detail(r);
    if (sub === 'timeline') return page(r.events.slice().reverse(), 0, 200);
    if (sub === 'audit') return page(r.audit.slice().reverse(), 0, 200);
    if (sub === 'ownership-history') return page(r.ownership, 0, 200);
    if (sub === 'actions') return act(r, body);
    if (sub === 'assign') {
      const from = r.c.ownerId;
      if (body.ownerId) r.c.ownerId = String(body.ownerId);
      if (body.teamCode) r.c.ownerTeam = String(body.teamCode);
      r.ownership.push({ id: uid(), fromOwnerId: from, toOwnerId: r.c.ownerId, toTeam: r.c.ownerTeam, basis: 'ASSIGNED', reason: body.reason as string, actorId: actor, occurredAt: iso(0) });
      addEvent(r, 'CASE_ASSIGNED', { to: r.c.ownerId });
      refresh(r);
      return r.c;
    }
    if (sub === 'ai-summary') {
      return {
        facts: [{ text: `Result category: ${r.c.resultCategory}` }, { text: `Current status: ${label(r.c.status)}` }, { text: `${r.evidence.length} evidence item(s) recorded` }],
        missingInformation: closureCheck(r).missingEvidence.map(label), generatedBy: 'template-fallback', fallback: true, validationWarnings: [],
      };
    }
    if (sub === 'draft-communication') { const d = draftFor(r); r.comms.push(d); addEvent(r, 'DRAFT_CREATED'); if (r.c.status === 'RESULT_RECEIVED') setStatus(r, 'NOTIFICATION_PENDING', 'APPROVE DRAFT', 6); return d; }
    if (sub === 'referrals') { const ref = referral(r, 'PENDING'); setStatus(r, 'REFERRAL_SENT', 'AWAIT ACCEPTANCE', 48); addEvent(r, 'REFERRAL_SENT'); return ref; }
    if (sub === 'closure-check') return closureCheck(r);
    if (sub === 'close') {
      const check = closureCheck(r);
      const approved = r.overrides.find((o) => o.id === body.overrideRequestId && o.status === 'APPROVED');
      if (!check.eligible && !approved) {
        throw new DemoError(422, 'CLOSURE_BLOCKED', 'Closure blocked: required evidence is missing.', { closed: false, check, caseView: r.c });
      }
      if (approved) approved.status = 'USED';
      r.closureHistory.push({ id: uid(), outcome: approved ? 'CLOSED_WITH_OVERRIDE' : 'COMPLETED', evidencePresent: r.evidence.map((e) => e.type), waivedEvidence: approved?.waivedEvidence ?? [], closedBy: actor, closedAt: iso(0), approvedBy: approved?.decidedBy });
      r.c.closureOutcome = approved ? 'CLOSED_WITH_OVERRIDE' : 'COMPLETED';
      setStatus(r, 'CLOSED');
      addEvent(r, 'CASE_CLOSED');
      return { closed: true, check: closureCheck(r), caseView: r.c };
    }
    if (sub === 'closure-override-requests') {
      const o: OverrideRequest = { id: uid(), caseId: r.c.id, requestedBy: actor, reason: String(body.reason), waivedEvidence: (body.waivedEvidence as string[]) ?? [], status: 'PENDING', createdAt: iso(0) };
      r.overrides.push(o);
      return o;
    }
    if (sub === 'reopen') {
      const last = r.closureHistory[r.closureHistory.length - 1];
      if (last) Object.assign(last, { reopenedAt: iso(0), reopenedBy: actor, reopenReason: String(body.reason) });
      r.c.closureStatus = 'OPEN'; r.c.closureOutcome = undefined;
      setStatus(r, 'CLOSURE_REVIEW_PENDING', 'CONFIRM CLOSURE', 24);
      addEvent(r, 'CASE_REOPENED');
      return r.c;
    }
  }
  throw new DemoError(404, 'NOT_FOUND', `The demo does not implement ${method} ${pathname}.`);
}

/** Entry point used by client.ts. A short delay makes loading states visible, as with a real network. */
export async function demoRequest<T>(method: string, path: string, body: unknown, username: string | null): Promise<T> {
  await new Promise((resolve) => setTimeout(resolve, 120));
  if (!username) throw new DemoError(401, 'UNAUTHORIZED', 'Sign in first.');
  actor = username;
  const result = route(method, path, (body ?? {}) as Record<string, unknown>);
  return JSON.parse(JSON.stringify(result)) as T;
}
