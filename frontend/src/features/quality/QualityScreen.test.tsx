import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import type { ConfigSnapshot } from '../../api/index';
import { AppRuntimeProvider, createAppRuntime } from '../../app/index';
import { queryKeys, type MoviesPayload, type StatePayload, type UiConfigPayload } from '../../query/index';
import { ConfirmProvider } from '../../ui/index';
import { ProfilesScreen, QualityScreen } from './QualityScreen';

const navigateMock = vi.fn<(...args: unknown[]) => Promise<void>>(() => Promise.resolve());
vi.mock('@tanstack/react-router', async (orig) => ({ ...(await orig<typeof import('@tanstack/react-router')>()), Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => <a href={`#${to}`} className={className}>{children}</a>, useNavigate: () => navigateMock }));

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
const text = (body: string, status: number, statusText = '') => Promise.resolve(new Response(body, { status, statusText, headers: { 'Content-Type': 'text/plain; charset=utf-8' } }));
const must = <T,>(v: T | null | undefined): T => { if (v == null) throw new Error('missing'); return v; };
const urlOf = (i: Parameters<typeof fetch>[0]) => (typeof i === 'string' ? i : i instanceof URL ? i.toString() : i.url);
const jsonBody = (init?: RequestInit) => JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as Record<string, unknown>;
const setInput = (el: HTMLInputElement, value: string) => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(el, value); el.dispatchEvent(new Event('input', { bubbles: true })); };
const setSel = (el: HTMLSelectElement, value: string) => { Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set?.call(el, value); el.dispatchEvent(new Event('change', { bubbles: true })); };
const flush = async () => { for (let i = 0; i < 6; i += 1) await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };
const step = async (fn: () => void) => { act(fn); await flush(); };
const changedSet = (body: Record<string, unknown> | undefined) => new Set(body?.['changed'] as string[]);
const clickDeleteConfirm = () => step(() => { must(Array.from(document.querySelectorAll<HTMLButtonElement>('[role="alertdialog"] button')).find((b) => b.textContent.trim() === 'Delete')).click(); });

const BALANCED = { name: '1080p Balanced', steps: [{ codec: 'HEVC', range: 'SDR', tier: 1, min: 1080, max: 1080, min_kbps: 0, max_kbps: 0 }], profile: { order: 'quality', rules: ['hevc'], upgrades: true, min_gain: 1 } };
const TEMPLATES = { quality_ladders: [BALANCED], scoring_rules: [{ id: 'hevc', name: 'HEVC', field: 'codec', value: 'HEVC', points: 100 }] };
const STATE_SERIES = [{ id: 10, tvdbId: 900001, title: 'Harbor Lights' }];
const makeConfig = (overrides: Partial<ConfigSnapshot> = {}): ConfigSnapshot => ({
  versions: { settings: 'st1', quality_ladders: 'ql1', scoring_rules: 'sr1', service_defaults: 'sd1', 'series:900001': 's1' },
  settings: { quality_ladder: '1080p', movie_quality_ladder: '1080p', radarr_url: 'http://radarr.local', upgrade_recheck_spread: 20, upgrade_other_groups: false, upgrade_by_service_priority: true },
  quality_ladders: [{ name: '1080p', steps: [{ codec: 'AVC', range: '', min: 1080, max: 1080 }] }, BALANCED],
  scoring_rules: TEMPLATES.scoring_rules, service_defaults: { ATVP: { ladder: '1080p', worker: 'eu' } },
  series: { '900001': { managed: true, service: 'ATVP', title: 'Harbor Lights', ladder: '1080p', season_ladders: { '1': '1080p' } } },
  movies: { '777': { ladder: '1080p' } }, ...overrides,
});
const uiCfg = (config: ConfigSnapshot = makeConfig()): UiConfigPayload => ({ config, backups: { saved: [] }, dl_options: [], services: ['ATVP', 'DSNP'], service_names: { ATVP: 'Apple TV+', DSNP: 'Disney+' } });

function mount(element: ReactNode, fetchImpl: typeof fetch, seedState?: StatePayload) {
  navigateMock.mockClear();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('EventSource', class { onmessage: unknown = null; onerror: unknown = null; close = vi.fn(); });
  const runtime = createAppRuntime({ fetchImpl });
  if (seedState) runtime.queryClient.setQueryData(queryKeys.state, seedState);
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  onTestFinished(() => { act(() => { root.unmount(); }); container.remove(); runtime.dispose(); vi.unstubAllGlobals(); });
  act(() => { root.render(<AppRuntimeProvider runtime={runtime} autoBoot={false}><ConfirmProvider>{element}</ConfirmProvider></AppRuntimeProvider>); });
  return { container, runtime };
}

