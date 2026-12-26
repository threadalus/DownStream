import { afterEach, describe, expect, it, vi } from 'vitest';
import cases from '../../../../tests/web/fixtures/release_moments.json';
import { epAtMs } from '../schedule/scheduleHelpers';
import {
  asAppState,
  displayUses,
  due,
  nextEp,
  nextReleaseMs,
  numbering,
  release,
  replaceNote,
  upgradeLabel,
  uses,
} from './seriesHelpers';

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
      id: 1, tvdbId: 900001, title: 'Harbor Lights',
      nextAiring: '2026-07-14T20:00Z',
      nextRelease: first,
      missing: 1,
      upcomingReleases: [{ at: first, newMissing: 2 }, { at: last, newMissing: 0 }],
    };
    const snapshot = { config: { versions: {} }, series: [series] };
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

describe('series display-service helpers (ATVP vs ITUNES)', () => {
  const svc = (tag: string) => ({ ATVP: 'Apple TV+', ITUNES: 'iTunes', STAN: 'Stan' })[tag] ?? tag;

  it('keeps uses on adapter tags while displayUses separates Apple TV+ and iTunes without leaking season_ladders', () => {
    const itunesOnly = {
      sources: [{ service: 'ATVP', title: 'show', service_options: { '--catalog': 'itunes' } }],
      season_ladders: { '1': '4K' },
    };
    expect(uses(itunesOnly)).toEqual(['ATVP']);
    expect(displayUses(itunesOnly)).toEqual(['ITUNES']);

    const bothApple = {
      sources: [
        { service: 'ATVP', title: 'show', service_options: { '--catalog': 'itunes' } },
        { service: 'ATVP', title: 'show' },
      ],
    };
    expect([...new Set(uses(bothApple))]).toEqual(['ATVP']);
    expect(displayUses(bothApple)).toEqual(['ITUNES', 'ATVP']);

    const legacyItunes = {
      service: 'ATVP',
      title: 'show',
      service_options: { '--catalog': 'itunes' },
      season_pages: { '2': { service: 'STAN', url: 'https://stan.example/s2' } },
    };
    expect(uses(legacyItunes)).toEqual(['ATVP', 'STAN']);
    expect(displayUses(legacyItunes)).toEqual(['ITUNES', 'STAN']);
  });

  it('uses iTunes in numbering, upgradeLabel, and replaceNote', () => {
    expect(
      numbering(
        { service: 'ATVP', service_options: { '--catalog': 'itunes' }, season_map: { 1: 2 } },
        svc,
      ),
    ).toBe('Sonarr season 1 is season 2 on iTunes');

    expect(
      upgradeLabel(
        { better: '2160p DV', service: 'ATVP', display_service: 'ITUNES' },
        {},
        { seasonNumber: 1 },
        svc,
      ),
    ).toBe('Upgrade to 2160p on iTunes');

    // Legacy single-source iTunes config fallback when item carries no display_service
    expect(
      upgradeLabel(
        { better: '2160p DV' },
        { service: 'ATVP', service_options: { '--catalog': 'itunes' } },
        { seasonNumber: 1 },
        svc,
      ),
    ).toBe('Upgrade to 2160p on iTunes');

    // Multi-source iTunes config with top-level or per-source ATVP season_pages keeps iTunes label
    expect(
      upgradeLabel(
        { better: '2160p DV' },
        {
          sources: [{ service: 'ATVP', title: 'show', service_options: { '--catalog': 'itunes' } }],
          season_pages: { '2': { service: 'ATVP', url: 'https://tv.apple.com/s2' } },
        },
        { seasonNumber: 2 },
        svc,
      ),
    ).toBe('Upgrade to 2160p on iTunes');

    expect(
      upgradeLabel(
        { better: '2160p DV' },
        {
          sources: [
            { service: 'ATVP', title: 'show-sub' },
            {
              service: 'ATVP',
              title: 'show-itunes',
              service_options: { '--catalog': 'itunes' },
              season_pages: { '2': { service: 'ATVP', url: 'https://tv.apple.com/s2' } },
            },
          ],
        },
        { seasonNumber: 2 },
        svc,
      ),
    ).toBe('Upgrade to 2160p on iTunes');

    expect(
      replaceNote(
        {
          services: new Set(['ITUNES']),
          seasons: new Map(),
          episodes: new Map([
            [
              1,
              {
                services: [
                  {
                    service: 'ITUNES',
                    change: false,
                    resolution: '2160p',
                    sample: null,
                  },
                ],
                upgrade: null,
              },
            ],
          ]),
        },
        [
          {
            id: 1,
            seasonNumber: 1,
            episodeNumber: 1,
            title: 'Pilot',
            hasFile: true,
            monitored: true,
            file: { height: 1080 },
          },
        ],
        svc,
      ),
    ).toBe('\nOn disk: 1080p\niTunes 2160p');
  });
});
