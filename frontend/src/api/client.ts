import type {
  AiSummary, Analytics, AppointmentView, AuditView, CareDecision, CaseDetail, CaseFilters, CaseStatus, CaseView,
  ClosureCheck, CloseResult, CommunicationView, ConsultationKind, DemoUser, EventView, Me, OperationsStatus,
  OverrideRequest, OwnershipEntry, Page, Pathway, Queue, ReferralView, Team,
} from './types';
import { caseViewPageSchema, parseResponse } from './schemas';
import { DemoError, demoRequest } from './demo';

/** True in the static GitHub Pages build, which has no backend and uses the in-browser demo data. */
export const DEMO = import.meta.env.VITE_DEMO === 'true';

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public body?: unknown) {
    super(message);
  }
}

// Credentials live in memory only: reloading the page signs the user out.
let authHeader: string | null = null;
let tokenExpiresAt = 0;
let unauthorizedHandler: (() => void) | null = null;

/** Demo mode only (HTTP Basic with the placeholder password). */
export function setCredentials(username: string, password: string) {
  authHeader = 'Basic ' + btoa(`${username}:${password}`);
  tokenExpiresAt = 0;
}

/** OAuth2 mode: the access token obtained through Authorization Code + PKCE. */
export function setBearerToken(accessToken: string, expiresAt: number) {
  authHeader = `Bearer ${accessToken}`;
  tokenExpiresAt = expiresAt;
}

export function clearCredentials() {
  authHeader = null;
  tokenExpiresAt = 0;
}

/** Called when a bearer session has expired or the API refused the token. */
export function onUnauthorized(handler: () => void) {
  unauthorizedHandler = handler;
}

