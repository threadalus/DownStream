import { useInfiniteQuery, useMutation, useQuery, type InfiniteData } from '@tanstack/react-query';
import { useSyncExternalStore } from 'react';
import { isRecord, isFiniteNumber, PayloadValidationError } from '../../api/schemas/primitives';
import { UNREADABLE_ANSWER_MESSAGE, type BusyPayload, type HttpClient } from '../../api/index';
import type { AppRuntime } from '../../app/index';
import { leftoversQueryOptions, queryKeys, useSensitiveMutation } from '../../query/index';
import { PAGE_SIZE, isDownloadRun, type DownloadRun, type LeftoverItem, type PaginatedRunsResponse } from './downloadsModel';
import type { RetryPayload } from './JobOptionsSheet';

export type RunsPagePayload = { readonly kind: 'raw'; readonly runs: DownloadRun[] } | { readonly kind: 'paginated'; readonly page: PaginatedRunsResponse };
export interface JobOptionsPayload { readonly options: Record<string, unknown>; readonly service_options: Record<string, unknown> }
export interface DownloaderLogPayload { readonly log?: string }
export interface RetryOriginEntry { readonly origin: string; readonly pending: boolean }
export type JobControlVariables = { readonly kind: 'pause' | 'resume' | 'stop' | 'delete'; readonly batch: string } | { readonly kind: 'pause-all' | 'resume-all' };
export type QueueActionVariables = { readonly kind: 'add'; readonly episodeId: number; readonly batch: string | null | undefined; readonly run: string } | { readonly kind: 'remove'; readonly episodeId: number };

const Q_OPTS = { staleTime: 0, refetchOnMount: 'always', refetchOnWindowFocus: false, refetchOnReconnect: false, networkMode: 'always' } as const;
const EMPTY_BUSY: BusyPayload = { running: 0, queued: 0, approvals: [] };
export const promptAnswerKey = (runId: string, promptId: string): string => `${runId}:${promptId}`;

function createDownloadsLocalStore() {
  let snap: { promptAnswers: Readonly<Record<string, string>>; retryOrigins: Readonly<Record<number, RetryOriginEntry>> } = { promptAnswers: {}, retryOrigins: {} };
  let pendingLogToggle: { rowId: string; filter: string } | null = null;
  const listeners = new Set<() => void>();
  const emit = (next: typeof snap) => { snap = next; for (const fn of [...listeners]) fn(); };
  return {
    getSnapshot: () => snap,
    subscribe: (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; },
    setPromptAnswer: (k: string, v: string) => { if (snap.promptAnswers[k] !== v) emit({ ...snap, promptAnswers: { ...snap.promptAnswers, [k]: v } }); },
    clearPromptAnswer: (k: string) => { if (k in snap.promptAnswers) emit({ ...snap, promptAnswers: Object.fromEntries(Object.entries(snap.promptAnswers).filter(([key]) => key !== k)) }); },
    markRetries: (origins: ReadonlyArray<{ id: number; origin: string }>, pending: boolean) => { const next: Record<number, RetryOriginEntry> = { ...snap.retryOrigins }; for (const { id, origin } of origins) next[id] = { origin, pending }; emit({ ...snap, retryOrigins: next }); },
    clearRetries: (ids: readonly number[]) => { const drop = new Set(ids), entries = Object.entries(snap.retryOrigins).filter(([k]) => !drop.has(Number(k))); if (entries.length !== Object.keys(snap.retryOrigins).length) emit({ ...snap, retryOrigins: Object.fromEntries(entries) }); },
    setPendingLogToggle: (rowId: string, filter: string) => { pendingLogToggle = { rowId, filter }; },
    initialHistoryFilter: () => pendingLogToggle?.filter ?? 'all',
    consumePendingFocusRowId: () => {
      const rowId = pendingLogToggle?.rowId;
      pendingLogToggle = null;
      return rowId;
    },
    reset: () => { pendingLogToggle = null; if (Object.keys(snap.promptAnswers).length || Object.keys(snap.retryOrigins).length) emit({ promptAnswers: {}, retryOrigins: {} }); },
  };
}
const storesByRuntime = new WeakMap<AppRuntime, ReturnType<typeof createDownloadsLocalStore>>();
export function getDownloadsStore(runtime: AppRuntime) {
  let store = storesByRuntime.get(runtime);
  if (!store) { store = createDownloadsLocalStore(); storesByRuntime.set(runtime, store); runtime.registerResetHook(() => { store?.reset(); }); }
  return store;
}
export function useDownloadsStore(runtime: AppRuntime) {
  const store = getDownloadsStore(runtime), snap = useSyncExternalStore((cb) => store.subscribe(cb), () => store.getSnapshot(), () => store.getSnapshot());
  return { store, promptAnswers: snap.promptAnswers, retryOrigins: snap.retryOrigins };
}

