import { afterEach, describe, expect, it, vi } from 'vitest';
import cases from '../../../../tests/web/fixtures/release_moments.json';
import { due, nextEp, release } from './seriesHelpers';

describe('release', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  // The same cases check the server's release_slot in tests/web/test_melbourne_dst.py.
  it.each(cases)('shows the server moment: $name', ({ airs, out }) => {
    vi.stubEnv('TZ', 'Australia/Melbourne');
    const shown = out ?? airs;
    const rel = release({ airDateUtc: airs, release: out });
    expect(rel?.at.toISOString()).toBe(new Date(shown).toISOString());
    expect(rel?.date).toEqual(new Date(`${shown.slice(0, 10)}T00:00`));
    expect(rel?.time).toBe(shown.slice(11, 16));
  });

  it('shows the second occurrence of a repeated hour on the browser clock', () => {
    vi.stubEnv('TZ', 'America/New_York');
    const rel = release({ release: '2026-11-01T17:30+11:00' });
    expect(rel?.time).toBe('01:30');
    expect(rel?.at.getTimezoneOffset()).toBe(300);
  });

  it('uses the release boundary in either direction and keeps undated episodes out of Missing', () => {
    const now = Date.parse('2026-07-14T11:00:00Z');
    for (const airDateUtc of ['2026-07-13T11:00:00Z', '2026-07-15T11:00:00Z']) {
      const episode = { airDateUtc, release: '2026-07-14T21:00:00+10:00' };
      expect(due(episode, now - 1)).toBe(false);
      expect(due(episode, now)).toBe(true);
    }
    expect(due({ airDateUtc: null }, now)).toBe(false);
    expect(due({ airDateUtc: '2026-07-14T11:00:00Z' }, now)).toBe(true);
  });

  it('picks the next episode by instant even across a clock change', () => {
    const ep = { title: '', seasonNumber: 1, monitored: true, hasFile: false };
    const eps = [
      { ...ep, id: 1, episodeNumber: 1, airDateUtc: '2026-04-04T10:00Z', release: '2026-04-05T02:15+10:00' },
      { ...ep, id: 2, episodeNumber: 2, airDateUtc: '2026-04-04T11:00Z', release: '2026-04-05T02:30+11:00' },
    ];
    expect(nextEp(eps, Date.parse('2026-04-04T15:00Z'))?.id).toBe(2);
    expect(nextEp(eps, Date.parse('2026-04-04T15:30Z'))?.id).toBe(1);
  });
});
