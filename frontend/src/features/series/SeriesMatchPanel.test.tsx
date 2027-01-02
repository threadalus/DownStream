import { focusManager, onlineManager } from '@tanstack/react-query';
import { Activity, act, useEffect, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { HttpError } from '../../api/index';
import {
  AppRuntimeProvider,
  NavigationProvider,
  createAppRuntime,
  useNavigation,
  useNavigationState,
  type AppRuntime,
  type GlobalSearchReturnState,
  type NavigationContextValue,
  type NavigationState,
} from '../../app/index';
import { queryKeys, type StatePayload } from '../../query/index';
import {
  SeasonPills,
  ServiceOfferList,
  buildServiceOfferItems,
  buildSignInHref,
  formatDiskPills,
  formatOfferTracks,
  seriesAvailability,
  type ServiceOfferItem,
} from '../../ui/AvailabilityParts';
import { ProfileReportSection } from '../../ui/ProfilePreview';
import { resetAnnouncer } from '../../ui/index';
import { MovieDetailScreen } from '../movies/MovieDetailScreen';
import { AvailableServices, seasonLines } from './AvailableServices';
import { EpisodeDetailView } from './EpisodeDetailView';
import { EpisodeOffers, type EpisodeChoice } from './EpisodeOffers';
import { SeriesMatchPanel } from './SeriesMatchPanel';
import { listingEdits, listingIdentity, listingRowKey, sameListing, savedListings } from './listingEdits';
import { orderName } from './seriesHelpers';
import { SeriesDetailScreen } from './SeriesDetailScreen';
import { SeriesOverviewView } from './SeriesOverviewView';
import { seriesQueryKeys } from './queries';
import type { AppStateData, AvailabilityResponse, SeriesConfigEntry, SeriesEpisode, SeriesItem } from './types';

declare global {
  var IS_REACT_ACT_ENVIRONMENT: boolean | undefined;
}

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let appEl: HTMLDivElement;
let liveEl: HTMLDivElement;
let root: Root | null = null;
let activeRuntime: AppRuntime | null = null;

function mount(element: React.ReactNode): void {
  act(() => {
    root = createRoot(appEl);
    root.render(element);
  });
}

async function flushQuery(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 4; i += 1) await Promise.resolve();
    await new Promise((r) => window.setTimeout(r, 0));
    for (let i = 0; i < 4; i += 1) await Promise.resolve();
  });
}

