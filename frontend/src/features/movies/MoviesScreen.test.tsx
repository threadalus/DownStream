import { RouterProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from '@tanstack/react-router';
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRuntimeProvider, NavigationProvider, createAppRuntime, type AppRuntime } from '../../app/index';
import { queryKeys } from '../../query/index';
import { MovieDetailScreen } from './MovieDetailScreen';
import { MoviesScreen } from './MoviesScreen';

declare global { var IS_REACT_ACT_ENVIRONMENT: boolean | undefined; }
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

interface FakeSource {
  onmessage: ((event: { data: string; lastEventId?: string }) => void) | null;
  onerror: ((event: Event) => void) | null;
  close: ReturnType<typeof vi.fn>;
}

const jsonRes = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const urlOf = (input: RequestInfo | URL) =>
  typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;

const STATE = {
  config: { versions: { settings: 'v1' }, settings: { radarr_url: 'http://radarr' }, quality_ladders: [{ name: '1080p' }] },
  series: [],
  authentication: {},
  service_names: { ATVP: 'Apple TV+', DSNP: 'Disney+' },
  health: {},
};

const baseMovie = (overrides: Record<string, unknown> = {}) => ({
  id: 1, tmdbId: 700001, title: 'The Long Harbor', year: 2021, monitored: true,
  status: 'imported', movieFileId: 5, setup: { ladder: '' },
  file: { height: 1080, video: 'H.264' },
  search: {
    searched: ['DSNP'], searched_at: 1_700_000_000, movie_file_id: 5, failures: [],
    matches: [{ service: 'DSNP', title: 'harbor-dsnp', height: 1080, quality: '1080p', ladder_fit: true, audio: ['en'], subtitles: ['en'] }],
  },
  ...overrides,
});

let container: HTMLDivElement;
let root: Root | null = null;
let runtime: AppRuntime | null = null;
let sources: FakeSource[] = [];

const flush = () => act(async () => {
  for (let i = 0; i < 3; i += 1) {
    await new Promise((r) => setTimeout(r, 0));
  }
});

