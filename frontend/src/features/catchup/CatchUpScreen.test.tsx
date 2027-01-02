import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { expect, it, onTestFinished, vi } from 'vitest';
import { CatchUpScreen } from './CatchUpScreen';
import { createAppQueryClient, createSignInLock, invalidateQueriesSafely, queryKeys } from '../../query/index';

const request = vi.fn<(path: string, options?: unknown) => Promise<unknown>>();
const queryClient = createAppQueryClient();
const lock = createSignInLock();
const invalidateQueries = vi.fn((filters: Parameters<typeof invalidateQueriesSafely>[2]) => invalidateQueriesSafely(queryClient, lock, filters));
const runtime = { http: { request }, queryClient, invalidateQueries };
vi.mock('../../app/index', () => ({
  useAppRuntime: () => runtime,
  useAppState: () => ({ state: { config: { quality_ladders: [{ profile: {} }] } } }),
}));
vi.mock('../series/useLiveMergedRuns', () => ({ useLiveRunCards: vi.fn() }));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));

const items = [101, 102].map((episodeId) => ({
  episodeId, series: 'Winter', tvdbId: 1, sxxeyy: 'S01E0' + String(episodeId - 100),
  aired: '2025-10-01T09:00:00Z',
}));

async function click(label: string) {
  const button = Array.from(document.querySelectorAll('button')).find((b) => b.textContent === label);
  expect(button).toBeDefined();
  await act(async () => {
    button?.click();
    await Promise.resolve();
  });
}

