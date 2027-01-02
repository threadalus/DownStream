import { onlineManager } from '@tanstack/react-query';
import { RouterContextProvider } from '@tanstack/react-router';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, onTestFinished, vi } from 'vitest';
import { createAppRouter } from '../../App';
import { AppRuntimeProvider, createAppRuntime } from '../../app/index';
import { queryKeys } from '../../query/index';
import { ConfirmProvider } from '../../ui/index';
import { ServicesScreen, type ServicesScreenProps } from './ServicesScreen';

const auth = '/api/downloader/authentication/DEMO';
const statusUrl = '/api/status?auth=1';
const checksUrl = '/api/service-checks';
const idle = { running: 0, queued: 0, approvals: [] };
const prompt = { service: 'DEMO', state: 'waiting', prompt: 'Enter code' };
const waiting = { ...idle, authentication_setups: [prompt] };
const validated = { DEMO: { state: 'validated' } };
const names = { DEMO: 'Demo' };
const advance = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const click = (selector: string) => act(async () => {
  const button = document.querySelector<HTMLButtonElement>(selector);
  expect(button, selector).not.toBeNull();
  button?.click();
  await Promise.resolve();
});

async function mount(
  respond: (path: string, init: RequestInit) => Response | Promise<Response> | undefined,
  { locked = false, ...props }: ServicesScreenProps & { locked?: boolean } = {},
) {
  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('EventSource', class { close() {} });
  const requests: string[] = [];
  const runtime = createAppRuntime({
    fetchImpl: async (input, init = {}) => {
      const path = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      requests.push(`${init.method ?? 'GET'} ${path}`);
      const response = respond(path, init);
      if (response) return response;
      switch (path) {
        case '/api/state': return Response.json({ service_names: names });
        case '/api/ui/config': return Response.json({
          config: { versions: {} }, services: ['DEMO'], service_names: names, backups: { saved: [] }, dl_options: [],
        });
        case statusUrl: return Response.json({
          downloader: { ok: true }, authentication: validated, authentication_methods: { DEMO: ['credentials', 'cookies'] },
        });
        case '/api/cookies': return Response.json({ used: ['DEMO'], files: {} });
        case checksUrl: return Response.json({ running: false, services: {} });
        case '/api/busy': return Response.json(idle);
        default: return Response.json({});
      }
    },
  });
  const release = locked ? runtime.signInLock.begin('OTHER') : undefined;
  runtime.session.enterApp();
  const container = document.createElement('main');
  container.id = 'main';
  document.body.append(container);
  const root = createRoot(container);
  onTestFinished(async () => {
    await act(async () => { root.unmount(); await Promise.resolve(); });
    runtime.dispose();
    runtime.queryClient.clear();
    container.remove();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });
  await act(async () => {
    root.render(
      <AppRuntimeProvider runtime={runtime} autoBoot={false}>
        <RouterContextProvider router={createAppRouter()}>
          <ConfirmProvider><ServicesScreen {...props} /></ConfirmProvider>
        </RouterContextProvider>
      </AppRuntimeProvider>,
    );
    await Promise.resolve();
  });
  await advance();
  const count = (path: string) => requests.filter((request) => request === 'GET ' + path).length;
  return { runtime, requests, count, container, release, leave: () => act(async () => { root.render(null); await Promise.resolve(); }) };
}

it('keeps the one-second sign-in poll exclusive when a two-second service check finishes', async () => {
  let signing = false;
  let checks = 0;
  const { runtime, count, requests, leave } = await mount((path, init) => {
    if (path === auth) signing = init.method === 'POST';
    if (path === '/api/busy' && signing) return Response.json(waiting);
    if (path === checksUrl) return Response.json({ running: ++checks === 1, services: {} });
    return undefined;
  });
  await click('[data-signin]');
  expect(runtime.signInLock.isActive()).toBe(true);
  expect(document.querySelector('dialog input')).not.toBeNull();
  expect(count('/api/busy')).toBe(2);
  await advance(999);
  expect(count('/api/busy')).toBe(2);
  await advance(1);
  expect(count('/api/busy')).toBe(3);
  await advance(999);
  expect(checks).toBe(1);
  await advance(1);
  await advance(10);
  expect(checks).toBe(2);
  await act(async () => { await runtime.invalidateQueries(); });
  expect(count(statusUrl)).toBe(1);
  expect(count('/api/busy')).toBe(4);
  await leave();
  expect(runtime.signInLock.isActive()).toBe(false);
  expect(requests.filter((request) => request === 'DELETE ' + auth)).toHaveLength(1);
  await advance(4_000);
  expect(count('/api/busy')).toBe(4);
});