export const downloadsQueryKeys = {
  runsAll: queryKeys.runs.all,
  runs: (outcome: string, runId: string | null) => ['runs', 'paginated', outcome, runId] as const,
  leftovers: queryKeys.leftovers,
  busy: queryKeys.busy,
  jobOptions: (batch: string) => ['downloads', 'job-options', batch] as const,
  downloaderLog: (refCode: string) => ['downloads', 'downloader-log', refCode] as const,
} as const;

export function buildRunsUrl(limit: number, offset: number, outcome: string, runId: string | null): string {
  const q = new URLSearchParams({ paginated: '1', limit: String(limit), offset: String(offset), outcome });
  if (runId) q.set('run_id', runId);
  return `/api/runs?${q.toString()}`;
}
function isLeftover(item: unknown): item is LeftoverItem {
  return isRecord(item) && typeof item['folder'] === 'string'
    && isFiniteNumber(item['size']) && isFiniteNumber(item['since']);
}

function isRunList(value: unknown): value is DownloadRun[] {
  return Array.isArray(value) && value.every(isDownloadRun);
}

function isRunsPage(value: unknown): value is PaginatedRunsResponse {
  return isRecord(value) && isFiniteNumber(value['total']) && isRunList(value['items'])
    && (value['queued'] === undefined || isRunList(value['queued']))
    && (value['selected'] == null || isDownloadRun(value['selected']));
}

export function parseRunsPage(raw: unknown): RunsPagePayload {
  if (isRunList(raw)) return { kind: 'raw', runs: raw };
  if (isRunsPage(raw)) return { kind: 'paginated', page: raw };
  throw new PayloadValidationError(UNREADABLE_ANSWER_MESSAGE);
}

export function mergeRunsPages(pages: readonly RunsPagePayload[] | undefined): { paginatedRuns: PaginatedRunsResponse | null; rawRuns: DownloadRun[] | null } {
  const first = pages?.[0];
  if (!pages || !first) return { paginatedRuns: null, rawRuns: null };
  if (first.kind === 'raw') return { paginatedRuns: null, rawRuns: first.runs };
  const seen = new Set<string>(), items: DownloadRun[] = [];
  let batchImports: Record<string, number> = {}, batchFailures: Record<string, number[]> = {}, latest = first.page;
  for (const entry of pages) {
    if (entry.kind !== 'paginated') continue;
    latest = entry.page;
    for (const row of entry.page.items) if (!seen.has(row.id)) { seen.add(row.id); items.push(row); }
    if (entry.page.batch_imports) batchImports = { ...batchImports, ...entry.page.batch_imports };
    if (entry.page.batch_failures) batchFailures = { ...batchFailures, ...entry.page.batch_failures };
  }
  return { rawRuns: null, paginatedRuns: { ...latest, items, batch_imports: batchImports, batch_failures: batchFailures } };
}
const collectInfinite = (data: InfiniteData<RunsPagePayload, number>): DownloadRun[] => {
  const { paginatedRuns, rawRuns } = mergeRunsPages(data.pages);
  return rawRuns ?? (paginatedRuns ? [...(paginatedRuns.queued ?? []), ...paginatedRuns.items, ...(paginatedRuns.selected ? [paginatedRuns.selected] : [])] : []);
};

export const useDownloadsRunsQuery = (runtime: AppRuntime, outcome: string, runId: string | null) =>
  useInfiniteQuery<RunsPagePayload, Error, InfiniteData<RunsPagePayload, number>, ReturnType<typeof downloadsQueryKeys.runs>, number>({
    queryKey: downloadsQueryKeys.runs(outcome, runId), initialPageParam: 0, initialDataUpdatedAt: 0, ...Q_OPTS,
    queryFn: ({ pageParam, signal }) => runtime.http.request(buildRunsUrl(PAGE_SIZE, pageParam, outcome, runId), { signal, validate: parseRunsPage }),
    getNextPageParam: (last, all) => (last.kind !== 'paginated' || !last.page.items.length ? undefined : ((n) => (n < last.page.total ? n : undefined))(mergeRunsPages(all).paginatedRuns?.items.length ?? 0)),
    initialData: () => runtime.queryClient.getQueriesData<InfiniteData<RunsPagePayload, number>>({ queryKey: ['runs', 'paginated', outcome] }).map(([, c]) => c).find((c) => c && (!runId || collectInfinite(c).some((r) => r.id === runId))),
    placeholderData: (prev) => (!prev || (runId && !collectInfinite(prev).some((r) => r.id === runId)) ? undefined : prev),
  });