async function review() {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.useFakeTimers();
  HTMLDialogElement.prototype.showModal = vi.fn();
  HTMLDialogElement.prototype.close = vi.fn();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  onTestFinished(() => {
    act(() => { root.unmount(); }); queryClient.clear();
    container.remove();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    request.mockReset();
    invalidateQueries.mockClear();
    lock.reset();
  });
  act(() => {
    root.render(<QueryClientProvider client={queryClient}><CatchUpScreen /></QueryClientProvider>);
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  await click('Select eligible');
  await click('Review 2');
  return root;
}

it('skips an import before profile review and queues just the remaining episode', async () => {
  request.mockImplementation((path) => {
    if (path === '/api/missing') return Promise.resolve({ items });
    if (path === '/api/missing/check') return Promise.resolve({ episodeIds: [102] });
    if (path === '/api/profiles/preview') return Promise.resolve([]);
    return Promise.resolve({});
  });
  await review();
  lock.begin();
  const protectedKeys = [queryKeys.busy, queryKeys.services.status('auth'), queryKeys.services.status('full')];
  for (const key of [...protectedKeys, queryKeys.runs.live, queryKeys.counts, queryKeys.movies]) queryClient.setQueryData(key, []);
  await click('Queue 2');
  for (const key of protectedKeys) expect(queryClient.getQueryState(key)?.isInvalidated).toBe(false);
  for (const key of [queryKeys.runs.live, queryKeys.counts, queryKeys.movies]) expect(queryClient.getQueryState(key)?.isInvalidated).toBe(true);
  expect(request).toHaveBeenCalledWith('/api/missing/check', { method: 'POST', body: { episodeIds: [101, 102] } });
  expect(request).toHaveBeenCalledWith('/api/profiles/preview', { method: 'POST', body: { episodeIds: [102] } });
  expect(request).toHaveBeenCalledWith('/api/ui/download', { method: 'POST', body: { episodeIds: [102], catchup: true } });
  expect(document.body.textContent).toContain('1 queued · 1 skipped');
  expect(invalidateQueries).toHaveBeenCalledWith(expect.objectContaining({ queryKey: queryKeys.missing }));
  expect(invalidateQueries).toHaveBeenCalledWith(expect.objectContaining({ queryKey: queryKeys.upgrades }));
  expect(invalidateQueries).toHaveBeenCalledWith(expect.objectContaining({ queryKey: queryKeys.runs.all }));
  expect(invalidateQueries).toHaveBeenCalledWith(expect.objectContaining({ queryKey: queryKeys.counts }));
  expect(invalidateQueries).toHaveBeenCalledWith(expect.objectContaining({ queryKey: queryKeys.movies }));
});

it('ignores a poll that finishes after the queue confirmation and keeps polling', async () => {
  let reads = 0;
  let finish!: (snapshot: unknown) => void;
  const late = new Promise((resolve) => { finish = resolve; });
  request.mockImplementation((path) => {
    if (path === '/api/missing/check') return Promise.resolve({ episodeIds: [101, 102] });
    if (path !== '/api/missing') return Promise.resolve([]);
    reads += 1;
    if (reads === 2) return late;
    return Promise.resolve({ items: [...items], incomplete: true });
  });
  await review();
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(reads).toBe(2);
  await click('Queue 2');
  expect(document.body.textContent).toContain('Still Checking');
  await act(async () => {
    finish({ items: [], incomplete: false });
    await late;
  });
  expect(document.body.textContent).toContain('Still Checking');
  expect(document.body.textContent).not.toContain('Caught Up');
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(reads).toBe(4);
});

it('suppresses incomplete polling while a download is in flight', async () => {
  let reads = 0;
  let finishCheck!: (result: { episodeIds: number[] }) => void;
  const pendingCheck = new Promise<{ episodeIds: number[] }>((resolve) => { finishCheck = resolve; });
  request.mockImplementation((path) => {
    if (path === '/api/missing/check') return pendingCheck;
    if (path !== '/api/missing') return Promise.resolve([]);
    reads += 1;
    return Promise.resolve({ items: [...items], incomplete: true });
  });
  await review();
  expect(reads).toBe(1);
  await click('Queue 2');
  expect(reads).toBe(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(reads).toBe(2);
  await act(async () => {
    finishCheck({ episodeIds: [101, 102] });
    await pendingCheck;
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(reads).toBe(3);
});

it('keeps polling unchanged incomplete results after one second and then every thirty seconds', async () => {
  request.mockResolvedValue({ items, incomplete: true });
  await review();
  let calls = 1;
  for (const delay of [1000, 30_000, 30_000]) {
    await act(async () => { await vi.advanceTimersByTimeAsync(delay - 1); });
    expect(request).toHaveBeenCalledTimes(calls);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(request).toHaveBeenCalledTimes(++calls);
  }
});

it.each(['job/1', undefined])('retries queued history every two seconds until job %s ends', async (job) => {
  const path = job ? '/api/runs?batch=job%2F1' : '/api/runs';
  let reads = 0;
  request.mockImplementation((url) => {
    if (url === '/api/missing') return Promise.resolve({ items });
    if (url === '/api/missing/check') return Promise.resolve({ episodeIds: [101, 102] });
    if (url === '/api/ui/download') return Promise.resolve({ job_id: job });
    if (url === path) {
      if (++reads === 1) return Promise.reject(new Error('History unavailable'));
      return Promise.resolve(items.map(({ episodeId }) => ({ episodeId, batch: job, id: String(episodeId), outcome: 'failed' })));
    }
    return Promise.resolve([]);
  });
  await review();
  await click('Queue 2');
  await act(async () => { await vi.advanceTimersByTimeAsync(1999); });
  expect(reads).toBe(0);
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(reads).toBe(1);
  expect(document.body.textContent).toContain('Caught Up');
  await act(async () => { await vi.advanceTimersByTimeAsync(2); });
  expect(document.body.textContent).toContain('Winter');
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(reads).toBe(2);
});

it.each(['/api/missing', '/api/missing/check', '/api/profiles/preview'])('queues the download when the page is left before %s answers', async (slow) => {
  const answers: Record<string, unknown> = {
    '/api/missing': { items }, '/api/missing/check': { episodeIds: [101, 102] }, '/api/profiles/preview': [],
  };
  let hold = false;
  let finish!: () => void;
  const left = new Promise<void>((resolve) => { finish = resolve; });
  request.mockImplementation((path) => {
    const answer = Promise.resolve(answers[path] ?? {});
    return hold && path === slow ? left.then(() => answer) : answer;
  });
  const root = await review();
  hold = true;
  await click('Queue 2');
  act(() => { root.unmount(); });
  const sent = ['/api/ui/download', { method: 'POST', body: { episodeIds: [101, 102], catchup: true } }];
  expect(request).not.toHaveBeenCalledWith(...sent);
  finish();
  await vi.advanceTimersByTimeAsync(0);
  expect(request).toHaveBeenCalledWith(...sent);
});