it('does not consume a sign-in owned by another screen, then loads after the last release', async () => {
  const { count, release, container } = await mount(() => undefined, { locked: true });
  expect(count(statusUrl)).toBe(0);
  expect(count('/api/busy')).toBe(0);
  act(() => { release?.(); });
  await advance(1_010);
  expect(count(statusUrl)).toBe(1);
  expect(count('/api/busy')).toBe(1);
  expect(container.textContent).toContain('Demo');
});

it.each([
  { methods: ['cookies'], message: 'Demo Cookies', textareas: 1 },
  { methods: [], message: 'Demo has no sign-in here.', textareas: 0 },
])('opens "$message" from a sign-in link without starting authentication', async ({ methods, message, textareas }) => {
  const { requests } = await mount((path) => path === statusUrl
    ? Response.json({ downloader: { ok: true }, authentication_methods: { DEMO: methods } })
    : undefined, { signin: 'DEMO' });
  const dialog = document.querySelector('dialog[open]');
  expect(dialog?.textContent ?? '').toContain(message);
  expect(dialog?.querySelectorAll('textarea')).toHaveLength(textareas);
  expect(requests.filter((request) => request.startsWith('POST /api/downloader/authentication/'))).toEqual([]);
});

it('keeps fresh authentication when an older state request completes and caches the typed reads', async () => {
  let resolve!: (value: Response) => void;
  const state = new Promise<Response>((done) => { resolve = done; });
  const { runtime, container } = await mount((path) => path === '/api/state' ? state : undefined);
  expect(container.textContent).toContain('Demo');
  resolve(Response.json({ authentication: { DEMO: { needs_user_action: true } } }));
  await advance(10);
  const client = runtime.queryClient;
  expect(client.getQueryData(queryKeys.state)).toMatchObject({ authentication: validated });
  expect(client.getQueryData(queryKeys.services.status('auth'))).toMatchObject({ authentication: validated });
  expect(client.getQueryData(queryKeys.services.cookies)).toEqual({ used: ['DEMO'], files: {} });
  expect(client.getQueryData(queryKeys.services.checks)).toEqual({ running: false, services: {} });
  expect(client.getQueryData(queryKeys.config)).toMatchObject({ service_names: names });
});

