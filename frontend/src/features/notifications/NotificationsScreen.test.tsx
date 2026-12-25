import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { AppRuntimeProvider, createAppRuntime } from '../../app/index';
import { queryKeys, type StatePayload, type UiConfigPayload } from '../../query/index';
import { ConfirmProvider } from '../../ui/index';
import { NotificationsScreen } from './NotificationsScreen';

vi.mock('@tanstack/react-router', async (orig) => ({ ...(await orig<typeof import('@tanstack/react-router')>()), Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => <a href={`#${to}`} className={className}>{children}</a> }));

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
const text = (body: string, status: number, statusText = '') => Promise.resolve(new Response(body, { status, statusText, headers: { 'Content-Type': 'text/plain; charset=utf-8' } }));
const must = <T,>(v: T | null | undefined): T => { if (v == null) throw new Error('missing'); return v; };
const urlOf = (i: Parameters<typeof fetch>[0]) => (typeof i === 'string' ? i : i instanceof URL ? i.toString() : i.url);
const jsonBody = (init?: RequestInit) => JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as Record<string, unknown>;
const setInput = (el: HTMLInputElement, value: string) => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(el, value); el.dispatchEvent(new Event('input', { bubbles: true })); };
const flush = async () => { for (let i = 0; i < 4; i += 1) await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };
const step = async (fn: () => void) => { act(fn); await flush(); };
const uiCfg = (notifications: Record<string, unknown> = {}, version = 'n1'): UiConfigPayload => ({
  config: { versions: { notifications: version }, notifications: { targets: [{ url: 'tgram://masked' }], success: true, warning: true, error: true, quiet: { from: 1320, to: 420 }, events: { down: true, cookies: true, cdm: true, precheck: true, disk: true }, ...notifications } },
  backups: { saved: [] }, dl_options: [], services: ['ATVP'], service_names: { ATVP: 'Apple TV+' },
});

function mountNotifications(fetchImpl: typeof fetch) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('EventSource', class { onmessage: unknown = null; onerror: unknown = null; close = vi.fn(); });
  const live = document.createElement('div'), container = document.createElement('div');
  live.id = 'live';
  document.body.append(live, container);
  const runtime = createAppRuntime({ fetchImpl }), root = createRoot(container);
  onTestFinished(() => { act(() => { root.unmount(); }); container.remove(); live.remove(); runtime.dispose(); vi.unstubAllGlobals(); });
  act(() => { root.render(<AppRuntimeProvider runtime={runtime} autoBoot={false}><ConfirmProvider><NotificationsScreen /></ConfirmProvider></AppRuntimeProvider>); });
  return { container, live, runtime };
}

