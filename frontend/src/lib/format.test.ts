import { fmtDuration, parseUtc } from './format';

describe('timestamps are UTC whether or not they say so', () => {
  it('reads a zoneless timestamp (as SQLite returns it) as UTC, not local time', () => {
    expect(parseUtc('2026-12-19T05:51:18.576944').toISOString()).toBe('2026-12-19T05:51:18.576Z');
    expect(parseUtc('2026-12-19 05:51:18').toISOString()).toBe('2026-12-19T05:51:18.000Z');
    expect(parseUtc('2026-12-19T05:51:18+00:00').toISOString()).toBe('2026-12-19T05:51:18.000Z');
    expect(parseUtc('2026-12-19T11:21:18+05:30').toISOString()).toBe('2026-12-19T05:51:18.000Z');
    expect(parseUtc('2026-12-19T05:51:18Z').toISOString()).toBe('2026-12-19T05:51:18.000Z');
  });
  it('measures a duration between a zoned and a zoneless timestamp correctly', () => {
    expect(fmtDuration('2026-12-19T05:51:18', '2026-12-19T05:51:20+00:00')).toBe('2.0 s');
  });
});
