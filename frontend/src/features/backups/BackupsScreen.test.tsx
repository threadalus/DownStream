import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { AppRuntimeProvider, createAppRuntime } from '../../app/index';
import { queryKeys, type StatePayload, type UiConfigPayload } from '../../query/index';
import { BackupsScreen } from './BackupsScreen';

vi.mock('@tanstack/react-router', async (orig) => ({
  ...(await orig<typeof import('@tanstack/react-router')>()),
  Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => <a href={`#${to}`} className={className}>{children}</a>,
}));

const OLD_STALE = 'These settings were changed elsewhere since this page was loaded. Reload the page, then make your change again.';
const SAVED_ONE = { name: 'downstream-2026-12-20-0100.yaml', at: '2026-12-20T01:00:00Z', size: 2048 };
const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
const text = (body: string, status: number, statusText = '') => Promise.resolve(new Response(body, { status, statusText, headers: { 'Content-Type': 'text/plain; charset=utf-8' } }));
const must = <T,>(v: T | null | undefined): T => { if (v == null) throw new Error('missing'); return v; };
const urlOf = (i: Parameters<typeof fetch>[0]) => (typeof i === 'string' ? i : i instanceof URL ? i.toString() : i.url);
const jsonBody = (init?: RequestInit) => JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as Record<string, unknown>;
const setInput = (el: HTMLInputElement, value: string) => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(el, value); el.dispatchEvent(new Event('input', { bubbles: true })); };
const flush = async () => { for (let i = 0; i < 4; i += 1) await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };
const uiCfg = (overrides: Record<string, unknown> = {}, backups: UiConfigPayload['backups'] = { saved: [SAVED_ONE] }, version = 'v1'): UiConfigPayload => ({
  config: {
    versions: { settings: version },
    settings: { backup_every_days: 7, backup_keep: 10, backup_remote: '', backup_remote_url: '', backup_remote_user: '', backup_remote_bucket: '', backup_remote_region: '', backup_remote_secret_set: false, backup_passphrase_set: false, ...overrides },
  },
  backups, dl_options: [], services: ['ATVP'], service_names: { ATVP: 'Apple TV+' },
});
const submitPassword = async (container: HTMLElement, pw: string) => {
  act(() => { setInput(must(container.querySelector<HTMLInputElement>('dialog input[name="password"]')), pw); });
  act(() => { must(container.querySelector<HTMLFormElement>('dialog form')).requestSubmit(); });
  await flush();
};

function mountBackups(fetchImpl: typeof fetch) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('EventSource', class { onmessage: unknown = null; onerror: unknown = null; close = vi.fn(); });
  const runtime = createAppRuntime({ fetchImpl }), container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  onTestFinished(() => { act(() => { root.unmount(); }); container.remove(); runtime.dispose(); vi.unstubAllGlobals(); });
  act(() => { root.render(<AppRuntimeProvider runtime={runtime} autoBoot={false}><BackupsScreen /></AppRuntimeProvider>); });
  return { container, runtime };
}

