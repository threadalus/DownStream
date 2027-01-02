import { QueryObserver } from '@tanstack/react-query';
import { createMemoryHistory } from '@tanstack/react-router';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { createAppRuntime } from '../app/AppRuntimeContext';
import { resolveRouteMeta } from '../app/routeMeta';
import { moviesQueryOptions, queryKeys, unlessAskedAhead } from '../query/index';
import { createAppRouter, parsePlainSearch, stringifyPlainSearch } from './router';

describe('plain URLSearchParams search codec', () => {
  it('parses deep-link service sign-in search without JSON quotes', () => {
    const parsed = parsePlainSearch('?signin=ATVP&return=%23%2Fseries%2F900001%2Fsetup');
    expect(parsed).toEqual({
      signin: 'ATVP',
      return: '#/series/900001/setup',
    });
  });

  it('stringifies plain search params without JSON serialization', () => {
    const search = stringifyPlainSearch({
      signin: 'ATVP',
      return: '#/series/900001/setup',
      ignored: undefined,
    });
    expect(search).toBe('?signin=ATVP&return=%23%2Fseries%2F900001%2Fsetup');
    expect(search).not.toContain('%22');
  });

  it('round-trips empty search cleanly', () => {
    expect(parsePlainSearch('')).toEqual({});
    expect(stringifyPlainSearch({})).toBe('');
  });
});

describe('TanStack hash router routes', () => {
  const validRoutes: ReadonlyArray<{
    readonly path: string;
    readonly expectedPath: string;
    readonly expectedScreen: string;
    readonly expectedLabel: string;
  }> = [
    { path: '/', expectedPath: '/', expectedScreen: 'home', expectedLabel: 'Home' },
    { path: '/series', expectedPath: '/series', expectedScreen: 'series', expectedLabel: 'Series' },
    { path: '/series/900001', expectedPath: '/series/900001', expectedScreen: 'detail', expectedLabel: 'Series' },
    { path: '/series/900001/episodes', expectedPath: '/series/900001/episodes', expectedScreen: 'detail', expectedLabel: 'Series' },
    { path: '/series/900001/episodes/42', expectedPath: '/series/900001/episodes/42', expectedScreen: 'detail', expectedLabel: 'Series' },
    { path: '/series/900001/setup', expectedPath: '/series/900001/setup', expectedScreen: 'detail', expectedLabel: 'Series' },
    { path: '/movies', expectedPath: '/movies', expectedScreen: 'series detail movies', expectedLabel: 'Movies' },
    { path: '/movies/550', expectedPath: '/movies/550', expectedScreen: 'series detail movies', expectedLabel: 'Movies' },
    { path: '/schedule', expectedPath: '/schedule', expectedScreen: 'schedule', expectedLabel: 'Schedule' },
    { path: '/downloads', expectedPath: '/downloads', expectedScreen: 'downloads', expectedLabel: 'Downloads' },
    { path: '/downloads/waiting', expectedPath: '/downloads/waiting', expectedScreen: 'downloads', expectedLabel: 'Downloads' },
    { path: '/downloads/log/run-42_ok', expectedPath: '/downloads/log/run-42_ok', expectedScreen: 'downloads', expectedLabel: 'Downloads' },
    { path: '/downloads/catchup', expectedPath: '/downloads/catchup', expectedScreen: 'catchup', expectedLabel: 'Catch-Up' },
    { path: '/downloads/upgrades', expectedPath: '/downloads/upgrades', expectedScreen: 'upgrades', expectedLabel: 'Upgrades' },
    { path: '/downloads/stats', expectedPath: '/downloads/stats', expectedScreen: 'stats', expectedLabel: 'Statistics' },
    { path: '/downloads/languages', expectedPath: '/downloads/languages', expectedScreen: 'languages', expectedLabel: 'Languages' },
    { path: '/services', expectedPath: '/services', expectedScreen: 'services', expectedLabel: 'Services' },
    { path: '/services/devices', expectedPath: '/services/devices', expectedScreen: 'devices', expectedLabel: 'Devices' },
    { path: '/settings', expectedPath: '/settings', expectedScreen: 'settings', expectedLabel: 'Display' },
    { path: '/settings/connections', expectedPath: '/settings/connections', expectedScreen: 'settings', expectedLabel: 'Connections' },
    { path: '/settings/downloads', expectedPath: '/settings/downloads', expectedScreen: 'settings', expectedLabel: 'Downloads' },
    { path: '/settings/automation', expectedPath: '/settings/automation', expectedScreen: 'settings', expectedLabel: 'Automation' },
    { path: '/settings/scheduler', expectedPath: '/settings/scheduler', expectedScreen: 'settings', expectedLabel: 'Scheduler' },
    { path: '/settings/availability', expectedPath: '/settings/availability', expectedScreen: 'settings', expectedLabel: 'Availability' },
    { path: '/settings/maintenance', expectedPath: '/settings/maintenance', expectedScreen: 'settings', expectedLabel: 'Maintenance' },
    { path: '/settings/account', expectedPath: '/settings/account', expectedScreen: 'settings', expectedLabel: 'Account' },
    { path: '/settings/display', expectedPath: '/settings/display', expectedScreen: 'settings', expectedLabel: 'Display' },
    { path: '/settings/quality', expectedPath: '/settings/quality', expectedScreen: 'quality', expectedLabel: 'Quality' },
    { path: '/settings/quality/new', expectedPath: '/settings/quality/new', expectedScreen: 'quality', expectedLabel: 'Quality' },
    { path: '/settings/quality/3', expectedPath: '/settings/quality/3', expectedScreen: 'quality', expectedLabel: 'Quality' },
    { path: '/settings/profiles', expectedPath: '/settings/profiles', expectedScreen: 'quality', expectedLabel: 'Download Profiles' },
    { path: '/settings/profiles/7', expectedPath: '/settings/profiles/7', expectedScreen: 'quality', expectedLabel: 'Download Profiles' },
    { path: '/settings/profiles/new/uhd', expectedPath: '/settings/profiles/new/uhd', expectedScreen: 'quality', expectedLabel: 'Download Profiles' },
    { path: '/settings/audio', expectedPath: '/settings/audio', expectedScreen: 'audio', expectedLabel: 'Audio preferences' },
    { path: '/settings/options', expectedPath: '/settings/options', expectedScreen: 'options', expectedLabel: 'Options' },
    { path: '/settings/downloader', expectedPath: '/settings/downloader', expectedScreen: 'downloader', expectedLabel: 'Downloader' },
    { path: '/settings/backups', expectedPath: '/settings/backups', expectedScreen: 'backups', expectedLabel: 'Backups' },
    { path: '/settings/notifications', expectedPath: '/settings/notifications', expectedScreen: 'notifications', expectedLabel: 'Notification delivery' },
    { path: '/inbox', expectedPath: '/inbox', expectedScreen: 'inbox', expectedLabel: 'Inbox' },
  ];

  it.each(validRoutes)(
    'matches $path and resolves screen metadata',
    async ({ path, expectedPath, expectedScreen, expectedLabel }) => {
      const history = createMemoryHistory({ initialEntries: [path] });
      const router = createAppRouter({ history });
      await router.load();
      expect(router.state.location.pathname).toBe(expectedPath);
      const meta = resolveRouteMeta(router.state.location.pathname);
      expect(meta.screen).toBe(expectedScreen);
      expect(meta.label).toBe(expectedLabel);
    },
  );

  it('preserves plain URLSearchParams on /services deep links', async () => {
    const history = createMemoryHistory({
      initialEntries: ['/services?signin=ATVP&return=%23%2Fseries%2F900001%2Fsetup'],
    });
    const router = createAppRouter({ history });
    await router.load();

    expect(router.state.location.pathname).toBe('/services');
    expect(router.state.location.search).toEqual({
      signin: 'ATVP',
      return: '#/series/900001/setup',
    });
    expect(router.state.location.searchStr).toBe(
      '?signin=ATVP&return=%23%2Fseries%2F900001%2Fsetup',
    );
  });

  it('redirects unknown routes to Home', async () => {
    const history = createMemoryHistory({ initialEntries: ['/unknown/route'] });
    const router = createAppRouter({ history });
    await router.load();
    expect(router.state.location.pathname).toBe('/');
    expect(resolveRouteMeta('/unknown/route').screen).toBe('home');
  });

  it.each([
    '/series/not-a-number',
    '/series/abc/setup',
    '/series/900001/episodes/not-a-number',
    '/movies/not-a-number',
    '/settings/quality/invalid',
    '/settings/profiles/invalid',
  ])('redirects invalid param path %s to /series', async (initialPath) => {
    const history = createMemoryHistory({ initialEntries: [initialPath] });
    const router = createAppRouter({ history });
    await router.load();
    expect(router.state.location.pathname).toBe('/series');
  });
});

