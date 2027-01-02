import { QueryObserver, type QueryClient, type QueryKey } from '@tanstack/react-query';
import { RouterContextProvider } from '@tanstack/react-router';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { createAppRouter } from './App';
import { AppRuntimeProvider, createAppRuntime } from './app/AppRuntimeContext';
import { FloatingProgress } from './app/FloatingProgress';
import { queryKeys, uiConfigQueryOptions } from './query/index';

const jsonRes = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
const urlOf = (input: RequestInfo | URL) => (typeof input === 'string' ? input : input instanceof URL ? input.href : input.url);
function stubEventSource() {
  const sources: Array<{ onerror: ((e: Event) => void) | null; close: () => void }> = [];
  vi.stubGlobal('EventSource', class {
    onmessage: unknown = null; onerror: ((e: Event) => void) | null = null; close = vi.fn();
    constructor() { sources.push(this); }
  });
  return () => sources.at(-1) ?? null;
}
function watchKeys(client: QueryClient, entries: ReadonlyArray<readonly [string, QueryKey]>) {
  const calls: Record<string, number> = {};
  const unsubs = entries.map(([name, queryKey]) => {
    calls[name] = 0;
    return new QueryObserver(client, { queryKey, queryFn: () => { calls[name] = (calls[name] ?? 0) + 1; return Promise.resolve({ ok: true }); } }).subscribe(() => {});
  });
  onTestFinished(() => { for (const unsub of unsubs) unsub(); });
  return calls;
}

