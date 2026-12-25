import { queryOptions, useMutation } from '@tanstack/react-query';
import type { ConfigSnapshot, HttpClient } from '../../api/index';
import type { AppRuntime } from '../../app/index';
import type { AvailabilityResponse, ProbeResult, SeriesConfigEntry, SeriesSourceEntry } from './types';

export type SeriesAvailabilityParams =
  | { readonly mode: 'cached' }
  | { readonly mode: 'live' }
  | { readonly mode: 'refresh'; readonly service?: string | null }
  | { readonly mode: 'episode'; readonly episodeId: number; readonly refresh?: boolean };

export interface SeriesEpisodesParams {
  readonly tvdbId?: number | null;
  readonly refresh?: boolean;
}

export interface ProbeRequestPayload {
  show: SeriesConfigEntry | SeriesSourceEntry;
  seriesId: number;
  title: string;
  tvdbId?: number;
  savedTvdbId?: number;
}

export interface ProbeQualitiesPayload {
  tvdbId: number;
  show: SeriesConfigEntry;
  seriesId: number;
  title: string;
  refresh?: boolean;
}

export interface SaveSeriesConfigVariables {
  config: ConfigSnapshot;
  tvdbId: number;
  edits: Record<string, unknown>;
  onAfterSave?: () => void;
}

export const seriesQueryKeys = {
  all: ['series'] as const,
  detail: (tvdbId: number) => ['series', tvdbId] as const,
  availabilityAll: (tvdbId: number) => ['series', tvdbId, 'availability'] as const,
  availability: (tvdbId: number, params: SeriesAvailabilityParams) =>
    params.mode === 'cached'
      ? (['series', tvdbId, 'availability', 'cached'] as const)
      : params.mode === 'live'
        ? (['series', tvdbId, 'availability', 'live'] as const)
        : params.mode === 'refresh'
          ? (['series', tvdbId, 'availability', 'refresh', params.service ?? null] as const)
          : (['series', tvdbId, 'availability', 'episode', params.episodeId, Boolean(params.refresh)] as const),
  probe: (tvdbId: number) => ['series', tvdbId, 'probe'] as const,
  episodesAll: (seriesId: number) => ['series', 'episodes', seriesId] as const,
  episodes: (seriesId: number, p: SeriesEpisodesParams = {}) =>
    ['series', 'episodes', seriesId, p.tvdbId ?? null, Boolean(p.refresh)] as const,
  upgradesAll: ['series', 'upgrades', 'all'] as const,
  upgrades: (tvdbId: number) => ['series', tvdbId, 'upgrades'] as const,
  health: ['series', 'health'] as const,
  release: (tvdbId: number, zone?: string | null) => ['series', tvdbId, 'release', zone ?? null] as const,
  profiles: (service: string) => ['series', 'profiles', service] as const,
  services: (service: string) => ['series', 'services', service] as const,
} as const;

export function seriesAvailabilitySearch(p: SeriesAvailabilityParams): string {
  if (p.mode === 'cached') return '?cached=1';
  if (p.mode === 'live') return '';
  if (p.mode === 'refresh') {
    const svc = p.service?.trim();
    return svc ? `?refresh=1&service=${svc.split(',').map(encodeURIComponent).join(',')}` : '?refresh=1';
  }
  return p.refresh ? `?episode=${String(p.episodeId)}&refresh=1` : `?episode=${String(p.episodeId)}`;
}

export const seriesAvailabilityPath = (tvdbId: number, p: SeriesAvailabilityParams): string =>
  `/api/series/${String(tvdbId)}/availability${seriesAvailabilitySearch(p)}`;

export function parseSeriesAvailabilityQuery(query = ''): SeriesAvailabilityParams {
  const search = query.startsWith('?') ? query.slice(1) : query;
  if (!search) return { mode: 'live' };
  const sp = new URLSearchParams(search);
  const epRaw = sp.get('episode');
  if (epRaw !== null && Number.isFinite(Number(epRaw))) {
    return { mode: 'episode', episodeId: Number(epRaw), refresh: sp.get('refresh') === '1' };
  }
  if (sp.get('refresh') === '1') {
    const service = sp.get('service');
    return service ? { mode: 'refresh', service } : { mode: 'refresh' };
  }
  return sp.get('cached') === '1' ? { mode: 'cached' } : { mode: 'live' };
}

export const sameSeriesAvailabilityParams = (a: SeriesAvailabilityParams, b: SeriesAvailabilityParams): boolean =>
  a.mode === b.mode &&
  (a.mode !== 'refresh' || (b.mode === 'refresh' && (a.service ?? null) === (b.service ?? null))) &&
  (a.mode !== 'episode' || (b.mode === 'episode' && a.episodeId === b.episodeId && Boolean(a.refresh) === Boolean(b.refresh)));

export const fetchSeriesAvailability = (http: HttpClient, tvdbId: number, p: SeriesAvailabilityParams, signal?: AbortSignal) =>
  http.request<AvailabilityResponse>(seriesAvailabilityPath(tvdbId, p), signal ? { signal } : undefined);

export const fetchSeriesProbe = (http: HttpClient, tvdbId: number, signal?: AbortSignal) =>
  http.request<ProbeResult | null>(`/api/probe/${String(tvdbId)}`, signal ? { signal } : undefined);

export const seriesAvailabilityQueryOptions = (http: HttpClient, tvdbId: number, p: SeriesAvailabilityParams) =>
  queryOptions<AvailabilityResponse>({
    queryKey: seriesQueryKeys.availability(tvdbId, p),
    queryFn: ({ signal }) => fetchSeriesAvailability(http, tvdbId, p, signal),
    staleTime: 0,
  });

export const seriesProbeQueryOptions = (http: HttpClient, tvdbId: number) =>
  queryOptions<ProbeResult | null>({
    queryKey: seriesQueryKeys.probe(tvdbId),
    queryFn: ({ signal }) => fetchSeriesProbe(http, tvdbId, signal),
    staleTime: 0,
  });

export const useProbeMutation = (http: HttpClient) =>
  useMutation<ProbeResult, unknown, ProbeRequestPayload>({
    mutationFn: (body) => http.request<ProbeResult>('/api/probe', { method: 'POST', body }),
  });

export const useProbeQualitiesMutation = (http: HttpClient) =>
  useMutation<Partial<ProbeResult>, unknown, ProbeQualitiesPayload>({
    mutationFn: (body) => http.request<Partial<ProbeResult>>('/api/probe/qualities', { method: 'POST', body }),
  });

export const useSaveSeriesConfigMutation = (runtime: AppRuntime) =>
  useMutation<ConfigSnapshot, unknown, SaveSeriesConfigVariables>({
    mutationFn: async ({ config, tvdbId, edits, onAfterSave }) => {
      const saved = await runtime.saveConfig(config, `series:${String(tvdbId)}`, edits);
      onAfterSave?.();
      return saved;
    },
  });
