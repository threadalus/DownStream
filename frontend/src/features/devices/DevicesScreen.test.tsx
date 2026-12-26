import { useQuery } from '@tanstack/react-query';
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRuntimeProvider, createAppRuntime, type AppRuntime } from '../../app/index';
import { queryKeys } from '../../query/index';
import { ConfirmProvider } from '../../ui/index';
import { DevicesScreen, devicesQueryKeys } from './DevicesScreen';

declare global { var IS_REACT_ACT_ENVIRONMENT: boolean | undefined; }
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const text = (body: string, status: number) => new Response(body, { status, headers: { 'Content-Type': 'text/plain' } });
const urlOf = (input: RequestInfo | URL) => (typeof input === 'string' ? input : input instanceof URL ? input.href : input.url);
const STATE = { config: { versions: { settings: 'v1' }, settings: {} }, series: [], authentication: {}, service_names: { ATVP: 'Apple TV+', DSNP: 'Disney+' }, health: {} };
const makeCdm = () => ({
  folder: '/data/downloader',
  devices: [
    { name: 'pixel_l3', kind: 'Widevine', type: 'Android', level: 'L3', folder: 'WVDs', routable: true, used_by: ['default'], info: { company: 'Google', model: 'Pixel 6' }, test: null as Record<string, unknown> | null },
    { name: 'shield_pr', kind: 'PlayReady', level: 'SL3000', folder: 'PRDs', routable: true, used_by: [], info: { reprovisionable: true, expires: '2028-01-01T00:00:00Z' }, test: null as Record<string, unknown> | null },
  ],
  remote: [{ name: 'vault', type: 'decrypt_labs', label: 'Decrypt Labs', has_secret: true, editable: true, routable: true, used_by: [] }],
  services: ['ATVP', 'DSNP'],
  routes: { default: { widevine: 'pixel_l3', preferred: 'widevine' }, ATVP: { widevine: 'pixel_l3', preferred: 'widevine' } } as Record<string, Record<string, unknown>>,
});

let container: HTMLDivElement;
let root: Root | null = null;
let runtime: AppRuntime | null = null;
const flush = () => act(async () => { for (let i = 0; i < 4; i += 1) await new Promise((r) => setTimeout(r, 0)); });
const mount = (rt: AppRuntime, el: ReactNode) => { act(() => { root = createRoot(container); root.render(<AppRuntimeProvider runtime={rt} autoBoot={false}><ConfirmProvider routeKey="/services/devices">{el}</ConfirmProvider></AppRuntimeProvider>); }); };
const clickBtn = (sel: string, rootEl: ParentNode = container) => { act(() => { rootEl.querySelector<HTMLButtonElement>(sel)?.click(); }); };
const clickDialog = (label: string) => { act(() => { Array.from(document.querySelectorAll<HTMLButtonElement>('dialog button')).find((b) => b.textContent === label)?.click(); }); };

beforeEach(() => {
  vi.stubGlobal('EventSource', class { onmessage = null; onerror = null; close = vi.fn(); });
  document.body.replaceChildren();
  container = document.createElement('div');
  const live = document.createElement('div'); live.id = 'live';
  document.body.append(container, live);
});
afterEach(() => {
  if (root) { const cur = root; root = null; act(() => { cur.unmount(); }); }
  runtime?.dispose(); runtime = null; vi.restoreAllMocks(); vi.unstubAllGlobals();
});

