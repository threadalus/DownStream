import { queryOptions } from '@tanstack/react-query';
import {
  parseBusyPayload,
  parseCountsPayload,
  parseSessionPayload,
  parseUiConfigPayload,
  parseInboxPayload, parseLeftoversPayload, parseMoviesPayload, parseRunsListPayload, parseRunsLivePayload,
  parseServiceChecksPayload, parseServiceCookiesPayload, parseServiceStatusPayload, parseStatePayload,
  type BusyPayload,
  type CountsPayload,
  type HttpClient,
  type LiveRunCard,
  type SessionPayload,
  type UiConfigPayload,
} from '../api/index';

export type { UiConfigPayload };

export type ServiceStatusMode = 'default' | 'auth' | 'full';

export type StatePayload = ReturnType<typeof parseStatePayload>;

export interface RunHistoryRow {
  id: string;
  [key: string]: unknown;
}
export interface LeftoversPayload {
  items: unknown[];
  [key: string]: unknown;
}

export interface MoviesPayload {
  radarr: boolean;
  ended?: number;
  movies: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export interface InboxPayload {
  lastSync?: string | null;
  nextSync?: string;
  read_at?: string;
  unread?: number;
  items: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export interface UpgradeGroup {
  group: string;
  where?: string;
  series: number[];
}

export interface UpgradeGroupsPayload {
  groups: UpgradeGroup[];
  none: number[];
}

export interface ServiceStatusPayload {
  downloader?: { ok: boolean | null; error?: string; proxy_refused?: string | number | null; [key: string]: unknown };
  authentication?: Record<string, Record<string, unknown>>;
  authentication_methods?: Record<string, string[]>;
  [key: string]: unknown;
}

export interface ServiceCookiesPayload {
  used: string[];
  files: Record<string, unknown[]>;
  error?: string;
  [key: string]: unknown;
}

export type ServiceChecksPayload = ReturnType<typeof parseServiceChecksPayload>;

export const queryKeys = {
  session: ['session'] as const,
  state: ['state'] as const,
  upgrades: ['upgrades', 'list'] as const,
  upgradeGroups: ['upgrades', 'groups'] as const,
  missing: ['missing'] as const,
  calendar: ['calendar'] as const,
  counts: ['counts'] as const,
  stats: ['stats'] as const,
  busy: ['busy'] as const,
  runs: {
    all: ['runs'] as const,
    list: ['runs', 'list'] as const,
    live: ['runs', 'live'] as const,
    batch: (batches: readonly string[]) => ['runs', 'batch', batches] as const,
  },
  leftovers: ['leftovers'] as const,
  movies: ['movies'] as const,
  inbox: ['inbox'] as const,
  config: ['ui', 'config'] as const,
  syncLog: ['sync', 'log'] as const,
  services: {
    all: ['services'] as const,
    status: (mode: ServiceStatusMode = 'default') => ['services', 'status', mode] as const,
    cookies: ['services', 'cookies'] as const,
    checks: ['services', 'checks'] as const,
  },
} as const;

export function sessionQueryOptions(http: HttpClient) {
  return queryOptions<SessionPayload>({
    queryKey: queryKeys.session,
    queryFn: ({ signal }) =>
      http.request('/api/session', {
        signal,
        abortWithSession: false,
        validate: parseSessionPayload,
      }),
    staleTime: 0,
  });
}

export function stateQueryOptions(http: HttpClient) {
  return queryOptions<StatePayload>({
    queryKey: queryKeys.state,
    queryFn: ({ signal }) => http.request('/api/state', { signal, validate: parseStatePayload }),
    staleTime: 0,
  });
}

export function countsQueryOptions(http: HttpClient) {
  return queryOptions<CountsPayload>({
    queryKey: queryKeys.counts,
    queryFn: ({ signal }) =>
      http.request('/api/counts', {
        signal,
        validate: parseCountsPayload,
      }),
    staleTime: 0,
  });
}

export function busyQueryOptions(http: HttpClient) {
  return queryOptions<BusyPayload>({
    queryKey: queryKeys.busy,
    queryFn: ({ signal }) =>
      http.request('/api/busy', {
        signal,
        validate: parseBusyPayload,
      }),
    staleTime: 0,
  });
}

export function runsListQueryOptions(http: HttpClient) {
  return queryOptions<RunHistoryRow[]>({
    queryKey: queryKeys.runs.list,
    queryFn: ({ signal }) => http.request('/api/runs', { signal, validate: parseRunsListPayload }),
    staleTime: 0,
  });
}

export function runsLiveQueryOptions(http: HttpClient) {
  return queryOptions<LiveRunCard[]>({
    queryKey: queryKeys.runs.live,
    queryFn: ({ signal }) => http.request('/api/runs?live=1', { signal, validate: parseRunsLivePayload }),
    staleTime: 0,
  });
}

export function leftoversQueryOptions(http: HttpClient) {
  return queryOptions<LeftoversPayload>({
    queryKey: queryKeys.leftovers,
    queryFn: ({ signal }) => http.request('/api/leftovers', { signal, validate: parseLeftoversPayload }),
    staleTime: 0,
  });
}

export function moviesQueryOptions(http: HttpClient) {
  return queryOptions<MoviesPayload>({
    queryKey: queryKeys.movies,
    queryFn: ({ signal }) => http.request('/api/movies', { signal, validate: parseMoviesPayload }),
    staleTime: 0,
  });
}

export function upgradesQueryOptions(http: HttpClient) {
  return queryOptions({
    queryKey: queryKeys.upgrades,
    queryFn: ({ signal }) => http.request('/api/upgrades', { signal }),
    staleTime: 0,
  });
}

export function missingQueryOptions(http: HttpClient) {
  return queryOptions({
    queryKey: [...queryKeys.missing, ''],
    queryFn: ({ signal }) => http.request('/api/missing', { signal }),
    staleTime: 0,
  });
}

export function upgradeGroupsQueryOptions(http: HttpClient) {
  return queryOptions<UpgradeGroupsPayload>({
    queryKey: queryKeys.upgradeGroups,
    queryFn: ({ signal }) => http.request<UpgradeGroupsPayload>('/api/upgrades/groups', { signal }),
    staleTime: 0,
  });
}

export function inboxQueryOptions(http: HttpClient) {
  return queryOptions<InboxPayload>({
    queryKey: queryKeys.inbox,
    queryFn: ({ signal }) => http.request('/api/inbox', { signal, validate: parseInboxPayload }),
    staleTime: 0,
  });
}

export function uiConfigQueryOptions(http: HttpClient) {
  return queryOptions<UiConfigPayload>({
    queryKey: queryKeys.config,
    queryFn: ({ signal }) =>
      http.request('/api/ui/config', {
        signal,
        validate: parseUiConfigPayload,
        reuseUnchanged: true,
      }),
    staleTime: 0,
  });
}


export function serviceStatusPath(mode: ServiceStatusMode = 'default'): string {
  if (mode === 'auth') {
    return '/api/status?auth=1';
  }
  if (mode === 'full') {
    return '/api/status?full=1';
  }
  return '/api/status';
}

export function serviceStatusQueryOptions(http: HttpClient, mode: ServiceStatusMode = 'default') {
  return queryOptions<ServiceStatusPayload>({
    queryKey: queryKeys.services.status(mode),
    queryFn: ({ signal }) => http.request(serviceStatusPath(mode), { signal, validate: parseServiceStatusPayload }),
    staleTime: 0,
  });
}

export function serviceCookiesQueryOptions(http: HttpClient) {
  return queryOptions<ServiceCookiesPayload>({
    queryKey: queryKeys.services.cookies,
    queryFn: ({ signal }) => http.request('/api/cookies', { signal, validate: parseServiceCookiesPayload }),
    staleTime: 0,
  });
}

export function serviceChecksQueryOptions(http: HttpClient) {
  return queryOptions<ServiceChecksPayload>({
    queryKey: queryKeys.services.checks,
    queryFn: ({ signal }) => http.request('/api/service-checks', { signal, validate: parseServiceChecksPayload }),
    staleTime: 0,
  });
}