describe('frontend scaffold', () => {
  it('keeps FloatingProgress Retry from invalidating sign-in exclusive queries while SignInLock is active', async () => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const getSource = stubEventSource();
    const runtime = createAppRuntime({ fetchImpl: vi.fn<typeof fetch>().mockResolvedValue(jsonRes({ running: 0, queued: 0, approvals: [], audio_questions: 0 })) });
    const container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);
    const calls = watchKeys(runtime.queryClient, [['busy', queryKeys.busy], ['auth', queryKeys.services.status('auth')], ['full', queryKeys.services.status('full')], ['def', queryKeys.services.status('default')], ['state', queryKeys.state]]);
    onTestFinished(() => { act(() => { root.unmount(); }); runtime.dispose(); container.remove(); vi.unstubAllGlobals(); });
    runtime.session.enterApp();
    await act(async () => { root.render(createElement(AppRuntimeProvider, { runtime, autoBoot: false, children: createElement(RouterContextProvider, { router: createAppRouter(), children: createElement(FloatingProgress) }) })); await Promise.resolve(); });
    await vi.waitFor(() => { expect(Object.values(calls)).toEqual([1, 1, 1, 1, 1]); expect(runtime.queryClient.isFetching()).toBe(0); });
    act(() => { getSource()?.onerror?.(new Event('error')); });
    const release = runtime.signInLock.begin('ATVP'), retryBtn = container.querySelector<HTMLButtonElement>('[data-live-retry]');
    expect(retryBtn).not.toBeNull();
    await act(async () => { retryBtn?.click(); await Promise.resolve(); });
    await vi.waitFor(() => { expect(calls.state).toBe(2); });
    expect(calls).toEqual({ busy: 1, auth: 1, full: 1, def: 2, state: 2 });
    release();
    await act(async () => { retryBtn?.click(); await Promise.resolve(); });
    await vi.waitFor(() => { expect(calls).toEqual({ busy: 2, auth: 2, full: 2, def: 3, state: 3 }); });
  });

  it('populates queryKeys.busy, cancels/invalidates queryKeys.config on restore, and refreshes active queries on sync completion', async () => {
    stubEventSource();
    let configCalls = 0, firstAborted = false, logCalls = 0, inactive = 0;
    const runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input, init) => {
        const url = urlOf(input);
        if (url === '/api/busy') return Promise.resolve(jsonRes({ running: 1, queued: 2, approvals: [], audio_questions: 0 }));
        if (url === '/api/sync') return Promise.resolve(jsonRes({ running: true }));
        if (url === '/api/log') { logCalls += 1; return Promise.resolve(jsonRes({ running: logCalls === 1, updated: logCalls === 1 ? '2026-12-25T00:01:00Z' : '2026-12-25T00:02:00Z' })); }
        if (url === '/api/ui/config') {
          configCalls += 1;
          if (configCalls === 1) return new Promise<Response>((_res, rej) => { init?.signal?.addEventListener('abort', () => { firstAborted = true; rej(new DOMException('Aborted', 'AbortError')); }); });
          return Promise.resolve(jsonRes({ config: { versions: { settings: 'v2' } }, backups: { saved: [] }, dl_options: [], services: ['ATVP'], service_names: { ATVP: 'Apple TV+' } }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    });
    const calls = watchKeys(runtime.queryClient, [['state', queryKeys.state], ['missing', [...queryKeys.missing, 7]], ['calendar', [...queryKeys.calendar, '2026-12-25']], ['homeMissing', ['home', 'missing', 1]], ['homeCal', ['home', 'calendar', '2026-12-25']], ['searchMissing', ['search', 'missing']], ['searchCal', ['search', '/api/calendar?start=2026-12-25&days=7']], ['homeCdm', ['home', 'cdm']], ['movies', queryKeys.movies], ['runs', queryKeys.runs.list], ['busy', queryKeys.busy]]);
    await runtime.queryClient.query({ queryKey: [...queryKeys.missing, 30], queryFn: () => { inactive += 1; return Promise.resolve({ ok: true }); } });
    onTestFinished(() => { runtime.dispose(); vi.unstubAllGlobals(); });
    await vi.waitFor(() => { expect(Object.values(calls).every((n) => n === 1)).toBe(true); expect(runtime.queryClient.isFetching()).toBe(0); });
    runtime.session.enterApp();
    const busy = await runtime.live.askBusy();
    expect(runtime.queryClient.getQueryData(queryKeys.busy)).toEqual(busy);
    const unsubCfg = new QueryObserver(runtime.queryClient, uiConfigQueryOptions(runtime.http)).subscribe(() => {});
    onTestFinished(() => { unsubCfg(); });
    await vi.waitFor(() => { expect(configCalls).toBe(1); });
    runtime.configRestored();
    await vi.waitFor(() => { expect(firstAborted).toBe(true); expect(configCalls).toBe(2); expect(runtime.queryClient.getQueryData<{ config: { versions: Record<string, string> } }>(queryKeys.config)?.config.versions['settings']).toBe('v2'); });
    const release = runtime.signInLock.begin('ATVP');
    await runtime.sync.triggerSync();
    expect(calls.state).toBe(2);
    await runtime.sync.checkSync();
    await vi.waitFor(() => { expect(calls).toEqual({ state: 3, missing: 2, calendar: 2, homeMissing: 2, homeCal: 2, searchMissing: 2, searchCal: 2, homeCdm: 1, movies: 2, runs: 2, busy: 1 }); });
    expect(inactive).toBe(1);
    expect(runtime.queryClient.getQueryData(queryKeys.syncLog)).toEqual({ running: false, updated: '2026-12-25T00:02:00Z' });
    release();
  });

  it('invalidates calendar views after saving configuration', async () => {
    stubEventSource();
    const config = { versions: {}, series: {} };
    const runtime = createAppRuntime({ fetchImpl: vi.fn<typeof fetch>().mockResolvedValue(jsonRes(config)) });
    onTestFinished(() => { runtime.dispose(); vi.unstubAllGlobals(); });
    runtime.session.enterApp();
    const homeCalendar = ['home', 'calendar', '2026-12-25'] as const;
    const calendar = [...queryKeys.calendar, '2026-12-25'] as const;
    runtime.queryClient.setQueryData(homeCalendar, [{ sxxeyy: 'S01E01' }]);
    runtime.queryClient.setQueryData(calendar, [{ sxxeyy: 'S01E01' }]);

    await runtime.saveConfig(config, 'series:900001', { release_time: '22:00' });

    await vi.waitFor(() => {
      expect(runtime.queryClient.getQueryState(homeCalendar)?.isInvalidated).toBe(true);
      expect(runtime.queryClient.getQueryState(calendar)?.isInvalidated).toBe(true);
    });
  });
});