describe('BackupsScreen', () => {
  it('loads /api/ui/config into queryKeys.config, validates uncontrolled numeric inputs, and saves via useConfigUnit', async () => {
    const putBodies: Array<Record<string, unknown>> = [];
    let current = uiCfg();
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config' && init?.method === 'PUT') {
        const body = jsonBody(init);
        putBodies.push(body);
        current = uiCfg((body['settings'] ?? {}) as Record<string, unknown>, current.backups, 'v2');
        return json(current.config);
      }
      return url === '/api/ui/config' ? json(current) : json({});
    });
    const { container, runtime } = mountBackups(fetchImpl);
    runtime.queryClient.setQueryData(queryKeys.state, { config: current.config });
    await flush();
    expect(runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['settings']).toBe('v1');
    const every = must(container.querySelector<HTMLInputElement>('input[name="backup_every_days"]'));
    const keep = must(container.querySelector<HTMLInputElement>('input[name="backup_keep"]'));
    const autoForm = must(container.querySelector<HTMLFormElement>('form[data-auto]'));
    const autoSave = must(autoForm.querySelector<HTMLButtonElement>('button[type="submit"]'));
    expect([every.value, keep.value, autoSave.disabled]).toEqual(['7', '10', true]);
    act(() => { setInput(keep, '3.5'); });
    act(() => { autoForm.requestSubmit(); });
    await flush();
    expect(putBodies).toHaveLength(0);
    expect(container.querySelector('[data-refused]')?.textContent).toContain('Keep takes a whole number from 1 to 365.');
    act(() => { setInput(every, '14'); setInput(keep, '20'); });
    act(() => { autoForm.requestSubmit(); });
    await flush();
    expect(putBodies[0]).toMatchObject({ changed: ['settings'], base: { settings: 'v1' }, settings: { backup_every_days: 14, backup_keep: 20 } });
    expect(runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['settings']).toBe('v2');
    expect(runtime.queryClient.getQueryData<StatePayload>(queryKeys.state)?.config?.settings?.['backup_every_days']).toBe(14);
    expect(autoSave.disabled).toBe(true);
  });

  it('shows data-reload Reload banner on any HTTP 409 conflict and not on non-409 matching old STALE text', async () => {
    let puts = 0;
    const fetchImpl = vi.fn<typeof fetch>((input, init) =>
      urlOf(input) === '/api/ui/config' && init?.method === 'PUT'
        ? ++puts === 1 ? text('Version mismatch for settings', 409, 'Conflict') : text(OLD_STALE, 400, 'Bad Request')
        : urlOf(input) === '/api/ui/config' ? json(uiCfg()) : json({}),
    );
    const { container } = mountBackups(fetchImpl);
    await flush();
    const autoForm = must(container.querySelector<HTMLFormElement>('form[data-auto]'));
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('input[name="backup_keep"]')), '12'); });
    act(() => { autoForm.requestSubmit(); });
    await flush();
    expect(container.querySelector('[data-refused]')?.textContent).toContain('Version mismatch for settings');
    expect(container.querySelector('[data-reload]')).not.toBeNull();
    act(() => { autoForm.requestSubmit(); });
    await flush();
    expect([container.querySelector('[data-refused]')?.textContent.includes(OLD_STALE), container.querySelector('[data-reload]')]).toEqual([true, null]);
  });

  it('keeps backups.error fatal handling local to BackupsScreen while queryKeys.config stays parsed', async () => {
    let calls = 0;
    const fetchImpl = vi.fn<typeof fetch>((input) =>
      urlOf(input) === '/api/ui/config' ? json(++calls === 1 ? uiCfg({}, { error: 'Can’t read /data/backups: Permission denied' }) : uiCfg()) : json({}),
    );
    const { container, runtime } = mountBackups(fetchImpl);
    await flush();
    expect(container.textContent).toContain('Can’t Load Backups');
    expect(runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.backups).toMatchObject({ error: 'Can’t read /data/backups: Permission denied' });
    act(() => { Array.from(container.querySelectorAll('button')).find((b) => b.textContent.includes('Try Again'))?.click(); });
    await flush();
    expect(container.textContent).toContain(SAVED_ONE.name);
  });

  it('syncs and invalidates queryKeys.config and queryKeys.state after POST /api/backup/offsite, preserves auto draft, and purges secrets', async () => {
    let current = uiCfg();
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return json(current);
      if (url === '/api/backup/offsite' && init?.method === 'POST') {
        const sent = { at: '2026-12-25T09:00:00Z', ok: true, name: 'downstream-2026-12-25.yaml' };
        const nextSettings = { ...current.config.settings, backup_remote: 'webdav', backup_remote_url: 'https://dav.example/backups', backup_remote_user: 'alice', backup_remote_secret_set: true, backup_passphrase_set: true };
        current = uiCfg(nextSettings, { saved: [SAVED_ONE], offsite: sent }, 'v2');
        return json({ settings: nextSettings, sent });
      }
      return json({});
    });
    const { container, runtime } = mountBackups(fetchImpl);
    runtime.queryClient.setQueryData(queryKeys.state, { config: current.config });
    await flush();
    act(() => { setInput(must(container.querySelector<HTMLInputElement>('input[name="backup_every_days"]')), '14'); });
    act(() => { must(container.querySelector<HTMLInputElement>('input[name="backup_remote"][value="webdav"]')).click(); });
    act(() => {
      setInput(must(container.querySelector<HTMLInputElement>('input[name="backup_remote_url"]')), 'https://dav.example/backups');
      setInput(must(container.querySelector<HTMLInputElement>('input[name="backup_remote_user"]')), 'alice');
      setInput(must(container.querySelector<HTMLInputElement>('input[name="backup_remote_secret"]')), 'dav-secret-val');
      setInput(must(container.querySelector<HTMLInputElement>('input[name="backup_passphrase"]')), 'super-secret-passphrase');
    });
    act(() => { must(container.querySelector<HTMLFormElement>('form[data-offsite]')).requestSubmit(); });
    await flush();
    const invalidatedKeys: string[] = [];
    const unsub = runtime.queryClient.getQueryCache().subscribe((e) => { if (e.type === 'updated' && e.action.type === 'invalidate') invalidatedKeys.push(JSON.stringify(e.query.queryKey)); });
    try { await submitPassword(container, 'admin-pw-123'); } finally { unsub(); }
    expect(invalidatedKeys).toEqual(expect.arrayContaining([JSON.stringify(queryKeys.config), JSON.stringify(queryKeys.state)]));
    expect(runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['settings']).toBe('v2');
    expect(runtime.queryClient.getQueryData<StatePayload>(queryKeys.state)?.config?.settings?.['backup_remote']).toBe('webdav');
    expect(must(container.querySelector<HTMLInputElement>('input[name="backup_every_days"]')).value).toBe('14');
    expect([must(container.querySelector<HTMLButtonElement>('form[data-auto] button[type="submit"]')).disabled, must(container.querySelector<HTMLButtonElement>('form[data-offsite] button[type="submit"]')).disabled, must(container.querySelector<HTMLInputElement>('input[name="backup_remote_secret"]')).value]).toEqual([false, true, '']);
    expect(JSON.stringify(runtime.queryClient.getMutationCache().getAll().map((m) => ({ v: m.state.variables, d: m.state.data })))).not.toMatch(/admin-pw-123|dav-secret-val|super-secret-passphrase/);
  });

  it('downloads a saved backup via typed mutation and shows 400 offsite refusals while keeping inputs', async () => {
    const createObjectUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock');
    const revokeObjectUrl = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    onTestFinished(() => { createObjectUrl.mockRestore(); revokeObjectUrl.mockRestore(); anchorClick.mockRestore(); });
    const downloadBodies: Array<Record<string, unknown>> = [];
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return json(uiCfg());
      if (url === '/api/backups/download' && init?.method === 'POST') { downloadBodies.push(jsonBody(init)); return json({ name: SAVED_ONE.name, text: 'api_key: super-secret-yaml-body\n' }); }
      if (url === '/api/backup/offsite' && init?.method === 'POST') return text('Passphrase must be at least 12 characters.', 400, 'Bad Request');
      return json({});
    });
    const { container, runtime } = mountBackups(fetchImpl);
    await flush();
    act(() => { must(container.querySelector<HTMLButtonElement>(`[data-download="${SAVED_ONE.name}"]`)).click(); });
    await flush();
    await submitPassword(container, 'download-pw-999');
    expect([downloadBodies, anchorClick.mock.calls.length]).toEqual([[{ password: 'download-pw-999', name: SAVED_ONE.name }], 1]);
    expect(JSON.stringify(runtime.queryClient.getMutationCache().getAll().map((m) => ({ v: m.state.variables, d: m.state.data })))).not.toMatch(/download-pw-999|super-secret-yaml-body/);
    act(() => { must(container.querySelector<HTMLInputElement>('input[name="backup_remote"][value="webdav"]')).click(); });
    act(() => {
      setInput(must(container.querySelector<HTMLInputElement>('input[name="backup_remote_url"]')), 'https://dav.example/backups');
      setInput(must(container.querySelector<HTMLInputElement>('input[name="backup_passphrase"]')), 'short');
    });
    act(() => { must(container.querySelector<HTMLFormElement>('form[data-offsite]')).requestSubmit(); });
    await flush();
    await submitPassword(container, 'admin-pw');
    expect([container.querySelector('[data-refused]')?.textContent.includes('Passphrase must be at least 12 characters.'), container.querySelector('[data-reload]')]).toEqual([true, null]);
    expect(must(container.querySelector<HTMLInputElement>('input[name="backup_remote_url"]')).value).toBe('https://dav.example/backups');
    expect(JSON.stringify(runtime.queryClient.getMutationCache().getAll().map((m) => ({ v: m.state.variables, d: m.state.data })))).not.toMatch(/admin-pw|short/);
  });
});
