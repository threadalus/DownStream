import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { AppRuntimeProvider, createAppRuntime } from '../../app/index';
import { queryKeys } from '../../query/index';
import { ConfirmProvider } from '../../ui/index';
import { SettingsModal } from './SettingsModal';
import { SettingsScreen } from './SettingsScreen';
import { getSettingsStore } from './settingsStore';
import type { PendingSettingsSave, SettingsConfig, SettingsDraft, SettingsPart, SettingsSaveResult } from './types';

vi.mock('@tanstack/react-router', async (orig) => ({
  ...(await orig<typeof import('@tanstack/react-router')>()),
  useRouterState: () => undefined,
  useBlocker: () => ({ status: 'idle' }),
  Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => <a href={`#${to}`} className={className}>{children}</a>,
}));

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
const must = <T,>(v: T | null): T => { if (v === null) throw new Error('missing'); return v; };
const urlOf = (i: Parameters<typeof fetch>[0]) => (typeof i === 'string' ? i : i instanceof URL ? i.toString() : i.url);
const uiCfg = (overrides: Record<string, unknown> = {}, version = 'v1') => ({
  config: { versions: { settings: version, service_defaults: 'sd-1' }, settings: { sonarr_url: 'http://sonarr.local:8989', radarr_url: 'http://radarr.local:7878', sync_every_hours: 4, history_days: 30, history_keep: 100, debug: false, proxy_auth_header: '', proxy_auth_from: '', ...overrides }, service_defaults: {} },
  backups: { saved: [] }, dl_options: [], services: ['ATVP'], service_names: { ATVP: 'Apple TV+' },
});
const setInput = (el: HTMLInputElement, value: string) => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(el, value);
  el.dispatchEvent(new Event('input', { bubbles: true }));
};
const flush = async () => { for (let i = 0; i < 4; i += 1) await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };

function schedulerTimezoneTrail(container: HTMLElement): HTMLElement | null {
  return Array.from(container.querySelectorAll('.cell')).find((cell) => cell.textContent.startsWith('Time Zone'))
    ?.querySelector('.trail') ?? null;
}

function mountSettings(part: SettingsPart, fetchImpl: typeof fetch, opts?: { keyed?: boolean }) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const runtime = createAppRuntime({ fetchImpl }), container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const keyed = opts?.keyed ?? true;
  const renderPart = (p: SettingsPart | 'backups') => {
    act(() => {
      root.render(
        <AppRuntimeProvider runtime={runtime} autoBoot={false}>
          <ConfirmProvider routeKey={`/settings/${p}`}>
            {p === 'backups' ? (
              <SettingsModal pathname="/settings/backups" scrollRef={{ current: null }} onClose={() => { root.render(null); }}>
                <main>Backups</main>
              </SettingsModal>
            ) : keyed ? <SettingsScreen key={p} part={p} /> : <SettingsScreen part={p} />}
          </ConfirmProvider>
        </AppRuntimeProvider>,
      );
    });
  };
  onTestFinished(() => { act(() => { root.unmount(); }); container.remove(); runtime.dispose(); window.location.hash = ''; vi.unstubAllGlobals(); });
  renderPart(part);
  return { container, runtime, renderPart };
}

