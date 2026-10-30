import type { CaseStatus } from '../api/types';

export function label(s: string): string {
  return s.toLowerCase().replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
}

export function fmt(iso?: string): string {
  return iso ? new Date(iso).toLocaleString() : '—';
}

export function relative(iso?: string): string {
  if (!iso) return '—';
  const ms = new Date(iso).getTime() - Date.now();
  const abs = Math.abs(ms);
  const hours = abs / 36e5;
  const text = hours < 1 ? `${Math.round(abs / 6e4)} min` : hours < 48 ? `${Math.round(hours)} h` : `${Math.round(hours / 24)} d`;
  return ms < 0 ? `${text} overdue` : `in ${text}`;
}

const tone: Partial<Record<CaseStatus, string>> = {
  NOTIFICATION_FAILED: 'bad',
  OPEN_ACTION_REQUIRED: 'bad',
  REFERRAL_REJECTED: 'bad',
  REFERRAL_STALLED: 'bad',
  ALTERNATIVE_PROVIDER_REQUIRED: 'bad',
  REFERRAL_INFO_REQUESTED: 'warn',
  APPOINTMENT_MISSED: 'bad',
  CARE_DECISION_PENDING: 'warn',
  CONFIRMATORY_TEST_PENDING: 'warn',
  CONSULTATION_PENDING: 'warn',
  CLOSED: 'done',
  CLOSURE_REVIEW_PENDING: 'info',
  CLINICAL_REVIEW_PENDING: 'warn',
};

export function StatusBadge({ status }: { status: CaseStatus }) {
  return <span className={`badge ${tone[status] ?? ''}`}>{label(status)}</span>;
}

export function ErrorNote({ error }: { error: string | null }) {
  return error ? <div className="alert error" role="alert">{error}</div> : null;
}

export function messageOf(e: unknown): string {
  return e instanceof Error ? e.message : 'Unexpected error';
}