describe('DevicesScreen query and mutation integration', () => {
  it('loads /api/cdm and /api/cdm/routes via useQuery, falls back when routes fail, and invalidates ["home", "cdm"] on every CDM mutation', async () => {
    let cdmState = makeCdm();
    let routesOk = false;
    const posts: string[] = [];
    runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input, init) => {
        const url = urlOf(input);
        if ((init?.method ?? 'GET') === 'POST') posts.push(url);
        if (url === '/api/state') return Promise.resolve(json(STATE));
        if (url === '/api/cdm') return Promise.resolve(json(cdmState));
        if (url === '/api/cdm/routes') return routesOk ? Promise.resolve(json({ routes: cdmState.routes })) : Promise.resolve(text('Routes down', 503));
        if (url === '/api/cdm/route') { cdmState = { ...cdmState, routes: { ...cdmState.routes, ATVP: { playready: 'shield_pr', preferred: 'playready' } } }; return Promise.resolve(json({ routes: cdmState.routes })); }
        if (url === '/api/cdm/choose') { cdmState = { ...cdmState, routes: { default: { widevine: 'pixel_l3' } } }; return Promise.resolve(json(cdmState)); }
        if (url === '/api/cdm/add') { cdmState = { ...cdmState, devices: [...cdmState.devices, { name: 'added_wv', kind: 'Widevine', type: 'Android', level: 'L3', folder: 'WVDs', routable: true, used_by: [], info: { company: '', model: '' }, test: null }] }; return Promise.resolve(json(cdmState)); }
        if (url === '/api/cdm/remote-save') { cdmState = { ...cdmState, remote: [...cdmState.remote, { name: 'labs2', type: 'decrypt_labs', label: 'Decrypt Labs', has_secret: true, editable: true, routable: true, used_by: [] }] }; return Promise.resolve(json(cdmState)); }
        if (url === '/api/cdm/remote-delete') { cdmState = { ...cdmState, remote: [] }; return Promise.resolve(json(cdmState)); }
        if (url === '/api/cdm/reprovision') return Promise.resolve(json({ backup: 'shield_pr.bak', state: cdmState }));
        if (url === '/api/cdm/delete') { cdmState = { ...cdmState, devices: cdmState.devices.filter((d) => d.name !== 'shield_pr') }; return Promise.resolve(json(cdmState)); }
        return Promise.resolve(json({}));
      }),
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.queryClient.setQueryData(devicesQueryKeys.homeCdm, cdmState);
    runtime.session.enterApp();

    const invSpy = vi.spyOn(runtime, 'invalidateQueries');
    const assertInvalidated = (expectedPath: string) => {
      expect(posts).toContain(expectedPath);
      expect(invSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['home', 'cdm'] }));
      expect(invSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: devicesQueryKeys.cdm }));
      expect(invSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: devicesQueryKeys.routes }));
      expect(runtime?.queryClient.getQueryState(['home', 'cdm'])?.isInvalidated).toBe(true);
      invSpy.mockClear(); runtime?.queryClient.setQueryData(devicesQueryKeys.homeCdm, cdmState);
    };

    mount(runtime, <DevicesScreen />); await flush();
    expect(runtime.queryClient.getQueryCache().find({ queryKey: devicesQueryKeys.cdm })?.getObserversCount()).toBeGreaterThan(0);
    expect(runtime.queryClient.getQueryCache().find({ queryKey: devicesQueryKeys.routes })?.getObserversCount()).toBeGreaterThan(0);
    expect(container.querySelector<HTMLSelectElement>('select[data-r-wv="ATVP"]')?.value).toBe('pixel_l3');
    routesOk = true;

    const prSel = container.querySelector<HTMLSelectElement>('select[data-r-pr="ATVP"]');
    const wvSel = container.querySelector<HTMLSelectElement>('select[data-r-wv="ATVP"]');
    act(() => { if (prSel) { prSel.value = 'shield_pr'; prSel.dispatchEvent(new Event('change', { bubbles: true })); } }); await flush(); assertInvalidated('/api/cdm/route');
    act(() => { if (wvSel) { wvSel.value = ''; wvSel.dispatchEvent(new Event('change', { bubbles: true })); } }); await flush();
    act(() => { if (prSel) { prSel.value = ''; prSel.dispatchEvent(new Event('change', { bubbles: true })); } }); await flush(); assertInvalidated('/api/cdm/choose');

    clickBtn('button[data-reprov="1"]'); await flush(); clickDialog('Reprovision'); await flush(); assertInvalidated('/api/cdm/reprovision');
    clickBtn('button[data-remdel="0"]'); await flush(); clickDialog('Delete'); await flush(); assertInvalidated('/api/cdm/remote-delete');
    clickBtn('button[data-del="1"]'); await flush(); clickDialog('Delete'); await flush(); assertInvalidated('/api/cdm/delete');

    clickBtn('button[data-remote=""]'); await flush();
    const nameInput = document.querySelector<HTMLInputElement>('dialog input[name="name"]');
    const secretInput = document.querySelector<HTMLInputElement>('dialog input[name="secret"]');
    act(() => {
      if (nameInput) { Reflect.set(HTMLInputElement.prototype, 'value', 'labs2', nameInput); nameInput.dispatchEvent(new Event('input', { bubbles: true })); }
      if (secretInput) { Reflect.set(HTMLInputElement.prototype, 'value', 'remote-secret-xyz', secretInput); secretInput.dispatchEvent(new Event('input', { bubbles: true })); }
    });
    await flush(); clickDialog('Save'); await flush(); assertInvalidated('/api/cdm/remote-save');

    const fileInput = container.querySelector<HTMLInputElement>('input[data-add]');
    Object.defineProperty(fileInput, 'files', { configurable: true, value: [new File([new Uint8Array([1, 2])], 'added_wv.wvd')] });
    act(() => { fileInput?.dispatchEvent(new Event('change', { bubbles: true })); }); await flush(); assertInvalidated('/api/cdm/add');

    const cachedVars = JSON.stringify(runtime.queryClient.getMutationCache().getAll().map((m) => m.state.variables));
    expect(cachedVars).not.toContain('remote-secret-xyz');
    expect(cachedVars).not.toContain('AQI=');
    expect(cachedVars).not.toContain('added_wv.wvd');
  });

  it('posts only the service and no_cdm flag when No CDM replaces a device route', async () => {
    const cdm = makeCdm();
    const posts: unknown[] = [];
    runtime = createAppRuntime({
      fetchImpl: (input, init) => {
        const url = urlOf(input);
        if (url === '/api/cdm') return Promise.resolve(json(cdm));
        if (url === '/api/cdm/routes') return Promise.resolve(json({ routes: cdm.routes }));
        if (url === '/api/cdm/route' && init?.method === 'POST') {
          posts.push(JSON.parse(typeof init.body === 'string' ? init.body : '{}'));
          cdm.routes.ATVP = { no_cdm: true };
          return Promise.resolve(json({ routes: cdm.routes }));
        }
        return Promise.resolve(json(STATE));
      },
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.session.enterApp();
    mount(runtime, <DevicesScreen />); await flush();

    act(() => { container.querySelector<HTMLInputElement>('input[data-r-nocdm="ATVP"]')?.click(); });
    await flush();
    expect(posts).toEqual([{ service: 'ATVP', no_cdm: true }]);
  });

  it('preserves sequential Test All and recovers from /api/cdm failure on Retry', async () => {
    let cdmState = makeCdm();
    let failInitial = true;
    const testOrder: string[] = [];
    const resolvers: Array<() => void> = [];
    runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input, init) => {
        const url = urlOf(input);
        if (url === '/api/state') return Promise.resolve(json(STATE));
        if (url === '/api/cdm') return failInitial ? Promise.resolve(text('CDM offline', 503)) : Promise.resolve(json(cdmState));
        if (url === '/api/cdm/routes') return Promise.resolve(json({ routes: cdmState.routes }));
        if (url === '/api/cdm/test') {
          const body = JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as { name: string };
          testOrder.push(body.name);
          return new Promise<Response>((resolve) => {
            resolvers.push(() => {
              const result = { ok: true, at: '2026-12-26T00:00:00Z', keys: body.name === 'pixel_l3' ? 4 : 2 };
              cdmState = { ...cdmState, devices: cdmState.devices.map((d) => (d.name === body.name ? { ...d, test: result } : d)) };
              resolve(json(result));
            });
          });
        }
        return Promise.resolve(json({}));
      }),
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.queryClient.setQueryData(devicesQueryKeys.homeCdm, cdmState);
    runtime.session.enterApp();

    mount(runtime, <DevicesScreen />); await flush(); expect(container.textContent).toContain('CDM offline');
    failInitial = false;
    act(() => { Array.from(container.querySelectorAll<HTMLButtonElement>('button')).find((b) => b.textContent.includes('Try Again'))?.click(); }); await flush();

    clickBtn('button[data-test-all]'); await flush(); expect(testOrder).toEqual(['pixel_l3']);
    act(() => { resolvers[0]?.(); }); await flush(); expect(testOrder).toEqual(['pixel_l3', 'shield_pr']);
    act(() => { resolvers[1]?.(); }); await flush();
    expect(container.textContent).toContain('4 keys'); expect(container.textContent).toContain('2 keys');
    expect(runtime.queryClient.getQueryState(['home', 'cdm'])?.isInvalidated).toBe(true);
  });

  it('causes a Home ["home", "cdm"] consumer with 30 s staleTime to refetch immediately after a CDM mutation', async () => {
    let cdmState = makeCdm();
    let cdmGets = 0;
    const rt = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input) => {
        const url = urlOf(input);
        if (url === '/api/state') return Promise.resolve(json(STATE));
        if (url === '/api/cdm') { cdmGets += 1; return Promise.resolve(json(cdmState)); }
        if (url === '/api/cdm/routes') return Promise.resolve(json({ routes: cdmState.routes }));
        if (url === '/api/cdm/remote-delete') { cdmState = { ...cdmState, remote: [] }; return Promise.resolve(json(cdmState)); }
        return Promise.resolve(json({}));
      }),
    });
    runtime = rt; rt.queryClient.setQueryData(queryKeys.state, STATE); rt.session.enterApp();
    function HomeCdmProbe() {
      const q = useQuery({ queryKey: ['home', 'cdm'], queryFn: () => rt.http.request<{ devices: unknown[]; remote: unknown[] }>('/api/cdm'), staleTime: 30_000, refetchOnMount: true, retry: false });
      return <div data-home-count="">{q.data ? q.data.devices.length + q.data.remote.length : 'loading'}</div>;
    }
    const show = (el: ReactNode) => { act(() => { root ??= createRoot(container); root.render(<AppRuntimeProvider runtime={rt} autoBoot={false}><ConfirmProvider routeKey="/services/devices">{el}</ConfirmProvider></AppRuntimeProvider>); }); };
    show(<HomeCdmProbe />); await flush(); expect(container.querySelector('[data-home-count]')?.textContent).toBe('3');
    show(<DevicesScreen />); await flush(); clickBtn('button[data-remdel="0"]'); await flush(); clickDialog('Delete'); await flush();
    const before = cdmGets; show(<HomeCdmProbe />); await flush();
    expect(cdmGets).toBeGreaterThan(before); expect(container.querySelector('[data-home-count]')?.textContent).toBe('2');
  });

  it('clears cached routes when a snapshot omits routes and follow-up /api/cdm/routes fails', async () => {
    let cdmState: Omit<ReturnType<typeof makeCdm>, 'routes'> & { routes?: ReturnType<typeof makeCdm>['routes'] } = makeCdm();
    let routesOk = true;
    runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input) => {
        const url = urlOf(input);
        if (url === '/api/state') return Promise.resolve(json(STATE));
        if (url === '/api/cdm') return Promise.resolve(json(cdmState));
        if (url === '/api/cdm/routes') return routesOk ? Promise.resolve(json({ routes: cdmState.routes ?? {} })) : Promise.resolve(text('Routes down', 503));
        if (url === '/api/cdm/remote-delete') {
          const next = makeCdm();
          cdmState = { folder: next.folder, devices: next.devices, remote: [], services: next.services };
          return Promise.resolve(json(cdmState));
        }
        return Promise.resolve(json({}));
      }),
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.session.enterApp();

    mount(runtime, <DevicesScreen />); await flush();
    expect(container.querySelector<HTMLSelectElement>('select[data-r-wv="ATVP"]')?.value).toBe('pixel_l3');

    routesOk = false;
    clickBtn('button[data-remdel="0"]'); await flush(); clickDialog('Delete'); await flush();
    expect(runtime.queryClient.getQueryData(devicesQueryKeys.routes)).toBeUndefined();
    expect(container.querySelector<HTMLSelectElement>('select[data-r-wv="ATVP"]')?.value).toBe('');
  });

  it('uses the fresh CDM route when a cached route fails to refresh', async () => {
    runtime = createAppRuntime({
      fetchImpl: (input) => {
        const url = urlOf(input);
        if (url === '/api/cdm') return Promise.resolve(json(makeCdm()));
        if (url === '/api/cdm/routes') return Promise.resolve(text('Routes down', 503));
        return Promise.resolve(json(STATE));
      },
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.queryClient.setQueryData(devicesQueryKeys.routes, {
      routes: { ATVP: { playready: 'shield_pr', preferred: 'playready' } },
    });
    runtime.session.enterApp();
    mount(runtime, <DevicesScreen />); await flush();

    expect(container.querySelector<HTMLSelectElement>('select[data-r-wv="ATVP"]')?.value).toBe('pixel_l3');
  });
});
