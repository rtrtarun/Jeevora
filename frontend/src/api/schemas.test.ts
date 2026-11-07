import { describe, expect, it } from 'vitest';
import { caseViewPageSchema, parseResponse, ResponseShapeError } from './schemas';
import { label, relative } from '../components/ui';

const item = {
  id: 'a', syntheticPatientId: 'SYN-1', status: 'RESULT_RECEIVED', overdue: false, escalationLevel: 0,
  closureStatus: 'OPEN', flagReasons: [], availableActions: [], version: 1, extra: 'kept',
};

describe('response validation', () => {
  it('accepts a well-formed page and keeps unknown fields', () => {
    const page = parseResponse(caseViewPageSchema, { items: [item], page: 0, size: 50, total: 1 }, 'case list');
    expect(page.items[0].syntheticPatientId).toBe('SYN-1');
    expect(page.items[0]).toHaveProperty('extra');
  });

  it('names the failing field without echoing values', () => {
    const bad = { items: [{ ...item, overdue: 'yes' }], page: 0, size: 50, total: 1 };
    expect(() => parseResponse(caseViewPageSchema, bad, 'case list')).toThrow(ResponseShapeError);
    expect(() => parseResponse(caseViewPageSchema, bad, 'case list')).toThrow(/items\.0\.overdue/);
    expect(() => parseResponse(caseViewPageSchema, bad, 'case list')).not.toThrow(/yes/);
  });

  it('rejects a missing envelope', () => {
    expect(() => parseResponse(caseViewPageSchema, [item], 'case list')).toThrow(ResponseShapeError);
  });
});

describe('display helpers', () => {
  it('labels codes for people', () => {
    expect(label('BLOCKED_FROM_CLOSURE')).toBe('Blocked from closure');
  });

  it('describes due times relative to now', () => {
    expect(relative(undefined)).toBe('—');
    expect(relative(new Date(Date.now() - 3 * 36e5).toISOString())).toBe('3 h overdue');
    expect(relative(new Date(Date.now() + 30 * 6e4 + 5000).toISOString())).toMatch(/^in (30|31) min$/);
  });
});