describe('SettingsScreen queries, saves, drafts, and restore', () => {
  it('shows the saved settings time zone while the upgrade schedule is pending or failed', async () => {
    let resolveSchedule!: (value: Response) => void;
    const schedulePending = new Promise<Response>((resolve) => { resolveSchedule = resolve; });
    const savedTimezone = 'Australia/Melbourne';
    const scheduleBody = {
      checked: null,
      next: '2027-01-01T00:00:00Z',
      due: false,
      running: false,
      stopping: false,
      timezone: 'UTC',
    };
    const baseFetch = (input: Parameters<typeof fetch>[0]) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return json(uiCfg({ timezone: savedTimezone, upgrade_check_days: 7 }));
      return json({});
    };
    const pendingFetch = vi.fn<typeof fetch>((input) => {
      const url = urlOf(input);
      if (url === '/api/upgrades?schedule=1') return schedulePending;
      return baseFetch(input);
    });
    const { container: pendingContainer } = mountSettings('scheduler', pendingFetch);
    await flush();
    expect(schedulerTimezoneTrail(pendingContainer)?.textContent).toBe(savedTimezone);
    expect(pendingContainer.textContent).not.toMatch(/Last Full Check.*Never/);
    await act(async () => { resolveSchedule(await json(scheduleBody)); });
    await flush();
    expect(schedulerTimezoneTrail(pendingContainer)?.textContent).toBe('UTC');

    const failedFetch = vi.fn<typeof fetch>((input) => {
      const url = urlOf(input);
      if (url === '/api/upgrades?schedule=1') return json({ message: 'Upgrade schedule unavailable' }, 503);
      return baseFetch(input);
    });
    const { container: failedContainer } = mountSettings('scheduler', failedFetch);
    await flush();
    expect(schedulerTimezoneTrail(failedContainer)?.textContent).toBe(savedTimezone);
    expect(failedContainer.querySelector('.cell.bad')).not.toBeNull();
  });

  it('loads ui/config, status, session, and availability/rechecks into TanStack Query cache', async () => {
    const fetchImpl = vi.fn<typeof fetch>((input) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return json(uiCfg());
      if (url === '/api/status') return json({ sonarr: { ok: true, version: '4.0' }, radarr: { ok: true, version: '5.1' }, downloader: { ok: true, services: 2 } });
      if (url === '/api/session') return json({ configured: true, logged_in: true, api_key: { set: true } });
      if (url === '/api/availability/rechecks?services=1') return json({ movies: { connected: true, services: ['ATVP'], running: null, last: null }, tv: { connected: true, services: ['ATVP'], running: null, last: null } });
      return json({});
    });
    const { container, runtime, renderPart } = mountSettings('connections', fetchImpl);
    await flush();
    expect(runtime.queryClient.getQueryData(queryKeys.config)).toMatchObject({ services: ['ATVP'] });
    expect(runtime.queryClient.getQueryData(queryKeys.services.status('default'))).toMatchObject({ sonarr: { ok: true } });
    expect(container.querySelector<HTMLInputElement>('input[name="sonarr_url"]')?.value).toBe('http://sonarr.local:8989');
    renderPart('account'); await flush();
    expect(runtime.queryClient.getQueryData(queryKeys.session)).toMatchObject({ configured: true, logged_in: true });
    renderPart('availability'); await flush();
    expect(runtime.queryClient.getQueryData(['availability', 'rechecks'])).toMatchObject({ movies: { connected: true } });
  });

  it('saves radarr_url with sidebar sync and sends extra.password on proxy auth edits', async () => {
    const calls: Array<{ url: string; method: string; body: Record<string, unknown> | null }> = [];
    let current = uiCfg();
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input), method = init?.method ?? 'GET';
      const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : null;
      calls.push({ url, method, body });
      if (url === '/api/ui/config' && method === 'PUT') { current = uiCfg((body?.['settings'] ?? {}) as Record<string, unknown>, 'v2'); return json(current.config); }
      if (url === '/api/ui/config') return json(current);
      if (url === '/api/status') return json({ sonarr: { ok: true }, radarr: { ok: true }, downloader: { ok: true } });
      if (url === '/api/session') return json({ configured: true, logged_in: true });
      return json({});
    });
    const { container, runtime, renderPart } = mountSettings('connections', fetchImpl);
    runtime.queryClient.setQueryData(queryKeys.state, { config: current.config });
    await flush();
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('input[name="radarr_url"]')), 'http://radarr.new:7878'); });
    act(() => { container.querySelector<HTMLButtonElement>('button[type="submit"]')?.click(); });
    await flush();
    expect(calls.find((c) => c.url === '/api/ui/config' && c.method === 'PUT')?.body).toMatchObject({ changed: ['settings'], settings: { radarr_url: 'http://radarr.new:7878' } });
    expect(runtime.queryClient.getQueryData<{ config?: { settings?: Record<string, unknown> } }>(queryKeys.state)?.config?.settings?.['radarr_url']).toBe('http://radarr.new:7878');
    renderPart('account'); await flush();
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('input[name="proxy_auth_header"]')), 'Remote-User'); });
    act(() => { container.querySelector<HTMLButtonElement>('button[type="submit"]')?.click(); });
    await flush();
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('dialog input[name="password"]')), 'secret-pass'); });
    act(() => { container.querySelector<HTMLFormElement>('dialog form')?.requestSubmit(); });
    await flush();
    expect(calls.filter((c) => c.url === '/api/ui/config' && c.method === 'PUT').at(-1)?.body).toMatchObject({ password: 'secret-pass', settings: { proxy_auth_header: 'Remote-User' } });
  });

  it('preserves multi-tab unsaved drafts and invalidates queryKeys.config on backup restore', async () => {
    let configPayload = uiCfg({ history_days: 30 }, 'v1');
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return json(configPayload);
      if (url === '/api/restore' && init?.method === 'POST') { configPayload = uiCfg({ history_days: 99 }, 'v-restored'); return json({ ok: true }); }
      return json({});
    });
    const { container, runtime, renderPart } = mountSettings('automation', fetchImpl);
    await flush();
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('input[name="sync_every_hours"]')), '8'); });
    window.location.hash = '#/settings/maintenance';
    renderPart('maintenance'); await flush();
    const store = getSettingsStore(runtime);
    expect(store.getPending()?.fields).toMatchObject({ sync_every_hours: 8 });
    act(() => { Array.from(container.querySelectorAll('button')).find((b) => b.textContent.includes('Restore From Backup'))?.click(); });
    await flush();
    const fileInput = must(container.querySelector<HTMLInputElement>('dialog input[type="file"]'));
    const file = new File(['settings:\n  history_days: 99\n'], 'backup.yaml', { type: 'application/yaml' });
    Object.defineProperty(file, 'text', { value: () => Promise.resolve('settings:\n  history_days: 99\n') });
    Object.defineProperty(fileInput, 'files', { value: [file], configurable: true });
    act(() => { fileInput.dispatchEvent(new Event('change', { bubbles: true })); });
    await flush();
    let configInvalidated = false;
    const unsub = runtime.queryClient.getQueryCache().subscribe((event) => {
      if (event.type === 'updated' && event.action.type === 'invalidate' && JSON.stringify(event.query.queryKey) === JSON.stringify(queryKeys.config)) {
        configInvalidated = true;
      }
    });
    try {
      act(() => { setInput(must(container.querySelector<HTMLInputElement>('dialog input[name="password"]')), 'pw123'); });
      act(() => { container.querySelector<HTMLFormElement>('dialog form')?.requestSubmit(); });
      await flush();
    } finally {
      unsub();
    }
    expect(configInvalidated).toBe(true);
    expect(store.getPending()).toBeNull();
    expect(JSON.stringify(runtime.queryClient.getMutationCache().getAll().map((m) => m.state.variables))).not.toContain('pw123');
    expect(runtime.queryClient.getQueryData<{ config: { settings: { history_days: number } } }>(queryKeys.config)?.config.settings.history_days).toBe(99);
    expect(container.querySelector<HTMLInputElement>('input[name="history_days"]')?.value).toBe('99');
  });

  it('refetches before saving a draft related to a completed save', async () => {
    const calls: Array<{ method: string; url: string; body: Record<string, unknown> | undefined }> = [];
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      const method = init?.method ?? 'GET';
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined;
      calls.push({ method, url, body });
      if (url === '/api/ui/config' && method === 'PUT') {
        return json({ versions: { settings: 'saved-write', service_defaults: 'sd-1' }, settings: { sync_every_hours: 8 }, service_defaults: {} });
      }
      if (url === '/api/ui/config') return json(uiCfg({ sync_every_hours: 9 }, 'current'));
      return json({});
    });
    const runtime = createAppRuntime({ fetchImpl });
    const store = getSettingsStore(runtime);
    onTestFinished(() => { runtime.dispose(); });
    const base = uiCfg().config as SettingsConfig;
    const sent: SettingsConfig['settings'] = { ...base.settings, sync_every_hours: 7 };
    const sentDraft = { baseConfig: base, fields: { sync_every_hours: 7 }, routes: {}, fieldErrors: [] };
    const saved: SettingsConfig = {
      ...base,
      settings: sent,
      versions: { ...base.versions, settings: 'saved' },
    };
    const pending: PendingSettingsSave & { saved?: SettingsConfig } = {
      part: 'automation',
      sent: sentDraft,
      result: Promise.resolve({ sent: sentDraft, saved } satisfies SettingsSaveResult),
    };
    store.setReader({
      saving: () => pending,
      read: () => null,
      discard: () => {},
      refuse: () => {},
      take: () => {},
      drop: () => {},
    });
    store.flushReader();
    await flush();
    calls.length = 0;

    const result = await store.saveDraft({ baseConfig: base, fields: { sync_every_hours: 8 }, routes: {}, fieldErrors: [] });

    expect(calls.map(({ method, url }) => `${method} ${url}`)).toEqual([
      'GET /api/ui/config',
      'PUT /api/ui/config',
    ]);
    expect(calls[1]?.body?.base).toEqual(base.versions);
    expect(result?.sent.baseConfig.versions).toEqual(base.versions);
  });

  it('saves a route after its own save came back with another client’s route', async () => {
    const base = uiCfg().config as SettingsConfig;
    const merged = {
      ...base,
      service_defaults: { ATVP: { worker: 'eu' }, DSNP: { worker: 'uk' } },
      versions: { ...base.versions, service_defaults: 'sd-merged' },
    } satisfies SettingsConfig;
    const puts: unknown[] = [];
    const runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>((_, init) => {
        if (init?.method === 'PUT') {
          puts.push(JSON.parse(init.body as string));
          return json(merged);
        }
        return json({ ...uiCfg(), config: merged });
      }),
    });
    const store = getSettingsStore(runtime);
    onTestFinished(() => { runtime.dispose(); });
    const sent: SettingsDraft = { baseConfig: base, fields: {}, routes: { ATVP: 'eu' }, fieldErrors: [] };
    store.setReader({
      saving: () => ({ part: 'connections', sent, result: Promise.resolve({ sent, saved: merged }) }),
      read: () => null,
      discard: () => {},
      refuse: () => {},
      take: () => {},
      drop: () => {},
    });
    store.flushReader();
    await flush();

    await store.saveDraft({ ...sent, routes: { ATVP: 'us' } });

    expect(puts).toMatchObject([{ base: merged.versions, service_defaults: { ATVP: { worker: 'us' }, DSNP: { worker: 'uk' } } }]);
  });

  it('does not blame another client for its own trailing-slash cache folder', async () => {
    let stored = uiCfg({ cache_dir: '' });
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      if (urlOf(input) !== '/api/ui/config') return json({});
      if (init?.method !== 'PUT') return json(stored);
      stored = uiCfg({ cache_dir: '/srv/cache' }, 'v2');
      return new Promise<Response>(() => {});
    });
    const { container, renderPart } = mountSettings('connections', fetchImpl);
    const folder = () => must(container.querySelector<HTMLInputElement>('input[name="cache_dir"]'));
    await flush();
    act(() => { setInput(folder(), '/srv/cache/'); });
    act(() => { must(container.querySelector<HTMLFormElement>('form')).requestSubmit(); });
    await flush();
    expect(stored.config.versions.settings).toBe('v2');
    act(() => { setInput(folder(), '/srv/next'); });
    renderPart('maintenance'); await flush();
    renderPart('connections'); await flush();
    expect(folder().value).toBe('/srv/next');
    expect(container.textContent).not.toContain('Changed elsewhere');
  });

  it('waits for every related save before choosing a base', async () => {
    let releaseFirst!: (result: SettingsSaveResult) => void;
    const firstResult = new Promise<SettingsSaveResult>((resolve) => { releaseFirst = resolve; });
    const calls: string[] = [];
    const runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>((input, init) => {
        calls.push(`${init?.method ?? 'GET'} ${urlOf(input)}`);
        if (urlOf(input) === '/api/ui/config' && init?.method === 'PUT') {
          return json(uiCfg({ late_warning_hours: 8, history_days: 46 }, 'saved-write').config);
        }
        return json(uiCfg({ late_warning_hours: 7, history_days: 45 }, 'maintenance'));
      }),
    });
    const store = getSettingsStore(runtime);
    onTestFinished(() => { runtime.dispose(); });
    const base = uiCfg().config as SettingsConfig;
    const automationSent = { baseConfig: base, fields: { late_warning_hours: 7 }, routes: {}, fieldErrors: [] };
    const maintenanceSent = { baseConfig: base, fields: { history_days: 45 }, routes: {}, fieldErrors: [] };
    const completed = {
      sent: maintenanceSent,
      saved: { ...base, settings: { ...base.settings, late_warning_hours: 7, history_days: 45 }, versions: { ...base.versions, settings: 'maintenance' } },
    } satisfies SettingsSaveResult;
    const reader = (part: SettingsPart, result: Promise<SettingsSaveResult | undefined>, sent: SettingsDraft) => ({
      saving: () => ({ part, sent, result }),
      read: () => null,
      discard: () => {},
      refuse: () => {},
      take: () => {},
      drop: () => {},
    });
    store.setReader(reader('automation', firstResult, automationSent));
    store.flushReader();
    store.setReader(reader('maintenance', Promise.resolve(completed), maintenanceSent));
    store.flushReader();
    await flush();

    const save = store.saveDraft({
      baseConfig: base,
      fields: { late_warning_hours: 8, history_days: 46 },
      routes: {},
      fieldErrors: [],
    });
    await flush();
    expect(calls).toEqual([]);
    releaseFirst({
      sent: automationSent,
      saved: { ...base, settings: { ...base.settings, late_warning_hours: 7 }, versions: { ...base.versions, settings: 'automation' } },
    });
    const result = await save;
    expect(result?.sent.baseConfig.versions).toEqual({ ...base.versions, settings: 'maintenance' });
  });

  it('backs off availability recheck polling to 15s on error even with stale running state', async () => {
    vi.useFakeTimers();
    onTestFinished(() => { vi.useRealTimers(); });
    let recheckCalls = 0;
    const fetchImpl = vi.fn<typeof fetch>((input) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return json(uiCfg());
      if (url.startsWith('/api/availability/rechecks')) {
        recheckCalls += 1;
        if (recheckCalls === 1) {
          return json({ movies: { connected: true, services: ['ATVP'], running: { mode: 'full', checked: 0, skipped: 0, failed: 0, total: 1 }, last: null }, tv: { connected: true, services: ['ATVP'], running: null, last: null } });
        }
        return json({ error: 'boom' }, 500);
      }
      return json({});
    });
    mountSettings('availability', fetchImpl);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(recheckCalls).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(recheckCalls).toBe(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(recheckCalls).toBe(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(10500); });
    expect(recheckCalls).toBe(3);
  });

  it('clears secret-bearing mutations from MutationCache after settle and dialog close', async () => {
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input), method = init?.method ?? 'GET';
      if (url === '/api/ui/config' && method === 'PUT') return json(uiCfg({ proxy_auth_header: 'Remote-User' }, 'v2').config);
      if (url === '/api/ui/config') return json(uiCfg());
      if (url === '/api/status') return json({ sonarr: { ok: true }, radarr: { ok: true }, downloader: { ok: true } });
      if (url === '/api/session') return json({ configured: true, logged_in: true, api_key: { set: false } });
      if (url === '/api/api-key/new' && method === 'POST') return json({ key: 'ds-created-api-key' });
      if (url === '/api/sonarr/test' && method === 'POST') return json({ version: '4.0' });
      return json({});
    });
    const { container, runtime, renderPart } = mountSettings('account', fetchImpl);
    await flush();
    act(() => { container.querySelector<HTMLButtonElement>('button[data-act="key"]')?.click(); });
    await flush();
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('dialog input[name="password"]')), 'top-secret-pw'); });
    act(() => { container.querySelector<HTMLFormElement>('dialog form')?.requestSubmit(); });
    await flush();
    act(() => { container.querySelector<HTMLFormElement>('dialog form')?.requestSubmit(); });
    await flush();
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('input[name="proxy_auth_header"]')), 'Remote-User'); });
    act(() => { container.querySelector<HTMLButtonElement>('button[type="submit"]')?.click(); });
    await flush();
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('dialog input[name="password"]')), 'proxy-reauth-pw'); });
    act(() => { container.querySelector<HTMLFormElement>('dialog form')?.requestSubmit(); });
    await flush();
    renderPart('connections');
    await flush();
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('input[name="sonarr_api_key"]')), 'sonarr-secret-key'); });
    act(() => { container.querySelector<HTMLButtonElement>('[data-test="sonarr"]')?.click(); });
    await flush();
    const serialized = JSON.stringify(runtime.queryClient.getMutationCache().getAll().map((m) => ({ v: m.state.variables, d: m.state.data })));
    expect(serialized).not.toContain('top-secret-pw');
    expect(serialized).not.toContain('ds-created-api-key');
    expect(serialized).not.toContain('proxy-reauth-pw');
    expect(serialized).not.toContain('sonarr-secret-key');
  });

  it('syncs newly-enabled queries and form fields when part changes on a mounted screen', async () => {
    const fetchImpl = vi.fn<typeof fetch>((input) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return json(uiCfg({ proxy_auth_header: 'X-Forwarded-User' }));
      if (url === '/api/status') return json({ sonarr: { ok: true, version: '4.0' }, radarr: { ok: true, version: '5.1' }, downloader: { ok: true, services: 2 } });
      if (url === '/api/session') return json({ configured: true, logged_in: true, api_key: { set: true } });
      if (url.startsWith('/api/availability/rechecks')) return json({ movies: { connected: true, services: ['ATVP'], running: null, last: null }, tv: { connected: true, services: ['ATVP'], running: null, last: null } });
      return json({});
    });
    const { container, renderPart } = mountSettings('connections', fetchImpl, { keyed: false });
    await flush();
    expect(container.querySelector<HTMLInputElement>('input[name="sonarr_url"]')?.value).toBe('http://sonarr.local:8989');
    renderPart('account');
    await flush();
    expect(Array.from(container.querySelectorAll('button')).some((b) => b.textContent.includes('Delete API Key'))).toBe(true);
    expect(container.querySelector<HTMLInputElement>('input[name="proxy_auth_header"]')?.value).toBe('X-Forwarded-User');
    renderPart('availability');
    await flush();
    expect(container.textContent).toContain('Movies');
  });
});