describe('QualityScreen and ProfileEditor', () => {
  it('loads overview via useConfigUnit + upgrades/groups useQuery, validates duplicate seasons, saves multi-unit edits, and shows 400 vs 409 Reload', async () => {
    const putBodies: Array<Record<string, unknown>> = [];
    let current = makeConfig(), putCount = 0, groupsCalls = 0;
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config' && init?.method === 'PUT') {
        putBodies.push(jsonBody(init));
        if (++putCount === 1) {
          current = { ...current, versions: { ...current.versions, settings: 'st2', service_defaults: 'sd2', 'series:900001': 's2' }, settings: { ...current.settings, upgrade_recheck_spread: 50 }, service_defaults: { ATVP: { ladder: 'off', worker: 'eu' } }, series: { '900001': { ...current.series?.['900001'], ladder: '1080p Balanced', skip_upgrades: true, season_ladders: { '1': '1080p', '2': '1080p Balanced' } } } };
          return json(current);
        }
        return putCount === 2 ? text('Spread Rechecks must be between 0 and 90', 400, 'Bad Request') : text('Quality settings changed elsewhere', 409, 'Conflict');
      }
      if (url === '/api/ui/config') return json(uiCfg(current));
      if (url === '/api/upgrades/groups') return ++groupsCalls === 1 ? text('Sonarr did not answer', 502, 'Bad Gateway') : json({ groups: [{ group: 'NTb', where: 'Default', series: [900001] }], none: [] });
      return json({});
    });
    const { container, runtime } = mount(<QualityScreen />, fetchImpl, { config: current, series: STATE_SERIES, service_names: { ATVP: 'Apple TV+', DSNP: 'Disney+' } });
    await flush();
    expect([container.textContent.includes('Can’t Load Quality'), container.textContent.includes('Sonarr did not answer')]).toEqual([true, true]);
    await step(() => { Array.from(container.querySelectorAll('button')).find((b) => b.textContent.includes('Try Again'))?.click(); });
    expect([runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['settings'], container.textContent.includes('NTb')]).toEqual(['st1', true]);
    const saveBtn = must(container.querySelector<HTMLButtonElement>('button[type="submit"][form="f-quality"]'));
    const spread = must(container.querySelector<HTMLInputElement>('input[name="upgrade_recheck_spread"]'));
    expect(saveBtn.disabled).toBe(true);
    await step(() => {
      setInput(spread, '50'); setSel(must(container.querySelector<HTMLSelectElement>('select[data-svc="ATVP"]')), 'off');
      setSel(must(container.querySelector<HTMLSelectElement>('select[data-ser="900001"]')), '1080p Balanced');
      must(container.querySelector<HTMLInputElement>('input[data-up="900001"]')).click();
      must(container.querySelector<HTMLButtonElement>('button[data-season="900001"]')).click();
    });
    const secondSeason = must(container.querySelectorAll<HTMLInputElement>('[data-seasons="900001"] input[type="number"]')[1]);
    const validitySpy = vi.spyOn(secondSeason, 'reportValidity').mockImplementation(() => true);
    await step(() => { setInput(secondSeason, '1'); setSel(must(container.querySelectorAll<HTMLSelectElement>('[data-seasons="900001"] select')[1]), '1080p Balanced'); });
    await step(() => { must(container.querySelector<HTMLFormElement>('#f-quality')).requestSubmit(); });
    expect([putBodies.length, validitySpy.mock.calls.length > 0]).toEqual([0, true]);
    await step(() => { setInput(secondSeason, '2'); });
    await step(() => { must(container.querySelector<HTMLFormElement>('#f-quality')).requestSubmit(); });
    expect(putBodies[0]).toMatchObject({ changed: ['settings', 'service_defaults', 'series:900001'], settings: { upgrade_recheck_spread: 50 }, service_defaults: { ATVP: { worker: 'eu', ladder: 'off' } }, series: { '900001': { ladder: '1080p Balanced', skip_upgrades: true, season_ladders: { '1': '1080p', '2': '1080p Balanced' } } } });
    expect([runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['settings'], runtime.queryClient.getQueryData<StatePayload>(queryKeys.state)?.config?.['versions'], saveBtn.disabled]).toEqual(['st2', expect.objectContaining({ settings: 'st2' }), true]);
    await step(() => { setInput(spread, '91'); });
    await step(() => { must(container.querySelector<HTMLFormElement>('#f-quality')).requestSubmit(); });
    expect([container.querySelector('[data-refused]')?.textContent.includes('Spread Rechecks must be between 0 and 90'), container.querySelector('[data-reload]')]).toEqual([true, null]);
    await step(() => { setInput(spread, '40'); });
    expect(container.querySelector('[data-refused]')?.textContent).toBe('');
    await step(() => { must(container.querySelector<HTMLFormElement>('#f-quality')).requestSubmit(); });
    expect([container.querySelector('[data-refused]')?.textContent.includes('Quality settings changed elsewhere'), container.querySelector('[data-reload]') !== null]).toEqual([true, true]);
  });

  it('sends extra.rename_ladder atomically on LadderEditor rename and delete and shows 409 Reload banner', async () => {
    const putBodies: Array<Record<string, unknown>> = [];
    let current = makeConfig(), conflict = false;
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config' && init?.method === 'PUT') {
        putBodies.push(jsonBody(init));
        if (conflict) return text('Ladder changed in another tab', 409, 'Conflict');
        current = { ...current, versions: { ...current.versions, quality_ladders: 'ql2' } };
        return json(current);
      }
      return url === '/api/ui/config' ? json(uiCfg(current)) : url === '/api/profiles/preview' ? json(TEMPLATES) : json({});
    });
    const { container, runtime } = mount(<QualityScreen ladder="0" />, fetchImpl, { config: current, series: STATE_SERIES });
    await flush();
    expect(runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['quality_ladders']).toBe('ql1');
    await step(() => { setInput(must(container.querySelector<HTMLInputElement>('input[name="name"]')), 'Full HD'); });
    await step(() => { must(container.querySelector<HTMLFormElement>('#f-ladder')).requestSubmit(); });
    expect(putBodies[0]).toMatchObject({ rename_ladder: ['1080p', 'Full HD'], settings: { quality_ladder: 'Full HD', movie_quality_ladder: 'Full HD' }, service_defaults: { ATVP: { worker: 'eu', ladder: 'Full HD' } }, series: { '900001': { ladder: 'Full HD', season_ladders: { '1': 'Full HD' } } } });
    expect([changedSet(putBodies[0]), runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['quality_ladders'], navigateMock.mock.calls[0]?.[0]]).toEqual([new Set(['settings', 'service_defaults', 'series:900001', 'quality_ladders']), 'ql2', { to: '/settings/quality' }]);
    conflict = true;
    await step(() => { must(container.querySelector<HTMLButtonElement>('[data-del]')).click(); });
    await clickDeleteConfirm();
    expect(putBodies[1]).toMatchObject({ rename_ladder: ['1080p', ''], settings: { quality_ladder: '', movie_quality_ladder: '' } });
    expect([changedSet(putBodies[1]), container.querySelector('[data-refused]')?.textContent.includes('Ladder changed in another tab'), container.querySelector('[data-reload]') !== null]).toEqual([new Set(['settings', 'service_defaults', 'series:900001', 'quality_ladders']), true, true]);
  });

  it.each([
    { incomplete: true, reads: 2, episode: '1001' },
    { incomplete: false, reads: 1, episode: undefined },
  ])('retries an empty Test episode list only while the catalogue is incomplete ($incomplete)', async ({ incomplete, reads, episode }) => {
    const config = makeConfig();
    let episodeReads = 0;
    const { container } = mount(<ProfilesScreen ladder="1" />, (input) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return json(uiCfg(config));
      if (url === '/api/profiles/preview') return json(TEMPLATES);
      if (url !== '/api/series/10/episodes') return json({});
      episodeReads += 1;
      if (!incomplete) return json([]);
      if (episodeReads === 1) return Promise.resolve(Response.json([], { headers: { 'X-DownStream-Incomplete': '1' } }));
      return json([{ id: 1001, seasonNumber: 1, episodeNumber: 1 }]);
    }, { config, series: STATE_SERIES });
    await flush();
    const testProfile = must(container.querySelector<HTMLButtonElement>('[data-act="test"]'));
    const testEpisode = () => container.querySelector<HTMLSelectElement>('select[name="episode"]');
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    onTestFinished(() => { vi.useRealTimers(); });
    await step(() => { setSel(must(container.querySelector<HTMLSelectElement>('select[name="title"]')), 's900001'); });
    expect(episodeReads).toBe(1);
    expect(testEpisode()).toBeNull();
    expect(testProfile.disabled).toBe(true);

    await step(() => { vi.advanceTimersByTime(1_000); });
    expect(testEpisode()?.value).toBe(episode);
    expect(testProfile.disabled).toBe(episode === undefined);
    await step(() => { vi.advanceTimersByTime(30_000); });
    expect(episodeReads).toBe(reads);
  });

  it('ProfileEditor shares queryKeys.movies, loads episodes via useQuery, previews via useMutation with stale guard, and saves rename_ladder + 409 Reload', async () => {
    const putBodies: Array<Record<string, unknown>> = [], previewBodies: Array<Record<string, unknown>> = [], seenUrls: string[] = [];
    let releasePreview: (() => void) | null = null, putConflict = false;
    let current = makeConfig({ settings: { quality_ladder: '1080p Balanced', movie_quality_ladder: '1080p Balanced', radarr_url: 'http://radarr.local' }, service_defaults: { ATVP: { ladder: '1080p Balanced' } }, series: { '900001': { managed: true, service: 'ATVP', title: 'Harbor Lights', ladder: '1080p Balanced' } } });
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input); seenUrls.push(`${init?.method ?? 'GET'} ${url}`);
      if (url === '/api/ui/config' && init?.method === 'PUT') {
        putBodies.push(jsonBody(init));
        if (putConflict) return text('Profile edited elsewhere', 409, 'Conflict');
        current = { ...current, versions: { ...current.versions, quality_ladders: 'ql2', scoring_rules: 'sr2' } };
        return json(current);
      }
      if (url === '/api/ui/config') return json(uiCfg(current));
      if (url === '/api/movies') return json({ radarr: true, movies: [{ tmdbId: 550, title: 'The Long Harbor' }] });
      if (url === '/api/series/10/episodes') return json([{ id: 1001, seasonNumber: 1, episodeNumber: 1 }, { id: 1003, seasonNumber: 1, episodeNumber: 3 }]);
      if (url === '/api/profiles/preview') {
        const body = jsonBody(init); previewBodies.push(body);
        if (body['templates'] === true) return json(TEMPLATES);
        if (previewBodies.length === 2) return new Promise<Response>((resolve) => { releasePreview = () => { resolve(new Response(JSON.stringify([{ id: 1003, complete: true, matches: [], failures: [] }]), { status: 200, headers: { 'Content-Type': 'application/json' } })); }; });
        return json([{ id: 550, complete: true, matches: [], failures: [] }]);
      }
      return json({});
    });
    const { container, runtime } = mount(<ProfilesScreen ladder="1" />, fetchImpl, { config: current, series: STATE_SERIES, service_names: { ATVP: 'Apple TV+' } });
    await flush();
    expect([runtime.queryClient.getQueryData<MoviesPayload>(queryKeys.movies)?.movies, seenUrls.includes('GET /api/movies'), previewBodies[0]]).toEqual([[{ tmdbId: 550, title: 'The Long Harbor' }], true, { templates: true }]);
    const titleSel = must(container.querySelector<HTMLSelectElement>('select[name="title"]'));
    await step(() => { setSel(titleSel, 's900001'); });
    const epSel = must(container.querySelector<HTMLSelectElement>('select[name="episode"]'));
    expect([seenUrls.includes('GET /api/series/10/episodes'), epSel.value]).toEqual([true, '1001']);
    await step(() => { setSel(epSel, '1003'); });
    await step(() => { must(container.querySelector<HTMLButtonElement>('[data-act="test"]')).click(); });
    expect(previewBodies[1]).toMatchObject({ episodeIds: [1003] });
    await step(() => { setInput(must(container.querySelector<HTMLInputElement>('input[name="name"]')), 'Balanced TV'); });
    await step(() => { releasePreview?.(); });
    expect(container.querySelector('[data-results]')?.textContent).toBe('');
    await step(() => { setSel(titleSel, 'm550'); });
    await step(() => { must(container.querySelector<HTMLButtonElement>('[data-act="test"]')).click(); });
    expect(previewBodies[2]).toMatchObject({ tmdb: 550, ladder: { name: 'Balanced TV' } });
    await step(() => { must(container.querySelector<HTMLFormElement>('#f-profile')).requestSubmit(); });
    expect(putBodies[0]).toMatchObject({ rename_ladder: ['1080p Balanced', 'Balanced TV'], settings: { quality_ladder: 'Balanced TV', movie_quality_ladder: 'Balanced TV' } });
    expect(changedSet(putBodies[0])).toEqual(new Set(['quality_ladders', 'scoring_rules', 'settings', 'service_defaults', 'series:900001']));
    putConflict = true;
    await step(() => { must(container.querySelector<HTMLButtonElement>('[data-act="delete"]')).click(); });
    await clickDeleteConfirm();
    expect(putBodies[1]).toMatchObject({ rename_ladder: ['1080p Balanced', ''], settings: { quality_ladder: '', movie_quality_ladder: '' } });
    expect([changedSet(putBodies[1]), container.querySelector('[data-refused]')?.textContent.includes('Profile edited elsewhere'), container.querySelector('[data-reload]') !== null]).toEqual([new Set(['quality_ladders', 'scoring_rules', 'settings', 'service_defaults', 'series:900001']), true, true]);
  });
});
