import { queryOptions, useMutation } from '@tanstack/react-query';
import type { ConfigSnapshot, HttpClient } from '../../api/index';
import type { AppRuntime } from '../../app/index';
import { queryKeys, type StatePayload, type UiConfigPayload } from '../../query/index';
import type { AvailabilityResponse, ProbeResult, SearchResultItem, SeasonTrackData, SeriesConfigEntry, SeriesSourceEntry, TrackServiceOption } from './types';

export interface ReleaseSuggestion { time: string; day?: number }
export interface ReleaseApiResponse { suggestion?: ReleaseSuggestion | null; seen?: number }
export interface ProfilesApiResponse { profiles?: string[] }
export interface ServiceFlagSpec { flag: string }
export interface SeriesSearchPayload { show: { service: string; service_options: Record<string, unknown> }; query: string }
export interface SetSeriesHiddenVariables { tvdbId: number; hidden: boolean }
export interface RemoteLoginInputVariables { itemId: string; loginId: string; response: string }
export interface TracksApiResponse { services?: TrackServiceOption[]; seasons?: Record<string, SeasonTrackData | undefined> }
export interface ProbeSeriesTracksVariables { tvdbId: number; seasons: number[]; episodeIds: Record<string, number[]>; service?: string }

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
    staleTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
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

export const seriesReleaseQueryOptions = (http: HttpClient, tvdbId: number, zone?: string) =>
  queryOptions<ReleaseApiResponse>({
    queryKey: seriesQueryKeys.release(tvdbId, zone),
    queryFn: ({ signal }) => http.request<ReleaseApiResponse>(
      zone !== undefined ? `/api/series/${String(tvdbId)}/release?zone=${encodeURIComponent(zone)}` : `/api/series/${String(tvdbId)}/release`,
      { signal },
    ),
    staleTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });

export const seriesProfilesQueryOptions = (http: HttpClient, service: string) =>
  queryOptions<ProfilesApiResponse>({
    queryKey: seriesQueryKeys.profiles(service),
    queryFn: ({ signal }) => http.request<ProfilesApiResponse>(`/api/profiles/${encodeURIComponent(service)}`, { signal }),
    staleTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });

export const seriesServiceFlagsQueryOptions = (http: HttpClient, service: string) =>
  queryOptions<ServiceFlagSpec[]>({
    queryKey: seriesQueryKeys.services(service),
    queryFn: ({ signal }) => http.request<ServiceFlagSpec[]>(`/api/services/${encodeURIComponent(service)}`, { signal }),
    staleTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });

export const useSeriesSearchMutation = (http: HttpClient) =>
  useMutation<{ results: SearchResultItem[] }, Error, SeriesSearchPayload>({
    mutationFn: (body) => http.request<{ results: SearchResultItem[] }>('/api/series/search', { method: 'POST', body }),
  });

export const useSeriesHiddenMutation = (runtime: AppRuntime) =>
  useMutation<number[], Error, SetSeriesHiddenVariables>({
    mutationFn: ({ tvdbId, hidden }) => runtime.http.request<number[]>('/api/hidden', { method: 'POST', body: { tvdbId, hidden } }),
    onSuccess: (nextHidden) => {
      runtime.queryClient.setQueryData<StatePayload | undefined>(queryKeys.state, (prev) =>
        prev?.config ? { ...prev, config: { ...prev.config, hidden_series: nextHidden } } : prev,
      );
      runtime.queryClient.setQueryData<UiConfigPayload | undefined>(queryKeys.config, (prev) =>
        prev ? { ...prev, config: { ...prev.config, hidden_series: nextHidden } } : prev,
      );
      void runtime.queryClient.cancelQueries({ queryKey: queryKeys.config, exact: true });
    },
  });

export const useSeriesLanguageMutation = (http: HttpClient) =>
  useMutation<{ language: string }, Error, number>({
    mutationFn: (tvdbId) => http.request<{ language: string }>(`/api/series/${String(tvdbId)}/language`, { method: 'POST', body: {} }),
  });

export const useSeriesTracksMutation = (http: HttpClient) =>
  useMutation<TracksApiResponse, Error, ProbeSeriesTracksVariables>({
    mutationFn: ({ tvdbId, seasons, episodeIds, service }) =>
      http.request<TracksApiResponse>(`/api/series/${String(tvdbId)}/tracks`, {
        method: 'POST', body: { seasons, episodeIds, ...(service ? { service } : {}) },
      }),
  });

export const useRemoteLoginInputMutation = (http: HttpClient) =>
  useMutation<unknown, Error, RemoteLoginInputVariables>({
    mutationFn: ({ loginId, response }) =>
      http.request(`/api/remote-logins/${encodeURIComponent(loginId)}/input`, { method: 'POST', body: { response } }),
  });
