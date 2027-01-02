import { queryOptions, useIsFetching, useMutation, useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useRef } from 'react';
import type { ConfigSnapshot, HttpClient } from '../../api/index';
import type { AppRuntime } from '../../app/index';
import { queryKeys, type StatePayload, type UiConfigPayload } from '../../query/index';
import type { DownloadPreviewBody, ProfileReport } from '../../ui/index';
import { episodeRequest } from './seriesHelpers';
import type {
  AppStateData, AvailabilityResponse, MergedRunCard, ProbeResult, SearchResultItem, SeasonTrackData,
  SeriesConfigEntry, SeriesEpisode, SeriesItem, SeriesSourceEntry, TrackServiceOption,
  UpgradesAllResponse, UpgradesSeriesResponse,
} from './types';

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
  upgrades: (tvdbId: number, watchScan = true) => watchScan
    ? (['series', tvdbId, 'upgrades'] as const)
    : (['series', tvdbId, 'upgrades', 'detail'] as const),
  health: ['series', 'health'] as const,
  release: (tvdbId: number, zone?: string | null) => ['series', tvdbId, 'release', zone ?? null] as const,
  profiles: (service: string) => ['series', 'profiles', service] as const,
  services: (service: string) => ['series', 'services', service] as const,
} as const;

export function completeEpisodes(payload: unknown, response: Response): SeriesEpisode[] | null {
  return response.headers.has('X-DownStream-Incomplete') ? null : payload as SeriesEpisode[];
}

export function catalogueRetryInterval(reads: number) {
  return reads <= 3 ? 1_000 : 30_000;
}