async function mountRoute(rt: AppRuntime, initialPath: string, element: ReactNode) {
  const rootRoute = createRootRoute({
    component: () => (
      <AppRuntimeProvider runtime={rt} autoBoot={false}>
        <NavigationProvider>{element}</NavigationProvider>
      </AppRuntimeProvider>
    ),
  });
  const pathRoute = createRoute({ getParentRoute: () => rootRoute, path: initialPath, component: () => null });
  const router = createRouter({
    routeTree: rootRoute.addChildren([pathRoute]),
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  await router.load();
  act(() => {
    root = createRoot(container);
    root.render(<RouterProvider router={router} />);
  });
  await flush();
}

beforeEach(() => {
  sources = [];
  vi.stubGlobal('EventSource', class {
    onmessage: FakeSource['onmessage'] = null;
    onerror: FakeSource['onerror'] = null;
    close = vi.fn();
    constructor() { sources.push(this); }
  });
  document.body.replaceChildren();
  container = document.createElement('div');
  container.id = 'app';
  document.body.append(container);
  window.scrollTo = vi.fn();
});

afterEach(() => {
  if (root) {
    const current = root;
    root = null;
    act(() => { current.unmount(); });
  }
  runtime?.dispose();
  runtime = null;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('MoviesScreen and MovieDetailScreen query integration', () => {
  it.each([
    ['download', 200],
    ['download', 409],
    ['search', 502],
  ] as const)('keeps a later movie independent of a late %s response (%i)', async (action, code) => {
    let finishFirst!: (response: Response) => void;
    let finishSecond!: (response: Response) => void;
    const movies = [baseMovie(), baseMovie({ id: 2, tmdbId: 700002, title: 'Night Ferry' })];
    runtime = createAppRuntime({
      fetchImpl: (input) => {
        const url = urlOf(input);
        if (url === '/api/state') return Promise.resolve(jsonRes(STATE));
        if (url === '/api/movies') return Promise.resolve(jsonRes({ radarr: true, movies }));
        if (url === `/api/movies/700001/${action}`) return new Promise((resolve) => { finishFirst = resolve; });
        if (url === '/api/movies/700002/search') return new Promise((resolve) => { finishSecond = resolve; });
        return Promise.resolve(jsonRes({ running: 0, queued: 0, approvals: [], audio_questions: 0 }));
      },
    });
    runtime.session.enterApp();
    await mountRoute(runtime, '/movies', <MoviesScreen />);
    const click = (name: string) => {
      const button = [...container.querySelectorAll('button')].find(
        (b) => b.getAttribute('aria-label') === name || b.textContent === name,
      );
      expect(button?.disabled).toBe(false);
      act(() => { button?.click(); });
    };
    click('Choose download options for The Long Harbor');
    click(action === 'search' ? 'Check availability' : 'Replace');
    await flush();
    click('Close');
    click('Choose download options for Night Ferry');
    act(() => { container.querySelector<HTMLButtonElement>('dialog .lib-dialog-foot button')?.click(); });
    await flush();
    finishFirst(new Response(code === 200 ? '{}' : 'First movie failed', { status: code }));
    await flush();
    const dialog = () => container.querySelector('dialog[open]');
    expect(dialog()?.textContent).toContain('Night Ferry');
    expect(dialog()?.querySelector('[role="alert"]')).toBeNull();
    expect(dialog()?.textContent).toContain('Checking…');
    finishSecond(new Response('Second movie failed', { status: 502 }));
    await flush();
    expect(dialog()?.querySelector('[role="alert"]')?.textContent).toBe('Second movie failed');
  });

  it('shares queryKeys.movies on the shelf, refreshes on first SSE import marker, and uses ?refresh=1 in QuickPicker', async () => {
    const seenUrls: string[] = [];
    let movieState = baseMovie({ status: 'downloading', movieFileId: null });
    let ended = 0;

    runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input, init) => {
        const url = urlOf(input);
        const method = init?.method ?? 'GET';
        seenUrls.push(`${method} ${url}`);
        if (url === '/api/state') return Promise.resolve(jsonRes(STATE));
        if (url === '/api/movies' || url === '/api/movies?refresh=1') {
          return Promise.resolve(jsonRes({ radarr: true, ended, movies: [movieState] }));
        }
        if (url === '/api/movies/700001/search' && method === 'POST') {
          movieState = baseMovie({ status: 'imported', movieFileId: 6 });
          return Promise.resolve(jsonRes({ matches: [], failures: [], searched: ['DSNP'], searched_at: 1, movie_file_id: 6 }));
        }
        return Promise.resolve(jsonRes({ running: 0, queued: 0, approvals: [], audio_questions: 0 }));
      }),
    });
    runtime.session.enterApp();

    await mountRoute(runtime, '/movies', <MoviesScreen />);

    expect(runtime.queryClient.getQueryCache().find({ queryKey: queryKeys.movies })?.getObserversCount()).toBeGreaterThan(0);
    expect(container.textContent).toContain('Downloading');

    // First SSE frame arriving after an import finished invalidates queryKeys.movies.
    movieState = baseMovie({ status: 'imported', movieFileId: 5 });
    ended = 1;
    act(() => { sources.at(-1)?.onmessage?.({ data: '[]', lastEventId: '~1' }); });
    await flush();
    expect(container.textContent).toContain('1080p');

    // QuickPicker search seeing a new movie_file_id triggers explicit /api/movies?refresh=1.
    const chooseBtn = container.querySelector<HTMLButtonElement>('button[aria-label*="Choose download options"]');
    act(() => { chooseBtn?.click(); });
    const checkBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent.includes('Check availability'));
    act(() => { checkBtn?.click(); });
    await flush();
    expect(seenUrls).toContain('POST /api/movies/700001/search');
    expect(seenUrls).toContain('GET /api/movies?refresh=1');
  });

  it('holds ladderValue while dirty/focused, invalidates queryKeys.config on save, refreshes on 409, and toggles monitor', async () => {
    const seenUrls: string[] = [];
    let movieState = baseMovie({ setup: { ladder: '' }, monitored: true });

    const rt = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input, init) => {
        const url = urlOf(input);
        const method = init?.method ?? 'GET';
        seenUrls.push(`${method} ${url}`);
        if (url === '/api/state') return Promise.resolve(jsonRes(STATE));
        if (url === '/api/movies' || url === '/api/movies?refresh=1') {
          return Promise.resolve(jsonRes({ radarr: true, ended: 0, movies: [movieState] }));
        }
        if (url === '/api/movies/700001' && method === 'PUT') {
          movieState = baseMovie({ setup: { ladder: '1080p' }, monitored: movieState.monitored });
          return Promise.resolve(jsonRes({ ladder: '1080p' }));
        }
        if (url === '/api/movies/700001/download' && method === 'POST') {
          movieState = baseMovie({ movieFileId: 9, file: { height: 720, video: 'H.264' }, setup: { ladder: '1080p' } });
          return Promise.resolve(new Response('Radarr changed the file on disk.', { status: 409, headers: { 'Content-Type': 'text/plain' } }));
        }
        if (url === '/api/movies/700001/monitored' && method === 'PUT') {
          movieState = { ...movieState, monitored: false };
          return Promise.resolve(jsonRes({ monitored: false }));
        }
        return Promise.resolve(jsonRes({ running: 0, queued: 0, approvals: [], audio_questions: 0 }));
      }),
    });
    runtime = rt;
    rt.session.enterApp();
    const invSpy = vi.spyOn(rt, 'invalidateQueries');

    await mountRoute(rt, '/movies/700001', <MovieDetailScreen tmdb="700001" />);
    expect(rt.queryClient.getQueryCache().find({ queryKey: queryKeys.movies })?.getObserversCount()).toBeGreaterThan(0);

    // Dirty ladder draft survives a background movies refresh.
    const select = container.querySelector<HTMLSelectElement>('#mv-ladder');
    act(() => {
      if (select) {
        select.value = '1080p';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      }
    });
    act(() => { void rt.invalidateQueries({ queryKey: queryKeys.movies, exact: true }); });
    await flush();
    expect(select?.value).toBe('1080p');

    // Saving preferences persists ladder and invalidates queryKeys.config.
    const form = container.querySelector<HTMLFormElement>('form[data-setup]');
    act(() => { form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
    await flush();
    expect(seenUrls).toContain('PUT /api/movies/700001');
    expect(invSpy).toHaveBeenCalledWith({ queryKey: queryKeys.config, exact: true });

    // 409 download conflict triggers explicit /api/movies?refresh=1.
    act(() => { container.querySelector<HTMLButtonElement>('[data-offer-action="DSNP"]')?.click(); });
    const dialog = container.querySelector<HTMLDialogElement>('dialog.detail-dialog');
    act(() => { dialog?.querySelector<HTMLButtonElement>('.board-actions button:last-child')?.click(); });
    act(() => { dialog?.querySelector<HTMLButtonElement>('[data-confirm-download]')?.click(); });
    await flush();
    expect(seenUrls).toContain('GET /api/movies?refresh=1');
    expect(container.textContent).toContain('Radarr changed the file on disk.');

    // MonitorButton toggles monitored via PUT and refreshes shared movies cache.
    const eye = container.querySelector<HTMLButtonElement>('button[aria-label="Monitored"]');
    act(() => { eye?.click(); });
    await flush();
    expect(seenUrls).toContain('PUT /api/movies/700001/monitored');
    expect(container.querySelector<HTMLButtonElement>('button[aria-label="Unmonitored"]')).not.toBeNull();
  });

  it('holds clean focused ladderValue across background refreshes and triggers ?refresh=1 on detail Check Again', async () => {
    const seenUrls: string[] = [];
    let movieState = baseMovie({ setup: { ladder: '' }, movieFileId: 5 });

    const rt = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input, init) => {
        const url = urlOf(input);
        const method = init?.method ?? 'GET';
        seenUrls.push(`${method} ${url}`);
        if (url === '/api/state') return Promise.resolve(jsonRes(STATE));
        if (url === '/api/movies' || url === '/api/movies?refresh=1') {
          return Promise.resolve(jsonRes({ radarr: true, ended: 0, movies: [movieState] }));
        }
        if (url === '/api/movies/700001/search' && method === 'POST') {
          movieState = baseMovie({ setup: { ladder: '1080p' }, movieFileId: 8 });
          return Promise.resolve(jsonRes({ matches: [], failures: [], searched: ['DSNP'], searched_at: 2, movie_file_id: 8 }));
        }
        return Promise.resolve(jsonRes({ running: 0, queued: 0, approvals: [], audio_questions: 0 }));
      }),
    });
    runtime = rt;
    rt.session.enterApp();

    await mountRoute(rt, '/movies/700001', <MovieDetailScreen tmdb="700001" />);

    const select = container.querySelector<HTMLSelectElement>('#mv-ladder');
    expect(select?.value).toBe('');

    // Focus the clean select without editing it: background movies update must not overwrite it.
    act(() => { select?.focus(); });
    expect(container.querySelector('form[data-setup]')?.matches(':focus-within')).toBe(true);
    movieState = baseMovie({ setup: { ladder: '1080p' }, movieFileId: 5 });
    act(() => { void rt.invalidateQueries({ queryKey: queryKeys.movies, exact: true }); });
    await flush();
    expect(select?.value).toBe('');

    // Blurring lets the next movies refresh sync server ladder into the clean control.
    act(() => { select?.blur(); });
    act(() => { void rt.invalidateQueries({ queryKey: queryKeys.movies, exact: true }); });
    await flush();
    expect(select?.value).toBe('1080p');

    // Detail Check Again seeing a newer movie_file_id triggers explicit /api/movies?refresh=1.
    const checkAgain = container.querySelector<HTMLButtonElement>('button[data-search]');
    act(() => { checkAgain?.click(); });
    await flush();
    expect(seenUrls).toContain('POST /api/movies/700001/search');
    expect(seenUrls).toContain('GET /api/movies?refresh=1');
  });

  it('preserves a post-save #mv-ladder edit before the refetch settles and clears forceSyncDraftRef on a failed refetch', async () => {
    let movieState = baseMovie({ setup: { ladder: '' } });
    let moviesCalls = 0;
    let resolveDeferredRefetch: ((res: Response) => void) | null = null;
    let failNextMoviesFetch = false;

    const rt = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input, init) => {
        const url = urlOf(input);
        const method = init?.method ?? 'GET';
        if (url === '/api/state') return Promise.resolve(jsonRes(STATE));
        if (url === '/api/movies') {
          moviesCalls += 1;
          if (moviesCalls === 2) {
            return new Promise<Response>((resolve) => {
              resolveDeferredRefetch = resolve;
            });
          }
          if (failNextMoviesFetch) {
            failNextMoviesFetch = false;
            return Promise.resolve(new Response('Radarr unavailable', { status: 500, headers: { 'Content-Type': 'text/plain' } }));
          }
          return Promise.resolve(jsonRes({ radarr: true, ended: 0, movies: [movieState] }));
        }
        if (url === '/api/movies/700001' && method === 'PUT') {
          const rawBody = typeof init?.body === 'string' ? init.body : '{}';
          const parsed = JSON.parse(rawBody) as { ladder?: string };
          const nextLadder = parsed.ladder ?? '';
          movieState = baseMovie({ setup: { ladder: nextLadder } });
          return Promise.resolve(jsonRes({ ladder: nextLadder }));
        }
        return Promise.resolve(jsonRes({ running: 0, queued: 0, approvals: [], audio_questions: 0 }));
      }),
    });
    runtime = rt;
    rt.session.enterApp();

    await mountRoute(rt, '/movies/700001', <MovieDetailScreen tmdb="700001" />);

    const select = container.querySelector<HTMLSelectElement>('#mv-ladder');
    const form = container.querySelector<HTMLFormElement>('form[data-setup]');
    expect(select?.value).toBe('');

    // Save '1080p'; post-save GET /api/movies (#2) is still in flight.
    act(() => {
      if (select) {
        select.value = '1080p';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      }
    });
    act(() => { form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
    await flush();
    expect(resolveDeferredRefetch).not.toBeNull();

    // User immediately edits #mv-ladder to 'off' before the post-save refetch settles.
    act(() => {
      if (select) {
        select.value = 'off';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      }
    });
    expect(select?.value).toBe('off');

    // Post-save refetch settles with '1080p': must NOT revert the user's new unsaved 'off' draft.
    act(() => {
      resolveDeferredRefetch?.(jsonRes({ radarr: true, ended: 0, movies: [movieState] }));
      resolveDeferredRefetch = null;
    });
    await flush();
    expect(select?.value).toBe('off');

    // Save 'off' while the post-save GET /api/movies fails with 500.
    failNextMoviesFetch = true;
    act(() => { form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
    await flush();
    expect(select?.value).toBe('off');

    // Focus the clean select; a later background/SSE refresh with a different server ladder must hold.
    act(() => { select?.focus(); });
    expect(form?.matches(':focus-within')).toBe(true);
    movieState = baseMovie({ setup: { ladder: '1080p' } });
    act(() => { void rt.invalidateQueries({ queryKey: queryKeys.movies, exact: true }); });
    await flush();
    expect(select?.value).toBe('off');
  });
});
