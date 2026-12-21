import { afterEach, describe, expect, it, vi } from 'vitest';
import cases from '../../../../tests/web/fixtures/release_moments.json';
import { epAtMs } from '../schedule/scheduleHelpers';
import { asAppState, due, nextEp, nextReleaseMs, release } from './seriesHelpers';

describe('episode releases', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.useRealTimers();
  });

  it.each(cases)('shows the server moment: $name', ({ airs, out }) => {
    vi.stubEnv('TZ', 'Australia/Melbourne');
    const shown = out ?? airs;
    const rel = release(epAtMs({ airDateUtc: airs, release: out }));
    expect(rel?.at.toISOString()).toBe(new Date(shown).toISOString());
    expect(rel?.date).toEqual(new Date(`${shown.slice(0, 10)}T00:00`));
    expect(rel?.time).toBe(shown.slice(11, 16));
  });

  it.each([
    ['UTC', '2026-07-14T21:00+10:00', '2026-07-14', '11:00'],
    ['America/New_York', '2026-07-14T21:00+10:00', '2026-07-14', '07:00'],
    ['America/New_York', '2026-11-01T17:30+11:00', '2026-11-01', '01:30'],
    ['America/New_York', '2026-10-04T04:30+11:00', '2026-10-03', '13:30'],
  ])('formats %s local time for %s', (tz, slot, date, time) => {
    vi.stubEnv('TZ', tz);
    const rel = release(Date.parse(slot));
    expect(rel?.date).toEqual(new Date(`${date}T00:00`));
    expect(rel?.time).toBe(time);
    expect(rel?.at).toEqual(new Date(slot));
  });

  it('counts a group once and stops offering an early release before its air date', () => {
    const first = '2026-07-13T20:00Z';
    const last = '2026-07-13T20:35Z';
    const series = {
      nextAiring: '2026-07-14T20:00Z',
      nextRelease: first,
      missing: 1,
      upcomingReleases: [{ at: first, newMissing: 2 }, { at: last, newMissing: 0 }],
    };
    const snapshot = { config: {}, series: [series] };
    const at = (time: string) => asAppState(snapshot, Date.parse(time))?.series[0];
    expect(at(first)).toMatchObject({ missing: 3, nextRelease: last });
    const finished = at(last);
    expect(finished).toMatchObject({ missing: 3, nextRelease: null });
    expect(finished && nextReleaseMs(finished)).toBeNaN();
    expect(series.missing).toBe(1);
  });

  it('orders by release and changes from upcoming to due at the release instant', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-07-13T19:00Z'));
    const base = { seasonNumber: 1, title: '', hasFile: false, monitored: true };
    const later = { ...base, id: 1, episodeNumber: 1, airDateUtc: '2026-07-12T21:00Z', release: '2026-07-13T21:00Z' };
    const first = { ...base, id: 2, episodeNumber: 2, airDateUtc: '2026-07-14T20:00Z', release: '2026-07-13T20:00Z' };
    const unmonitored = { ...first, monitored: false, release: '2026-07-13T19:30Z' };
    expect(nextEp([later, unmonitored, first])).toBe(first);
    expect(due(later)).toBe(false);
    vi.setSystemTime(new Date(first.release));
    expect(due(first)).toBe(true);
    expect(nextEp([later, first])).toBe(later);
    expect(due({ airDateUtc: null })).toBe(false);
    expect(due({ airDateUtc: later.airDateUtc })).toBe(true);
  });
});