describe('first visit', () => {
  function visit() {
    vi.stubGlobal('EventSource', class { onmessage = null; onerror = null; close() {} });
    const asked: string[] = [];
    const runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input) => {
        asked.push(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url);
        return Promise.resolve(new Response(JSON.stringify({ radarr: true, movies: [] }), {
          status: 200, headers: { 'Content-Type': 'application/json' },
        }));
      }),
    });
    onTestFinished(() => { runtime.dispose(); vi.unstubAllGlobals(); });
    runtime.session.enterApp();
    const router = createAppRouter({ runtime, history: createMemoryHistory({ initialEntries: ['/movies'] }) });
    return { router, runtime, asked: () => asked.filter((url) => url === '/api/movies').length };
  }

  it('asks for the movies while the screen loads, once', async () => {
    const { router, asked } = visit();
    await router.load();
    expect(asked()).toBe(1);
    await router.navigate({ to: '/movies', search: { again: '1' } });
    expect(asked()).toBe(1);
  });

  it('leaves the screen nothing to ask for on the first visit, and lets it ask on the next', async () => {
    const { router, runtime, asked } = visit();
    const { queryClient } = runtime;
    const mountScreen = async () => {
      const leave = new QueryObserver(queryClient, {
        ...moviesQueryOptions(runtime.http),
        queryFn: () => runtime.fetchMovies(),
        refetchOnMount: unlessAskedAhead(queryClient),
      }).subscribe(() => {});
      await vi.waitFor(() => { expect(queryClient.isFetching()).toBe(0); });
      leave();
    };
    await router.load();
    await vi.waitFor(() => { expect(queryClient.getQueryData(queryKeys.movies)).toBeDefined(); });
    await mountScreen();
    expect(asked()).toBe(1);
    await router.navigate({ to: '/settings' });
    await router.navigate({ to: '/movies' });
    await mountScreen();
    expect(asked()).toBe(2);
  });

  it('preloads the code without asking for the data', async () => {
    const { router, asked } = visit();
    await router.preloadRoute({ to: '/movies' });
    expect(asked()).toBe(0);
  });
});
