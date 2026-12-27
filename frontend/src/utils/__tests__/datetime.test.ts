import { describe, expect, it } from 'vitest';
import { parseApiDate } from '../datetime';

describe('parseApiDate', () => {
  it('treats naive ISO datetimes from the API as UTC', () => {
    const naive = parseApiDate('2026-12-28T04:48:00');
    const zulu = parseApiDate('2026-12-28T04:48:00Z');
    expect(naive.toISOString()).toBe('2026-12-28T04:48:00.000Z');
    expect(naive.getTime()).toBe(zulu.getTime());
  });

  it('keeps explicit offsets and Zulu timestamps', () => {
    expect(parseApiDate('2026-12-28T04:48:00+00:00').toISOString()).toBe(
      '2026-12-28T04:48:00.000Z',
    );
    expect(parseApiDate('2026-12-27T22:48:00-06:00').toISOString()).toBe(
      '2026-12-28T04:48:00.000Z',
    );
  });

  it('treats naive timestamps with microseconds as UTC', () => {
    expect(parseApiDate('2026-12-27T05:00:11.049796').toISOString()).toBe(
      '2026-12-27T05:00:11.049Z',
    );
  });
});
