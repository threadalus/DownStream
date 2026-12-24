import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, onTestFinished, vi } from 'vitest';
import { UpgradesScreen } from './UpgradesScreen';

const request = vi.fn<(path: string, options?: unknown) => Promise<unknown>>();
const runtime = { http: { request } };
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
  const el = document.createElement('div');
  document.body.append(el);
  const root = createRoot(el);
  onTestFinished(() => { act(() => { root.unmount(); }); el.remove(); vi.unstubAllGlobals(); request.mockReset(); });
  await act(async () => { root.render(<UpgradesScreen />); await Promise.resolve(); });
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
  vi.useFakeTimers();
  onTestFinished(() => { vi.useRealTimers(); });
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