function fill(selector: string, value: string) {
  const field = document.querySelector<HTMLInputElement | HTMLTextAreaElement>(selector);
  if (!field) throw new Error(`Missing ${selector}`);
  const prototype = field instanceof HTMLInputElement ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
  act(() => {
    Object.getOwnPropertyDescriptor(prototype, 'value')?.set?.call(field, value);
    field.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

it('keeps a refused code editable, clears settled mutation data and reloads after a refused cancellation', async () => {
  const sent: unknown[] = [];
  let signing = false;
  const { runtime, container, count } = await mount((path, init) => {
    if (path === auth) {
      signing = init.method === 'POST';
      if (!signing) return new Response('Cancel refused', { status: 409 });
    }
    if (path === '/api/busy' && signing) return Response.json(waiting);
    if (path === auth + '/input') {
      sent.push(JSON.parse(typeof init.body === 'string' ? init.body : '{}'));
      return new Response('Code refused', { status: 400 });
    }
    return undefined;
  });
  await click('[data-signin]');
  fill('dialog input', 'synthetic-code');
  await click('dialog [type=submit]');
  expect(sent).toEqual([{ response: 'synthetic-code' }]);
  expect(document.querySelector('dialog')?.textContent).toContain('Code refused');
  expect(document.querySelector<HTMLInputElement>('dialog input')?.value).toBe('synthetic-code');
  expect(JSON.stringify(runtime.queryClient.getMutationCache().getAll().map((m) => m.state))).not.toContain('synthetic-code');
  expect(runtime.signInLock.isActive()).toBe(true);
  await click('dialog [data-close]');
  expect(runtime.signInLock.isActive()).toBe(false);
  expect(count(statusUrl)).toBe(2);
  expect(container.textContent).toContain('Cancel refused');
});

it('keeps a refused cookie upload in the sheet and purges the submitted text on failure and success', async () => {
  const sent: unknown[] = [];
  const { runtime, count } = await mount((path, init) => {
    if (path !== '/api/cookies' || init.method !== 'POST') return undefined;
    sent.push(JSON.parse(typeof init.body === 'string' ? init.body : '{}'));
    return sent.length === 1 ? new Response('Upload refused', { status: 400 }) : Response.json({});
  });
  await click('[data-cookies]');
  fill('dialog input', '  Test  ');
  fill('dialog textarea', 'synthetic-file');
  await click('dialog [type=submit]');
  expect(document.querySelector('dialog')?.textContent).toContain('Upload refused');
  expect(document.querySelector('textarea')?.value).toBe('synthetic-file');
  expect(runtime.queryClient.getMutationCache().getAll()).toHaveLength(0);
  await click('dialog [type=submit]');
  const body = { service: 'DEMO', profile: 'Test', text: 'synthetic-file' };
  expect(sent).toEqual([body, body]);
  expect(runtime.queryClient.getMutationCache().getAll()).toHaveLength(0);
  expect(count('/api/cookies')).toBe(2);
  expect(document.querySelector('dialog')).toBeNull();
});

it('rejects a malformed Check All response without starting a poll', async () => {
  const { container, count } = await mount((path, init) =>
    path === checksUrl && init.method === 'POST' ? Response.json({ running: 'no', services: {} }) : undefined);
  await click('[data-checkall]');
  await advance(2_010);
  expect(container.querySelector('[role=alert]')?.textContent).toContain('service_checks.running');
  expect(count(checksUrl)).toBe(1);
});

it('releases the lock when start fails and aborts an outstanding busy read on unmount', async () => {
  let starts = 0;
  let signal: AbortSignal | null | undefined;
  const { runtime, requests, container, leave } = await mount((path, init) => {
    if (path === auth && init.method === 'POST' && ++starts === 1) return new Response('Start refused', { status: 409 });
    if (path === '/api/busy' && starts === 2) {
      signal = init.signal;
      return new Promise<Response>((_, reject) => {
        init.signal?.addEventListener('abort', () => { reject(new DOMException('Aborted', 'AbortError')); });
      });
    }
    return undefined;
  });
  await click('[data-signin]');
  expect(container.textContent).toContain('Start refused');
  expect(runtime.signInLock.isActive()).toBe(false);
  await click('[data-signin]');
  expect(runtime.signInLock.isActive()).toBe(true);
  await leave();
  expect(signal?.aborted).toBe(true);
  expect(requests.filter((request) => request === 'DELETE ' + auth)).toHaveLength(1);
  expect(runtime.signInLock.isActive()).toBe(false);
});

it.each(['network', 'Network'])('explains a terminal %s failure without changing the account', async (failure) => {
  let signing = false;
  const { runtime, requests, container } = await mount((path, init) => {
    if (path === auth) signing = init.method === 'POST';
    if (path === '/api/busy' && signing) {
      return Response.json({ ...idle, authentication_setups: [{ service: 'DEMO', state: 'error', failure }] });
    }
    return undefined;
  });
  await click('[data-signin]');
  expect(container.querySelector('dialog [role=alert]')?.textContent).toBe(
    'DownStream couldn’t reach Demo to sign you in. Check your connection, then try again.',
  );
  expect(runtime.signInLock.isActive()).toBe(false);
  expect(runtime.queryClient.getQueryData(queryKeys.services.status('auth'))).toMatchObject({ authentication: validated });
  expect(requests.filter((request) => request.endsWith(auth))).toEqual(['POST ' + auth]);
});

it('keeps polling after a temporary sign-in lookup failure and finishes the same sign-in', async () => {
  let polls = 0;
  const { runtime, requests, container, count } = await mount((path) => {
    if (path === auth) polls = 1;
    if (path === '/api/busy' && polls) {
      const state = polls++ === 1 ? 'unavailable' : 'authenticated';
      return Response.json({ ...idle, authentication_setups: [{ service: 'DEMO', state }] });
    }
    return undefined;
  });
  await click('[data-signin]');
  expect(runtime.signInLock.isActive()).toBe(true);
  await advance(999);
  expect(count('/api/busy')).toBe(2);
  await advance(1);
  expect(runtime.signInLock.isActive()).toBe(false);
  expect(count(statusUrl)).toBe(2);
  expect(container.querySelector('dialog')).toBeNull();
  expect(requests.filter((request) => request.endsWith(auth))).toEqual(['POST ' + auth]);
});

it('cancels conflicting reads before starting and preserves the prompt across failed background refreshes', async () => {
  const pending: AbortSignal[] = [];
  let abortedAtPost: boolean[] | undefined;
  let refresh = false;
  let signing = false;
  const { runtime } = await mount((path, init) => {
    if (path === auth) {
      signing = init.method === 'POST';
      if (signing) abortedAtPost = pending.map((signal) => signal.aborted);
    }
    if (path === '/api/busy' && signing) return Response.json(waiting);
    if (refresh && (path === statusUrl || path === '/api/busy') && init.signal) {
      pending.push(init.signal);
      return new Promise<Response>((_, reject) => {
        init.signal?.addEventListener('abort', () => { reject(new DOMException('Aborted', 'AbortError')); });
      });
    }
    if (signing && path === '/api/cookies') return new Response('Unavailable', { status: 503 });
    return undefined;
  });
  refresh = true;
  const previous = runtime.invalidateQueries();
  expect(pending).toHaveLength(2);
  await click('[data-signin]');
  expect(abortedAtPost).toEqual([true, true]);
  await previous;
  fill('dialog input', 'synthetic-draft');
  await act(async () => { await runtime.invalidateQueries(); });
  await advance(10);
  expect(document.querySelector<HTMLInputElement>('dialog input')?.value).toBe('synthetic-draft');
});

it('does not queue submitted codes for a later connection', async () => {
  let signing = false;
  const { runtime, requests } = await mount((path) => {
    if (path === auth) signing = true;
    if (path === '/api/busy' && signing) return Response.json(waiting);
    if (path === auth + '/input') return new Response('Offline', { status: 503 });
    return undefined;
  });
  await click('[data-signin]');
  fill('dialog input', 'synthetic-offline-code');
  onlineManager.setOnline(false);
  try {
    await click('dialog [type=submit]');
    expect(document.querySelector('dialog')?.textContent).toContain('Offline');
    expect(runtime.queryClient.isMutating()).toBe(0);
  } finally {
    onlineManager.setOnline(true);
  }
  await advance(5);
  expect(requests.filter((request) => request === 'POST ' + auth + '/input')).toHaveLength(1);
});

it('refreshes service data after allowing proxies and deleting a profile', async () => {
  let refused = true;
  let deleted: unknown;
  const { container, count } = await mount((path, init) => {
    if (path === '/api/downloader/allow-proxies' && init.method === 'POST') refused = false;
    if (path === statusUrl && refused) return Response.json({ downloader: { ok: true, proxy_refused: 1 } });
    if (path === '/api/cookies' && !deleted) return Response.json({ used: ['DEMO'], files: { DEMO: [{ profile: 'Test' }] } });
    if (path === '/api/cookies/delete' && init.method === 'POST') {
      deleted = JSON.parse(typeof init.body === 'string' ? init.body : '{}');
    }
    return undefined;
  });
  await click('[data-allow]');
  await advance(5);
  expect(container.querySelector('[data-allow]')).toBeNull();
  await click('[data-delete]');
  await click('dialog [value=yes]');
  await advance(5);
  expect(deleted).toEqual({ service: 'DEMO', profile: 'Test' });
  expect(container.querySelector('[data-delete]')).toBeNull();
  expect(count(statusUrl)).toBe(3);
  expect(count('/api/cookies')).toBe(3);
});

it('retries a failed Services read and tolerates unavailable display names', async () => {
  let reads = 0;
  const { container } = await mount((path) => {
    if (path === '/api/state') return Response.json({});
    if (path === '/api/ui/config') return new Response('Config unavailable', { status: 503 });
    if (path === statusUrl && ++reads === 1) return new Response('Status unavailable', { status: 503 });
    return undefined;
  });
  expect(container.textContent).toContain('Status unavailable');
  await click('[data-reload]');
  await advance(5);
  expect(container.querySelector('[data-signin]')?.getAttribute('aria-label')).toBe('Sign In to DEMO');
});
