import { QueryClient, notifyManager } from '@tanstack/react-query';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { HttpError, PayloadValidationError, type ConfigSnapshot, type UiConfigPayload } from '../api/index';
import { AppRuntimeProvider, createAppRuntime } from '../app/AppRuntimeContext';
import { isConfigConflictError, queryKeys, useConfigUnit, type UseConfigUnitOptions, type UseConfigUnitResult } from './index';

const jsonRes = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const textRes = (body: string, status: number, statusText = '') => new Response(body, { status, statusText, headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
const urlOf = (input: RequestInfo | URL) => (typeof input === 'string' ? input : input instanceof URL ? input.href : input.url);
const jsonBody = (init?: RequestInit) => JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as Record<string, unknown>;

const makeConfig = (overrides: Partial<ConfigSnapshot> = {}): ConfigSnapshot => ({
  versions: { settings: 'v1', defaults: 'd1', service_defaults: 'sd1', notifications: 'n1', quality_ladders: 'ql1', 'series:42': 's42-1' },
  settings: { audio_accept: 'en', backup_every_days: 7, quality_ladder: 'Main', custom_yaml_key: 'keep-me' },
  defaults: { retries: 3, keep_temp: true },
  service_defaults: { ATVP: { ladder: 'Main', options: { quality: '1080p' } } },
  series: { '42': { managed: true, ladder: 'Main', title: 'Severance' } },
  notifications: { targets: [{ url: 'https://ntfy.sh/demo' }], success: true },
  quality_ladders: [{ name: 'Main', steps: [{ codec: 'HEVC', min: 1080 }] }],
  ...overrides,
});
const makeUiConfig = (config: ConfigSnapshot = makeConfig()): UiConfigPayload => ({
  config, backups: { saved: [] }, dl_options: [], services: ['ATVP'], service_names: { ATVP: 'Apple TV+' },
});

async function mountUnit<TDraft = undefined>(fetchImpl: typeof fetch, options?: UseConfigUnitOptions<TDraft>, queryClient?: QueryClient) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('EventSource', class { onmessage: unknown = null; onerror: unknown = null; close = vi.fn(); });
  notifyManager.setBatchNotifyFunction((cb) => { act(cb); });
  const runtime = createAppRuntime(queryClient ? { fetchImpl, queryClient } : { fetchImpl });
  runtime.session.enterApp();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  onTestFinished(() => {
    act(() => { root.unmount(); });
    runtime.dispose();
    container.remove();
    notifyManager.setBatchNotifyFunction((cb) => { cb(); });
    vi.unstubAllGlobals();
  });
  let latest: UseConfigUnitResult<TDraft> | null = null;
  function Harness({ opts }: { opts: UseConfigUnitOptions<TDraft> | undefined }) {
    latest = useConfigUnit(runtime, opts);
    return createElement('output', { 'data-dirty': String(latest.isDirty), 'data-conflict': String(latest.isConflict) });
  }
  const flush = () => act(async () => { await new Promise<void>((r) => { setTimeout(r, 0); }); });
  const render = async (show: boolean, nextOptions = options) => {
    await act(async () => {
      root.render(createElement(AppRuntimeProvider, { runtime, autoBoot: false, children: show ? createElement(Harness, { opts: nextOptions }) : null }));
      await new Promise<void>((r) => { setTimeout(r, 0); });
    });
    if (show) await vi.waitFor(() => { expect(latest?.isFetching).toBe(false); });
  };
  await render(true);
  return {
    runtime, flush,
    unit: (): UseConfigUnitResult<TDraft> => { if (!latest) throw new Error('Harness did not render'); return latest; },
    remount: async (nextOptions = options) => { await render(false, nextOptions); await render(true, nextOptions); },
  };
}

describe('useConfigUnit', () => {
  it('loads typed /api/ui/config, refetches on remount and configRestored(), and surfaces validation errors', async () => {
    let gets = 0;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input) => {
      if (urlOf(input) !== '/api/ui/config') return Promise.resolve(jsonRes({}));
      gets += 1;
      if (gets === 1) return Promise.resolve(jsonRes({ config: { versions: { settings: 123 } } }));
      return Promise.resolve(jsonRes(makeUiConfig(makeConfig({ versions: { settings: `v${String(gets)}` }, settings: { audio_accept: gets === 2 ? 'en' : gets === 3 ? 'fr' : 'it' } }))));
    });
    const h = await mountUnit(fetchMock, { fromConfig: (p) => String(p.config.settings?.audio_accept ?? '') });
    expect(h.unit().loadError).toBeInstanceOf(PayloadValidationError);
    await act(async () => { await h.unit().refetch(); });
    await h.flush();
    expect([h.unit().loadError, h.unit().data?.service_names['ATVP'], h.unit().config?.versions['settings'], h.unit().draft]).toEqual([null, 'Apple TV+', 'v2', 'en']);
    await h.remount();
    expect([gets, h.unit().config?.versions['settings'], h.unit().draft]).toEqual([3, 'v3', 'fr']);
    act(() => { h.runtime.configRestored(); });
    await h.flush();
    expect([gets, h.unit().draft]).toEqual([4, 'it']);
  });

  it('executes single-unit and atomic multi-unit saves with password and rename_ladder extras', async () => {
    const putBodies: Array<Record<string, unknown>> = [];
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input, init) => {
      if (urlOf(input) === '/api/ui/config' && init?.method === 'PUT') {
        putBodies.push(jsonBody(init));
        if (putBodies.length === 1) return Promise.resolve(jsonRes(makeConfig({ versions: { settings: 'v2', defaults: 'd1', quality_ladders: 'ql1', 'series:42': 's42-1' }, settings: { audio_accept: 'ja', backup_every_days: 7, quality_ladder: 'Main', custom_yaml_key: 'keep-me' } })));
        return Promise.resolve(jsonRes(makeConfig({ versions: { settings: 'v3', defaults: 'd2', quality_ladders: 'ql2', 'series:42': 's42-2' }, settings: { quality_ladder: '4K', audio_accept: 'ja', custom_yaml_key: 'keep-me' }, defaults: { retries: 5 }, quality_ladders: [{ name: '4K', steps: [{ codec: 'HEVC', min: 2160 }] }], series: { '42': { managed: true, ladder: '4K', title: 'Severance' } } })));
      }
      return Promise.resolve(urlOf(input) === '/api/ui/config' ? jsonRes(makeUiConfig()) : jsonRes({}));
    });
    const h = await mountUnit(fetchMock, { fromConfig: (p) => String(p.config.settings?.audio_accept ?? '') });
    act(() => { h.unit().edit('ja'); });
    await act(async () => { await h.unit().save({ unit: 'settings', edits: { audio_accept: 'ja' }, extra: { password: 'pw' } }); });
    await h.flush();
    expect(putBodies[0]).toEqual({ changed: ['settings'], base: makeConfig().versions, password: 'pw', settings: { audio_accept: 'ja', backup_every_days: 7, quality_ladder: 'Main', custom_yaml_key: 'keep-me' } });
    expect([h.unit().isDirty, h.runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['settings']]).toEqual([false, 'v2']);

    await act(async () => {
      await h.unit().save({
        units: { defaults: { retries: 5 }, quality_ladders: [{ name: '4K', steps: [{ codec: 'HEVC', min: 2160 }] }], settings: { quality_ladder: '4K' }, 'series:42': { ladder: '4K' } },
        extra: { rename_ladder: ['Main', '4K'] },
      });
    });
    await h.flush();
    expect(putBodies).toHaveLength(2);
    expect(putBodies[1]).toEqual({
      changed: ['defaults', 'quality_ladders', 'settings', 'series:42'],
      base: { settings: 'v2', defaults: 'd1', quality_ladders: 'ql1', 'series:42': 's42-1' },
      rename_ladder: ['Main', '4K'], defaults: { retries: 5 },
      quality_ladders: [{ name: '4K', steps: [{ codec: 'HEVC', min: 2160 }] }],
      settings: { audio_accept: 'ja', backup_every_days: 7, quality_ladder: '4K', custom_yaml_key: 'keep-me' },
      series: { '42': { managed: true, ladder: '4K', title: 'Severance' } },
    });
    expect(h.unit().config?.versions['quality_ladders']).toBe('ql2');
  });

  it('preserves in-flight edits across save settlement, supports markDirty/preserveDraft/resetDraft, and uses fresh versions next', async () => {
    let resolveFirst!: (res: Response) => void;
    const putBodies: Array<Record<string, unknown>> = [];
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input, init) => {
      if (urlOf(input) === '/api/ui/config' && init?.method === 'PUT') {
        putBodies.push(jsonBody(init));
        if (putBodies.length === 1) return new Promise<Response>((r) => { resolveFirst = r; });
        return Promise.resolve(jsonRes(makeConfig({ versions: { settings: `v${String(putBodies.length + 1)}` }, settings: { audio_accept: 'de', subs_accept: 'en' } })));
      }
      return Promise.resolve(urlOf(input) === '/api/ui/config' ? jsonRes(makeUiConfig()) : jsonRes({}));
    });
    const h = await mountUnit(fetchMock, { fromConfig: (p) => ({ audio: String(p.config.settings?.audio_accept ?? ''), subs: String(p.config.settings?.subs_accept ?? '') }) });
    act(() => { h.unit().edit((cur) => ({ ...cur, audio: 'fr' })); });
    let firstSave!: Promise<ConfigSnapshot>;
    act(() => { firstSave = h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } }); });
    await h.flush();
    expect([putBodies.length, h.unit().isSaving]).toEqual([1, true]);

    act(() => { h.unit().edit((cur) => ({ ...cur, audio: 'de', subs: 'en' })); });
    await act(async () => { resolveFirst(jsonRes(makeConfig({ versions: { settings: 'v2' }, settings: { audio_accept: 'fr' } }))); await firstSave; });
    await h.flush();
    expect([h.unit().config?.versions['settings'], h.unit().draft, h.unit().isDirty]).toEqual(['v2', { audio: 'de', subs: 'en' }, true]);

    await act(async () => { await h.unit().save({ unit: 'notifications', edits: { targets: [] }, preserveDraft: true }); });
    await h.flush();
    expect([putBodies[1]?.['base'], h.unit().draft, h.unit().isDirty]).toEqual([{ settings: 'v2' }, { audio: 'de', subs: 'en' }, true]);

    await act(async () => { await h.unit().save({ unit: 'settings', edits: { audio_accept: 'de', subs_accept: 'en' } }); });
    await h.flush();
    expect(h.unit().isDirty).toBe(false);
    act(() => { h.unit().markDirty(); });
    expect(h.unit().isDirty).toBe(true);
    act(() => { h.unit().resetDraft(); });
    expect(h.unit().isDirty).toBe(false);
  });

  it('exposes consistent isConflict for any HTTP 409 wording and false for non-409 responses', async () => {
    const replies = [
      textRes('Version mismatch in settings', 409, 'Conflict'),
      textRes('', 409, 'Conflict'),
      textRes('These settings were changed elsewhere since this page was loaded.', 400, 'Bad Request'),
      jsonRes(makeConfig({ versions: { settings: 'v2' }, settings: { audio_accept: 'es' } })),
    ];
    let puts = 0;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input, init) => {
      if (urlOf(input) === '/api/ui/config' && init?.method === 'PUT') { puts += 1; return Promise.resolve(replies[puts - 1] ?? jsonRes(makeConfig())); }
      return Promise.resolve(urlOf(input) === '/api/ui/config' ? jsonRes(makeUiConfig()) : jsonRes({}));
    });
    const h = await mountUnit(fetchMock, { fromConfig: (p) => String(p.config.settings?.audio_accept ?? '') });
    act(() => { h.unit().edit('es'); });
    for (const [n, conflict, msg] of [[1, true, 'Version mismatch in settings'], [2, true, '409 Conflict'], [3, false, 'These settings were changed elsewhere since this page was loaded.']] as const) {
      await act(async () => { await expect(h.unit().save({ unit: 'settings', edits: { audio_accept: 'es' } })).rejects.toThrow(HttpError); });
      await h.flush();
      expect([puts, h.unit().isConflict, isConfigConflictError(h.unit().saveError), h.unit().saveError?.message, h.unit().draft, h.unit().isDirty]).toEqual([n, conflict, conflict, msg, 'es', true]);
    }
    act(() => { h.unit().clearSaveError(); });
    await h.flush();
    expect([h.unit().saveError, h.unit().isConflict]).toEqual([null, false]);
    await act(async () => { await h.unit().save({ unit: 'settings', edits: { audio_accept: 'es' } }); });
    await h.flush();
    expect([puts, h.unit().isConflict, h.unit().isDirty]).toEqual([4, false, false]);
  });

  it('enforces staleTime:0, refetchOnMount:always, retry:false, enabled:false, and pre-load guard over QueryClient defaults', async () => {
    let gets = 0, puts = 0;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input, init) => {
      if (urlOf(input) === '/api/ui/config' && init?.method === 'PUT') { puts += 1; return Promise.resolve(jsonRes({ error: 'stale' }, 409)); }
      if (urlOf(input) === '/api/ui/config') { gets += 1; return Promise.resolve(jsonRes(makeUiConfig(makeConfig({ versions: { settings: `v${String(gets)}` } })))); }
      return Promise.resolve(jsonRes({}));
    });
    const cachingClient = new QueryClient({ defaultOptions: { queries: { staleTime: 60_000, refetchOnMount: false }, mutations: { retry: 2 } } });
    const h = await mountUnit(fetchMock, { enabled: false }, cachingClient);
    expect(gets).toBe(0);
    await expect(h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } })).rejects.toThrow('Config has not loaded yet.');
    expect(puts).toBe(0);
    await h.remount({});
    expect([gets, h.unit().config?.versions['settings']]).toEqual([1, 'v1']);
    await h.remount({});
    expect([gets, h.unit().config?.versions['settings']]).toEqual([2, 'v2']);
    await act(async () => { await expect(h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } })).rejects.toThrow(HttpError); });
    await h.flush();
    expect([puts, h.unit().isConflict, isConfigConflictError(new Error('409')), isConfigConflictError(new HttpError('err', 500))]).toEqual([1, true, false, false]);
  });

  it('keeps draft dirty when an earlier overlapping save settles first or markDirty fires in flight', async () => {
    const pending: Array<(res: Response) => void> = [];
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input, init) => {
      if (urlOf(input) === '/api/ui/config' && init?.method === 'PUT') return new Promise<Response>((r) => { pending.push(r); });
      return Promise.resolve(urlOf(input) === '/api/ui/config' ? jsonRes(makeUiConfig()) : jsonRes({}));
    });
    const h = await mountUnit(fetchMock, { fromConfig: (p) => String(p.config.settings?.audio_accept ?? '') });
    act(() => { h.unit().edit('fr'); });
    let s1!: Promise<ConfigSnapshot>, s2!: Promise<ConfigSnapshot>, s3!: Promise<ConfigSnapshot>;
    act(() => { s1 = h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } }); s2 = h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } }); });
    await h.flush();
    await act(async () => { pending[0]?.(jsonRes(makeConfig({ versions: { settings: 'v2' }, settings: { audio_accept: 'fr' } }))); await s1; });
    await h.flush();
    expect([h.unit().isDirty, h.unit().draft]).toEqual([true, 'fr']);
    await act(async () => { pending[1]?.(textRes('conflict', 409, 'Conflict')); await expect(s2).rejects.toThrow(HttpError); });
    await h.flush();
    expect([h.unit().isConflict, h.unit().isDirty, h.unit().draft]).toEqual([true, true, 'fr']);
    act(() => { s3 = h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } }); });
    await h.flush();
    act(() => { h.unit().markDirty(); });
    await act(async () => { pending[2]?.(jsonRes(makeConfig({ versions: { settings: 'v3' }, settings: { audio_accept: 'fr' } }))); await s3; });
    await h.flush();
    expect(h.unit().isDirty).toBe(true);
  });
});