// Largest page the API serves for list endpoints; the screens show one page of a case's history.
const COLLECTION_SIZE = 200;

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (DEMO) {
    const user = authHeader?.startsWith('Basic ') ? atob(authHeader.slice(6)).split(':')[0] : null;
    try {
      return await demoRequest<T>(method, path, body, user);
    } catch (e) {
      if (e instanceof DemoError) throw new ApiError(e.status, e.code, e.message, e.body);
      throw e;
    }
  }
  if (tokenExpiresAt > 0 && Date.now() > tokenExpiresAt - 15_000) {
    clearCredentials();
    unauthorizedHandler?.();
    throw new ApiError(401, 'SESSION_EXPIRED', 'Your session has expired. Sign in again.');
  }
  const headers: Record<string, string> = {};
  if (authHeader) headers.Authorization = authHeader;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(`/api/v1${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  const parsed = text ? JSON.parse(text) : undefined;
  if (!res.ok) {
    if (res.status === 401 && tokenExpiresAt > 0) {
      clearCredentials();
      unauthorizedHandler?.();
    }
    throw new ApiError(res.status, parsed?.code ?? 'ERROR', parsed?.message ?? res.statusText, parsed);
  }
  return parsed as T;
}

export const api = {
  me: () => request<Me>('GET', '/me'),
  users: () => request<Page<DemoUser>>('GET', `/users?size=${COLLECTION_SIZE}`).then((p) => p.items),
  analytics: () => request<Analytics>('GET', '/analytics/summary'),
  runGapDetection: () => request<Record<string, number>>('POST', '/admin/gap-detection/run'),

  listCases: (queue: Queue, page = 0, size = 50, filters: CaseFilters = {}) => {
    const params = new URLSearchParams({ queue, page: String(page), size: String(size) });
    for (const [k, v] of Object.entries(filters)) if (v) params.set(k, v);
    return request<Page<CaseView>>('GET', `/cases?${params.toString()}`).then(
      (p) => parseResponse(caseViewPageSchema, p, 'case list') as unknown as Page<CaseView>,
    );
  },
  operationsStatus: () => request<OperationsStatus>('GET', '/operations/status'),
  getCase: (id: string) => request<CaseDetail>('GET', `/cases/${id}`),
  timeline: (id: string) =>
    request<Page<EventView>>('GET', `/cases/${id}/timeline?size=${COLLECTION_SIZE}`).then((p) => p.items),
  audit: (id: string) =>
    request<Page<AuditView>>('GET', `/cases/${id}/audit?size=${COLLECTION_SIZE}`).then((p) => p.items),
  createCase: (syntheticPatientId: string, resultCategory: string) =>
    request<CaseView>('POST', '/cases', {
      syntheticPatientId, resultCategory, sourceSystem: 'MANUAL-ENTRY',
      externalEventId: `MANUAL-${Date.now()}`,
    }),
  assign: (id: string, ownerId: string | undefined, expectedVersion: number, teamCode?: string, reason?: string) =>
    request<CaseView>('POST', `/cases/${id}/assign`, { ownerId, teamCode, reason, expectedVersion }),
  teams: () => request<Page<Team>>('GET', `/teams?size=${COLLECTION_SIZE}`).then((p) => p.items),
  ownershipHistory: (id: string) =>
    request<Page<OwnershipEntry>>('GET', `/cases/${id}/ownership-history?size=${COLLECTION_SIZE}`).then((p) => p.items),
  bookAppointment: (referralId: string, scheduledAt: string) =>
    request<AppointmentView>('POST', `/referrals/${referralId}/appointments`, { scheduledAt }),
  updateAppointment: (id: string, status: string) =>
    request<AppointmentView>('PATCH', `/appointments/${id}`, { status }),
  requestOverride: (id: string, expectedVersion: number, reason: string, waivedEvidence: string[]) =>
    request<OverrideRequest>('POST', `/cases/${id}/closure-override-requests`, { expectedVersion, reason, waivedEvidence }),
  decideOverride: (requestId: string, approve: boolean, note?: string) =>
    request<OverrideRequest>('POST', `/closure-override-requests/${requestId}/decision`, { approve, note }),
  reopen: (id: string, expectedVersion: number, reason: string) =>
    request<CaseView>('POST', `/cases/${id}/reopen`, { expectedVersion, reason }),
  act: (id: string, body: {
    action: string; expectedVersion: number; reference?: string; note?: string;
    decision?: Pathway; targetStatus?: CaseStatus; careDecision?: CareDecision; consultationKind?: ConsultationKind;
  }) => request<CaseView>('POST', `/cases/${id}/actions`, body),
  aiSummary: (id: string) => request<AiSummary>('POST', `/cases/${id}/ai-summary`),
  draft: (id: string) => request<CommunicationView>('POST', `/cases/${id}/draft-communication`),
  createReferral: (id: string, receivingProviderId: string, expectedVersion: number) =>
    request<ReferralView>('POST', `/cases/${id}/referrals`, { receivingProviderId, expectedVersion }),
  referralEvent: (referralId: string, type: string) =>
    request<{ applied: boolean; duplicate: boolean; message: string }>('POST', `/referrals/${referralId}/events`, {
      externalEventId: `UI-${type}-${Date.now()}`, type,
    }),
  closureCheck: (id: string) => request<ClosureCheck>('POST', `/cases/${id}/closure-check`),
  close: async (id: string, note: string, expectedVersion: number, overrideRequestId?: string): Promise<CloseResult> => {
    try {
      return await request<CloseResult>('POST', `/cases/${id}/close`, { note, expectedVersion, overrideRequestId });
    } catch (e) {
      // A blocked closure is a normal outcome (HTTP 422 with the missing evidence), not a failure.
      if (e instanceof ApiError && e.status === 422 && e.body && typeof e.body === 'object' && 'closed' in e.body) {
        return e.body as CloseResult;
      }
      throw e;
    }
  },

  drafts: () => request<Page<CommunicationView>>('GET', `/drafts?size=${COLLECTION_SIZE}`).then((p) => p.items),
  editDraft: (id: string, text: string) => request<CommunicationView>('PATCH', `/drafts/${id}`, { text }),
  approveDraft: (id: string, simulatedDelivery: 'DELIVERED' | 'FAILED') =>
    request<CommunicationView>('POST', `/drafts/${id}/approve`, { simulatedDelivery }),
  rejectDraft: (id: string, reason: string) => request<CommunicationView>('POST', `/drafts/${id}/reject`, { reason }),
};