export function seriesEpisodesQueryOptions(http: HttpClient, series: SeriesItem, config?: SeriesConfigEntry, refresh = false) {
  const request = episodeRequest(series, config, refresh);
  return queryOptions<SeriesEpisode[] | null>({
    queryKey: seriesQueryKeys.episodes(series.id, request),
    queryFn: ({ signal }) => http.request(request.path, { signal, validate: completeEpisodes }),
    refetchInterval: ({ state }) => state.data === null && !state.error ? catalogueRetryInterval(state.dataUpdateCount) : false,
    staleTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
}

export function useSeriesEpisodes(runtime: AppRuntime, series: SeriesItem, config?: SeriesConfigEntry) {
  const { queryClient, http } = runtime;
  const normal = seriesEpisodesQueryOptions(http, series, config);
  const episodes = useQuery(normal);
  const refresh = seriesEpisodesQueryOptions(http, series, config, true);
  const recovery = useQuery({ ...refresh, enabled: false });
  const { refetch } = episodes;
  const loadingState = useIsFetching({ queryKey: queryKeys.state, exact: true });
  const previousLoadingState = useRef(loadingState);
  const incomplete = episodes.data === null;
  useEffect(() => {
    if (incomplete && previousLoadingState.current > 0 && loadingState === 0) void refetch();
    previousLoadingState.current = loadingState;
  }, [incomplete, loadingState, refetch]);
  const reload = useCallback(() => {
    // A refetch alone would join a still-pending first read from before the run ended.
    void queryClient.cancelQueries({ queryKey: seriesQueryKeys.episodesAll(series.id) });
    void refetch();
  }, [queryClient, series.id, refetch]);

  function reviewAgain(onFresh?: () => void) {
    void queryClient.cancelQueries({ queryKey: normal.queryKey, exact: true });
    // Cancellation can resolve a refetch with its previous answer. Never reuse a past recovery.
    void queryClient.resetQueries({ queryKey: refresh.queryKey, exact: true });
    void recovery.refetch({ throwOnError: true }).then(({ data }) => {
      queryClient.setQueryData(normal.queryKey, data);
      if (data) onFresh?.();
    }, () => {});
  }

  const error = recovery.errorUpdatedAt > Math.max(episodes.dataUpdatedAt, episodes.errorUpdatedAt)
    ? recovery.error : episodes.error;
  return {
    // A retry hides the message, but cached episodes stay unsafe until a successful read.
    episodes: error || recovery.isFetching ? null : episodes.data ?? null,
    isFetchedAfterMount: episodes.isFetchedAfterMount,
    error: episodes.isFetching || recovery.isFetching ? '' : error?.message ?? '',
    reload,
    reviewAgain,
  };
}

export function useSeriesUpgrades(runtime: AppRuntime, tvdbId: number, managed: boolean, watchScan = true) {
  const { http, queryClient } = runtime;
  const { refetch: readScan } = useQuery({
    queryKey: seriesQueryKeys.upgradesAll,
    enabled: false,
    queryFn: ({ signal }) => http.request<UpgradesAllResponse>('/api/upgrades', { signal }),
  });
  const query = useQuery<UpgradesSeriesResponse & { all: UpgradesAllResponse | undefined }>({
    queryKey: seriesQueryKeys.upgrades(tvdbId, watchScan),
    enabled: managed,
    refetchOnWindowFocus: false, refetchOnReconnect: false,
    refetchInterval: ({ state }) => watchScan && state.data?.all?.scan.running ? 1500 : false,
    refetchIntervalInBackground: true,
    queryFn: async ({ signal }) => {
      // Read the scan first so the last poll includes the final candidates.
      const all = watchScan ? (await readScan({ throwOnError: true, cancelRefetch: false })).data : undefined;
      signal.throwIfAborted();
      const result = await http.request<UpgradesSeriesResponse>(`/api/upgrades?tvdb=${String(tvdbId)}`, { signal });
      return { ...result, all };
    },
  });
  const { refetch } = query;
  const reload = useCallback(async () => {
    if (!managed) return false;
    void queryClient.cancelQueries({ queryKey: seriesQueryKeys.upgrades(tvdbId, watchScan), exact: true });
    if (watchScan) void queryClient.cancelQueries({ queryKey: seriesQueryKeys.upgradesAll, exact: true });
    return (await refetch()).isSuccess;
  }, [managed, queryClient, refetch, tvdbId, watchScan]);
  return { data: managed ? query.data : undefined, read: !managed || query.isFetched, reload };
}

export function useSeriesRunRefresh(
  runtime: AppRuntime, seriesCards: MergedRunCard[], reloadEpisodes: () => void, reloadUpgrades: () => Promise<boolean>,
) {
  const previous = useRef<MergedRunCard[]>([]);
  const { refetch: loadHealth } = useQuery({
    queryKey: seriesQueryKeys.health,
    enabled: false,
    queryFn: async ({ signal }) => {
      const health = await runtime.http.request<AppStateData['health']>('/api/ui/health', { signal });
      if (!signal.aborted) {
        runtime.queryClient.setQueryData<StatePayload>(queryKeys.state, (prev) => prev && { ...prev, health });
      }
      return health;
    },
  });
  useEffect(() => {
    const ids = new Set(seriesCards.map((card) => card.id));
    const ended = previous.current.some((card) => !card.waiting && !ids.has(card.id));
    previous.current = seriesCards;
    if (!ended) return;
    reloadEpisodes();
    void reloadUpgrades();
    void runtime.queryClient.cancelQueries({ queryKey: seriesQueryKeys.health });
    void loadHealth();
    void runtime.invalidateQueries({ queryKey: queryKeys.missing });
  }, [seriesCards, reloadEpisodes, reloadUpgrades, loadHealth, runtime]);
}

export const useSeriesUpgradeMutation = (runtime: AppRuntime, tvdbId: number) =>
  useMutation<unknown, Error, 'check' | 'stop'>({
    mutationFn: (kind) => runtime.http.request(`/api/upgrades/${kind}`, {
      method: 'POST', body: kind === 'stop' ? {} : { series: [tvdbId] },
    }),
    onSuccess: () => {
      void runtime.invalidateQueries({ queryKey: seriesQueryKeys.upgradesAll, refetchType: 'none' });
      void runtime.invalidateQueries({ queryKey: seriesQueryKeys.upgrades(tvdbId), refetchType: 'none' });
    },
  });

export const useProfilePreviewMutation = (http: HttpClient) =>
  useMutation<ProfileReport[], Error, DownloadPreviewBody>({
    mutationFn: (body) => http.request<ProfileReport[]>('/api/profiles/preview', { method: 'POST', body }),
  });

export const useSeriesDownloadMutation = (runtime: AppRuntime) =>
  useMutation<{ job_id?: string } | null, Error, DownloadPreviewBody>({
    mutationFn: (body) => runtime.http.request<{ job_id?: string } | null>('/api/ui/download', { method: 'POST', body }),
    onSuccess: () => {
      void runtime.invalidateQueries({ queryKey: queryKeys.runs.all });
      void runtime.invalidateQueries({ queryKey: queryKeys.missing });
      void runtime.invalidateQueries({ queryKey: seriesQueryKeys.upgradesAll });
      void runtime.invalidateQueries({
        queryKey: seriesQueryKeys.all,
        predicate: ({ queryKey }) => queryKey[1] === 'episodes' || queryKey[2] === 'upgrades',
        refetchType: 'none',
      });
    },
  });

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