function fillMap(text: string) {
  const field = appEl.querySelector<HTMLTextAreaElement>('textarea[name="season_map"]');
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set?.call(field, text);
    field?.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

const SAMPLE_SERIES: SeriesItem = {
  id: 12,
  tvdbId: 900001,
  title: 'Severance',
  year: 2022,
  seasonCount: 2,
  order: 'dvd',
  orders: { official: 'Aired', dvd: 'DVD' },
};

const SAMPLE_CONFIG: SeriesConfigEntry = {
  service: 'ATVP',
  title: 'Severance',
  season_map: { '1': 1, '2': 2 },
  sonarr_order: 'official',
};

function makeState(overrides: Partial<AppStateData> = {}): AppStateData {
  return {
    config: {
      versions: {},
      settings: {},
      series: { '900001': SAMPLE_CONFIG },
    },
    series: [SAMPLE_SERIES],
    services: ['ATVP', 'AMZN', 'NF'],
    service_names: { ATVP: 'Apple TV+', AMZN: 'Prime Video', NF: 'Netflix' },
    authentication: { NF: { needs_user_action: true } },
    health: {},
    network_services: {},
    ...overrides,
  };
}

function makeRuntime(state: AppStateData): AppRuntime {
  const fetchImpl: typeof fetch = vi.fn(() =>
    Promise.resolve(
      new Response(JSON.stringify(state), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  );
  const runtime = createAppRuntime({ fetchImpl });
  runtime.queryClient.setQueryData(queryKeys.state, state);
  activeRuntime = runtime;
  return runtime;
}

beforeEach(() => {
  document.body.replaceChildren();
  appEl = document.createElement('div');
  appEl.id = 'app';
  appEl.className = 'app';
  liveEl = document.createElement('div');
  liveEl.id = 'live';
  liveEl.className = 'sr';
  liveEl.setAttribute('role', 'status');
  document.body.append(appEl, liveEl);
  window.location.hash = '#/series/900001';
  window.scrollTo = vi.fn();
});

afterEach(() => {
  if (root) {
    const current = root;
    root = null;
    act(() => {
      current.unmount();
    });
  }
  activeRuntime?.dispose();
  activeRuntime = null;
  resetAnnouncer();
  focusManager.setFocused(undefined); onlineManager.setOnline(true);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('ServiceOfferList and formatDiskPills', () => {
  it('omits file size when backend provides no bytes and formats present values accurately', () => {
    expect(formatDiskPills({ height: 1080, audio: 'EAC3', channels: '5.1' })).toEqual({
      video: '1080p',
      audio: 'Dolby Digital+ 5.1',
      size: '',
      summary: '1080p · Dolby Digital+ 5.1',
    });

    expect(
      formatDiskPills({
        height: 2160,
        track: { range: 'DV' },
        audio: 'ATMOS',
        size: 18_600_000_000,
      }),
    ).toEqual({
      video: '2160p Dolby Vision',
      audio: 'Atmos',
      size: '18.6 GB',
      summary: '2160p Dolby Vision · Atmos',
    });
  });

  it('renders action buttons and sign-in pill navigating to services return URL', () => {
    const onUpgrade = vi.fn();
    const items: ServiceOfferItem[] = [
      {
        key: 'atvp',
        tag: 'ATVP',
        facts: ['4K Dolby Vision', 'Dolby Atmos'],
        secondaryLine: 'Audio: English',
        actionKind: 'upgrade',
        onAction: onUpgrade,
      },
      {
        key: 'nf',
        tag: 'NF',
        needsSignIn: true,
        signInHref: buildSignInHref('NF', '#/movies/550'),
      },
    ];

    mount(
      <ServiceOfferList
        items={items}
        variant="cards"
        resolveServiceName={(tag) => ({ ATVP: 'Apple TV+', NF: 'Netflix' })[tag] ?? tag}
      />,
    );

    const upgradeBtn = appEl.querySelector<HTMLButtonElement>('[data-offer-action="ATVP"]');
    expect(upgradeBtn?.textContent).toBe('Upgrade');
    act(() => {
      upgradeBtn?.click();
    });
    expect(onUpgrade).toHaveBeenCalledTimes(1);

    const signInBtn = appEl.querySelector<HTMLButtonElement>('[data-signin="NF"]');
    expect(signInBtn?.getAttribute('aria-label')).toBe('Sign in to Netflix');
    expect(signInBtn?.textContent).toBe('Sign in');
    act(() => {
      signInBtn?.click();
    });
    expect(window.location.hash).toBe('#/services?signin=NF&return=%23%2Fmovies%2F550');
  });
});

describe('buildServiceOfferItems', () => {
  const resolve = (t: string) => ({ ATVP: 'Apple TV+', ITUNES: 'iTunes', NF: 'Netflix', AMZN: 'Prime Video', STAN: 'Stan' })[t] ?? t;
  it('maps kinds, facts, tracks, failure splits, disabled/busy state, and callbacks', () => {
    const onSelect = vi.fn();
    const onRetry = vi.fn();
    const items = buildServiceOfferItems({
      offers: [
        { key: 'atvp-0', tag: 'ATVP', displayTag: 'ITUNES', quality: '2160p DV', extraFacts: ['S01E01'], tracks: { audio: ['en'], subtitles: ['en'], audio_formats: [{ language: 'en', format: 'ATMOS' }] }, extraContent: <span>Rec</span>, isUpgrade: true, busy: true, onAction: onSelect },
        { key: 'amzn-1', tag: 'AMZN', height: 1080, isUpgrade: false, onAction: onSelect },
        { key: 'stan-2', tag: 'STAN', height: 720, errorText: 'Track check timed out', disabled: true, retry: true, onAction: onSelect },
      ],
      failures: [
        { service: 'ATVP', reason: 'Duplicate' }, { service: 'NF', reason: 'Cookies expired' },
        { service: 'BINGE', reason: 'Rate limited' }, { service: 'DISNEY', reason: 'Gateway timeout' }, { service: 'DISNEY', reason: 'Second' },
      ],
      hasFile: true, hasFileId: true, retryDisabled: false, authentication: { BINGE: { needs_user_action: true } }, returnHash: '#/movies/550', resolveServiceName: resolve, onRetry,
    });
    expect(items.map((i) => [i.key, i.actionKind, i.actionLabel, i.actionAriaLabel])).toEqual([
      ['atvp-0', 'upgrade', 'Upgrade', 'Upgrade from iTunes'], ['amzn-1', 'replace', 'Replace', 'Replace from Prime Video'],
      ['stan-2', 'replace', 'Retry', 'Retry Stan'], ['auth-NF-0', undefined, undefined, undefined],
      ['auth-BINGE-1', undefined, undefined, undefined], ['DISNEY', undefined, 'Retry', undefined],
    ]);
    expect(items[0]).toMatchObject({ facts: ['2160p Dolby Vision', 'Atmos', 'S01E01'], actionBusy: true });
    expect(items[0]?.extraContent).not.toBeNull();
    expect(items[1]?.facts).toEqual(['1080p']);
    expect(items[2]).toMatchObject({ errorText: 'Track check timed out', actionDisabled: false });
    expect(items[3]).toMatchObject({ needsSignIn: true, facts: ['Cookies expired'], signInHref: '#/services?signin=NF&return=%23%2Fmovies%2F550' });
    expect(items[4]).toMatchObject({ needsSignIn: true, facts: ['Rate limited'] });
    expect(items[5]).toMatchObject({ errorText: 'Gateway timeout', actionLabel: 'Retry', actionDisabled: false });
    items[0]?.onAction?.();
    expect(onSelect).toHaveBeenCalledWith({ kind: 'upgrade', displayTag: 'ITUNES', serviceName: 'iTunes', qualityFact: '2160p Dolby Vision' });
    items[2]?.onAction?.();
    items[5]?.onAction?.();
    expect(onRetry).toHaveBeenCalledTimes(2);
    expect(buildServiceOfferItems({ offers: [{ key: 'a', tag: 'AMZN', height: 1080 }], hasFile: true, hasFileId: false, resolveServiceName: resolve })[0]).toMatchObject({ actionKind: 'replace', actionDisabled: true });
    expect(buildServiceOfferItems({ offers: [{ key: 'a', tag: 'AMZN', height: 1080, isUpgrade: true }], hasFile: false, hasFileId: false, resolveServiceName: resolve })[0]).toMatchObject({ actionKind: 'download', actionLabel: 'Download', actionDisabled: false });
  });
});

describe('Listing corrections', () => {
  it('keeps listing identity stable and disambiguates duplicate rows', () => {
    const base = { service: 'ATVP', url: 'Severance', status: 'found' } as const;
    expect(listingRowKey(base)).toBe(
      listingRowKey({ ...base, catalog: 'subscription', listing_id: 'subscription' }),
    );
    expect(listingRowKey(base, listingIdentity(base, [], 0))).not.toBe(
      listingRowKey(base, listingIdentity(base, [], 1)),
    );
    expect(
      listingRowKey({ ...base, listing_id: 'same' }, listingIdentity({ ...base, listing_id: 'same' }, [], 0)),
    ).not.toBe(
      listingRowKey({ ...base, listing_id: 'same' }, listingIdentity({ ...base, listing_id: 'same' }, [], 1)),
    );
    const saved = [{ service: 'ATVP', title: 'Severance' }];
    const refreshed = { ...base, listing_id: 'subscription' };
    const beforeRefresh = listingIdentity(base, saved, 0);
    const afterRefresh = listingIdentity(refreshed, saved, 0);
    expect(afterRefresh).toBe('saved:0');
    expect(listingRowKey(base, beforeRefresh)).toBe(
      listingRowKey(refreshed, afterRefresh),
    );
    expect(
      listingRowKey(
        refreshed,
        listingIdentity(refreshed, saved, 1),
      ),
    ).not.toBe(listingRowKey(base, beforeRefresh));
    expect(listingRowKey({ ...base, display_service: 'ITUNES' })).toBe(
      listingRowKey({ ...base, catalog: 'itunes', listing_id: 'itunes' }),
    );
    expect(
      sameListing(
        { service: 'ATVP', title: 'Severance', service_options: { '--catalog': 'itunes' } },
        { ...base, display_service: 'ITUNES' },
      ),
    ).toBe(true);
  });

  it('keeps legacy numbering and sibling corrections separate, including same-URL catalogs', () => {
    const config = {
      ...SAMPLE_CONFIG,
      season_offset: 3,
      season_offset_from: 8,
      episode_offset: 1,
      season_pages: { 2: { service: 'NF', url: 'page', season: 1 } },
      episode_map: { S01E02: 'S01E03' },
      ladder: 'HD',
      fallback: { service: 'NF', title: 'Another edition', season_map: { 2: 4 } },
    };
    const owned = {
      service: 'ATVP',
      title: 'Severance',
      service_options: { '--catalog': 'itunes' },
    };
    const row = { service: 'ATVP', url: 'Severance', status: 'found', catalog: 'itunes' };
    const edits = listingEdits(config, row, owned, 'dvd');
    expect(edits.sources).toEqual([
      {
        service: 'ATVP',
        title: 'Severance',
        season_map: { 1: 1, 2: 2 },
        season_offset: 3,
        season_offset_from: 8,
        episode_offset: 1,
        season_pages: config.season_pages,
        episode_map: config.episode_map,
      },
      config.fallback,
      owned,
    ]);
    expect(edits.sonarr_order).toBe('official');
    expect(savedListings(listingEdits(edits, row, null, 'dvd'))).toEqual(edits.sources.slice(0, 2));
    expect(() => listingEdits(edits, { ...row, url: 'other' }, owned, 'dvd')).toThrow('already');
  });

  it('uses the order suffix once for both Sonarr naming formats', () => {
    const series = { ...SAMPLE_SERIES, orders: { official: 'Aired Order', dvd: 'DVD order' } };
    expect(orderName(series, 'official')).toBe('aired order');
    expect(orderName(series, 'dvd')).toBe('DVD order');
    expect(orderName(SAMPLE_SERIES, 'dvd')).toBe('DVD order');
  });
});

describe('SeriesMatchPanel interactions', () => {
  it('rejects invalid mappings, confirms only this listing and surfaces 409 conflicts', async () => {
    const state = makeState();
    const runtime = makeRuntime(state);
    const saveSpy = vi
      .spyOn(runtime, 'saveConfig')
      .mockRejectedValueOnce(new HttpError('Config changed elsewhere', 409))
      .mockResolvedValueOnce(state.config);
    const onSavedForRecheck = vi.fn();
    const onConfigUpdated = vi.fn();
    const onClose = vi.fn();

    mount(
      <AppRuntimeProvider runtime={runtime}>
        <SeriesMatchPanel
          row={{ service: 'ATVP', url: 'Severance', status: 'found' }}
          state={state}
          series={SAMPLE_SERIES}
          config={SAMPLE_CONFIG}
          onClose={onClose}
          onSavedForRecheck={onSavedForRecheck}
          onConfigUpdated={onConfigUpdated}
        />
      </AppRuntimeProvider>,
    );

    const dialog = appEl.querySelector<HTMLDialogElement>('dialog.match-panel');
    expect(dialog).not.toBeNull();
    expect(dialog?.querySelector('select')).toBeNull();
    fillMap('1: 3\n1: 4');
    act(() => {
      dialog?.querySelector<HTMLButtonElement>('[data-match-review]')?.click();
    });
    expect(dialog?.querySelector('[role="alert"]')?.textContent).toContain('distinct mapping');
    expect(saveSpy).not.toHaveBeenCalled();

    fillMap('1: 3');
    act(() => {
      dialog?.querySelector<HTMLButtonElement>('[data-match-review]')?.click();
    });
    expect(dialog?.textContent).toContain('Save this match?');
    expect(dialog?.textContent).toContain('Check numbering in Available Services');

    // First save fails with 409 -> stays open and renders alert inline
    await act(async () => {
      dialog?.querySelector<HTMLButtonElement>('[data-match-confirm-save]')?.click();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(saveSpy).toHaveBeenCalledTimes(1);
    expect(dialog?.querySelector('[role="alert"]')?.textContent).toContain(
      'Config changed elsewhere',
    );
    expect(onClose).not.toHaveBeenCalled();

    // Second save succeeds -> calls callbacks and closes panel
    await act(async () => {
      dialog?.querySelector<HTMLButtonElement>('[data-match-confirm-save]')?.click();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(saveSpy).toHaveBeenCalledTimes(2);
    expect(onSavedForRecheck).toHaveBeenCalledWith(900001);
    expect(onConfigUpdated).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('asks before discarding edits and restores focus to the listing button', async () => {
    const state = makeState();
    const runtime = makeRuntime(state);
    function Harness() {
      const [open, setOpen] = useState(false);
      return (
        <AppRuntimeProvider runtime={runtime}>
          <button
            id="trigger-btn"
            type="button"
            onClick={() => {
              setOpen(true);
            }}
          >
            Edit match
          </button>
          {open && (
            <SeriesMatchPanel
              row={{ service: 'ATVP', url: 'Severance', status: 'found' }}
              state={state}
              series={SAMPLE_SERIES}
              config={SAMPLE_CONFIG}
              onClose={() => {
                setOpen(false);
              }}
              onSavedForRecheck={vi.fn()}
              onConfigUpdated={vi.fn()}
            />
          )}
        </AppRuntimeProvider>
      );
    }
    mount(<Harness />);
    const trigger = appEl.querySelector<HTMLButtonElement>('#trigger-btn');
    trigger?.focus();
    act(() => {
      trigger?.click();
    });
    fillMap('2: 1');
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-match-close]')?.click();
    });
    expect(appEl.textContent).toContain('Discard unsaved changes?');
    await act(async () => {
      appEl.querySelector<HTMLButtonElement>('[data-match-confirm-discard]')?.click();
      await Promise.resolve();
    });
    expect(appEl.querySelector('dialog.match-panel')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it('saves setup draft before navigating to sign-in when chosen service needs auth', async () => {
    const state = makeState();
    const runtime = makeRuntime(state);

    mount(
      <AppRuntimeProvider runtime={runtime}>
        <SeriesMatchPanel
          row={{ service: 'NF', status: 'needs_auth' }}
          state={state}
          series={SAMPLE_SERIES}
          config={SAMPLE_CONFIG}
          onClose={vi.fn()}
          onSavedForRecheck={vi.fn()}
          onConfigUpdated={vi.fn()}
        />
      </AppRuntimeProvider>,
    );
    await act(async () => {
      await Promise.resolve();
    });

    const dialog = appEl.querySelector<HTMLDialogElement>('dialog.match-panel');
    const signInBtn = dialog?.querySelector<HTMLButtonElement>('[data-match-signin="NF"]');
    expect(signInBtn?.textContent).toBe('Sign in');
    act(() => {
      signInBtn?.click();
    });

    expect(runtime.drafts.getSetupDraft(900001)).toMatchObject({
      service: 'NF',
      title: 'Severance',
    });
    expect(window.location.hash).toBe('#/services?signin=NF&return=%23%2Fseries%2F900001%2Fsetup');
  });
});

async function mountInRouter(
  runtime: AppRuntime,
  initialPath: string,
  renderScreen: () => React.ReactNode,
): Promise<void> {
  const rootRoute = createRootRoute({
    component: () => (
      <AppRuntimeProvider runtime={runtime} autoBoot={false}>
        <NavigationProvider>{renderScreen()}</NavigationProvider>
      </AppRuntimeProvider>
    ),
  });
  const catchAll = createRoute({
    getParentRoute: () => rootRoute,
    path: '$',
    component: () => null,
  });
  const indexRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: '/',
    component: () => null,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([indexRoute, catchAll]),
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  await router.load();
  mount(<RouterProvider router={router} />);
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
    await Promise.resolve();
  });
}

describe('MovieDetailScreen, SeriesOverviewView, and EpisodeDetailView (details24 A)', () => {
  it('renders MovieDetailScreen with ServiceOfferList cards, Sign in pill, and replacement preview dialog', async () => {
    const state = makeState();
    const moviesPayload = {
      radarr: true,
      ended: 0,
      movies: [
        {
          id: 5,
          tmdbId: 550,
          movieFileId: 567,
          title: 'Dune: Part Two',
          year: 2024,
          status: 'imported',
          digitalRelease: '2024-04-16T00:00:00Z',
          inCinemas: '2024-03-01T00:00:00Z',
          file: { height: 1080, audio: 'EAC3', channels: '5.1' },
          search: {
            searched: ['ATVP', 'NF'],
            searched_at: 1_700_000_000,
            movie_file_id: 567,
            matches: [
              {
                service: 'ATVP',
                title: 'Dune: Part Two',
                quality: '2160p DV · ATMOS',
                ladder_fit: true,
                decision: {
                  service: 'ATVP',
                  tier: 1,
                  score: 95,
                  stamp: 's1',
                  parts: [{ video: { height: 2160, range: 'DV' }, audio: { atmos: true } }],
                  unknown: [],
                  contributions: [],
                  comparison: {
                    current: { parts: [], unknown: [] },
                    gain: 20,
                    upgrade: true,
                    reason: 'Higher resolution',
                  },
                },
              },
            ],
            failures: [{ service: 'NF', reason: 'Sign in required' }],
          },
        },
      ],
    };

    const requests: Array<{ url: string; method: string; body: unknown }> = [];
    const runtime = makeRuntime(state);
    vi.spyOn(runtime.http, 'request').mockImplementation((url, opts) => {
      requests.push({ url, method: opts?.method ?? 'GET', body: opts?.body });
      if (url === '/api/state') {
        return Promise.resolve(state);
      }
      if (url === '/api/movies') {
        return Promise.resolve(moviesPayload);
      }
      if (url.includes('/runs') || url.includes('/jobs')) {
        return Promise.resolve([]);
      }
      return Promise.resolve({});
    });

    await mountInRouter(runtime, '/movies/550', () => <MovieDetailScreen tmdb="550" />);

    expect(appEl.querySelector('h1')?.textContent).toBe('Dune: Part Two');
    expect(appEl.textContent).toContain('Release Date ·');
    expect(appEl.textContent).toContain('On disk');
    expect(appEl.textContent).not.toContain('Download Best');
    expect(appEl.querySelector('[data-signin="NF"]')?.textContent).toBe('Sign in');

    // Open Replacement Preview dialog and confirm upgrade
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-offer-action="ATVP"]')?.click();
    });
    const dialog = appEl.querySelector<HTMLDialogElement>('dialog.detail-dialog');
    expect(dialog?.open).toBe(true);
    expect(dialog?.textContent).toContain('Choose tracks');
    act(() => {
      dialog?.querySelector<HTMLButtonElement>('.board-actions button:last-child')?.click();
    });
    expect(dialog?.textContent).toContain('Upgrade preview');
    expect(dialog?.textContent).toContain('Replace 1080p · Dolby Digital+ 5.1 with');

    await act(async () => {
      dialog?.querySelector<HTMLButtonElement>('[data-confirm-download]')?.click();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(
      requests.some(
        (r) =>
          r.url === '/api/movies/550/download' &&
          r.method === 'POST' &&
          (r.body as Record<string, unknown>)['service'] === 'ATVP' &&
          (r.body as Record<string, unknown>)['replace'] === true,
      ),
    ).toBe(true);
  });

  it('splits movie detail auth vs non-auth failures and retries failed checks', async () => {
    const runtime = makeRuntime(makeState({ authentication: { NF: { needs_user_action: true } } }));
    const payload = {
      radarr: true, ended: 0,
      movies: [{ id: 5, tmdbId: 550, movieFileId: null, title: 'Dune: Part Two', year: 2024, status: 'missing', search: {
        searched: ['ATVP', 'NF', 'AMZN'], searched_at: 1_700_000_000,
        matches: [{ service: 'ATVP', title: 'Dune: Part Two', height: 2160, ladder_fit: false, track_error: 'Track check failed' }],
        failures: [{ service: 'NF', reason: 'Session expired' }, { service: 'AMZN', reason: 'Gateway timeout' }],
      } }],
    };
    const requests: string[] = [];
    vi.spyOn(runtime.http, 'request').mockImplementation((url, opts) => {
      requests.push(`${opts?.method ?? 'GET'} ${url}`);
      return Promise.resolve(url === '/api/movies' ? payload : url === '/api/movies/550/search' ? { matches: [] } : url.includes('/runs') || url.includes('/jobs') ? [] : {});
    });
    await mountInRouter(runtime, '/movies/550', () => <MovieDetailScreen tmdb="550" />);
    expect(appEl.querySelector('[data-signin="NF"]')?.textContent).toBe('Sign in');
    expect(appEl.querySelector<HTMLButtonElement>('[data-offer-action="ATVP"]')?.getAttribute('aria-label')).toBe('Retry Apple TV+');
    await act(async () => { appEl.querySelector<HTMLButtonElement>('[data-offer-action="AMZN"]')?.click(); await Promise.resolve(); await Promise.resolve(); });
    expect(requests).toContain('POST /api/movies/550/search');
  });

  async function returnToSeries(fromGlobalSearch?: GlobalSearchReturnState) {
    const state = makeState();
    const runtime = makeRuntime(state);
    const episodes = vi.fn(() => Promise.resolve([{ id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot' }]));
    const resizes = new Set<() => void>();
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly resize: () => void) {}
      observe() { resizes.add(this.resize); }
      disconnect() { resizes.delete(this.resize); }
    });
    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      if (url.includes('/episodes')) return episodes();
      if (url.includes('/availability')) return Promise.resolve({ services: [] });
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });

    type Mode = 'hidden' | 'visible';
    const key = '/series/900001';
    let show: (mode: Mode) => void;
    let anchors: Pick<NavigationContextValue, 'saveReturnAnchor' | 'peekReturnAnchor'> | undefined;
    function SeriesReturn() {
      const { saveReturnAnchor, peekReturnAnchor } = useNavigation();
      const [mode, setMode] = useState<Mode | null>(null);
      useEffect(() => {
        saveReturnAnchor(key, { scrollTop: 240, focusSelector: '[data-ep-link="101"]', season: 1, fromGlobalSearch });
        show = setMode;
        anchors = { saveReturnAnchor, peekReturnAnchor };
      }, [saveReturnAnchor, peekReturnAnchor]);
      return mode && (
        <Activity mode={mode}>
          <div className="scroll">
            <SeriesOverviewView
              state={state}
              series={SAMPLE_SERIES}
              config={SAMPLE_CONFIG}
            />
          </div>
        </Activity>
      );
    }

    await mountInRouter(runtime, key, () => <SeriesReturn />);
    if (!anchors) throw new Error('Missing series navigation');
    const hide = () => { act(() => { show('hidden'); }); };
    const reveal = () => act(async () => {
      show('visible');
      await Promise.resolve();
    });
    await reveal();
    await flushQuery();
    const scroll = appEl.querySelector<HTMLElement>('.scroll');
    if (!scroll) throw new Error('Missing series scroll container');
    const episode = appEl.querySelector('[data-ep-link="101"]');
    for (const resize of resizes) resize();
    expect(document.activeElement).toBe(episode);
    return { ...anchors, key, hide, reveal, scroll, episode, resizes, episodes };
  }

  it('keeps the episode in view after the series is hidden and shown again', async () => {
    const { hide, reveal, scroll, episode, resizes } = await returnToSeries();
    hide();
    expect(resizes.size).toBe(0);
    await reveal();
    scroll.scrollTop = 0;
    for (const resize of resizes) resize();
    expect(scroll.scrollTop).toBe(240);
    expect(document.activeElement).toBe(episode);
    hide();
    expect(resizes.size).toBe(0);
  });

  it('keeps a newer search when the series reappears and reloads episodes', async () => {
    const initial = { query: 'Severance', scrollTop: 60 };
    const { key, hide, reveal, peekReturnAnchor, saveReturnAnchor } = await returnToSeries(initial);
    expect(peekReturnAnchor(key)?.fromGlobalSearch).toEqual(initial);
    hide();
    const newer = { scrollTop: 0, fromGlobalSearch: { query: 'Pilot', scrollTop: 95 } };
    saveReturnAnchor(key, newer);
    await reveal();
    expect(peekReturnAnchor(key)).toEqual(newer);
  });

  it('forgets earlier series searches when the session resets in place', async () => {
    const runtime = makeRuntime(makeState());
    const key = '/series/900001';
    let navigation: (NavigationContextValue & Pick<NavigationState, 'overlay'>) | undefined;
    function SeriesPage() {
      const actions = useNavigation();
      const { overlay } = useNavigationState();
      useEffect(() => { navigation = { ...actions, overlay }; }, [actions, overlay]);
      return null;
    }
    await mountInRouter(runtime, key, () => <SeriesPage />);
    if (!navigation) throw new Error('Missing series navigation');
    const { saveReturnAnchor, goBackTo, peekReturnAnchor } = navigation;
    const search = (query: string) => {
      saveReturnAnchor(key, { scrollTop: 0, fromGlobalSearch: { query, scrollTop: 0, originPath: key } });
    };
    search('Severance');
    search('Pilot');
    await act(() => runtime.resetSession());
    search('Mark');
    await act(async () => {
      goBackTo('/series');
      await Promise.resolve();
    });
    expect(navigation.overlay).toMatchObject({ kind: 'global-search', query: 'Mark' });
    expect(peekReturnAnchor(key)).toBeUndefined();
  });

  it('leaves focus and scroll alone when retrying a refresh after a completed return', async () => {
    const { hide, reveal, scroll, episodes, resizes } = await returnToSeries({ query: 'Severance', scrollTop: 60 });
    hide();
    episodes.mockRejectedValueOnce(new Error('offline'));
    await reveal();
    await flushQuery();
    const retry = appEl.querySelector<HTMLButtonElement>('#episodes button');
    const chosen = appEl.querySelector<HTMLButtonElement>('button[aria-label="Series actions"]');
    if (!retry || !chosen) throw new Error('Missing retry or series actions button');
    expect(retry.textContent).toBe('Try Again');
    scroll.scrollTop = 15;
    await act(async () => {
      retry.click();
      chosen.focus();
      await Promise.resolve();
    });
    await flushQuery();
    expect(appEl.querySelector('[data-ep-link="101"]')).not.toBeNull();
    for (const resize of resizes) resize();
    expect(document.activeElement).toBe(chosen);
    expect(scroll.scrollTop).toBe(15);
  });

  it('renders SeriesOverviewView hold banner, season tabs, sticky batch toolbar, and quick picker', async () => {
    const state = makeState();
    const runtime = makeRuntime(state);
    const episodes: SeriesEpisode[] = [
      {
        id: 101,
        seasonNumber: 1,
        episodeNumber: 1,
        title: 'Good News About Hell',
        airDateUtc: '2022-02-18T00:00:00Z',
        hasFile: true,
        monitored: true,
        file: { height: 1080, audio: 'EAC3', channels: '5.1' },
      },
      {
        id: 201,
        seasonNumber: 2,
        episodeNumber: 1,
        title: 'Hello, Ms. Cobel',
        airDateUtc: '2025-01-17T00:00:00Z',
        hasFile: false,
        monitored: true,
      },
    ];

    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      if (url === '/api/state') {
        return Promise.resolve(state);
      }
      if (url.includes('/runs') || url.includes('/jobs')) {
        return Promise.resolve([]);
      }
      if (url.includes('/episodes')) {
        return Promise.resolve(episodes);
      }
      if (url.includes('/availability')) {
        return Promise.resolve({
          services: [],
          episode: {
            state: 'Available',
            offers: [
              {
                service: 'ATVP',
                catalog: 'subscription',
                code: 'S02E01',
                listing_id: 'apple-1',
                video: '2160p DV',
              },
            ],
            failures: [],
          },
        });
      }
      if (url.includes('/upgrades')) {
        return Promise.resolve({ scan: {}, items: [] });
      }
      return Promise.resolve(null);
    });

    await mountInRouter(runtime, '/series/900001', () => (
      <SeriesOverviewView
        state={state}
        series={SAMPLE_SERIES}
        config={SAMPLE_CONFIG}
      />
    ));

    expect(appEl.querySelector('[data-match-banner]')?.textContent).toContain('New episodes held');
    const hold = appEl.querySelector<HTMLButtonElement>('[data-match-banner] button');
    expect(hold?.textContent).toBe('Check numbering');
    const save = vi.spyOn(runtime, 'saveConfig').mockResolvedValue(state.config);
    act(() => {
      hold?.click();
    });
    expect(appEl.textContent).toContain('Keep saved numbering?');
    await act(async () => {
      appEl.querySelector<HTMLButtonElement>('[role="alertdialog"] button[value="yes"]')?.click();
      await Promise.resolve();
    });
    expect(save).toHaveBeenCalledWith(state.config, 'series:900001', { sonarr_order: 'dvd' });
    expect(appEl.querySelector('[data-season-tab="2"]')?.getAttribute('aria-pressed')).toBe('true');

    // Toggle Missing (1) -> enables Review (1) -> opens Review modal grouped under Download missing
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-batch-missing]')?.click();
    });
    const reviewBtn = appEl.querySelector<HTMLButtonElement>('[data-batch-review]');
    expect(reviewBtn?.textContent).toBe('Review (1)');
    expect(reviewBtn?.disabled).toBe(false);
    act(() => {
      reviewBtn?.click();
    });
    expect(appEl.textContent).toContain('Download missing');

    // Open episode Quick Picker dialog reusing ServiceOfferList
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-ep-pick="201"]')?.click();
    });
    await flushQuery();
    expect(appEl.querySelector('[data-offer-action="ATVP"]')?.textContent).toBe('Download');
  });

  function seriesFixture(answer: (...args: Parameters<AppRuntime['http']['request']>) => unknown, state = makeState()) {
    const runtime = makeRuntime(state);
    const upgrades: string[] = [];
    const request = vi.spyOn(runtime.http, 'request').mockImplementation((url, opts) => {
      if (url === '/api/state') return Promise.resolve(state);
      if (url.includes('/availability')) return Promise.resolve({ services: [] });
      if (url.startsWith('/api/upgrades')) upgrades.push(url);
      const result = answer(url, opts);
      if (result !== undefined) return Promise.resolve(result);
      if (url.includes('/episodes') || url.includes('/runs')) return Promise.resolve([]);
      if (url === '/api/upgrades') return Promise.resolve({ scan: { running: false }, items: [] });
      if (url.startsWith('/api/upgrades?')) return Promise.resolve({ items: [] });
      return Promise.resolve(null);
    });
    return { runtime, request, upgrades };
  }

  it('retries incomplete episodes immediately only when a state refresh finishes', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    onTestFinished(() => { vi.useRealTimers(); });
    let reads = 0;
    const { runtime } = seriesFixture((url) => {
      if (url !== '/api/series/12/episodes') return;
      reads += 1;
      return null;
    });
    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flushQuery();
    expect(reads).toBe(1);

    let finish!: () => void;
    const refresh = runtime.queryClient.query({
      queryKey: queryKeys.state,
      queryFn: () => new Promise((resolve) => { finish = () => { resolve(makeState()); }; }),
    });
    await flushQuery();
    expect(reads).toBe(1);
    finish();
    await refresh;
    await flushQuery();
    expect(reads).toBe(2);
  });

  it('reloads episodes, upgrades and health only when a run of this series ends', async () => {
    const state = makeState({ health: { '900001': { failing: 3 } } });
    let waiting = true;
    const { runtime, request } = seriesFixture((url) => {
      if (url === '/api/runs?live=1' && waiting) return [{ id: 'queued', tvdbId: 900001, waiting: true }];
      return url === '/api/ui/health' ? {} : undefined;
    }, state);
    runtime.queryClient.setQueryData(queryKeys.missing, []);
    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flushQuery();
    expect(runtime.queryClient.getQueryData(queryKeys.runs.live)).toEqual([{ id: 'queued', tvdbId: 900001, waiting: true }]);
    request.mockClear();
    waiting = false;
    // The live coordinator retains a departed waiting card for one extra poll.
    for (let i = 0; i < 2; i += 1) {
      await act(async () => { await runtime.queryClient.refetchQueries({ queryKey: queryKeys.runs.live, exact: true }); });
      await flushQuery();
    }
    expect(request.mock.calls.map(([url]) => url)).toEqual(['/api/runs?live=1', '/api/runs?live=1']);
    expect(runtime.queryClient.getQueryState(queryKeys.missing)?.isInvalidated).toBe(false);
    const frame = async (runs: { id: string; tvdbId: number }[]) => {
      act(() => { runtime.queryClient.setQueryData(queryKeys.runs.live, runs); });
      await flushQuery();
      await flushQuery();
    };
    const ours = { id: 'our-run', tvdbId: 900001 };
    await frame([ours, { id: 'other', tvdbId: 900002 }]);
    request.mockClear();
    await frame([ours]);
    expect(request).not.toHaveBeenCalled();
    expect(appEl.textContent).toContain('Last 3 Downloads Failed');
    await frame([]);
    expect(request.mock.calls.map(([url]) => url).sort()).toEqual([
      '/api/series/12/episodes', '/api/ui/health', '/api/upgrades', '/api/upgrades?tvdb=900001',
    ]);
    expect(appEl.textContent).not.toContain('Last 3 Downloads Failed');
    expect(runtime.queryClient.getQueryState(queryKeys.missing)?.isInvalidated).toBe(true);
    expect(runtime.queryClient.getQueryData(seriesQueryKeys.health)).toEqual({});
    expect(runtime.queryClient.getQueryData(seriesQueryKeys.upgrades(900001))).toMatchObject({ items: [] });
  });

  it('keeps the running scan visible when returning from an episode while the next scan read is pending', async () => {
    let finishScan!: () => void;
    const pending = new Promise<void>((resolve) => { finishScan = resolve; });
    let firstScan = true;
    const { runtime, upgrades: calls } = seriesFixture((url) => {
      if (url.includes('/episodes')) return [{ id: 201, seasonNumber: 2, episodeNumber: 1, title: 'Pilot' }];
      if (url !== '/api/upgrades') return;
      if (!firstScan) return pending.then(() => ({ scan: { running: false } }));
      firstScan = false;
      return { scan: { running: true, series: 'Severance' } };
    });
    let showEpisode!: (detail: boolean) => void;
    function Switcher() {
      const [detail, setDetail] = useState(false);
      useEffect(() => { showEpisode = setDetail; }, []);
      return detail ? <EpisodeDetailView tvdb="900001" episodeId="201" /> : <SeriesDetailScreen tvdb="900001" />;
    }
    await mountInRouter(runtime, '/series/900001', () => <Switcher />);
    await flushQuery();
    expect(appEl.querySelector('[data-upstop]')).not.toBeNull();
    expect(calls.splice(0)).toEqual(['/api/upgrades', '/api/upgrades?tvdb=900001']);
    act(() => { showEpisode(true); });
    await flushQuery();
    expect(calls.splice(0)).toEqual(['/api/upgrades?tvdb=900001']);
    act(() => { showEpisode(false); });
    await flushQuery();
    expect(calls.splice(0)).toEqual(['/api/upgrades']);
    expect(appEl.querySelector('[data-upstop]')).not.toBeNull();
    finishScan();
    await vi.waitFor(async () => {
      await flushQuery();
      expect(appEl.querySelector('[data-upstop]')).toBeNull();
    });
    expect(calls).toEqual(['/api/upgrades?tvdb=900001']);
  });

  it('polls both upgrade reads every 1500 ms until the stopped scan finishes', async () => {
    let running = false;
    let failScan = false;
    const { runtime, upgrades: calls } = seriesFixture((url, opts) => {
      if (!url.startsWith('/api/upgrades')) return;
      if (opts?.method === 'POST') {
        expect(opts.body).toEqual(url.endsWith('/check') ? { series: [900001] } : {});
        running = url.endsWith('/check');
        return {};
      }
      if (failScan) return Promise.reject(new Error('Scan unavailable'));
      return { scan: { running, series: 'Severance' }, items: [] };
    });
    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flushQuery();
    const pair = ['/api/upgrades', '/api/upgrades?tvdb=900001'];
    expect(calls).toEqual(pair);
    const dialog = appEl.querySelector<HTMLDialogElement>('dialog.series-actions');
    if (dialog && typeof dialog.close !== 'function') dialog.close = vi.fn();
    const detailKey = seriesQueryKeys.upgrades(900001, false);
    let finishDetail!: () => void;
    const detail = runtime.queryClient.query({
      queryKey: detailKey,
      queryFn: () => new Promise((resolve) => { finishDetail = () => { resolve({ items: [] }); }; }),
    });
    vi.useFakeTimers();
    try {
      const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
      act(() => { appEl.querySelector<HTMLButtonElement>('[data-upcheck]')?.click(); });
      await advance(1499);
      expect(calls.splice(0)).toEqual([...pair, '/api/upgrades/check', ...pair]);
      expect(runtime.queryClient.getQueryState(detailKey)).toMatchObject({ isInvalidated: true, fetchStatus: 'fetching' });
      finishDetail();
      await detail;
      await advance(1);
      expect(calls.splice(0)).toEqual(pair);
      act(() => { appEl.querySelector<HTMLButtonElement>('[data-upstop]')?.click(); });
      await advance(3100);
      expect(calls.splice(0)).toEqual(['/api/upgrades/stop', ...pair]);
      expect(runtime.queryClient.getQueryData(seriesQueryKeys.upgradesAll)).toMatchObject({ scan: { running: false } });
      resetAnnouncer();
      failScan = true;
      act(() => { appEl.querySelector<HTMLButtonElement>('[data-upcheck]')?.click(); });
      await advance(100);
      expect(calls).toEqual(['/api/upgrades/check', '/api/upgrades']);
      expect(liveEl.textContent).not.toContain('No upgrades found');
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps mapped episodes separate and reloads the mapping after monitoring', async () => {
    const state = makeState();
    state.config.series = { '900001': { ...SAMPLE_CONFIG, episode_map: { '2x1': '1x1' } } };
    let monitored = true;
    const episode = { id: 201, seasonNumber: 2, episodeNumber: 1, title: 'Pilot', hasFile: false, monitored };
    const { runtime, request } = seriesFixture((url, opts) => {
      if (url === '/api/series/900001/episodes/201/monitored') {
        expect(opts).toMatchObject({ method: 'PUT', body: { id: 12, expected: true, monitored: false } });
        monitored = false;
        return { monitored };
      }
      return url.startsWith('/api/series/12/episodes') ? [{ ...episode, monitored }] : undefined;
    }, state);
    await mountInRouter(runtime, '/series/900001/episodes/201', () => <EpisodeDetailView tvdb="900001" episodeId="201" />);
    await flushQuery();
    expect(runtime.queryClient.getQueryData(seriesQueryKeys.episodes(12, { tvdbId: 900001 }))).toEqual([episode]);
    expect(runtime.queryClient.getQueryData(seriesQueryKeys.episodes(12))).toBeUndefined();
    act(() => { appEl.querySelector<HTMLButtonElement>('button[aria-label="Monitored"]')?.click(); });
    await flushQuery();
    await flushQuery();
    const urls = request.mock.calls.map(([url]) => url).filter((url) => url.startsWith('/api/series/12/episodes'));
    expect(urls).toEqual(['/api/series/12/episodes?tvdb=900001', '/api/series/12/episodes?tvdb=900001']);
    expect(appEl.querySelector('[aria-label="Unmonitored"]')).not.toBeNull();
  });

  it.each(['queued', 'mapped conflict'])('previews a download on the episode detail screen (%s)', async (outcome) => {
    const state = makeState();
    const mapped = outcome === 'mapped conflict';
    if (mapped) state.config.series = { '900001': { ...SAMPLE_CONFIG, episode_map: { S02E01: 'S01E01' } } };
    state.config.quality_ladders = [{ name: 'Best', profile: {} }];
    const runtime = makeRuntime(state);
    const release = runtime.signInLock.begin();
    for (const key of [queryKeys.missing, queryKeys.runs.list, queryKeys.busy]) runtime.queryClient.setQueryData(key, []);
    const episodes: SeriesEpisode[] = [
      {
        id: 201,
        seasonNumber: 2,
        episodeNumber: 1,
        title: 'Hello, Ms. Cobel',
        airDateUtc: '2025-01-17T00:00:00Z',
        hasFile: false,
        monitored: true,
      },
    ];
    const downloaded: Array<{ url: string; body: unknown }> = [];

    const request = vi.spyOn(runtime.http, 'request').mockImplementation((url, opts) => {
      if (url === '/api/state') {
        return Promise.resolve(state);
      }
      if (url.includes('/runs') || url.includes('/jobs')) {
        return Promise.resolve([]);
      }
      if (url === '/api/profiles/preview') return Promise.resolve([]);
      if (url === '/api/ui/download') {
        downloaded.push({ url, body: opts?.body });
        if (mapped) return Promise.reject(new HttpError('Episode changed', 409));
        return Promise.resolve({ job_id: 'job-1' });
      }
      if (url.includes('/episodes')) {
        if (url.endsWith('&refresh=1')) return Promise.resolve(episodes.map((ep) => ({ ...ep, title: 'Updated' })));
        return Promise.resolve(episodes);
      }
      if (url.includes('/availability')) {
        return Promise.resolve({
          episode: {
            state: 'Available',
            offers: [
              {
                service: 'ATVP',
                catalog: 'subscription',
                code: 'S02E01',
                listing_id: 'apple-1',
                video: '2160p DV',
              },
            ],
            failures: [],
          },
          services: [
            {
              service: 'ATVP',
              status: 'found',
              seasons: { '2': { quality: { video: '2160p DV', audio: 'ATMOS' } } },
            },
          ],
        });
      }
      if (url.includes('/upgrades')) {
        return Promise.resolve({ items: [] });
      }
      if (url === '/api/probe/qualities') {
        return Promise.resolve({ qualities: {}, titles: [] });
      }
      return Promise.resolve(null);
    });

    await mountInRouter(runtime, '/series/900001/episodes/201', () => (
      <EpisodeDetailView tvdb="900001" episodeId="201" />
    ));

    const episodeKey = seriesQueryKeys.episodes(12, { tvdbId: mapped ? 900001 : null });
    expect(runtime.queryClient.getQueryData(episodeKey)).toEqual(episodes);
    expect(request.mock.calls.map(([url]) => url).filter((url) => url.startsWith('/api/upgrades')))
      .toEqual(['/api/upgrades?tvdb=900001']);
    expect(request.mock.calls.map(([url]) => url)).not.toContain('/api/series/900001/availability?episode=201');
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-check]')?.click();
    });
    await flushQuery();
    expect(request.mock.calls.some(([u]) => u === '/api/series/900001/availability?episode=201')).toBe(true);
    expect(appEl.querySelector('h1')?.textContent).toBe('Hello, Ms. Cobel');
    expect(appEl.textContent).toContain('Severance · S02E01');
    expect(appEl.textContent).toContain('Missing');

    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-offer-action="ATVP"]')?.click();
    });
    const dialog = appEl.querySelector<HTMLDialogElement>('dialog.detail-dialog');
    expect(dialog?.open).toBe(true);
    expect(dialog?.textContent).toContain('Choose tracks');
    act(() => {
      dialog?.querySelector<HTMLButtonElement>('.board-actions button:last-child')?.click();
    });
    expect(dialog?.textContent).toContain('Download preview');

    await act(async () => {
      dialog?.querySelector<HTMLButtonElement>('[data-ep-confirm-download]')?.click();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(request).toHaveBeenCalledWith('/api/profiles/preview', { method: 'POST', body: downloaded[0]?.body });
    expect(runtime.queryClient.getQueryState(queryKeys.missing)?.isInvalidated).toBe(!mapped);
    expect(runtime.queryClient.getQueryState(queryKeys.runs.list)?.isInvalidated).toBe(!mapped);
    expect(runtime.queryClient.getQueryState(episodeKey)?.isInvalidated).toBe(!mapped);
    expect(runtime.queryClient.getQueryState(queryKeys.busy)?.isInvalidated).toBe(false);
    release();
    expect(downloaded).toHaveLength(1);
    expect(downloaded[0]?.body).toEqual({ episodeIds: [201], service: 'ATVP', listing_id: 'apple-1' });
    if (mapped) {
      act(() => { appEl.querySelector<HTMLButtonElement>('[role="alert"] button')?.click(); });
      await flushQuery();
      await flushQuery();
      const fresh = seriesQueryKeys.episodes(12, { tvdbId: 900001, refresh: true });
      expect(runtime.queryClient.getQueryData(fresh)).toMatchObject([{ title: 'Updated' }]);
      expect(runtime.queryClient.getQueryData(episodeKey)).toEqual(runtime.queryClient.getQueryData(fresh));
      expect(appEl.querySelector('h1')?.textContent).toBe('Updated');
      await act(async () => { await runtime.invalidateQueries({ queryKey: seriesQueryKeys.episodesAll(12) }); });
      expect(request.mock.calls.map(([url]) => url).filter((url) => url.includes('/episodes'))).toEqual([
        '/api/series/12/episodes?tvdb=900001', '/api/series/12/episodes?tvdb=900001&refresh=1',
        '/api/series/12/episodes?tvdb=900001',
      ]);
    }
  });
});

