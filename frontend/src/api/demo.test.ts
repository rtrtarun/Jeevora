import { describe, expect, it } from 'vitest';
import type { CaseDetail, CaseView, CloseResult, CommunicationView, Page } from './types';
import { DemoError, demoRequest } from './demo';

const call = <T>(method: string, path: string, body?: unknown, user = 'coordinator1') => demoRequest<T>(method, path, body, user);

describe('static demo backend', () => {
  it('refuses calls without a signed-in user', async () => {
    await expect(demoRequest('GET', '/me', undefined, null)).rejects.toBeInstanceOf(DemoError);
  });

  it('lists seeded cases and walks one case from draft to acknowledgement', async () => {
    const open = await call<Page<CaseView>>('GET', '/cases?queue=OPEN&page=0&size=50');
    expect(open.total).toBeGreaterThan(5);
    const c = open.items.find((x) => x.syntheticPatientId === 'SYN-1002')!;
    const drafts = await call<Page<CommunicationView>>('GET', '/drafts?size=200');
    const draft = drafts.items.find((d) => d.caseId === c.id)!;
    await call('POST', `/drafts/${draft.id}/approve`, { simulatedDelivery: 'DELIVERED' });
    const after = await call<CaseDetail>('GET', `/cases/${c.id}`);
    expect(after.caseView.status).toBe('ACKNOWLEDGEMENT_PENDING');
    expect(after.caseView.availableActions).toContain('RECORD_ACKNOWLEDGEMENT');
  });

  it('blocks closure without evidence and closes with it', async () => {
    const all = await call<Page<CaseView>>('GET', '/cases?queue=ALL&size=50');
    const blocked = all.items.find((x) => x.syntheticPatientId === 'SYN-1011')!;
    await expect(call('POST', `/cases/${blocked.id}/close`, { note: 'x', expectedVersion: blocked.version })).rejects.toMatchObject({ status: 422 });
    const ok = all.items.find((x) => x.syntheticPatientId === 'SYN-1012')!;
    const res = await call<CloseResult>('POST', `/cases/${ok.id}/close`, { note: 'done', expectedVersion: ok.version }, 'clinician1');
    expect(res.closed).toBe(true);
  });
});