describe('saving Settings against concurrent changes', () => {
  async function scenario(part: SettingsPart) {
    type Fields = Record<string, unknown>;
    let boot = 1, revision = 1;
    let fields: Fields = {
      ...uiCfg().config.settings, late_warning_hours: 24, min_free_gb: 1,
      tmdb_api_key: 'existing-key', radarr_api_key: 'existing-key',
    };
    const history = new Map<string, Fields>();
    const snapshot = () => {
      const { tmdb_api_key, radarr_api_key, ...visible } = fields;
      const settings = { ...visible, tmdb_api_key_set: Boolean(tmdb_api_key), radarr_api_key_set: Boolean(radarr_api_key) };
      const version = `${String(boot)}:r${String(revision)}.${JSON.stringify(settings)}`;
      history.set(version, fields);
      return uiCfg(settings, version);
    };
    const change = (patch: Fields) => {
      fields = { ...fields, ...patch };
      revision++;
    };
    const held: Array<(failure?: string) => void> = [];
    let hold = true;
    const fetchImpl: typeof fetch = (input, init) => {
      if (urlOf(input) !== '/api/ui/config') return json({});
      if (init?.method !== 'PUT') return json(snapshot());
      const bodyText = typeof init.body === 'string' ? init.body : '';
      const { base, settings, secret_bases } = JSON.parse(bodyText) as {
        base: { settings: string }; settings: Fields; secret_bases?: Record<string, string>;
      };
      return new Promise<Response>((resolve) => {
        const answer = (failure?: string) => {
          if (failure) {
            resolve(new Response(failure, { status: 400 }));
            return;
          }
          const current = snapshot().config.versions.settings;
          const before = history.get(base.settings) ??
            (current.slice(current.indexOf('.')) === base.settings.slice(base.settings.indexOf('.')) && !settings['tmdb_api_key'] ? fields : undefined);
          const conflict = () => {
            resolve(new Response('These settings were changed elsewhere', { status: 409 }));
          };
          if (!before) {
            conflict();
            return;
          }
          for (const key of ['tmdb_api_key', 'radarr_api_key']) {
            const keyBase = history.get(secret_bases?.[key] ?? base.settings);
            if (settings[key] && (!keyBase || keyBase[key] !== fields[key])) {
              conflict();
              return;
            }
          }
          const patch: Fields = {};
          for (const [key, typed] of Object.entries(settings)) {
            if (key.endsWith('_set') || typed === before[key]) continue;
            if (fields[key] !== before[key] && fields[key] !== typed) {
              conflict();
              return;
            }
            patch[key] = typed;
          }
          change(patch);
          resolve(json(snapshot().config));
        };
        if (hold) held.push(answer);
        else answer();
      });
    };
    const { container, runtime, renderPart } = mountSettings(part, fetchImpl);
    const store = getSettingsStore(runtime);
    await flush();
    return {
      store,
      container,
      edit(name: string, value: string) {
        act(() => {
          setInput(must(container.querySelector<HTMLInputElement>(`input[name="${name}"]`)), value);
        });
      },
      async save() {
        act(() => {
          must(container.querySelector<HTMLButtonElement>('button[type="submit"]')).click();
        });
        await flush();
      },
      async open(next: SettingsPart | 'backups') {
        window.location.hash = `#/settings/${next}`;
        renderPart(next);
        await flush();
      },
      async answer(index: number, failure?: string) {
        const respond = held[index];
        if (!respond) throw new Error('No pending save');
        act(() => {
          respond(failure);
        });
        await flush();
      },
      leave: async () => {
        hold = false;
        const draft = must(store.getPending());
        if (draft.save) await draft.save();
        else await store.saveDraft(draft);
      },
      change,
      restart() { boot++; history.clear(); },
      saved: () => fields,
    };
  }

  it('keeps the new edit after reopening with an advanced draft', async () => {
    const s = await scenario('maintenance');
    s.edit('history_days', '45');
    await s.open('automation');
    s.edit('sync_every_hours', '7');
    await s.save();
    await s.answer(0);
    await s.open('display');
    s.change({ late_warning_hours: 50 });
    await s.open('automation');
    s.edit('late_warning_hours', '24');
    await act(s.leave);
    expect(s.saved()).toMatchObject({ late_warning_hours: 24, sync_every_hours: 7, history_days: 45 });
  });

  it('keeps a follow-up when a disjoint change was included in its first answer', async () => {
    const s = await scenario('automation');
    s.edit('late_warning_hours', '37');
    await s.save();
    s.edit('late_warning_hours', '38');
    await s.open('display');
    s.change({ history_days: 60 });
    await s.answer(0);
    await act(s.leave);
    expect(s.saved()).toMatchObject({ history_days: 60, late_warning_hours: 38 });
  });

  it('can undo its own save after a restart', async () => {
    const s = await scenario('automation');
    s.edit('late_warning_hours', '37');
    await s.save();
    s.edit('late_warning_hours', '24');
    await s.open('display');
    await s.answer(0);
    s.restart();
    await act(s.leave);
    expect(s.saved()['late_warning_hours']).toBe(24);
  });

  it('saves a key and a second disk edit after the first disk save', async () => {
    const s = await scenario('downloads');
    s.edit('min_free_gb', '10');
    await s.save();
    s.edit('min_free_gb', '20');
    s.edit('tmdb_api_key', 'fixture-key');
    await s.open('display');
    await s.answer(0);
    await act(s.leave);
    expect(s.saved()).toMatchObject({ min_free_gb: 20, tmdb_api_key: 'fixture-key' });
  });

  it('does not move the key base when a pending disk save picks up a replacement key', async () => {
    const s = await scenario('downloads');
    s.edit('min_free_gb', '10');
    await s.save();
    s.edit('min_free_gb', '20');
    s.edit('tmdb_api_key', 'fixture-key');
    await s.open('display');
    s.change({ tmdb_api_key: 'other-key' });
    await s.answer(0);
    await act(async () => { await expect(s.leave()).rejects.toThrow('changed elsewhere'); });
    expect(s.saved()).toMatchObject({ min_free_gb: 10, tmdb_api_key: 'other-key' });
  });

  it.each([
    ['stay_during_save', 'downloads', 'tmdb_api_key'],
    ['reopen_section', 'connections', 'radarr_api_key'],
  ] as const)('section Save refuses a replaced key in %s', async (mode, part, key) => {
    const s = await scenario(part);
    if (mode === 'stay_during_save') {
      s.edit('min_free_gb', '10');
      await s.save();
      s.edit(key, 'queued-key');
      s.change({ [key]: 'other-key' });
      await s.answer(0);
    } else {
      s.edit(key, 'queued-key');
      await s.open('display');
      s.change({ [key]: 'other-key' });
      await s.open(part);
    }
    await s.save();
    await s.answer(mode === 'stay_during_save' ? 1 : 0);
    expect(s.saved()[key]).toBe('other-key');
    expect(s.container.textContent).toContain('These settings were changed elsewhere');
  });

  it.each([false, true])('merges only untouched fields when leaving during a save, conflict=%s', async (conflict) => {
    const s = await scenario('automation');
    s.edit('late_warning_hours', '37');
    await s.save();
    if (conflict) s.edit('sync_every_hours', '7');
    else s.edit('late_warning_hours', '38');
    const outcome = s.leave().then(
      () => 'ok',
      (error: unknown) => (error instanceof Error ? error.message : String(error)),
    );
    s.change({ sync_every_hours: 9 });
    await s.answer(0);
    expect(await outcome).toBe(conflict ? 'These settings were changed elsewhere' : 'ok');
    expect(s.saved()).toMatchObject({ sync_every_hours: 9, late_warning_hours: conflict ? 37 : 38 });
  });

  it.each([0, 1])('keeps both edits when reply %i arrives first', async (first) => {
    const s = await scenario('automation');
    s.edit('late_warning_hours', '37');
    await s.save();
    s.edit('late_warning_hours', '38');
    await s.open('maintenance');
    s.edit('history_days', '45');
    await s.save();
    s.edit('history_days', '46');
    await s.open('display');
    await s.answer(first);
    await s.answer(1 - first);
    await act(s.leave);
    expect(s.saved()).toMatchObject({ history_days: 46, late_warning_hours: 38 });
  });

  it.each([0, 1])('reports failure of save %i on its own edit and allows retry', async (failed) => {
    const s = await scenario('automation');
    s.edit('late_warning_hours', '37');
    await s.save();
    await s.open('maintenance');
    s.edit('history_days', '45');
    await s.save();
    await s.open('display');
    await s.answer(failed, 'invalid field');
    await s.answer(1 - failed);
    expect(s.store.getPending()?.fieldErrors).toEqual([[failed ? 'history_days' : 'late_warning_hours', 'invalid field']]);
    await act(s.leave);
    expect(s.saved()).toMatchObject({ history_days: 45, late_warning_hours: 37 });
  });

  it.each([true, false])('forgets a typed key on close from Backups, pending=%s', async (pending) => {
    const dialog = HTMLDialogElement.prototype;
    const showModalDesc = Object.getOwnPropertyDescriptor(dialog, 'showModal');
    const closeDesc = Object.getOwnPropertyDescriptor(dialog, 'close');
    Object.assign(dialog, { showModal: vi.fn(), close: vi.fn() });
    onTestFinished(() => {
      if (showModalDesc) Object.defineProperty(dialog, 'showModal', showModalDesc);
      else Reflect.deleteProperty(dialog, 'showModal');
      if (closeDesc) Object.defineProperty(dialog, 'close', closeDesc);
      else Reflect.deleteProperty(dialog, 'close');
    });
    vi.stubGlobal('ResizeObserver', class {
      observe = vi.fn();
      disconnect = vi.fn();
    });
    const s = await scenario('downloads');
    s.edit('tmdb_api_key', 'fixture-key');
    await s.save();
    await s.open('backups');
    if (!pending) await s.answer(0);
    expect(s.store.getSectionSave('downloads')?.fields).toHaveProperty('tmdb_api_key');
    act(() => {
      must(s.container.querySelector<HTMLButtonElement>('button[aria-label="Close settings"]')).click();
    });
    if (pending) await s.answer(0);
    expect(s.saved()['tmdb_api_key']).toBe('fixture-key');
    expect(s.store.getSectionSave('downloads')).toBeNull();
  });
});