describe('Available Services', () => {
  it.each([false, true])('shows the ranked season sample and score (configured source: %s)', (configured) => {
    const cached: AvailabilityResponse = {
      winners: { 1: { service: 'BBBB' } },
      configured_winners: configured ? { 1: { service: 'AAAA' } } : {},
      services: [
        { service: 'AAAA', status: 'found', seasons: { 1: { quality: { video: '1080p HDR10', estimate: { score: 10 } } } } },
        { service: 'BBBB', status: 'found', seasons: { 1: { quality: { video: '1080p HDR10+', estimate: { score: 25 } } } } },
      ],
    };
    const listing = seriesAvailability(
      configured ? { service: 'AAAA', title: 'saved' } : {},
      [],
      configured ? { qualities: { 1: { service: 'AAAA', video: '1080p HDR10' } } } : null,
      cached,
    );
    mount(<SeasonPills season={listing.seasons.get(1)} />);
    const badge = appEl.querySelector('.season-quality');
    expect(badge?.getAttribute('aria-label')).toBe('Season sample from BBBB');
    expect(badge?.textContent).toContain('25 points');
    expect(badge?.textContent).toContain('HDR10+');
  });

  it('shows the best remaining season sample when the cached winner is missing', () => {
    const listing = seriesAvailability({}, [], null, {
      winners: { 1: { service: 'GONE' } },
      services: [
        { service: 'AAAA', status: 'found', seasons: { 1: { quality: { video: '720p' } } } },
        { service: 'BBBB', status: 'found', seasons: { 1: { quality: { video: '1080p' } } } },
      ],
    });
    mount(<SeasonPills season={listing.seasons.get(1)} />);
    const badge = appEl.querySelector('.season-quality');
    expect(badge?.getAttribute('aria-label')).toBe('Season sample from BBBB');
    expect(badge?.textContent).toBe('1080p');
  });

  function servicesView(config: SeriesConfigEntry, availability: AvailabilityResponse | null) {
    const state = makeState();
    const runtime = makeRuntime(state);
    const render = (focusServices: boolean) => (
      <AppRuntimeProvider runtime={runtime}>
        <AvailableServices
          state={state}
          series={SAMPLE_SERIES}
          config={config}
          tracker={{
            listing: seriesAvailability(config, [], null, availability),
            availability,
            refreshing: false,
            refresh: vi.fn(),
            availabilityError: null,
            probeError: null,
            error: '',
            checking: false,
            ready: true,
            unchecked: new Set(),
            incomplete: false,
            checked: false,
            check: vi.fn(),
            probe: null,
            onProbeChecked: vi.fn(),
            resetForSave: vi.fn(),
          }}
          focusServices={focusServices}
          onSaved={vi.fn()}
          onSavedForRecheck={vi.fn()}
        />
      </AppRuntimeProvider>
    );
    return { render, runtime };
  }

  it('groups both purchases under iTunes and keeps the legacy Apple link editable', async () => {
    const url = 'https://tv.apple.com/au/show/secret-city/umc.cmc.secret';
    const config = { service: 'ATVP', title: url };
    const purchase = {
      service: 'ATVP', url, catalog: 'itunes', saved_catalog: 'subscription', status: 'found', configured: true,
      seasons: { 1: { quality: { video: '1080p' }, access: { S01E01: 'eligible' } } },
    };
    const second = {
      service: 'ATVP', url: 'umc.cmc.eagle', catalog: 'itunes', status: 'found',
      title: 'Secret City: Under the Eagle', match: 'needs_confirmation',
      seasons: { 2: { quality: { video: '1080p' }, access: { S02E01: 'eligible' } } },
    };
    const { render } = servicesView(config, { services: [purchase, second] });
    await act(async () => {
      mount(render(false));
      await Promise.resolve();
    });
    expect([...appEl.querySelectorAll('.series-service h3')].map((h) => h.textContent)).toEqual(['iTunes']);
    expect(appEl.textContent).toContain('Edit match');
    expect(appEl.textContent).toContain('Secret City: Under the Eagle');
    expect(appEl.textContent).toContain('Season 2');
    expect(listingEdits(config, purchase, null, 'official').sources).toEqual([]);
    const eps = [{ id: 1, seasonNumber: 2, episodeNumber: 1 }];
    const listing = seriesAvailability(config, eps, null, { services: [purchase, second] });
    expect(listing.episodes.get(1)).toMatchObject({ services: [], blocked: 'needs_confirmation' });
    const mapped = seriesAvailability({ ...config, season_map: { 2: 1 } }, eps, null, { services: [purchase] });
    expect(mapped.episodes.get(1)?.services).toMatchObject([{ service: 'ITUNES' }]);
  });

  it('shows one editable Hayu listing for saved aliases and keeps missing saved listings', async () => {
    const show = 'https://www.hayu.com/show/100';
    const episode = 'https://www.hayu.com/show/episode/200';
    const missing = 'https://www.hayu.com/show/300';
    const config = { sources: [episode, show, missing].map((title) => ({ service: 'HAYU', title })) };
    const { render } = servicesView(config, {
      services: [
        {
          service: 'HAYU', status: 'found', url: episode, listing_id: 'episode', alias_of: 'show',
          seasons: { 1: { verified: { S01E02: '720p' } } },
        },
        {
          service: 'HAYU', status: 'found', url: show, listing_id: 'show',
          seasons: { 1: { verified: { S01E01: '1080p' } } },
        },
      ],
    });
    await act(async () => {
      mount(render(false));
      await Promise.resolve();
    });
    const listings = appEl.querySelectorAll('.series-listing');
    expect(listings).toHaveLength(2);
    expect(listings[0]?.textContent).toContain(show);
    expect(listings[0]?.textContent).toContain('Edit match');
    expect(listings[0]?.textContent).toContain('Mixed Quality');
    expect(listings[0]?.textContent).toContain('S01E01 · 1080p');
    expect(listings[0]?.textContent).toContain('S01E02 · 720p');
    expect(listings[1]?.textContent).toContain(missing);
    expect(appEl.textContent).not.toContain(episode);
  });

  it('keeps a Hayu alias check intact unless the primary has its own check for that episode', () => {
    const primary = {
      service: 'HAYU', status: 'found', listing_id: 'show',
      seasons: { 1: { verified: { S01E01: '1080p', S01E03: '1080p' }, verified_audio: { S01E03: 'AAC 2.0' } } },
    };
    const alias = {
      service: 'HAYU', status: 'found', listing_id: 'episode', alias_of: 'show',
      seasons: {
        1: {
          verified: { S01E01: '720p', S01E02: '1080p' },
          verified_audio: { S01E01: 'EC3 5.1 Atmos', S01E02: 'EC3 5.1' },
          verified_tracks: {
            S01E01: { audio_formats: [{ language: 'fr', format: 'EC3 5.1 Atmos' }] },
            S01E02: { audio_formats: [{ language: 'fr', format: 'EC3 5.1' }, { language: 'en', format: 'AAC 2.0' }] },
          },
        },
      },
    };
    expect(seasonLines(primary, [alias, primary])).toEqual([{
      seasons: [1], label: 'Mixed Quality',
      verified: {
        S01E01: '1080p',
        S01E02: '1080p · Dolby Digital+ 5.1: French · AAC 2.0: English',
        S01E03: '1080p · AAC 2.0',
      },
    }]);
    const access = { S01E01: 'eligible', S01E02: 'eligible' };
    for (const pair of [[primary, alias], [alias, primary]]) {
      const services = pair.map((item) => ({
        ...item, seasons: { 1: { ...item.seasons[1], access } },
      }));
      const { episodes } = seriesAvailability(
        {}, [1, 2].map(id => ({ id, seasonNumber: 1, episodeNumber: id })), null, { services },
      );
      expect(episodes.get(1)?.services).toMatchObject([{ resolution: '1080p', verifiedAudio: '', tracks: undefined }]);
      expect(episodes.get(2)?.services).toMatchObject([{
        resolution: '1080p', tracks: alias.seasons[1].verified_tracks.S01E02,
      }]);
    }
  });

  it('keeps confirmation on unresolved listings without flagging eligible services for unchecked episodes', async () => {
    const { render } = servicesView({}, {
      services: [
        {
          service: 'ATVP',
          status: 'found',
          eligibility: 'eligible',
          seasons: {
            1: {
              access: {
                S01E01: 'eligible',
                S01E02: 'needs_confirmation',
                S01E03: 'denied',
                S01E04: 'payment_required',
              },
            },
          },
        },
        { service: 'NF', status: 'found', eligibility: 'needs_confirmation' },
        {
          service: 'TV',
          status: 'found',
          eligibility: 'denied',
          seasons: { 1: { access: { S01E01: 'needs_confirmation', S01E02: 'denied' } } },
        },
      ],
    });
    await act(async () => {
      mount(render(false));
      await Promise.resolve();
    });
    const listings = appEl.querySelectorAll('.series-listing');
    expect(listings[0]?.textContent).not.toContain('Needs Confirmation');
    expect(listings[0]?.textContent).toContain('Access denied');
    expect(listings[0]?.textContent).toContain('Payment required');
    expect(listings[1]?.textContent).toContain('Needs Confirmation');
    expect(listings[2]?.textContent).toContain('Access denied');
    expect(listings[2]?.textContent).toContain('Needs Confirmation');
  });

  it('restores a sign-in draft once when setup opens on the mounted overview', async () => {
    const { render, runtime } = servicesView({ service: 'ATVP', title: 'saved' }, null);
    const navigate = async (focus: boolean) => {
      act(() => root?.render(render(focus)));
      await act(async () => {
        await new Promise(requestAnimationFrame);
      });
    };
    mount(render(false));
    const heading = appEl.querySelector('h2');
    if (heading) heading.scrollIntoView = vi.fn();
    runtime.drafts.setSetupDraft(900001, { service: 'ATVP', catalog: 'itunes', url: 'saved', saved_catalog: 'subscription', title: 'Draft URL' });
    await navigate(true);
    expect(appEl.querySelector<HTMLInputElement>('[aria-label="Listing URL or ID"]')?.value).toBe('Draft URL');
    expect(appEl.querySelector('dialog.match-panel')?.textContent).toContain('iTunes');
    expect(appEl.querySelector('dialog.match-panel')?.textContent).toContain('Forget match');
    expect(runtime.drafts.getSetupDraft(900001)).toBeNull();
    fillMap('2: 1');
    await navigate(false);
    await navigate(true);
    expect(appEl.querySelector<HTMLTextAreaElement>('[name="season_map"]')?.value).toBe('2: 1');
    act(() => appEl.querySelector<HTMLButtonElement>('[data-match-close]')?.click());
    act(() => appEl.querySelector<HTMLButtonElement>('[data-match-confirm-discard]')?.click());
    await navigate(false);
    await navigate(true);
    expect(appEl.querySelector('dialog.match-panel')).toBeNull();
  });

  it.each([
    [{ service: 'ATVP', listing_id: 'owned' }, 'owned'],
    [{ service: 'ATVP', listing_id: 'removed', display_service: 'ITUNES' }, null],
    [{ service: 'ATVP', decision: { listing_id: 'owned', comparison: { reason: 'HD', gain: 1 } } }, 'owned'],
    [{ service: 'ATVP', display_service: 'ITUNES' }, 'owned'],
    [{ service: 'ITUNES' }, 'owned'],
    [{ service: 'ATVP' }, 'included'],
    [{}, null],
  ] as const)('keeps an upgrade on its own Apple listing for %j', async (upgrade, target) => {
    const runtime = makeRuntime(makeState());
    const offer = { service: 'ATVP', code: 'S01E01', video: '2160p' };
    vi.spyOn(runtime.http, 'request').mockResolvedValue({
      episode: {
        state: 'Available',
        offers: [
          { ...offer, catalog: 'subscription', listing_id: 'included' },
          { ...offer, catalog: 'itunes', listing_id: 'owned' },
        ],
        failures: [],
      },
    });
    const choices: EpisodeChoice[] = [];
    mount(
      <AppRuntimeProvider runtime={runtime}>
        <EpisodeOffers
          tvdb={900001}
          episode={{ id: 1, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', hasFile: true, episodeFileId: 32, monitored: true }}
          upgrade={upgrade}
          variant="list"
          onSelect={(choice) => choices.push(choice)}
        />
      </AppRuntimeProvider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    const buttons = appEl.querySelectorAll<HTMLButtonElement>('[data-offer-action]');
    expect(buttons).toHaveLength(2);
    for (const button of buttons) button.click();
    expect(choices).toMatchObject(['included', 'owned'].map((listingId) => ({
      listingId,
      tag: 'ATVP',
      kind: listingId === target ? 'upgrade' : 'replace',
      upgrade: listingId === target ? upgrade : null,
    })));
  });

  it('splits estimates at a gap, unknown season or mixed verified quality', () => {
    const hd = { quality: { video: '1080p' } };
    const lines = seasonLines({
      service: 'STAN',
      status: 'found',
      seasons: {
        1: hd,
        2: hd,
        4: hd,
        5: {},
        6: hd,
        7: { ...hd, verified: { S07E01: '1080p', S07E02: '720p' } },
        8: { quality: { video: '720p' } },
        9: { quality: { video: '720p' } },
      },
    });
    expect(lines.map((l) => [l.seasons, l.label])).toEqual([
      [[1, 2], '1080p (estimate)'],
      [[4], '1080p (estimate)'],
      [[5], 'Quality unknown'],
      [[6], '1080p (estimate)'],
      [[7], 'Mixed Quality'],
      [[8, 9], '720p (estimate)'],
    ]);
    expect(lines[4]?.verified).toEqual({ S07E01: '1080p', S07E02: '720p' });
  });

  it('splits identical video estimates by audio and keeps episode checks separate', () => {
    const stereo = { quality: { video: '1080p', audio: 'AAC 2.0' } };
    const surround = { quality: { video: '1080p', audio: 'EC3 5.1 Atmos' } };
    const lines = seasonLines({
      service: 'STAN',
      status: 'found',
      seasons: {
        1: stereo,
        2: surround,
        3: { ...surround, verified: { S03E01: '720p' }, verified_audio: { S03E01: 'AC3 5.1' } },
        4: { quality: { video: '1080p' } },
        5: { ...stereo, quality_stale: true },
        6: { ...surround, quality_stale: true },
        7: {
          ...stereo,
          verified: { S07E01: '1080p', S07E02: '1080p' },
          verified_audio: { S07E01: 'AAC 2.0', S07E02: 'EC3 5.1' },
        },
        8: { quality: { video: '', audio: '', height: 2160 } },
      },
    });
    expect(lines.map((line) => [line.seasons, line.label])).toEqual([
      [[1], '1080p · AAC 2.0 (estimate)'],
      [[2, 3], '1080p · Dolby Digital+ 5.1 Atmos (estimate)'],
      [[4], '1080p (estimate)'],
      [[5], 'Check incomplete'],
      [[6], 'Check incomplete'],
      [[7], 'Mixed Quality'],
      [[8], 'Quality unknown'],
    ]);
    expect(lines[1]?.verified).toEqual({ S03E01: '720p · Dolby Digital 5.1' });
  });

  it('counts distinct audio formats when several languages share a mix', () => {
    const tracks = formatOfferTracks({
      audio_formats: [
        { language: 'en', format: 'AAC 2.0' },
        { language: 'fr', format: 'EC3 5.1 Atmos' },
        { language: 'de', format: 'AC3 5.1' },
        { language: 'es', format: 'AAC 2.0' },
      ],
    });
    expect(tracks.summary).toBe('3 audio formats');
  });

  it('keeps saved mixes on their own listing and qualifies multilingual episode summaries', () => {
    const stereo = { language: 'en', format: 'AAC 2.0' };
    const surround = { language: 'fr', format: 'EC3 5.1 Atmos' };
    const rows = [[stereo, surround], [stereo]].map((audio_formats, i) => ({
      service: 'STAN',
      status: 'found',
      listing_id: String(i),
      seasons: {
        1: {
          access: { S01E01: 'eligible' },
          verified: { S01E01: '1080p' },
          verified_audio: { S01E01: i ? stereo.format : surround.format },
          verified_tracks: { S01E01: { audio_formats } },
        },
      },
    }));
    const result = seriesAvailability(
      {}, [{ id: 1, seasonNumber: 1, episodeNumber: 1 }], null, { services: rows },
    );
    expect(result.episodes.get(1)?.services).toHaveLength(2);
    expect(rows.map(row => seasonLines(row)[0]?.verified)).toEqual([
      { S01E01: '1080p · AAC 2.0: English · Dolby Digital+ 5.1 Atmos: French' },
      { S01E01: '1080p · AAC 2.0' },
    ]);
  });

  it('keeps legacy episode matches for included services when another is excluded', () => {
    const result = seriesAvailability(
      { service: 'STAN' },
      [{ id: 1, seasonNumber: 1, episodeNumber: 1 }, { id: 2, seasonNumber: 1, episodeNumber: 2 }],
      { available: { 1: { source: 'STAN' }, 2: { source: 'NF' } } },
      { services: [{ service: 'NF', status: 'found', excluded: true }] },
    );
    expect(result.episodes.get(1)?.services.map(s => s.service)).toEqual(['STAN']);
    expect(result.episodes.get(2)?.services).toEqual([]);
  });

  it('keeps an older single-source upgrade on its configured service when only another service is cached', () => {
    const result = seriesAvailability(
      { service: 'STAN' },
      [{ id: 1, seasonNumber: 1, episodeNumber: 1, hasFile: true }],
      null,
      { services: [{ service: 'NF', status: 'found' }] },
      [{ episodeId: 1, better: '2160p' }],
    );
    expect(result.episodes.get(1)?.services.map((offer) => offer.service)).toEqual(['STAN']);
  });

  it.each([true, false])('keeps a cached iTunes upgrade on its listing with episode access %s', (checked) => {
    const result = seriesAvailability(
      { service: 'ATVP' },
      [{ id: 1, seasonNumber: 1, episodeNumber: 1, hasFile: true }],
      null,
      {
        services: [
          {
            service: 'ATVP',
            status: 'found',
            catalog: 'subscription',
            listing_id: 'included',
            seasons: { 1: checked ? { access: { S01E01: 'denied' } } : {} },
          },
          {
            service: 'ATVP',
            status: 'found',
            catalog: 'itunes',
            display_service: 'ITUNES',
            listing_id: 'owned',
            seasons: { 1: checked ? { access: { S01E01: 'eligible' } } : {} },
          },
        ],
      },
      [{ episodeId: 1, service: 'ATVP', listing_id: 'owned', better: '2160p' }],
    );
    expect(result.episodes.get(1)?.services).toEqual([
      expect.objectContaining({ service: 'ITUNES', change: 'Upgrade to 2160p' }),
    ]);
  });

  it('uses exact catalog numbering, never a sibling sample or title for a missing episode', () => {
    const result = seriesAvailability(
      {
        sources: [
          {
            service: 'ATVP',
            title: '911',
            service_options: { '--catalog': 'itunes' },
            season_map: { 10: 9 },
          },
        ],
      },
      [
        { id: 1, seasonNumber: 10, episodeNumber: 1, title: 'Premiere' },
        { id: 2, seasonNumber: 10, episodeNumber: 2, title: 'Second' },
      ],
      null,
      {
        services: [
          {
            service: 'ATVP',
            status: 'found',
            catalog: 'subscription',
            url: '911',
            seasons: {
              10: {
                episode_titles: ['Premiere', 'Second'],
                access: { S10E02: 'payment_required' },
              },
            },
          },
          {
            service: 'ATVP',
            display_service: 'ITUNES',
            catalog: 'itunes',
            status: 'found',
            url: '911',
            seasons: { 9: { quality: { video: '2160p' }, access: { S09E01: 'eligible' } } },
          },
        ],
      },
    );
    expect(result.episodes.get(1)?.services).toEqual([
      expect.objectContaining({ service: 'ITUNES', resolution: '' }),
    ]);
    expect(result.episodes.get(2)?.services).toEqual([]);
  });
});

describe('SeriesDetailScreen save preservation', () => {
  const flush = async () => {
    await flushQuery();
    await flushQuery();
  };

  it('keeps a season picked during a held Start Managing save and refreshes services and qualities', async () => {
    const unmanagedState = makeState({
      config: { versions: {}, settings: {}, series: {} },
    });
    const runtime = makeRuntime(unmanagedState);
    const episodes: SeriesEpisode[] = [
      { id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', airDateUtc: '2022-02-18T00:00:00Z', hasFile: false, monitored: true },
      { id: 201, seasonNumber: 2, episodeNumber: 1, title: 'Return', airDateUtc: '2025-01-17T00:00:00Z', hasFile: false, monitored: true },
    ];
    let saved = false;
    const requestedUrls: string[] = [];
    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      requestedUrls.push(url);
      if (url === '/api/state') return Promise.resolve(runtime.queryClient.getQueryData(queryKeys.state));
      if (url.includes('/episodes')) return Promise.resolve(episodes);
      if (url.includes('/availability')) {
        return Promise.resolve({
          checked: '2026-12-20T00:00:00Z',
          cached: false,
          priority: ['ATVP'],
          services: [
            {
              service: 'ATVP',
              status: 'found',
              eligibility: 'eligible',
              seasons: {
                '1': { quality: { video: saved ? '2160p DV' : '1080p' } },
                '2': { quality: { video: '1080p' } },
              },
            },
          ],
          winners: { '1': { service: 'ATVP', quality: saved ? '2160p DV' : '1080p', sample: true } },
          configured_winners: {},
        });
      }
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });

    let finishSave!: () => void;
    vi.spyOn(runtime, 'saveConfig').mockImplementation(
      () =>
        new Promise((resolve) => {
          finishSave = () => {
            saved = true;
            const nextConfig = {
              ...unmanagedState.config,
              series: { '900001': { managed: true } },
            };
            runtime.queryClient.setQueryData(queryKeys.state, {
              ...unmanagedState,
              config: nextConfig,
            });
            resolve(nextConfig);
          };
        }),
    );

    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flush();

    expect(appEl.querySelector('[data-season-tab="2"]')?.getAttribute('aria-pressed')).toBe('true');

    const startBtn = [...appEl.querySelectorAll<HTMLButtonElement>('button')].find(
      (b) => b.textContent === 'Start Managing',
    );
    expect(startBtn).toBeDefined();
    await act(async () => {
      startBtn?.click();
      await Promise.resolve();
    });

    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-season-tab="1"]')?.click();
    });
    expect(appEl.querySelector('[data-season-tab="1"]')?.getAttribute('aria-pressed')).toBe('true');

    requestedUrls.length = 0;
    finishSave();
    await flush();

    expect(appEl.querySelector('[data-season-tab="1"]')?.getAttribute('aria-pressed')).toBe('true');
    expect(requestedUrls.filter((u) => u.includes('/availability'))).toEqual([
      '/api/series/900001/availability',
    ]);
    expect(requestedUrls.filter((u) => u.includes('/api/probe/'))).toEqual(['/api/probe/900001']);
    expect(requestedUrls).toContain('/api/upgrades?tvdb=900001');
    expect(appEl.querySelector('[data-sq="1"]')?.textContent).toContain('2160p');
  });

  it('keeps ticked episodes that still exist and refreshes settings-dependent data across saves', async () => {
    const state = makeState();
    const runtime = makeRuntime(state);
    let saveCount = 0;
    const requestedUrls: string[] = [];
    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      requestedUrls.push(url);
      if (url === '/api/state') return Promise.resolve(runtime.queryClient.getQueryData(queryKeys.state));
      if (url.includes('/episodes')) {
        const eps: SeriesEpisode[] = [
          { id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', airDateUtc: '2022-02-18T00:00:00Z', hasFile: true, monitored: true, file: { height: 1080 } },
          ...(saveCount !== 1
            ? [{ id: 102, seasonNumber: 1, episodeNumber: 2, title: 'Half Loop', airDateUtc: '2022-02-25T00:00:00Z', hasFile: false, monitored: true }]
            : []),
          { id: 201, seasonNumber: 2, episodeNumber: 1, title: 'Return', airDateUtc: '2025-01-17T00:00:00Z', hasFile: false, monitored: true },
        ];
        return Promise.resolve(eps);
      }
      if (url.includes('/availability')) {
        return Promise.resolve({
          checked: '2026-12-20T00:00:00Z',
          cached: saveCount === 0,
          priority: ['ATVP'],
          services: [
            {
              service: 'ATVP',
              status: 'found',
              eligibility: 'eligible',
              seasons: {
                '1': { quality: { video: saveCount >= 1 ? '2160p DV' : '1080p' } },
                '2': { quality: { video: '1080p' } },
              },
            },
          ],
          winners: { '1': { service: 'ATVP', quality: saveCount >= 1 ? '2160p DV' : '1080p', sample: true } },
          configured_winners: {},
        });
      }
      if (url.includes('/upgrades?tvdb=')) {
        return Promise.resolve({
          items: saveCount === 1 ? [{ episodeId: 101, service: 'ATVP', better: '2160p DV' }] : [],
          scanned: true,
        });
      }
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });

    vi.spyOn(runtime, 'saveConfig').mockImplementation((_cfg, _unit, edits) => {
      saveCount += 1;
      const cur = runtime.queryClient.getQueryData<AppStateData>(queryKeys.state) ?? state;
      const patch = (edits ?? {}) as Record<string, unknown>;
      const nextSeries = { ...(cur.config.series?.['900001'] ?? {}), ...patch };
      const nextConfig = { ...cur.config, series: { ...cur.config.series, '900001': nextSeries } };
      runtime.queryClient.setQueryData(queryKeys.state, { ...cur, config: nextConfig });
      return Promise.resolve(nextConfig);
    });

    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flush();

    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-season-tab="1"]')?.click();
    });
    const cb101 = () => appEl.querySelector<HTMLInputElement>('[data-episode-row="101"] input[type="checkbox"]');
    const cb102 = () => appEl.querySelector<HTMLInputElement>('[data-episode-row="102"] input[type="checkbox"]');
    act(() => {
      cb101()?.click();
      cb102()?.click();
    });
    expect(appEl.querySelector('[data-batch-review]')?.textContent).toBe('Review (2)');

    requestedUrls.length = 0;
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-match-banner] button')?.click();
    });
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[role="alertdialog"] button[value="yes"]')?.click();
    });
    await flush();

    expect(appEl.querySelector('[data-season-tab="1"]')?.getAttribute('aria-pressed')).toBe('true');
    expect(cb101()?.checked).toBe(true);
    expect(cb102()).toBeNull();
    expect(appEl.querySelector('[data-batch-review]')?.textContent).toBe('Review (1)');
    expect(requestedUrls).toContain('/api/series/900001/availability');
    expect(appEl.querySelector('[data-sq="1"]')?.textContent).toContain('2160p');
    expect(appEl.querySelector('[data-episode-row="101"]')?.textContent).toContain('Upgrade');

    requestedUrls.length = 0;
    const actionsDialog = appEl.querySelector<HTMLDialogElement>('dialog.series-actions');
    if (actionsDialog && typeof actionsDialog.close !== 'function') {
      actionsDialog.close = vi.fn();
    }
    const stopBtn = [...appEl.querySelectorAll<HTMLButtonElement>('button')].find(
      (b) => b.textContent === 'Stop Managing',
    );
    act(() => {
      stopBtn?.click();
    });
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[role="alertdialog"] button[value="yes"]')?.click();
    });
    await flush();

    expect(appEl.querySelector('[data-season-tab="1"]')?.getAttribute('aria-pressed')).toBe('true');
    expect(requestedUrls).toContain('/api/series/900001/availability');
    expect(appEl.querySelector('[data-episode-row="101"]')?.textContent).not.toContain('Upgrade');

    requestedUrls.length = 0;
    const startBtn = [...appEl.querySelectorAll<HTMLButtonElement>('button')].find(
      (b) => b.textContent === 'Start Managing',
    );
    await act(async () => {
      startBtn?.click();
      await Promise.resolve();
    });
    await flush();

    expect(appEl.querySelector('[data-season-tab="1"]')?.getAttribute('aria-pressed')).toBe('true');
    expect(cb101()?.checked).toBe(true);
    expect(cb102()?.checked).toBe(false);
    expect(appEl.querySelector('[data-batch-review]')?.textContent).toBe('Review (1)');
  });

  it('starts fresh when opening another series after saving', async () => {
    const secondSeries: SeriesItem = {
      id: 22,
      tvdbId: 900002,
      title: 'The Long Field',
      year: 2023,
      seasonCount: 2,
    };
    const state = makeState({
      series: [SAMPLE_SERIES, secondSeries],
      config: {
        versions: {},
        settings: {},
        series: {
          '900001': SAMPLE_CONFIG,
          '900002': { managed: true },
        },
      },
    });
    const runtime = makeRuntime(state);
    const requestedUrls: string[] = [];
    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      requestedUrls.push(url);
      if (url === '/api/state') return Promise.resolve(runtime.queryClient.getQueryData(queryKeys.state));
      if (url.includes('/series/12/episodes')) {
        return Promise.resolve([
          { id: 101, seasonNumber: 1, episodeNumber: 1, title: 'S1', airDateUtc: '2022-02-18T00:00:00Z', hasFile: false, monitored: true },
          { id: 201, seasonNumber: 2, episodeNumber: 1, title: 'S2', airDateUtc: '2025-01-17T00:00:00Z', hasFile: false, monitored: true },
        ]);
      }
      if (url.includes('/series/22/episodes')) {
        return Promise.resolve([
          { id: 301, seasonNumber: 1, episodeNumber: 1, title: 'Other S1', airDateUtc: '2022-02-18T00:00:00Z', hasFile: false, monitored: true },
          { id: 401, seasonNumber: 2, episodeNumber: 1, title: 'Other S2', airDateUtc: '2025-01-17T00:00:00Z', hasFile: false, monitored: true },
        ]);
      }
      if (url.includes('/availability')) return Promise.resolve({ services: [], cached: true });
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });
    vi.spyOn(runtime, 'saveConfig').mockImplementation((_cfg, _unit, edits) => {
      const cur = runtime.queryClient.getQueryData<AppStateData>(queryKeys.state) ?? state;
      const nextSeries = { ...(cur.config.series?.['900001'] ?? {}), ...((edits ?? {}) as Record<string, unknown>) };
      const nextConfig = { ...cur.config, series: { ...cur.config.series, '900001': nextSeries } };
      runtime.queryClient.setQueryData(queryKeys.state, { ...cur, config: nextConfig });
      return Promise.resolve(nextConfig);
    });

    let setTvdb!: (id: string) => void;
    function Switcher() {
      const [tvdb, update] = useState('900001');
      useEffect(() => {
        setTvdb = update;
      }, []);
      return <SeriesDetailScreen tvdb={tvdb} />;
    }

    await mountInRouter(runtime, '/series/900001', () => <Switcher />);
    await flush();

    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-season-tab="1"]')?.click();
    });
    act(() => {
      appEl.querySelector<HTMLInputElement>('[data-episode-row="101"] input[type="checkbox"]')?.click();
    });
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-match-banner] button')?.click();
    });
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[role="alertdialog"] button[value="yes"]')?.click();
    });
    await flush();

    requestedUrls.length = 0;
    act(() => {
      setTvdb('900002');
    });
    await flush();

    expect(appEl.querySelector('[data-season-tab="2"]')?.getAttribute('aria-pressed')).toBe('true');
    expect(appEl.querySelector('[data-batch-review]')?.textContent).toBe('Review (0)');
    expect(requestedUrls).toContain('/api/series/900002/availability?cached=1');
    expect(requestedUrls).not.toContain('/api/series/900002/availability');
  });

  it('refetches availability with the new query mode when managed flips externally without a local save', async () => {
    const state = makeState();
    const runtime = makeRuntime(state);
    const requestedUrls: string[] = [];
    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      requestedUrls.push(url);
      if (url === '/api/state') return Promise.resolve(runtime.queryClient.getQueryData(queryKeys.state));
      if (url.includes('/episodes')) {
        return Promise.resolve([
          { id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', airDateUtc: '2022-02-18T00:00:00Z', hasFile: false, monitored: true },
        ]);
      }
      if (url.includes('/availability')) return Promise.resolve({ services: [], cached: url.includes('cached=1') });
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });

    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flush();
    expect(requestedUrls).toContain('/api/series/900001/availability?cached=1');

    requestedUrls.length = 0;
    act(() => {
      runtime.queryClient.setQueryData(queryKeys.state, {
        ...state,
        config: { ...state.config, series: { '900001': { managed: false } } },
      });
    });
    await flush();
    expect(requestedUrls.filter((u) => u.includes('/availability'))).toEqual([
      '/api/series/900001/availability',
    ]);

    requestedUrls.length = 0;
    act(() => {
      runtime.queryClient.setQueryData(queryKeys.state, {
        ...state,
        config: { ...state.config, series: { '900001': { managed: true } } },
      });
    });
    await flush();
    expect(requestedUrls.filter((u) => u.includes('/availability'))).toEqual([
      '/api/series/900001/availability?cached=1',
    ]);
    expect(requestedUrls.filter((u) => u.includes('/api/probe/'))).toEqual(['/api/probe/900001']);
  });

  it('triggers POST /api/probe on match save while keeping the picked season and ticked episodes', async () => {
    const state = makeState();
    const runtime = makeRuntime(state);
    const probePosts: Array<{ url: string; method?: string }> = [];
    vi.spyOn(runtime.http, 'request').mockImplementation((url, options) => {
      if (url === '/api/probe' && options?.method === 'POST') {
        probePosts.push({ url, method: options.method });
        return Promise.resolve({ titles: [{ key: 'S01E01' }], available: {} });
      }
      if (url === '/api/probe/qualities') {
        return Promise.resolve({ qualities: {} });
      }
      if (url === '/api/state') return Promise.resolve(runtime.queryClient.getQueryData(queryKeys.state));
      if (url.includes('/episodes')) {
        return Promise.resolve([
          { id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', airDateUtc: '2022-02-18T00:00:00Z', hasFile: false, monitored: true },
          { id: 201, seasonNumber: 2, episodeNumber: 1, title: 'Return', airDateUtc: '2025-01-17T00:00:00Z', hasFile: false, monitored: true },
        ]);
      }
      if (url.includes('/availability')) {
        return Promise.resolve({
          checked: '2026-12-20T00:00:00Z',
          cached: false,
          priority: ['ATVP'],
          services: [{ service: 'ATVP', status: 'found', url: 'Severance', eligibility: 'eligible' }],
          winners: {},
          configured_winners: {},
        });
      }
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });
    vi.spyOn(runtime, 'saveConfig').mockImplementation((_cfg, _unit, edits) => {
      const cur = runtime.queryClient.getQueryData<AppStateData>(queryKeys.state) ?? state;
      const nextSeries = { ...(cur.config.series?.['900001'] ?? {}), ...((edits ?? {}) as Record<string, unknown>) };
      const nextConfig = { ...cur.config, series: { ...cur.config.series, '900001': nextSeries } };
      runtime.queryClient.setQueryData(queryKeys.state, { ...cur, config: nextConfig });
      return Promise.resolve(nextConfig);
    });

    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flush();

    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-season-tab="1"]')?.click();
    });
    const cb101 = () => appEl.querySelector<HTMLInputElement>('[data-episode-row="101"] input[type="checkbox"]');
    act(() => {
      cb101()?.click();
    });
    expect(appEl.querySelector('[data-batch-review]')?.textContent).toBe('Review (1)');

    const editBtn = [...appEl.querySelectorAll<HTMLButtonElement>('button')].find(
      (b) => b.textContent === 'Edit match and numbering',
    );
    expect(editBtn).toBeDefined();
    act(() => {
      editBtn?.click();
    });
    fillMap('1: 3');
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-match-review]')?.click();
    });
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-match-confirm-save]')?.click();
    });
    await flush();

    expect(probePosts).toEqual([{ url: '/api/probe', method: 'POST' }]);
    expect(appEl.querySelector('[data-season-tab="1"]')?.getAttribute('aria-pressed')).toBe('true');
    expect(cb101()?.checked).toBe(true);
    expect(appEl.querySelector('[data-batch-review]')?.textContent).toBe('Review (1)');
  });

  it('defers availability and probe listing refresh until the saved state.config arrives', async () => {
    const initialState = makeState();
    const savedConfig = {
      ...initialState.config,
      series: { '900001': { ...SAMPLE_CONFIG, numbering_confirmed: true } },
    };
    const savedState: AppStateData = { ...initialState, config: savedConfig };
    const runtime = makeRuntime(initialState);
    const requestedUrls: string[] = [];
    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      requestedUrls.push(url);
      if (url === '/api/state') return Promise.resolve(runtime.queryClient.getQueryData(queryKeys.state));
      if (url.includes('/episodes')) {
        return Promise.resolve([
          { id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', airDateUtc: '2022-02-18T00:00:00Z', hasFile: false, monitored: true },
        ]);
      }
      if (url.includes('/availability')) return Promise.resolve({ services: [], cached: url.includes('cached=1') });
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });
    vi.spyOn(runtime, 'saveConfig').mockImplementation(() => {
      runtime.queryClient.setQueryData(queryKeys.state, savedState);
      return Promise.resolve(savedConfig);
    });

    let setViewState!: (next: AppStateData) => void;
    function Harness() {
      const [viewState, update] = useState<AppStateData>(initialState);
      useEffect(() => {
        setViewState = update;
      }, []);
      return (
        <SeriesOverviewView
          state={viewState}
          series={SAMPLE_SERIES}
          config={viewState.config.series?.['900001']}
        />
      );
    }

    await mountInRouter(runtime, '/series/900001', () => <Harness />);
    await flush();

    requestedUrls.length = 0;
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-match-banner] button')?.click();
    });
    act(() => {
      appEl.querySelector<HTMLButtonElement>('[role="alertdialog"] button[value="yes"]')?.click();
    });
    await flush();

    expect(requestedUrls.filter((u) => u.includes('/availability'))).toEqual([]);
    expect(requestedUrls.filter((u) => u.includes('/api/probe/'))).toEqual([]);

    act(() => {
      setViewState(savedState);
    });
    await flush();

    expect(requestedUrls.filter((u) => u.includes('/availability'))).toEqual([
      '/api/series/900001/availability',
    ]);
    expect(requestedUrls.filter((u) => u.includes('/api/probe/'))).toEqual(['/api/probe/900001']);
  });

  it('toggles DownStream auto-downloads from the TV show eye button without changing Sonarr monitoring', async () => {
    const initialSeries: SeriesItem = { ...SAMPLE_SERIES, monitored: true };
    let currentState = makeState({ series: [initialSeries] });
    const runtime = makeRuntime(currentState);
    const requestedUrls: string[] = [];
    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      requestedUrls.push(url);
      if (url === '/api/state') return Promise.resolve(runtime.queryClient.getQueryData(queryKeys.state));
      if (url.includes('/episodes')) {
        return Promise.resolve([
          {
            id: 101,
            seasonNumber: 1,
            episodeNumber: 1,
            title: 'Pilot',
            airDateUtc: '2022-02-18T00:00:00Z',
            hasFile: false,
            monitored: true,
          },
        ]);
      }
      if (url.includes('/availability')) return Promise.resolve({ services: [], cached: true });
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });

    const savedEdits: Array<{ scope: string | Record<string, unknown>; edits: Record<string, unknown> }> = [];
    let failNextSave = false;
    let setViewState!: (next: AppStateData) => void;
    vi.spyOn(runtime, 'saveConfig').mockImplementation((_cfg, scope, edits) => {
      if (failNextSave) {
        failNextSave = false;
        return Promise.reject(new Error('DownStream could not save config.'));
      }
      const patch = edits ?? {};
      savedEdits.push({ scope, edits: { ...patch } });
      const existing = currentState.config.series?.['900001'] ?? {};
      const nextSeriesConfig = { ...existing, ...patch } as SeriesConfigEntry;
      const nextConfig = {
        ...currentState.config,
        series: { ...currentState.config.series, '900001': nextSeriesConfig },
      };
      currentState = { ...currentState, config: nextConfig };
      runtime.queryClient.setQueryData(queryKeys.state, currentState);
      setViewState(currentState);
      return Promise.resolve(nextConfig);
    });

    function Harness() {
      const [viewState, update] = useState<AppStateData>(currentState);
      useEffect(() => {
        setViewState = update;
      }, []);
      return (
        <SeriesOverviewView
          state={viewState}
          series={initialSeries}
          config={viewState.config.series?.['900001']}
        />
      );
    }

    await mountInRouter(runtime, '/series/900001', () => <Harness />);
    await flush();

    const eyeOn = appEl.querySelector<HTMLButtonElement>('button[aria-label="Auto-downloads on"]');
    expect(eyeOn).not.toBeNull();
    expect(eyeOn?.getAttribute('aria-pressed')).toBe('true');

    const episodeRequestsBeforeToggle = requestedUrls.filter((u) => u.includes('/episodes')).length;
    act(() => {
      eyeOn?.click();
    });
    await flush();

    expect(savedEdits).toEqual([{ scope: 'series:900001', edits: { managed: false } }]);
    expect(requestedUrls.filter((u) => u.includes('/episodes')).length).toBeGreaterThan(
      episodeRequestsBeforeToggle,
    );
    expect(requestedUrls.filter((u) => u.includes('/monitored'))).toEqual([]);
    expect(appEl.textContent).not.toContain('Not Monitored in Sonarr');
    const eyeOff = appEl.querySelector<HTMLButtonElement>('button[aria-label="Auto-downloads off"]');
    expect(eyeOff).not.toBeNull();
    expect(eyeOff?.getAttribute('aria-pressed')).toBe('false');
    expect(
      [...appEl.querySelectorAll<HTMLButtonElement>('button')].some((b) => b.textContent === 'Start Managing'),
    ).toBe(true);

    failNextSave = true;
    act(() => {
      eyeOff?.click();
    });
    await flush();

    expect(appEl.querySelector('.board-eye [role="alert"]')?.textContent).toBe(
      'DownStream could not save config.',
    );
    expect(
      appEl.querySelector<HTMLButtonElement>('button[aria-label="Auto-downloads off"]')?.getAttribute('aria-pressed'),
    ).toBe('false');

    requestedUrls.length = 0;
    act(() => {
      appEl.querySelector<HTMLButtonElement>('button[aria-label="Auto-downloads off"]')?.click();
    });
    await flush();

    expect(requestedUrls.filter((url) => url.startsWith('/api/probe/'))).toEqual(['/api/probe/900001']);
    expect(savedEdits).toEqual([
      { scope: 'series:900001', edits: { managed: false } },
      { scope: 'series:900001', edits: { managed: true } },
    ]);
    expect(appEl.querySelector('.board-eye [role="alert"]')).toBeNull();
    expect(
      appEl.querySelector<HTMLButtonElement>('button[aria-label="Auto-downloads on"]')?.getAttribute('aria-pressed'),
    ).toBe('true');
  });
});

