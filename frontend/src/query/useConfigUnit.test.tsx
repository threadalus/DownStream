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
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>((r) => { resolve = r; }); return { promise, resolve }; };

const makeConfig = (overrides: Partial<ConfigSnapshot> = {}): ConfigSnapshot => ({
  versions: { settings: 'v1', defaults: 'd1', service_defaults: 'sd1', notifications: 'n1', quality_ladders: 'ql1', 'series:42': 's42-1' },
  settings: { audio_accept: 'en', backup_every_days: 7, quality_ladder: 'Main', custom_yaml_key: 'keep-me' },
  defaults: { retries: 3, keep_temp: true }, service_defaults: { ATVP: { ladder: 'Main', options: { quality: '1080p' } } },
  series: { '42': { managed: true, ladder: 'Main', title: 'Severance' } }, notifications: { targets: [{ url: 'https://ntfy.sh/demo' }], success: true },
  quality_ladders: [{ name: 'Main', steps: [{ codec: 'HEVC', min: 1080 }] }], ...overrides,
});
const makeUiConfig = (config: ConfigSnapshot = makeConfig()): UiConfigPayload => ({ config, backups: { saved: [] }, dl_options: [], services: ['ATVP'], service_names: { ATVP: 'Apple TV+' } });
const audioCfg = (ver: string, audio: string, extra?: Partial<ConfigSnapshot>) => makeConfig({ versions: { settings: ver }, settings: { audio_accept: audio }, ...extra });
const audioFrom = (p: UiConfigPayload) => String(p.config.settings?.audio_accept ?? '');
const mockConfigFetch = (handlers: { get?: (init?: RequestInit) => Promise<Response>; put?: (body: Record<string, unknown>, init?: RequestInit) => Promise<Response> }) =>
  vi.fn<typeof fetch>().mockImplementation((input, init) => {
    if (urlOf(input) !== '/api/ui/config') return Promise.resolve(jsonRes({}));
    if (init?.method === 'PUT') return handlers.put ? handlers.put(jsonBody(init), init) : Promise.resolve(jsonRes(makeConfig()));
    return handlers.get ? handlers.get(init) : Promise.resolve(jsonRes(makeUiConfig()));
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
  onTestFinished(() => { act(() => { root.unmount(); }); runtime.dispose(); container.remove(); notifyManager.setBatchNotifyFunction((cb) => { cb(); }); vi.unstubAllGlobals(); });
  let latest: UseConfigUnitResult<TDraft> | null = null;
  function Harness({ opts }: { opts: UseConfigUnitOptions<TDraft> | undefined }) {
    latest = useConfigUnit(runtime, opts);
    return createElement('output', { 'data-dirty': String(latest.isDirty), 'data-conflict': String(latest.isConflict) });
  }
  const flush = () => act(async () => { await new Promise<void>((r) => { setTimeout(r, 0); }); });
  const render = async (show: boolean, nextOptions = options) => {
    await act(async () => { root.render(createElement(AppRuntimeProvider, { runtime, autoBoot: false, children: show ? createElement(Harness, { opts: nextOptions }) : null })); await new Promise<void>((r) => { setTimeout(r, 0); }); });
    if (show) await vi.waitFor(() => { expect(latest?.isFetching).toBe(false); });
  };
  await render(true);
  return {
    runtime, flush, unit: (): UseConfigUnitResult<TDraft> => { if (!latest) throw new Error('Harness did not render'); return latest; },
    remount: async (nextOptions = options) => { await render(false, nextOptions); await render(true, nextOptions); },
    run: async (fn: () => unknown) => { await act(async () => { await fn(); }); await flush(); },
    start: <T,>(fn: () => T): T => { let out!: T; act(() => { out = fn(); }); return out; },
  };
}

describe('useConfigUnit', () => {
  it('loads typed /api/ui/config, refetches on remount and configRestored(), and surfaces validation errors', async () => {
    let gets = 0;
    const h = await mountUnit(mockConfigFetch({ get: () => Promise.resolve(jsonRes(++gets === 1 ? { config: { versions: { settings: 123 } } } : makeUiConfig(audioCfg(`v${String(gets)}`, gets === 2 ? 'en' : gets === 3 ? 'fr' : 'it')))) }), { fromConfig: audioFrom });
    expect(h.unit().loadError).toBeInstanceOf(PayloadValidationError);
    await h.run(() => h.unit().refetch());
    expect([h.unit().loadError, h.unit().data?.service_names['ATVP'], h.unit().config?.versions['settings'], h.unit().draft]).toEqual([null, 'Apple TV+', 'v2', 'en']);
    await h.remount(); expect([gets, h.unit().config?.versions['settings'], h.unit().draft]).toEqual([3, 'v3', 'fr']);
    await h.run(() => { h.runtime.configRestored(); }); expect([gets, h.unit().draft]).toEqual([4, 'it']);
  });

  it('executes single-unit and atomic multi-unit saves with password and rename_ladder extras', async () => {
    const putBodies: Array<Record<string, unknown>> = [];
    const ladder4k = [{ name: '4K', steps: [{ codec: 'HEVC', min: 2160 }] }];
    const h = await mountUnit(mockConfigFetch({
      put: (body) => {
        putBodies.push(body);
        if (putBodies.length === 1) return Promise.resolve(jsonRes(makeConfig({ versions: { settings: 'v2', defaults: 'd1', quality_ladders: 'ql1', 'series:42': 's42-1' }, settings: { audio_accept: 'ja', backup_every_days: 7, quality_ladder: 'Main', custom_yaml_key: 'keep-me' } })));
        return Promise.resolve(jsonRes(makeConfig({ versions: { settings: 'v3', defaults: 'd2', quality_ladders: 'ql2', 'series:42': 's42-2' }, settings: { quality_ladder: '4K', audio_accept: 'ja', custom_yaml_key: 'keep-me' }, defaults: { retries: 5 }, quality_ladders: ladder4k, series: { '42': { managed: true, ladder: '4K', title: 'Severance' } } })));
      },
    }), { fromConfig: audioFrom });
    await h.run(() => { h.unit().edit('ja'); return h.unit().save({ unit: 'settings', edits: { audio_accept: 'ja' }, extra: { password: 'pw' } }); });
    expect(putBodies[0]).toEqual({ changed: ['settings'], base: makeConfig().versions, password: 'pw', settings: { audio_accept: 'ja', backup_every_days: 7, quality_ladder: 'Main', custom_yaml_key: 'keep-me' } });
    expect([h.unit().isDirty, h.runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['settings']]).toEqual([false, 'v2']);
    await h.run(() => h.unit().save({ units: { defaults: { retries: 5 }, quality_ladders: ladder4k, settings: { quality_ladder: '4K' }, 'series:42': { ladder: '4K' } }, extra: { rename_ladder: ['Main', '4K'] } }));
    expect(putBodies[1]).toEqual({
      changed: ['defaults', 'quality_ladders', 'settings', 'series:42'], base: { settings: 'v2', defaults: 'd1', quality_ladders: 'ql1', 'series:42': 's42-1' },
      rename_ladder: ['Main', '4K'], defaults: { retries: 5 }, quality_ladders: ladder4k,
      settings: { audio_accept: 'ja', backup_every_days: 7, quality_ladder: '4K', custom_yaml_key: 'keep-me' }, series: { '42': { managed: true, ladder: '4K', title: 'Severance' } },
    });
    expect(h.unit().config?.versions['quality_ladders']).toBe('ql2');
  });

  it('preserves in-flight edits across save settlement, supports markDirty/preserveDraft/resetDraft, and uses fresh versions next', async () => {
    const firstPut = deferred<Response>();
    const putBodies: Array<Record<string, unknown>> = [];
    const h = await mountUnit(mockConfigFetch({
      put: (body) => { putBodies.push(body); return putBodies.length === 1 ? firstPut.promise : Promise.resolve(jsonRes(makeConfig({ versions: { settings: `v${String(putBodies.length + 1)}` }, settings: { audio_accept: 'de', subs_accept: 'en' } }))); },
    }), { fromConfig: (p) => ({ audio: audioFrom(p), subs: String(p.config.settings?.subs_accept ?? '') }) });
    const firstSave = h.start(() => { h.unit().edit((cur) => ({ ...cur, audio: 'fr' })); return h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } }); });
    await h.flush();
    expect([putBodies.length, h.unit().isSaving]).toEqual([1, true]);
    act(() => { h.unit().edit((cur) => ({ ...cur, audio: 'de', subs: 'en' })); });
    await h.run(() => { firstPut.resolve(jsonRes(audioCfg('v2', 'fr'))); return firstSave; });
    expect([h.unit().config?.versions['settings'], h.unit().draft, h.unit().isDirty]).toEqual(['v2', { audio: 'de', subs: 'en' }, true]);
    act(() => { h.unit().edit((cur) => cur); });
    expect(h.unit().draft).toEqual({ audio: 'de', subs: 'en' });
    await h.run(() => h.unit().save({ unit: 'notifications', edits: { targets: [] }, preserveDraft: true }));
    expect([putBodies[1]?.['base'], h.unit().draft, h.unit().isDirty]).toEqual([{ settings: 'v2' }, { audio: 'de', subs: 'en' }, true]);
    await h.run(() => h.unit().save({ unit: 'settings', edits: { audio_accept: 'de', subs_accept: 'en' } }));
    expect(h.unit().isDirty).toBe(false);
    act(() => { h.unit().markDirty(); }); expect(h.unit().isDirty).toBe(true);
    act(() => { h.unit().edit((cur) => ({ ...cur, audio: 'pt' })); });
    expect([h.unit().draft, h.unit().isDirty]).toEqual([{ audio: 'pt', subs: 'en' }, true]);
    act(() => { h.unit().resetDraft(); });
    expect([h.unit().draft, h.unit().isDirty]).toEqual([{ audio: 'de', subs: 'en' }, false]);
  });

  it('exposes consistent isConflict for any HTTP 409 wording and false for non-409 responses', async () => {
    const replies = [textRes('Version mismatch in settings', 409, 'Conflict'), textRes('', 409, 'Conflict'), textRes('These settings were changed elsewhere since this page was loaded.', 400, 'Bad Request'), jsonRes(audioCfg('v2', 'es'))];
    let puts = 0;
    const h = await mountUnit(mockConfigFetch({ put: () => Promise.resolve(replies[puts++] ?? jsonRes(makeConfig())) }), { fromConfig: audioFrom });
    act(() => { h.unit().edit('es'); });
    for (const [n, conflict, msg] of [[1, true, 'Version mismatch in settings'], [2, true, '409 Conflict'], [3, false, 'These settings were changed elsewhere since this page was loaded.']] as const) {
      await h.run(() => expect(h.unit().save({ unit: 'settings', edits: { audio_accept: 'es' } })).rejects.toThrow(HttpError));
      expect([puts, h.unit().isConflict, isConfigConflictError(h.unit().saveError), h.unit().saveError?.message, h.unit().draft, h.unit().isDirty]).toEqual([n, conflict, conflict, msg, 'es', true]);
    }
    await h.run(() => { h.unit().clearSaveError(); });
    expect([h.unit().saveError, h.unit().isConflict]).toEqual([null, false]);
    await h.run(() => h.unit().save({ unit: 'settings', edits: { audio_accept: 'es' } }));
    expect([puts, h.unit().isConflict, h.unit().isDirty]).toEqual([4, false, false]);
  });

  it('enforces staleTime:0, refetchOnMount:always, retry:false, enabled:false, and pre-load guard over QueryClient defaults', async () => {
    let gets = 0, puts = 0;
    const cachingClient = new QueryClient({ defaultOptions: { queries: { staleTime: 60_000, refetchOnMount: false }, mutations: { retry: 2 } } });
    const h = await mountUnit(mockConfigFetch({
      get: () => Promise.resolve(jsonRes(makeUiConfig(audioCfg(`v${String(++gets)}`, 'en')))),
      put: () => { puts += 1; return Promise.resolve(jsonRes({ error: 'stale' }, 409)); },
    }), { enabled: false }, cachingClient);
    expect(gets).toBe(0);
    act(() => { expect(() => { h.unit().edit((cur) => cur); }).toThrow('Cannot apply draft updater before config has loaded.'); });
    expect(h.unit().isDirty).toBe(false);
    await h.run(() => expect(h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } })).rejects.toThrow('Config has not loaded yet.'));
    expect(puts).toBe(0);
    await h.remount({}); expect([gets, h.unit().config?.versions['settings']]).toEqual([1, 'v1']);
    await h.remount({}); expect([gets, h.unit().config?.versions['settings']]).toEqual([2, 'v2']);
    await h.run(() => expect(h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } })).rejects.toThrow(HttpError));
    expect([puts, h.unit().isConflict, isConfigConflictError(new Error('409')), isConfigConflictError(new HttpError('err', 500))]).toEqual([1, true, false, false]);
  });

  it('serializes overlapping saves with chained base versions, keeps isSaving true until all settle, and honors markDirty', async () => {
    const pending: Array<ReturnType<typeof deferred<Response>>> = [];
    const putBodies: Array<Record<string, unknown>> = [];
    const h = await mountUnit(mockConfigFetch({ put: (body) => { putBodies.push(body); const d = deferred<Response>(); pending.push(d); return d.promise; } }), { fromConfig: audioFrom });
    const explicitBase = makeConfig({ versions: { settings: 'explicit-v0' } });
    const [s1, s2] = h.start(() => { h.unit().edit('fr'); return [h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } }), h.unit().save({ unit: 'notifications', edits: { targets: [] } })] as const; });
    await h.flush(); expect([putBodies.length, h.unit().isSaving]).toEqual([1, true]);
    await h.run(() => { pending[0]?.resolve(jsonRes(makeConfig({ versions: { settings: 'v2', notifications: 'n2' }, settings: { audio_accept: 'fr' } }))); return s1; });
    expect([putBodies.length, putBodies[1]?.['base'], h.unit().isSaving, h.unit().isDirty, h.unit().draft]).toEqual([2, { settings: 'v2', notifications: 'n2' }, true, true, 'fr']);
    await h.run(() => { pending[1]?.resolve(textRes('conflict', 409, 'Conflict')); return expect(s2).rejects.toThrow(HttpError); });
    expect([h.unit().isSaving, h.unit().isConflict, h.unit().isDirty]).toEqual([false, true, true]);
    const [s3, s4] = h.start(() => [h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' }, config: explicitBase }), h.unit().save({ unit: 'settings', edits: { audio_accept: 'fr' } })] as const);
    await h.flush(); expect([putBodies.length, putBodies[2]?.['base'], h.unit().isSaving]).toEqual([3, explicitBase.versions, true]);
    await h.run(() => { pending[2]?.resolve(textRes('conflict', 409, 'Conflict')); return expect(s3).rejects.toThrow(HttpError); });
    expect([putBodies.length, h.unit().isSaving]).toEqual([4, true]);
    act(() => { h.unit().markDirty(); });
    await h.run(() => { pending[3]?.resolve(jsonRes(audioCfg('v3', 'fr'))); return s4; });
    expect([h.unit().isSaving, h.unit().isDirty]).toEqual([false, true]);
  });

  it('prevents pending GET /api/ui/config from reverting a saved snapshot without cancelling configRestored()', async () => {
    let gets = 0, staleAborted = false, inFlightAborted = false;
    const staleGet = deferred<Response>(), midGet = deferred<Response>(), put = deferred<Response>();
    const h = await mountUnit(mockConfigFetch({
      get: (init) => {
        gets += 1;
        if (gets === 1) return Promise.resolve(jsonRes(makeUiConfig()));
        if (gets === 2) { init?.signal?.addEventListener('abort', () => { staleAborted = true; }); return staleGet.promise; }
        if (gets === 3) { init?.signal?.addEventListener('abort', () => { inFlightAborted = true; }); return midGet.promise; }
        return Promise.resolve(jsonRes(makeUiConfig(audioCfg('v9', 'restored'))));
      },
      put: () => put.promise,
    }), { fromConfig: audioFrom });
    const r1 = h.start(() => h.unit().refetch()); await h.flush();
    const saveP = h.start(() => { h.unit().edit('ja'); return h.unit().save({ unit: 'settings', edits: { audio_accept: 'ja' } }); }); await h.flush();
    expect(staleAborted).toBe(true);
    const r2 = h.start(() => h.unit().refetch()); await h.flush();
    await h.run(() => { put.resolve(jsonRes(audioCfg('v2', 'ja'))); return saveP; }); expect(inFlightAborted).toBe(true);
    await h.run(() => { staleGet.resolve(jsonRes(makeUiConfig())); midGet.resolve(jsonRes(makeUiConfig())); return Promise.allSettled([r1, r2]); });
    expect([h.unit().config?.versions['settings'], h.unit().draft, h.unit().loadError, h.unit().isDirty]).toEqual(['v2', 'ja', null, false]);
    act(() => { h.runtime.configRestored(); }); await vi.waitFor(() => { expect(h.unit().config?.versions['settings']).toBe('v9'); });
    expect([gets, h.unit().draft]).toEqual([4, 'restored']);
  });

  it('clears dirty drafts and save errors on configRestored() and resetSession(), ignoring late pre-reset saves', async () => {
    let gets = 0, puts = 0;
    const pending: Array<ReturnType<typeof deferred<Response>>> = [];
    const h = await mountUnit(mockConfigFetch({
      get: () => Promise.resolve(jsonRes(makeUiConfig(audioCfg(`v${String(++gets)}`, gets === 1 ? 'en' : gets === 2 ? 'restored' : 'new-session')))),
      put: () => { puts += 1; if (puts === 1) return Promise.resolve(textRes('conflict', 409, 'Conflict')); const d = deferred<Response>(); pending.push(d); return d.promise; },
    }), { fromConfig: audioFrom });
    await h.run(() => { h.unit().edit('stale-1'); return expect(h.unit().save({ unit: 'settings', edits: { audio_accept: 'stale-1' } })).rejects.toThrow(HttpError); });
    const s1 = h.start(() => h.unit().save({ unit: 'settings', edits: { audio_accept: 'stale-1' } })); await h.flush();
    act(() => { h.runtime.configRestored(); }); await vi.waitFor(() => { expect(h.unit().config?.versions['settings']).toBe('v2'); });
    expect([h.unit().isDirty, h.unit().draft, h.unit().saveError, h.unit().isConflict]).toEqual([false, 'restored', null, false]);
    act(() => { h.unit().edit('post-restore'); });
    await h.run(() => { pending[0]?.resolve(jsonRes(audioCfg('v-old', 'stale-1'))); return s1; });
    expect([h.unit().config?.versions['settings'], h.unit().draft, h.unit().isDirty]).toEqual(['v2', 'post-restore', true]);
    const [s2, queued] = h.start(() => [h.unit().save({ unit: 'settings', edits: { audio_accept: 'post-restore' } }), h.unit().save({ unit: 'notifications', edits: { targets: [] } })] as const);
    await h.flush(); await act(async () => { await h.runtime.resetSession(); });
    await vi.waitFor(() => { expect(h.unit().draft).toBe('new-session'); });
    expect([h.unit().isDirty, h.unit().saveError, h.unit().isConflict]).toEqual([false, null, false]);
    await h.run(async () => { pending[1]?.resolve(textRes('conflict', 409, 'Conflict')); await expect(s2).rejects.toThrow(HttpError); await expect(queued).rejects.toThrow('Save cancelled by config reset.'); });
    expect([puts, h.unit().saveError, h.unit().isConflict, h.unit().isSaving]).toEqual([3, null, false, false]);
  });

  it('throws synchronously on pre-load edit(fn) without marking dirty and composes same-tick edits across resets', async () => {
    let gets = 0;
    const put = deferred<Response>();
    const h = await mountUnit<string>(mockConfigFetch({
      get: () => Promise.resolve(jsonRes(makeUiConfig(audioCfg(++gets === 1 ? 'v1' : 'v3', gets === 1 ? 'en' : 'restored')))),
      put: () => put.promise,
    }), { enabled: false, fromConfig: audioFrom });
    act(() => {
      expect(() => { h.unit().edit((cur) => `${cur}-next`); }).toThrow('Cannot apply draft updater before config has loaded.');
    });
    expect([h.unit().isDirty, h.unit().draft]).toEqual([false, undefined]);
    act(() => {
      h.unit().edit('fr');
      h.unit().edit((cur) => `${cur}-ca`);
    });
    expect([h.unit().isDirty, h.unit().draft]).toEqual([true, 'fr-ca']);
    act(() => {
      h.unit().resetDraft();
      expect(() => { h.unit().edit((cur) => `${cur}-after-reset`); }).toThrow('Cannot apply draft updater before config has loaded.');
    });
    expect([h.unit().isDirty, h.unit().draft]).toEqual([false, undefined]);
    await h.remount({ fromConfig: audioFrom });
    expect(h.unit().draft).toBe('en');
    act(() => {
      h.unit().edit('de');
      h.unit().resetDraft();
      h.unit().edit((cur) => `${cur}-server`);
    });
    expect([h.unit().isDirty, h.unit().draft]).toEqual([true, 'en-server']);
    const saveP = h.start(() => h.unit().save({ unit: 'settings', edits: { audio_accept: 'saved' } }));
    await h.flush();
    act(() => {
      expect(() => { h.unit().edit(() => { throw new Error('updater failed'); }); }).toThrow('updater failed');
    });
    await h.run(() => { put.resolve(jsonRes(audioCfg('v2', 'saved'))); return saveP; });
    expect([h.unit().isDirty, h.unit().draft]).toEqual([false, 'saved']);
    act(() => { h.unit().edit((cur) => `${cur}-next`); });
    expect(h.unit().draft).toBe('saved-next');
    act(() => { h.runtime.configRestored(); });
    await vi.waitFor(() => { expect(h.unit().config?.versions['settings']).toBe('v3'); });
    act(() => { h.unit().edit((cur) => `${cur}-after-restore`); });
    expect(h.unit().draft).toBe('restored-after-restore');
  });
});
