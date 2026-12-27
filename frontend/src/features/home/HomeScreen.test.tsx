import { RouterContextProvider } from '@tanstack/react-router';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, onTestFinished, vi } from 'vitest';
import { AppRuntimeProvider, NavigationProvider, createAppRuntime } from '../../app/index';
import { queryKeys } from '../../query/index';
import { createAppRouter } from '../../router/index';
import { HomeScreen } from './HomeScreen';

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

it.each(['empty', 'missing release times'])('retries an incomplete episode list (%s) on Home', async (reason) => {
  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const nextRelease = new Date(Date.now() + 3_600_000).toISOString();
  const incomplete = reason === 'empty' ? [] : [
    { id: 41, seasonNumber: 2, episodeNumber: 1, title: 'Pilot', airDateUtc: nextRelease },
  ];
  let reads = 0;
  const runtime = createAppRuntime({
    fetchImpl: (path) => {
      if (path !== '/api/series/10/episodes') return Promise.resolve(Response.json([]));
      reads += 1;
      if (reads === 1) {
        return Promise.resolve(Response.json(incomplete, { headers: { 'X-DownStream-Incomplete': '1' } }));
      }
      return Promise.resolve(Response.json([
        { id: 42, seasonNumber: 2, episodeNumber: 2, title: 'High Tide', monitored: true, release: nextRelease },
      ]));
    },
  });
  runtime.queryClient.setQueryData(queryKeys.state, {
    config: { versions: {}, series: { '900001': { managed: true } } },
    series: [{ id: 10, tvdbId: 900001, title: 'Harbor Lights', nextRelease }],
  });
  const container = document.createElement('div');
  const root = createRoot(container);
  onTestFinished(() => {
    act(() => { root.unmount(); });
    runtime.dispose();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });
  act(() => {
    root.render(
      <AppRuntimeProvider runtime={runtime} autoBoot={false}>
        <RouterContextProvider router={createAppRouter()}>
          <NavigationProvider><HomeScreen /></NavigationProvider>
        </RouterContextProvider>
      </AppRuntimeProvider>,
    );
  });

  const hero = () => container.querySelector('[data-home-hero]');
  await advance(500);
  expect(reads).toBe(1);
  expect(hero()?.textContent).toContain('View series');

  await advance(1_000);
  expect(hero()?.getAttribute('href')).toBe('#/series/900001/episodes/42');
  expect(hero()?.textContent).toContain('S02E02 · High Tide');
  expect(hero()?.textContent).toContain('View episode');
  await advance(30_000);
  expect(reads).toBe(2);
});
