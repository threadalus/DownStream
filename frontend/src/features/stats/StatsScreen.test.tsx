import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { expect, it, onTestFinished, vi } from 'vitest';
import { StatsScreen } from './StatsScreen';
import { createAppQueryClient, queryKeys } from '../../query/index';

const request = vi.fn<(path: string, options?: { signal?: AbortSignal }) => Promise<unknown>>();
const runtime = { http: { request }, queryClient: createAppQueryClient() };
const payload = {
  since: '2026-10-01T00:00:00Z',
  month: { downloaded: 3, failed: 1, kept: 0, success: 75, average: 400 },
  weeks: [{ start: '2026-12-21', downloaded: 3, failed: 1, kept: 0 }],
  services: [{ service: 'ATVP', success: 75, downloaded: 3, failed: 1, kept: 0, average: 400, last_success: '2026-12-25T00:00:00Z' }],
};

vi.mock('../../app/index', () => ({
  useAppRuntime: () => runtime,
  useAppState: () => ({ state: null, svc: (tag: string) => tag === 'ATVP' ? 'Apple TV+' : tag }),
}));

async function mount() {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.useFakeTimers();
  onTestFinished(() => { vi.useRealTimers(); });
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const { queryClient } = runtime;
  onTestFinished(() => {
    act(() => { root.unmount(); }); queryClient.clear();
    container.remove();
    vi.unstubAllGlobals();
    request.mockReset();
  });
  act(() => {
    root.render(<QueryClientProvider client={queryClient}><StatsScreen /></QueryClientProvider>);
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  return container;
}

it('loads and renders stats from the typed query', async () => {
  request.mockResolvedValueOnce(payload);
  const container = await mount();
  expect(runtime.queryClient.getQueryData(queryKeys.stats)).toEqual(payload);
  expect(request.mock.calls[0]?.[0]).toBe('/api/stats');
  expect(container.textContent).toContain('6 min 40 s');
  expect(container.textContent).toContain('Apple TV+');
});

it('retries the stats query from the failure screen', async () => {
  request.mockRejectedValueOnce(new Error('stats unavailable')).mockResolvedValueOnce(payload);
  const container = await mount();
  expect(container.textContent).toContain('stats unavailable');
  act(() => { container.querySelector<HTMLButtonElement>('[data-reload]')?.click(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(container.textContent).toContain('75%');
  expect(request).toHaveBeenCalledTimes(2);
});

it('cancels a pending stats request when the session cancels queries', async () => {
  request.mockReturnValue(new Promise(() => {}));
  const container = await mount();
  expect(container.textContent).toContain('Loading stats');
  const signal = request.mock.calls[0]?.[1]?.signal;
  expect(signal?.aborted).toBe(false);
  await act(async () => { await runtime.queryClient.cancelQueries({ queryKey: queryKeys.stats }); });
  expect(signal?.aborted).toBe(true);
});
