import { describe, expect, it, vi } from 'vitest';
import type { HttpClient } from '../../api/index';
import {
  parseSeriesAvailabilityQuery,
  seriesAvailabilityPath,
  seriesAvailabilityQueryOptions,
  seriesProbeQueryOptions,
  seriesQueryKeys,
} from './queries';

describe('series query keys and helpers', () => {
  it('encodes cached, live, refresh, and episode availability modes distinctly', () => {
    const keys = [
      seriesQueryKeys.availability(900001, { mode: 'cached' }),
      seriesQueryKeys.availability(900001, { mode: 'live' }),
      seriesQueryKeys.availability(900001, { mode: 'refresh' }),
      seriesQueryKeys.availability(900001, { mode: 'refresh', service: 'ATVP' }),
      seriesQueryKeys.availability(900001, { mode: 'episode', episodeId: 201 }),
      seriesQueryKeys.availability(900001, { mode: 'episode', episodeId: 201, refresh: true }),
    ];
    expect(new Set(keys.map((k) => JSON.stringify(k))).size).toBe(6);
    expect(seriesAvailabilityPath(900001, { mode: 'cached' })).toBe('/api/series/900001/availability?cached=1');
    expect(seriesAvailabilityPath(900001, { mode: 'live' })).toBe('/api/series/900001/availability');
    expect(seriesAvailabilityPath(900001, { mode: 'refresh', service: 'ATVP,AMZN' })).toBe('/api/series/900001/availability?refresh=1&service=ATVP,AMZN');
    expect(seriesAvailabilityPath(900001, { mode: 'episode', episodeId: 201, refresh: true })).toBe('/api/series/900001/availability?episode=201&refresh=1');
  });

  it('round-trips query strings and builds signal-aware queryOptions', async () => {
    expect(parseSeriesAvailabilityQuery('?cached=1')).toEqual({ mode: 'cached' });
    expect(parseSeriesAvailabilityQuery('')).toEqual({ mode: 'live' });
    expect(parseSeriesAvailabilityQuery('?refresh=1&service=ATVP')).toEqual({ mode: 'refresh', service: 'ATVP' });
    expect(parseSeriesAvailabilityQuery('?episode=201&refresh=1')).toEqual({ mode: 'episode', episodeId: 201, refresh: true });
    expect(seriesQueryKeys.probe(900001)).toEqual(['series', 900001, 'probe']);
    expect(seriesQueryKeys.episodes(12, { tvdbId: 900001, refresh: true })).toEqual(['series', 'episodes', 12, 900001, true]);
    expect(seriesQueryKeys.upgrades(900001)).toEqual(['series', 900001, 'upgrades']);
    expect(seriesQueryKeys.release(900001, 'Australia/Melbourne')).toEqual(['series', 900001, 'release', 'Australia/Melbourne']);
    expect(seriesQueryKeys.profiles('ATVP')).toEqual(['series', 'profiles', 'ATVP']);
    expect(seriesQueryKeys.services('ATVP')).toEqual(['series', 'services', 'ATVP']);

    const request = vi.fn().mockResolvedValue({ services: [] });
    const http = { request } as unknown as HttpClient;
    const signal = new AbortController().signal;
    const avail = seriesAvailabilityQueryOptions(http, 900001, { mode: 'cached' });
    await avail.queryFn?.({ signal, queryKey: avail.queryKey, meta: undefined, client: {} as never });
    const probe = seriesProbeQueryOptions(http, 900001);
    await probe.queryFn?.({ signal, queryKey: probe.queryKey, meta: undefined, client: {} as never });
    expect(request).toHaveBeenCalledWith('/api/series/900001/availability?cached=1', { signal });
    expect(request).toHaveBeenCalledWith('/api/probe/900001', { signal });
  });
});