describe('Apple TV+ vs iTunes TV display-service separation', () => {
  it('renders separate Apple TV+ and iTunes sections in deterministic order while refreshing and authenticating on ATVP', () => {
    const state = makeState({
      service_names: { ATVP: 'Apple TV+', ITUNES: 'iTunes', STAN: 'Stan' },
    });
    const runtime = makeRuntime(state);
    const refresh = vi.fn();
    const availability: AvailabilityResponse = {
      priority: ['ATVP'],
      services: [
        {
          service: 'ATVP',
          display_service: 'ITUNES',
          catalog: 'itunes',
          status: 'needs_auth',
          url: 'https://tv.apple.com/show/severance',
        },
        {
          service: 'ATVP',
          catalog: 'subscription',
          status: 'found',
          url: 'https://tv.apple.com/show/severance',
          seasons: { 1: { quality: { video: '2160p DV' } } },
        },
      ],
    };

    mount(
      <AppRuntimeProvider runtime={runtime}>
        <AvailableServices
          state={state}
          series={SAMPLE_SERIES}
          config={{ managed: true }}
          tracker={{
            listing: seriesAvailability({}, [], null, availability),
            availability,
            refreshing: false,
            refresh,
            availabilityError: null,
            probeError: null,
            error: '',
            checking: false,
            ready: true,
            unchecked: new Set(),
            incomplete: false,
            checked: true,
            check: vi.fn(),
            probe: null,
            onProbeChecked: vi.fn(),
            resetForSave: vi.fn(),
          }}
          focusServices={false}
          onSaved={vi.fn()}
          onSavedForRecheck={vi.fn()}
        />
      </AppRuntimeProvider>,
    );

    const sections = [...appEl.querySelectorAll<HTMLElement>('section.series-service')];
    expect(sections.map((section) => section.getAttribute('aria-label'))).toEqual(['Apple TV+', 'iTunes']);
    expect(sections.map((section) => section.querySelector('h3')?.textContent)).toEqual(['Apple TV+', 'iTunes']);

    // Single found listing per display section hides URL subtext
    expect(sections[0]?.textContent).not.toContain('https://tv.apple.com/show/severance');

    // Separate logos per display service
    const logos = sections.map((section) => section.querySelector<HTMLImageElement>('img')?.getAttribute('src'));
    expect(logos).toEqual(['/services/ATVP.png', '/services/ITUNES.png']);

    // Both refresh buttons call adapter ATVP
    const refreshApple = sections[0]?.querySelector<HTMLButtonElement>('button[aria-label="Refresh Apple TV+"]');
    const refreshItunes = sections[1]?.querySelector<HTMLButtonElement>('button[aria-label="Refresh iTunes"]');
    act(() => {
      refreshApple?.click();
      refreshItunes?.click();
    });
    expect(refresh).toHaveBeenNthCalledWith(1, '?refresh=1&service=ATVP');
    expect(refresh).toHaveBeenNthCalledWith(2, '?refresh=1&service=ATVP');

    // Sign-in link inside iTunes section targets ATVP
    const signIn = sections[1]?.querySelector<HTMLAnchorElement>('a');
    expect(signIn?.getAttribute('href')).toBe('#/services?signin=ATVP&return=%23%2Fseries%2F900001');
  });

  it('shows URL subtext when two found listings share the same display section', () => {
    const state = makeState({
      service_names: { ATVP: 'Apple TV+', ITUNES: 'iTunes' },
    });
    const runtime = makeRuntime(state);
    const availability: AvailabilityResponse = {
      services: [
        { service: 'ATVP', catalog: 'subscription', status: 'found', url: 'https://tv.apple.com/show/one' },
        { service: 'ATVP', catalog: 'subscription', status: 'found', url: 'https://tv.apple.com/show/two' },
      ],
    };

    mount(
      <AppRuntimeProvider runtime={runtime}>
        <AvailableServices
          state={state}
          series={SAMPLE_SERIES}
          config={{ managed: true }}
          tracker={{
            listing: seriesAvailability({}, [], null, availability),
            availability,
            refreshing: false,
            refresh: vi.fn(),
            availabilityError: null,
            probeError: null,
            error: '',
            checking: false,
            ready: true,
            unchecked: new Set(),
            incomplete: false,
            checked: true,
            check: vi.fn(),
            probe: null,
            onProbeChecked: vi.fn(),
            resetForSave: vi.fn(),
          }}
          focusServices={false}
          onSaved={vi.fn()}
          onSavedForRecheck={vi.fn()}
        />
      </AppRuntimeProvider>,
    );

    const section = appEl.querySelector<HTMLElement>('section.series-service[aria-label="Apple TV+"]');
    expect(section?.textContent).toContain('https://tv.apple.com/show/one');
    expect(section?.textContent).toContain('https://tv.apple.com/show/two');
  });

  it('uses iTunes title/logo in SeriesMatchPanel and filters search results to iTunes while keeping adapter ATVP', async () => {
    const state = makeState({
      service_names: { ATVP: 'Apple TV+', ITUNES: 'iTunes' },
      authentication: { ATVP: { needs_user_action: false } },
    });
    const runtime = makeRuntime(state);
    const searchSpy = vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      if (url === '/api/series/search') {
        return Promise.resolve({
          results: [
            { title: 'Severance', url: 'apple-sub', label: 'Included', catalog: 'subscription' },
            { title: 'Severance', url: 'apple-buy', label: 'Purchase', catalog: 'itunes', display_service: 'ITUNES' },
          ],
        });
      }
      return Promise.resolve({});
    });

    mount(
      <AppRuntimeProvider runtime={runtime}>
        <SeriesMatchPanel
          row={{ service: 'ATVP', display_service: 'ITUNES', catalog: 'itunes', status: 'found', url: 'apple-buy' }}
          state={state}
          series={SAMPLE_SERIES}
          config={{ managed: true }}
          onClose={vi.fn()}
          onSavedForRecheck={vi.fn()}
          onConfigUpdated={vi.fn()}
        />
      </AppRuntimeProvider>,
    );

    const dialog = appEl.querySelector<HTMLDialogElement>('dialog.match-panel');
    expect(dialog?.querySelector('h2')?.textContent).toBe('iTunes');
    expect(dialog?.querySelector<HTMLImageElement>('img')?.getAttribute('src')).toBe('/services/ITUNES.png');

    await act(async () => {
      dialog?.querySelector<HTMLButtonElement>('[data-match-search]')?.click();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(searchSpy).toHaveBeenCalledWith(
      '/api/series/search',
      expect.objectContaining({
        method: 'POST',
        body: {
          show: { service: 'ATVP', service_options: { '--catalog': 'itunes' } },
          query: 'apple-buy',
        },
      }),
    );
    const resultBtns = [...(dialog?.querySelectorAll<HTMLButtonElement>('.m31-result-btn') ?? [])];
    expect(resultBtns).toHaveLength(1);
    expect(resultBtns[0]?.textContent).toContain('Purchase');
    expect(resultBtns[0]?.textContent).not.toContain('Included');
  });

  it('keeps EpisodeOffers busy state independent per listing and formats iTunes failures', async () => {
    const state = makeState({
      service_names: { ATVP: 'Apple TV+', ITUNES: 'iTunes' },
    });
    const runtime = makeRuntime(state);
    vi.spyOn(runtime.http, 'request').mockResolvedValue({
      episode: {
        state: 'Available',
        offers: [
          { service: 'ATVP', catalog: 'subscription', listing_id: 'included', code: 'S01E01', video: '2160p' },
          { service: 'ATVP', display_service: 'ITUNES', catalog: 'itunes', listing_id: 'owned', code: 'S01E01', video: '2160p' },
        ],
        failures: [
          { service: 'ATVP', display_service: 'ITUNES', reason: 'Payment required' },
        ],
      },
    });

    mount(
      <AppRuntimeProvider runtime={runtime}>
        <EpisodeOffers
          tvdb={900001}
          episode={{ id: 1, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', hasFile: false, monitored: true }}
          upgrade={null}
          variant="list"
          busyTag="included"
          onSelect={vi.fn()}
        />
      </AppRuntimeProvider>,
    );

    await flushQuery();

    const rows = [...appEl.querySelectorAll<HTMLElement>('.opt24')];
    expect(rows.map((row) => row.querySelector('.opt24-name')?.textContent)).toEqual(['Apple TV+', 'iTunes']);
    expect(rows.map((row) => row.querySelector<HTMLImageElement>('img')?.getAttribute('src'))).toEqual([
      '/services/ATVP.png',
      '/services/ITUNES.png',
    ]);
    const appleBtn = rows[0]?.querySelector<HTMLButtonElement>('[data-offer-action]');
    const itunesBtn = rows[1]?.querySelector<HTMLButtonElement>('[data-offer-action]');
    expect(appleBtn?.disabled).toBe(true);
    expect(appleBtn?.getAttribute('aria-busy')).toBe('true');
    expect(itunesBtn?.disabled).toBe(true);
    expect(itunesBtn?.getAttribute('aria-busy')).toBeNull();
    expect(itunesBtn?.textContent).toBe('Download');
    expect(appEl.textContent).toContain('iTunes · Payment required');
  });

  it('labels EpisodeOffers upgrade vs replace, passes episodeFileId, and disables without file id', async () => {
    const runtime = makeRuntime(makeState({ service_names: { ATVP: 'Apple TV+', AMZN: 'Prime Video' } }));
    vi.spyOn(runtime.http, 'request').mockResolvedValue({ episode: { state: 'Available', failures: [], offers: [
      { service: 'ATVP', listing_id: 'a1', code: 'S01E01', video: '2160p DV', audio: ['en'], subtitles: ['en'], audio_formats: [{ language: 'en', format: 'ATMOS' }] },
      { service: 'AMZN', listing_id: 'p1', code: 'S01E01', video: '1080p' },
    ] } });
    const onSelect = vi.fn();
    const upgrade = { listing_id: 'a1', service: 'ATVP', episodeId: 1 };
    const ep = { id: 1, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', hasFile: true, episodeFileId: 77, monitored: true };
    mount(<AppRuntimeProvider runtime={runtime} autoBoot={false}><EpisodeOffers tvdb={900001} episode={ep} upgrade={upgrade} variant="list" onSelect={onSelect} /></AppRuntimeProvider>);
    await flushQuery();
    expect(appEl.querySelector<HTMLButtonElement>('[data-offer-action="ATVP"]')?.textContent).toBe('Upgrade');
    expect(appEl.querySelector<HTMLButtonElement>('[data-offer-action="AMZN"]')?.textContent).toBe('Replace');
    expect(appEl.textContent).toContain('Audio & subtitles');
    act(() => { appEl.querySelector<HTMLButtonElement>('[data-offer-action="ATVP"]')?.click(); });
    expect(onSelect).toHaveBeenCalledWith({ fileId: 77, audio: ['en'], subtitles: ['en'], tag: 'ATVP', serviceName: 'Apple TV+', kind: 'upgrade', targetQuality: '2160p Dolby Vision', listingId: 'a1', upgrade });
    act(() => { root?.render(<AppRuntimeProvider runtime={runtime} autoBoot={false}><EpisodeOffers tvdb={900001} episode={{ ...ep, episodeFileId: null }} upgrade={upgrade} variant="list" onSelect={onSelect} /></AppRuntimeProvider>); });
    expect(appEl.querySelector<HTMLButtonElement>('[data-offer-action="ATVP"]')?.disabled).toBe(true);
  });

  it('labels Apple TV+ and iTunes separately in ProfileReportSection while still numbering duplicate listings', () => {
    const svc = (tag: string) => ({ ATVP: 'Apple TV+', ITUNES: 'iTunes' })[tag] ?? tag;
    const baseDecision = {
      tier: 1,
      score: 900,
      parts: [{ video: { height: 2160 }, audio: { language: 'en' } }],
      unknown: [],
      contributions: [],
    };

    mount(
      <ProfileReportSection
        choose
        selectedIndex="0"
        resolveServiceName={svc}
        report={{
          id: 1,
          code: 'S01E01',
          complete: true,
          matches: [
            { ...baseDecision, service: 'ATVP', listing_id: 'sub-1' },
            { ...baseDecision, service: 'ATVP', display_service: 'ITUNES', listing_id: 'buy-1' },
          ],
          failures: [{ service: 'ATVP', display_service: 'ITUNES', reason: 'No verified video' }],
        }}
      />,
    );
    const distinctOptions = [...appEl.querySelectorAll<HTMLOptionElement>('select option')].map((o) => o.textContent);
    expect(distinctOptions).toEqual(['Automatic', 'Apple TV+', 'iTunes']);
    expect(appEl.textContent).toContain('iTunes · No verified video');

    // Two listings on the same display service still get Listing 1 / Listing 2
    act(() => {
      root?.render(
        <ProfileReportSection
          choose
          selectedIndex="0"
          resolveServiceName={svc}
          report={{
            id: 2,
            code: 'S01E02',
            complete: true,
            matches: [
              { ...baseDecision, service: 'ATVP', listing_id: 'sub-1' },
              { ...baseDecision, service: 'ATVP', listing_id: 'sub-2' },
              { ...baseDecision, service: 'ATVP', display_service: 'ITUNES', listing_id: 'buy-1' },
            ],
            failures: [],
          }}
        />,
      );
    });
    const duplicateOptions = [...appEl.querySelectorAll<HTMLOptionElement>('select option')].map((o) => o.textContent);
    expect(duplicateOptions).toEqual(['Automatic', 'Apple TV+ · Listing 1', 'Apple TV+ · Listing 2', 'iTunes']);
  });

  it('resolves ITUNES in seriesAvailability for a saved iTunes-only config with no cached availability', () => {
    const result = seriesAvailability(
      {
        sources: [{ service: 'ATVP', title: 'Severance', service_options: { '--catalog': 'itunes' } }],
      },
      [{ id: 1, seasonNumber: 1, episodeNumber: 1, hasFile: false }],
      { available: { '1': { source: 'ATVP' } } },
      null,
    );
    expect([...result.services]).toEqual(['ITUNES']);
    expect(result.episodes.get(1)?.services.map((offer) => offer.service)).toEqual(['ITUNES']);
  });

  it('distinguishes Apple TV+ and iTunes probe sources sharing a URL, preserves iTunes season pages, and respects cached iTunes winner', () => {
    const sameUrl = 'https://tv.apple.com/show/severance';
    const result = seriesAvailability(
      {
        sources: [
          { service: 'ATVP', title: sameUrl, service_options: { '--catalog': 'subscription' } },
          {
            service: 'ATVP',
            title: sameUrl,
            service_options: { '--catalog': 'itunes' },
            season_pages: { 2: { service: 'ATVP', url: sameUrl + '/s2' } },
          },
        ],
      },
      [
        { id: 1, seasonNumber: 1, episodeNumber: 1, hasFile: false },
        { id: 2, seasonNumber: 2, episodeNumber: 1, hasFile: false },
      ],
      {
        sources: {
          ['ATVP:' + sameUrl]: { service: 'ATVP', title: sameUrl, available: { 1: { service: 'S01E01' } } },
          ['ATVP:itunes:' + sameUrl]: {
            service: 'ATVP',
            title: sameUrl,
            pages: { 2: { count: 1 } },
            available: { 2: { service: 'S02E01' } },
          },
        },
        qualities: {
          1: { service: 'ATVP', video: '2160p' },
        },
      },
      {
        services: [
          { service: 'ATVP', catalog: 'subscription', status: 'found', seasons: { 1: { quality: { video: '1080p' } } } },
          { service: 'ATVP', catalog: 'itunes', display_service: 'ITUNES', status: 'found', seasons: { 1: { quality: { video: '2160p' } } } },
        ],
        configured_winners: {
          1: { service: 'ATVP', display_service: 'ITUNES' },
        },
      },
    );
    expect(result.episodes.get(1)?.services.map((offer) => offer.service)).toEqual(['ATVP']);
    expect(result.episodes.get(2)?.services.map((offer) => offer.service)).toEqual(['ITUNES']);
    expect(result.seasons.get(1)?.winner).toBe('ITUNES');
  });

  it('preserves catalog expansion for legacy multi-URL configs without --catalog', () => {
    const result = seriesAvailability(
      {
        sources: [
          { service: 'ATVP', title: 'https://tv.apple.com/show/a' },
          { service: 'ATVP', title: 'https://tv.apple.com/show/b' },
        ],
      },
      [{ id: 1, seasonNumber: 1, episodeNumber: 1, hasFile: false }],
      {
        sources: {
          'ATVP:https://tv.apple.com/show/a': {
            service: 'ATVP',
            title: 'https://tv.apple.com/show/a',
            available: { 1: { service: 'S01E01' } },
          },
        },
      },
      {
        services: [
          { service: 'ATVP', catalog: 'subscription', status: 'found', seasons: { 1: {} } },
          { service: 'ATVP', catalog: 'itunes', display_service: 'ITUNES', status: 'found', seasons: { 1: {} } },
        ],
      },
    );
    expect(result.episodes.get(1)?.services.map((offer) => offer.service)).toEqual(['ATVP', 'ITUNES']);
  });

  it('marks only the confirmed listing aria-busy in EpisodeDetailView when two offers share Apple TV+', async () => {
    const state = makeState({
      service_names: { ATVP: 'Apple TV+', ITUNES: 'iTunes' },
    });
    const runtime = makeRuntime(state);
    const episodes: SeriesEpisode[] = [
      {
        id: 201,
        seasonNumber: 2,
        episodeNumber: 1,
        title: 'Hello, Ms. Cobel',
        airDateUtc: '2025-01-17T00:00:00Z',
        hasFile: false,
        monitored: true,
      },
    ];
    let resolveDownload!: (value: { job_id: string }) => void;
    const downloadPromise = new Promise<{ job_id: string }>((resolve) => {
      resolveDownload = resolve;
    });

    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      if (url === '/api/state') return Promise.resolve(state);
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      if (url === '/api/ui/download') return downloadPromise;
      if (url.includes('/episodes')) return Promise.resolve(episodes);
      if (url.includes('/availability')) {
        return Promise.resolve({
          episode: {
            state: 'Available',
            offers: [
              { service: 'ATVP', catalog: 'subscription', code: 'S02E01', listing_id: 'apple-1', video: '2160p DV' },
              { service: 'ATVP', catalog: 'subscription', code: 'S02E01', listing_id: 'apple-2', video: '1080p' },
            ],
            failures: [],
          },
          services: [
            { service: 'ATVP', status: 'found', seasons: { '2': { quality: { video: '2160p DV', audio: 'ATMOS' } } } },
          ],
        });
      }
      if (url.includes('/upgrades')) return Promise.resolve({ items: [] });
      if (url === '/api/probe/qualities') return Promise.resolve({ qualities: {}, titles: [] });
      return Promise.resolve(null);
    });

    await mountInRouter(runtime, '/series/900001/episodes/201', () => (
      <EpisodeDetailView tvdb="900001" episodeId="201" />
    ));

    act(() => {
      appEl.querySelector<HTMLButtonElement>('[data-check]')?.click();
    });
    await flushQuery();

    const offerButtons = () => [...appEl.querySelectorAll<HTMLButtonElement>('[data-offer-action]')];
    expect(offerButtons()).toHaveLength(2);

    act(() => {
      offerButtons()[0]?.click();
    });
    const dialog = appEl.querySelector<HTMLDialogElement>('dialog.detail-dialog');
    expect(dialog?.open).toBe(true);
    act(() => {
      dialog?.querySelector<HTMLButtonElement>('.board-actions button:last-child')?.click();
    });

    act(() => {
      dialog?.querySelector<HTMLButtonElement>('[data-ep-confirm-download]')?.click();
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(offerButtons().map((btn) => btn.getAttribute('aria-busy'))).toEqual(['true', null]);
    expect(offerButtons().every((btn) => btn.disabled)).toBe(true);

    await act(async () => {
      resolveDownload({ job_id: 'job-1' });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(offerButtons().map((btn) => btn.getAttribute('aria-busy'))).toEqual([null, null]);
  });

  it('coordinates stale /api/state via fetchState, guards probes, and caches EpisodeOffers keys', async () => {
    const staleState = makeState({ series: [{ ...SAMPLE_SERIES, title: 'Old Title' }] }) as unknown as StatePayload;
    const freshState = makeState({ series: [{ ...SAMPLE_SERIES, title: 'Fresh Title' }] }) as unknown as StatePayload;
    const runtime = makeRuntime(makeState({ series: [{ ...SAMPLE_SERIES, title: 'Old Title' }] }));
    let resolveStale!: (value: StatePayload) => void;
    let resolveStaleProbe!: (value: unknown) => void;
    let stateCalls = 0, probeReads = 0, blockNextAvail = false;
    const availUrls: string[] = [];

    const fetchStateSpy = vi.spyOn(runtime, 'fetchState').mockImplementation(() => {
      stateCalls += 1;
      return stateCalls === 1 ? new Promise<StatePayload>((resolve) => { resolveStale = resolve; }) : Promise.resolve(freshState);
    });
    const rawRequestSpy = vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      if (url.includes('/episodes')) return Promise.resolve([{ id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', airDateUtc: '2022-02-18T00:00:00Z', hasFile: false, monitored: true }]);
      if (url.includes('/availability')) {
        availUrls.push(url);
        if (blockNextAvail) return new Promise(() => {});
        return Promise.resolve({
          checked: '2026-12-20T00:00:00Z', cached: url.includes('cached=1'), priority: ['ATVP'],
          services: [{ service: 'ATVP', status: 'found', eligibility: 'eligible', seasons: { '1': { quality: { video: '1080p' } } } }],
          winners: {}, configured_winners: {},
          episode: { state: 'Available', offers: [{ service: 'ATVP', catalog: 'subscription', listing_id: 'a1', code: 'S01E01', video: url.includes('refresh=1') ? '2160p' : '1080p' }], failures: [] },
        });
      }
      if (url === '/api/probe/900001') { probeReads += 1; return new Promise((resolve) => { resolveStaleProbe = resolve; }); }
      if (url === '/api/probe') return Promise.resolve({ titles: [{ key: 'S01E01' }], available: { '101': { service: 'ATVP' } } });
      if (url === '/api/probe/qualities') return Promise.resolve({ titles: [{ key: 'S01E01' }], qualities: { '1': { service: 'ATVP', video: '2160p DV' } } });
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });

    void runtime.queryClient.query({ queryKey: queryKeys.state, queryFn: () => runtime.fetchState() });
    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flushQuery();
    expect(fetchStateSpy).toHaveBeenCalledTimes(2);
    expect(rawRequestSpy).not.toHaveBeenCalledWith('/api/state');
    expect(appEl.textContent).toContain('Fresh Title');
    expect(availUrls).toEqual(['/api/series/900001/availability?cached=1']);
    expect(runtime.queryClient.getQueryData(seriesQueryKeys.availability(900001, { mode: 'cached' }))).toBeDefined();
    expect(runtime.queryClient.getQueryData(seriesQueryKeys.availability(900001, { mode: 'live' }))).toBeUndefined();

    resolveStale(staleState);
    await flushQuery();
    expect(appEl.textContent).toContain('Fresh Title');

    const actionsDialog = appEl.querySelector<HTMLDialogElement>('dialog.series-actions');
    if (actionsDialog && typeof actionsDialog.close !== 'function') actionsDialog.close = vi.fn();
    const checkBtn = [...appEl.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent.includes('Check Episodes'));
    act(() => { checkBtn?.click(); });
    await flushQuery();
    expect(appEl.querySelector('[data-sq="1"]')?.textContent).toContain('2160p');

    resolveStaleProbe({ titles: [{ key: 'S01E01' }], qualities: { '1': { service: 'ATVP', video: '720p' } } });
    await flushQuery();
    expect(appEl.querySelector('[data-sq="1"]')?.textContent).toContain('2160p');
    expect(appEl.querySelector('[data-sq="1"]')?.textContent).not.toContain('720p');

    const pulseFocusReconnect = async () => { focusManager.setFocused(false); focusManager.setFocused(true); onlineManager.setOnline(false); onlineManager.setOnline(true); await flushQuery(); };
    const [availBeforeFocus, probeBeforeFocus] = [availUrls.length, probeReads];
    await pulseFocusReconnect();
    expect([availUrls.length, probeReads]).toEqual([availBeforeFocus, probeBeforeFocus]);

    act(() => { root?.unmount(); root = null; });
    availUrls.length = 0;
    mount(
      <AppRuntimeProvider runtime={runtime} autoBoot={false}>
        <EpisodeOffers tvdb={900001} episode={{ id: 201, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', hasFile: false, monitored: true }} upgrade={null} variant="list" saved={<p>Saved</p>} onSelect={vi.fn()} />
      </AppRuntimeProvider>,
    );
    expect(availUrls).toEqual([]);
    act(() => { appEl.querySelector<HTMLButtonElement>('[data-check]')?.click(); });
    await flushQuery();
    act(() => { appEl.querySelector<HTMLButtonElement>('[data-check]')?.click(); });
    await flushQuery();
    expect(availUrls).toEqual(['/api/series/900001/availability?episode=201', '/api/series/900001/availability?episode=201&refresh=1']);
    expect(runtime.queryClient.getQueryData(seriesQueryKeys.availability(900001, { mode: 'episode', episodeId: 201 }))).toBeDefined();
    expect(runtime.queryClient.getQueryData(seriesQueryKeys.availability(900001, { mode: 'episode', episodeId: 201, refresh: true }))).toBeDefined();
    blockNextAvail = true;
    await pulseFocusReconnect();
    expect([availUrls.length, appEl.querySelector('[data-check]')?.getAttribute('aria-busy')]).toEqual([2, null]);
    expect(appEl.textContent).toContain('Available · Apple TV+ · 2160p');
  });

  it('cancels a hung first-load /api/state with no cached data via fetchState so stale state cannot win', async () => {
    const staleState = makeState({ series: [{ ...SAMPLE_SERIES, title: 'Hung Title' }] }) as unknown as StatePayload;
    const freshState = makeState({ series: [{ ...SAMPLE_SERIES, title: 'Fresh Cold Title' }] }) as unknown as StatePayload;
    const runtime = makeRuntime(makeState());
    runtime.queryClient.removeQueries({ queryKey: queryKeys.state });

    let firstSignal: AbortSignal | undefined;
    let resolveStale!: (value: StatePayload) => void;
    let calls = 0;
    const fetchStateSpy = vi.spyOn(runtime, 'fetchState').mockImplementation((signal) => {
      calls += 1;
      if (calls === 1) {
        firstSignal = signal;
        return new Promise<StatePayload>((resolve) => { resolveStale = resolve; });
      }
      return Promise.resolve(freshState);
    });
    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      if (url.includes('/episodes')) return Promise.resolve([{ id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', airDateUtc: '2022-02-18T00:00:00Z', hasFile: false, monitored: true }]);
      if (url.includes('/availability')) return Promise.resolve({ services: [], cached: true });
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });

    void runtime.queryClient.query({ queryKey: queryKeys.state, queryFn: ({ signal }) => runtime.fetchState(signal) });
    expect(runtime.queryClient.getQueryData(queryKeys.state)).toBeUndefined();
    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flushQuery();

    expect(fetchStateSpy).toHaveBeenCalledTimes(2);
    expect(firstSignal?.aborted).toBe(true);
    expect(appEl.textContent).toContain('Fresh Cold Title');

    resolveStale(staleState);
    await flushQuery();
    expect(appEl.textContent).toContain('Fresh Cold Title');
    expect(appEl.textContent).not.toContain('Hung Title');
  });

  it('guards against stale cached availability, out-of-order quality probes, and recovers from save errors', async () => {
    const state = makeState();
    const runtime = makeRuntime(state);
    let resolveStaleCached!: (value: AvailabilityResponse) => void;
    let resolveFirstQual!: (value: unknown) => void;
    let qualCalls = 0;

    vi.spyOn(runtime.http, 'request').mockImplementation((url) => {
      if (url === '/api/state') return Promise.resolve(state);
      if (url.includes('/episodes')) return Promise.resolve([{ id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', airDateUtc: '2022-02-18T00:00:00Z', hasFile: false, monitored: true }]);
      if (url === '/api/series/900001/availability?cached=1') return new Promise<AvailabilityResponse>((resolve) => { resolveStaleCached = resolve; });
      if (url.includes('/availability')) {
        return Promise.resolve({
          checked: '2026-12-20T00:00:00Z', cached: false, priority: ['ATVP'],
          services: [{ service: 'ATVP', status: 'found', eligibility: 'eligible', seasons: { '1': { quality: { video: '2160p DV' } } } }],
          winners: {}, configured_winners: {},
        });
      }
      if (url === '/api/probe/900001') return Promise.resolve({ titles: [{ key: 'S01E01' }], available: { '101': { service: 'ATVP' } } });
      if (url === '/api/probe') return Promise.resolve({ titles: [{ key: 'S01E01' }], available: { '101': { service: 'ATVP' } } });
      if (url === '/api/probe/qualities') {
        qualCalls += 1;
        return qualCalls === 1
          ? new Promise((resolve) => { resolveFirstQual = resolve; })
          : Promise.resolve({ titles: [{ key: 'S01E01' }], qualities: { '1': { service: 'ATVP', video: '2160p DV' } } });
      }
      if (url.includes('/upgrades')) return Promise.resolve({ scan: {}, items: [] });
      if (url.includes('/runs') || url.includes('/jobs')) return Promise.resolve([]);
      return Promise.resolve(null);
    });
    vi.spyOn(runtime, 'saveConfig').mockImplementation(() => {
      const nextConfig = { ...state.config, series: { '900001': { ...SAMPLE_CONFIG, sonarr_order: 'dvd' } } };
      runtime.queryClient.setQueryData(queryKeys.state, { ...state, config: nextConfig });
      return Promise.resolve(nextConfig);
    });

    await mountInRouter(runtime, '/series/900001', () => <SeriesDetailScreen tvdb="900001" />);
    await flushQuery();

    const actionsDialog = appEl.querySelector<HTMLDialogElement>('dialog.series-actions');
    if (actionsDialog && typeof actionsDialog.close !== 'function') actionsDialog.close = vi.fn();
    const checkBtn = () => [...appEl.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent.includes('Check Episodes'));
    // First probe starts a hung POST /api/probe/qualities (#1) and switches availability from ?cached=1 to live (2160p).
    act(() => { checkBtn()?.click(); });
    await flushQuery();
    // Stale ?cached=1 resolving late with 720p must not overwrite the newer 2160p availability.
    resolveStaleCached({
      checked: '2026-12-19T00:00:00Z', cached: true, priority: ['ATVP'],
      services: [{ service: 'ATVP', status: 'found', eligibility: 'eligible', seasons: { '1': { quality: { video: '720p' } } } }],
      winners: {}, configured_winners: {},
    });
    await flushQuery();
    expect(appEl.querySelector('[data-sq="1"]')?.textContent).toContain('2160p');

    // Confirming numbering triggers resetForSave (bumping seqRef), then a newer probe (#2) returns 2160p.
    act(() => { appEl.querySelector<HTMLButtonElement>('[data-match-banner] button')?.click(); });
    act(() => { appEl.querySelector<HTMLButtonElement>('[role="alertdialog"] button[value="yes"]')?.click(); });
    await flushQuery();
    act(() => { checkBtn()?.click(); });
    await flushQuery();
    expect(qualCalls).toBe(2);
    expect(appEl.querySelector('[data-sq="1"]')?.textContent).toContain('2160p');

    // Stale POST /api/probe/qualities (#1) resolving late with 720p must not overwrite probe #2 (2160p).
    resolveFirstQual({ titles: [{ key: 'S01E01' }], qualities: { '1': { service: 'ATVP', video: '720p' } } });
    await flushQuery();
    expect(appEl.querySelector('[data-sq="1"]')?.textContent).toContain('2160p');
    expect(appEl.querySelector('[data-sq="1"]')?.textContent).not.toContain('720p');

    act(() => { root?.unmount(); root = null; });
    const onSaved = vi.fn();
    vi.spyOn(runtime, 'saveConfig')
      .mockRejectedValueOnce(new Error('Config conflict'))
      .mockResolvedValueOnce(state.config);
    mount(
      <AppRuntimeProvider runtime={runtime} autoBoot={false}>
        <AvailableServices
          state={state} series={SAMPLE_SERIES} config={undefined}
          tracker={{
            listing: seriesAvailability({}, [], null, { services: [] }), availability: { services: [] },
            refreshing: false, refresh: vi.fn(), availabilityError: null, probeError: null, error: '',
            checking: false, ready: true, unchecked: new Set(), incomplete: false, checked: true,
            check: vi.fn(), probe: null, onProbeChecked: vi.fn(), resetForSave: vi.fn(),
          }}
          focusServices={false} onSaved={onSaved} onSavedForRecheck={vi.fn()}
        />
      </AppRuntimeProvider>,
    );
    const startBtn = () => [...appEl.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent === 'Start Managing');
    act(() => { startBtn()?.click(); });
    await flushQuery();
    expect(appEl.querySelector('[role="alert"]')?.textContent).toBe('Config conflict');
    expect(onSaved).not.toHaveBeenCalled();

    act(() => { startBtn()?.click(); });
    await flushQuery();
    expect(appEl.querySelector('[role="alert"]')).toBeNull();
    expect(onSaved).toHaveBeenCalledTimes(1);
  });
});
