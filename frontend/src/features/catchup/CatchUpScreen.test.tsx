import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, onTestFinished, vi } from 'vitest';
import { CatchUpScreen } from './CatchUpScreen';

const request = vi.fn<(path: string, options?: unknown) => Promise<unknown>>();
const runtime = { http: { request } };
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
    act(() => { root.unmount(); });
    container.remove();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    request.mockReset();
  });
  await act(async () => {
    root.render(<CatchUpScreen />);
    await Promise.resolve();
  });
  await click('Select eligible');
  await click('Review 2');
}

it('skips an import before profile review and queues just the remaining episode', async () => {
  request.mockImplementation((path) => {
    if (path === '/api/missing') return Promise.resolve({ items });
    if (path === '/api/missing/check') return Promise.resolve({ episodeIds: [102] });
    if (path === '/api/profiles/preview') return Promise.resolve([]);
    return Promise.resolve({});
  });
  await review();
  await click('Queue 2');
  expect(request).toHaveBeenCalledWith('/api/missing/check', { method: 'POST', body: { episodeIds: [101, 102] } });
  expect(request).toHaveBeenCalledWith('/api/profiles/preview', { method: 'POST', body: { episodeIds: [102] } });
  expect(request).toHaveBeenCalledWith('/api/ui/download', { method: 'POST', body: { episodeIds: [102], catchup: true } });
  expect(document.body.textContent).toContain('1 queued · 1 skipped');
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
