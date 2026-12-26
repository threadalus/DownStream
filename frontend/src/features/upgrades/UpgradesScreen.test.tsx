import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { expect, it, onTestFinished, vi } from 'vitest';
import { UpgradesScreen } from './UpgradesScreen';
import { createAppQueryClient, queryKeys } from '../../query/index';

const request = vi.fn<(path: string, options?: unknown) => Promise<unknown>>();
const runtime = { http: { request }, queryClient: createAppQueryClient(), invalidateQueries: vi.fn() };
const appState = {
  series: [{ tvdbId: 900001, title: 'Harbor Lights', poster: null }],
  config: { series: { '900001': { managed: true, skip_upgrades: true } }, quality_ladders: [] },
};
vi.mock('../../app/index', () => ({
  useAppRuntime: () => runtime,
  useAppState: () => ({ state: appState, svc: (tag: string) => (tag === 'ATVP' ? 'Apple TV+' : tag) }),
  useLiveRuns: () => ({ runs: [], queue: '' }),
}));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));

async function mount(...payloads: unknown[]) {
  for (const payload of payloads) request.mockResolvedValueOnce(payload);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.useFakeTimers();
  onTestFinished(() => { vi.useRealTimers(); });
  const el = document.createElement('div');
  document.body.append(el);
  const root = createRoot(el);
  const { queryClient } = runtime;
  onTestFinished(() => { act(() => { root.unmount(); }); queryClient.clear(); el.remove(); vi.unstubAllGlobals(); request.mockReset(); runtime.invalidateQueries.mockClear(); });
  act(() => {
    root.render(<QueryClientProvider client={queryClient}><UpgradesScreen /></QueryClientProvider>);
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  return el;
}

it('renders both movies and TV series in Not Checked with their routes', async () => {
  const el = await mount({
    scan: { running: false }, checked: '2026-10-14T00:00:00Z', items: [],
    notChecked: [
      { kind: 'series', id: 603, title: 'Harbor Lights', poster: null, reason: 'Upgrades Off' },
      { kind: 'movie', id: 603, title: 'The Matrix', year: 1999, poster: null, reason: 'Upgrades Off' },
    ],
  });
  expect(el.querySelector('[data-k="skipped"] section')?.textContent).toContain('Not Checked 2');
  const links = Array.from(el.querySelectorAll<HTMLAnchorElement>('[data-k="skipped"] a'));
  expect(links.map((a) => [a.getAttribute('href'), a.textContent.trim()])).toEqual([
    ['#/settings/quality', 'Harbor LightsUpgrades Off'],
    ['#/movies/603', 'The Matrix (1999)Upgrades Off'],
  ]);
});

it('renders mixed movie and TV upgrade rows and falls back to skipped series when notChecked is absent', async () => {
  const el = await mount({
    scan: { running: false }, checked: '2026-10-14T00:00:00Z',
    items: [
      { tvdbId: 900001, series: 'Harbor Lights', episodeId: 1001, episodeFileId: 1501, sxxeyy: 'S01E01', title: 'Episode 1', file: '720p', better: '1080p', service: 'ATVP', ladder: '1080p' },
      { kind: 'movie', tmdbId: 603, title: 'The Matrix', year: 1999, movieFileId: 42, file: '1080p', better: '2160p', service: 'ATVP', title_id: 'ATVP-603' },
    ],
  });
  expect(el.textContent).toContain('Harbor Lights');
  expect(el.textContent).toContain('S01E01 · 720p on disk');
  expect(el.textContent).toContain('The Matrix (1999)');
  expect(el.textContent).toContain('1080p on disk');
  expect(Array.from(el.querySelectorAll('[data-k="skipped"] a')).map((a) => a.getAttribute('href'))).toEqual(['#/settings/quality']);
});

it('merges skipped series while shelves warm and refreshes until complete', async () => {
  const el = await mount(
    { scan: { running: false }, checked: null, items: [], notChecked: [], notCheckedIncomplete: true },
    {
      scan: { running: false }, checked: null, items: [], notCheckedIncomplete: false,
      notChecked: [
        { kind: 'series', id: 900001, title: 'Harbor Lights', poster: null, reason: 'Upgrades Off' },
        { kind: 'movie', id: 603, title: 'The Matrix', year: null, poster: null, reason: 'Upgrades Off' },
      ],
    },
  );
  expect(Array.from(el.querySelectorAll('[data-k="skipped"] a')).map((a) => a.getAttribute('href'))).toEqual(['#/settings/quality']);
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  expect(el.querySelector('[data-k="skipped"] section')?.textContent).toContain('Not Checked 2');
  expect(Array.from(el.querySelectorAll('[data-k="skipped"] a')).map((a) => [a.getAttribute('href'), a.textContent.trim()])).toEqual([
    ['#/settings/quality', 'Harbor LightsUpgrades Off'],
    ['#/movies/603', 'The MatrixUpgrades Off'],
  ]);
  expect(request).toHaveBeenCalledTimes(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  expect(request).toHaveBeenCalledTimes(2);
});

it('keeps polling identical scans and backs off only after each incomplete response', async () => {
  const scan = { scan: { running: true }, items: [], notCheckedIncomplete: true };
  const warming = { ...scan, scan: { running: false } };
  await mount(scan, scan, ...Array.from({ length: 7 }, () => warming), { ...warming, notCheckedIncomplete: false });
  let calls = 1;
  for (const delay of [1500, 1500, 400, 400, 400, 1500, 1500, 1500, 30_000]) {
    await act(async () => { await vi.advanceTimersByTimeAsync(delay - 1); });
    expect(request).toHaveBeenCalledTimes(calls);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(request).toHaveBeenCalledTimes(++calls);
  }
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(request).toHaveBeenCalledTimes(calls);
});

it.each(['idle', 'failed'])('retries at 150 ms when the first scan read is %s', async (result) => {
  const idle = { scan: { running: false }, checked: '2026-10-14T00:00:00Z', items: [] };
  const running = { ...idle, scan: { running: true } };
  const el = await mount(idle, {});
  if (result === 'failed') request.mockRejectedValueOnce(new Error('Scan unavailable'));
  else request.mockResolvedValueOnce(idle);
  request.mockResolvedValueOnce(running).mockResolvedValueOnce({}).mockResolvedValueOnce(idle);
  await act(async () => {
    el.querySelector<HTMLButtonElement>('[data-check]')?.click();
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(runtime.invalidateQueries).toHaveBeenCalledWith(expect.objectContaining({ queryKey: queryKeys.upgrades }));
  await act(async () => { await vi.advanceTimersByTimeAsync(149); });
  expect(request).toHaveBeenCalledTimes(3);
  await act(async () => { await vi.advanceTimersByTimeAsync(2); });
  act(() => { el.querySelector<HTMLButtonElement>('[data-stop]')?.click(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  expect(request.mock.calls.map(([path]) => path)).toEqual([
    '/api/upgrades', '/api/upgrades/check', '/api/upgrades', '/api/upgrades', '/api/upgrades/stop', '/api/upgrades',
  ]);
});