describe('NotificationsScreen', () => {
  it('loads into queryKeys.config, normalizes numeric quiet hours on destination and message saves, and tests targets via mutation', async () => {
    const putBodies: Array<Record<string, unknown>> = [], testBodies: Array<Record<string, unknown>> = [];
    let current = uiCfg(), ver = 1;
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config' && init?.method === 'PUT') { const body = jsonBody(init); putBodies.push(body); current = uiCfg(body['notifications'] as Record<string, unknown>, `n${String(++ver)}`); return json(current.config); }
      if (url === '/api/notifications/test' && init?.method === 'POST') { testBodies.push(jsonBody(init)); return json({ results: [{ ok: true }, { ok: false, error: 'Timed out' }] }); }
      return url === '/api/ui/config' ? json(current) : json({});
    });
    const { container, runtime } = mountNotifications(fetchImpl);
    runtime.queryClient.setQueryData(queryKeys.state, { config: current.config });
    await flush();
    expect([runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['notifications'], must(container.querySelector<HTMLInputElement>('input[name="quiet_from"]')).value, must(container.querySelector<HTMLInputElement>('input[name="quiet_to"]')).value]).toEqual(['n1', '22:00', '07:00']);
    await step(() => { must(container.querySelector<HTMLButtonElement>('[data-target="-1"]')).click(); });
    act(() => { setInput(must(document.body.querySelector<HTMLInputElement>('dialog input[name="url"]')), 'json://localhost/hook'); });
    await step(() => { must(document.body.querySelector<HTMLFormElement>('dialog form')).requestSubmit(); });
    expect(putBodies[0]).toMatchObject({ changed: ['notifications'], notifications: { targets: [{ url: 'tgram://masked' }, { url: 'json://localhost/hook', levels: ['success', 'warning', 'error'] }], quiet: { from: '22:00', to: '07:00' } } });
    await step(() => { must(container.querySelector<HTMLButtonElement>('[data-test]')).click(); });
    expect([testBodies, container.querySelector('[data-result="0"]')?.textContent.includes('Sent'), container.querySelector('[data-result="1"]')?.textContent.includes('Timed out')]).toEqual([[{ urls: ['tgram://masked', 'json://localhost/hook'] }], true, true]);
    const msgForm = must(container.querySelector<HTMLFormElement>('form[data-messages]')), msgSave = must(msgForm.querySelector<HTMLButtonElement>('button[type="submit"]'));
    expect(msgSave.disabled).toBe(true);
    await step(() => { must(msgForm.querySelector<HTMLInputElement>('input[name="warning"]')).click(); });
    await step(() => { msgForm.requestSubmit(); });
    expect(putBodies[1]).toMatchObject({ changed: ['notifications'], notifications: { warning: false, quiet: { from: '22:00', to: '07:00' } } });
    expect([runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['notifications'], msgSave.disabled]).toEqual(['n3', true]);
    expect(runtime.queryClient.getQueryData<StatePayload>(queryKeys.state)?.config?.['notifications']).toMatchObject({ warning: false });
  });

  it('preserves edits typed while a Messages save is in flight and renders Reload on 409', async () => {
    const putBodies: Array<Record<string, unknown>> = [];
    let releaseFirstPut: (() => void) | null = null, putCount = 0, current = uiCfg({ quiet: { from: '22:00', to: '07:00' } });
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config' && init?.method === 'PUT') {
        const body = jsonBody(init);
        putBodies.push(body);
        if (++putCount === 1) return new Promise<Response>((resolve) => {
          releaseFirstPut = () => {
            current = uiCfg(body['notifications'] as Record<string, unknown>, 'n2');
            resolve(new Response(JSON.stringify(current.config), { status: 200, headers: { 'Content-Type': 'application/json' } }));
          };
        });
        if (putCount === 2) { current = uiCfg(body['notifications'] as Record<string, unknown>, 'n3'); return json(current.config); }
        return putCount === 3 ? text('Invalid quiet hours', 400, 'Bad Request') : text('Notifications changed elsewhere', 409, 'Conflict');
      }
      return url === '/api/ui/config' ? json(current) : json({});
    });
    const { container, live } = mountNotifications(fetchImpl);
    await flush();
    const msgForm = must(container.querySelector<HTMLFormElement>('form[data-messages]')), warn = must(msgForm.querySelector<HTMLInputElement>('input[name="warning"]')), disk = must(msgForm.querySelector<HTMLInputElement>('input[name="ev_disk"]')), save = must(msgForm.querySelector<HTMLButtonElement>('button[type="submit"]'));
    await step(() => { warn.click(); });
    await step(() => { msgForm.requestSubmit(); });
    act(() => { disk.click(); });
    await step(() => { releaseFirstPut?.(); });
    expect([disk.checked, save.disabled, live.textContent === 'Saved']).toEqual([false, false, false]);
    await step(() => { msgForm.requestSubmit(); });
    expect(putBodies[1]).toMatchObject({ changed: ['notifications'], notifications: { warning: false, events: { disk: false } } });
    expect(save.disabled).toBe(true);
    await step(() => { warn.click(); });
    await step(() => { msgForm.requestSubmit(); });
    expect([container.querySelector('[data-refused]')?.textContent.includes('Invalid quiet hours'), container.querySelector('[data-reload]')]).toEqual([true, null]);
    act(() => { disk.click(); });
    expect(container.querySelector('[data-refused]')?.textContent).toBe('');
    await step(() => { msgForm.requestSubmit(); });
    expect([container.querySelector('[data-refused]')?.textContent.includes('Notifications changed elsewhere'), container.querySelector('[data-reload]') !== null]).toEqual([true, true]);
  });

  it('retries failed initial load and runs typed Web Push subscribe, test, and unsubscribe flows', async () => {
    const EP = 'https://push.example/device-1';
    type Sub = { endpoint: string; options: { applicationServerKey: ArrayBuffer }; toJSON: () => Record<string, unknown>; unsubscribe: () => Promise<boolean> };
    let sub: Sub | null = null, subscribed = false, configCalls = 0;
    const seen: string[] = [], unsubSpy = vi.fn(() => { sub = null; return Promise.resolve(true); });
    const reg = { pushManager: { getSubscription: vi.fn(() => Promise.resolve(sub)), subscribe: vi.fn((o: { applicationServerKey: Uint8Array }) => Promise.resolve(sub = { endpoint: EP, options: { applicationServerKey: o.applicationServerKey.buffer as ArrayBuffer }, toJSON: () => ({ endpoint: EP, keys: { p256dh: 'k', auth: 'a' } }), unsubscribe: unsubSpy })) } };
    const origSw = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker');
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: { register: vi.fn(() => Promise.resolve(reg)), ready: Promise.resolve(reg) } });
    vi.stubGlobal('PushManager', function PushManager() {});
    vi.stubGlobal('Notification', { permission: 'default', requestPermission: vi.fn(() => Promise.resolve('granted')) });
    onTestFinished(() => { if (origSw) Object.defineProperty(navigator, 'serviceWorker', origSw); else delete (navigator as unknown as Record<string, unknown>)['serviceWorker']; });
    const { container } = mountNotifications(vi.fn<typeof fetch>((input) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return ++configCalls === 1 ? text('Could not read config.yaml', 503, 'Service Unavailable') : json(uiCfg());
      if (url === '/api/push/status') { seen.push('status'); return json({ subscribed }); }
      if (url === '/api/push/key') { seen.push('key'); return json({ key: 'AQID' }); }
      if (url === '/api/push/subscribe') { seen.push('subscribe'); subscribed = true; return json({ devices: 1 }); }
      if (url === '/api/push/test') { seen.push('test'); return json({ sent: 1 }); }
      if (url === '/api/push/unsubscribe') { seen.push('unsubscribe'); subscribed = false; return json({ devices: 0 }); }
      return json({});
    }));
    await flush();
    expect(container.textContent).toContain('Can’t Load Notifications');
    await step(() => { Array.from(container.querySelectorAll('button')).find((b) => b.textContent.includes('Try Again'))?.click(); });
    const sw = must(container.querySelector<HTMLInputElement>('input[name="push"]'));
    expect(sw.checked).toBe(false);
    await step(() => { sw.click(); });
    expect(sw.checked).toBe(true);
    await step(() => { must(container.querySelector<HTMLButtonElement>('[data-push-test]')).click(); });
    await step(() => { sw.click(); });
    expect([sw.checked, unsubSpy.mock.calls.length, seen]).toEqual([false, 1, ['key', 'subscribe', 'status', 'test', 'unsubscribe']]);
  });
});