export const useDownloadsLeftoversQuery = (http: HttpClient) => useQuery({ ...leftoversQueryOptions(http), select: (data) => data.items.filter(isLeftover), ...Q_OPTS });
export const useDownloadsBusyQuery = (runtime: AppRuntime) => useQuery<BusyPayload>({ queryKey: downloadsQueryKeys.busy, enabled: false, staleTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false, networkMode: 'always', queryFn: () => (runtime.signInLock.isActive() ? Promise.resolve(runtime.queryClient.getQueryData<BusyPayload>(downloadsQueryKeys.busy) ?? EMPTY_BUSY) : runtime.live.askBusy()) });
export const useJobOptionsQuery = (http: HttpClient, batch: string, enabled: boolean) => useQuery<JobOptionsPayload>({ queryKey: downloadsQueryKeys.jobOptions(batch), enabled, ...Q_OPTS, queryFn: async ({ signal }) => { const raw = await http.request<{ options?: Record<string, unknown>; service_options?: Record<string, unknown> }>(`/api/jobs/${encodeURIComponent(batch)}/options`, { signal }); return { options: raw.options ?? {}, service_options: raw.service_options ?? {} }; } });
export const useDownloaderLogQuery = (http: HttpClient, refCode: string, enabled: boolean) => useQuery<DownloaderLogPayload>({ queryKey: downloadsQueryKeys.downloaderLog(refCode), enabled, ...Q_OPTS, queryFn: ({ signal }) => http.request<DownloaderLogPayload>(`/api/downloader/log?ref=${encodeURIComponent(refCode)}`, { signal }) });

export async function invalidateDownloadsQueries(runtime: AppRuntime): Promise<void> {
  await Promise.all([runtime.invalidateQueries({ queryKey: queryKeys.runs.all }), runtime.invalidateQueries({ queryKey: queryKeys.leftovers, exact: true }), runtime.invalidateQueries({ queryKey: queryKeys.counts, exact: true }), runtime.invalidateQueries({ queryKey: queryKeys.busy, exact: true })]);
  if (!runtime.signInLock.isActive()) await runtime.live.askBusy().catch(() => undefined);
}

export function useDownloadsMutations(runtime: AppRuntime) {
  const m = { onSuccess: () => invalidateDownloadsQueries(runtime), networkMode: 'always' } as const;
  const post = <T = unknown>(path: string, body: unknown = {}) => runtime.http.request<T>(path, { method: 'POST', body });
  const stopRun = useMutation<unknown, Error, string>({ ...m, mutationFn: (id) => post(`/api/runs/${encodeURIComponent(id)}/stop`) });
  const sendInput = useSensitiveMutation(async ({ runId, promptKey, response }: { runId: string; promptKey: string; response: string }) => {
    await post(`/api/runs/${encodeURIComponent(runId)}/input`, { response });
    getDownloadsStore(runtime).clearPromptAnswer(promptKey);
    await invalidateDownloadsQueries(runtime);
  });
  const clearRuns = useMutation<unknown, Error, 'all' | 'failed'>({ ...m, mutationFn: (what) => post('/api/runs/clear', { what }) });
  const deferRetry = useMutation<{ retry_at?: number }, Error, { episodeId: number; batch?: string }>({ ...m, mutationFn: ({ episodeId, batch }) => post<{ retry_at?: number }>('/api/ui/download', { episodeIds: [episodeId], retry: true, defer: true, ...(batch ? { batch } : {}) }) });
  const retryDownload = useMutation<unknown, Error, { body: RetryPayload & { service?: string; options?: Record<string, unknown>; service_options?: Record<string, unknown> }; origins: ReadonlyArray<{ id: number; origin: string }> }>({
    ...m, mutationFn: async ({ body, origins }) => { const store = getDownloadsStore(runtime); store.markRetries(origins, true); try { const res = await post('/api/ui/download', { ...body, retry: true }); store.markRetries(origins, false); return res; } catch (err) { store.clearRetries(body.episodeIds); throw err; } },
  });
  const jobControl = useMutation<unknown, Error, JobControlVariables>({
    ...m,
    mutationFn: (v) => {
      if (!('batch' in v)) return post(`/api/jobs/${v.kind}`);
      const batch = encodeURIComponent(v.batch);
      switch (v.kind) {
        case 'pause': return post(`/api/jobs/${batch}/pause`);
        case 'resume': return post(`/api/jobs/${batch}/resume`);
        case 'stop': return post(`/api/jobs/${batch}/stop`);
        case 'delete': return runtime.http.request(`/api/jobs/${batch}`, { method: 'DELETE' });
      }
    },
  });
  const saveJobOptions = useMutation<unknown, Error, { batch: string; service: string; options: Record<string, unknown>; service_options: Record<string, unknown> }>({ networkMode: 'always', mutationFn: ({ batch, service, options, service_options }) => post(`/api/jobs/${encodeURIComponent(batch)}/options`, { service, options, service_options }), onSuccess: (_d, { batch }) => runtime.invalidateQueries({ queryKey: downloadsQueryKeys.jobOptions(batch), exact: true, refetchType: 'none' }) });
  const queue = useMutation<unknown, Error, QueueActionVariables>({ ...m, mutationFn: (v) => (v.kind === 'add' ? post(`/api/queue/${String(v.episodeId)}/add`, { batch: v.batch, run: v.run }) : post(`/api/queue/${String(v.episodeId)}/remove`)) });
  const leftover = useMutation<unknown, Error, { kind: 'import' | 'delete'; folder: string }>({ ...m, mutationFn: ({ kind, folder }) => post(`/api/leftovers/${kind}`, { folder }) });
  return { stopRun, sendInput, clearRuns, deferRetry, retryDownload, jobControl, saveJobOptions, queue, leftover };
}
