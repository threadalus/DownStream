import { onlineManager } from '@tanstack/react-query';
import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, onTestFinished, vi } from 'vitest';
import { AppRuntimeProvider, createAppRuntime } from '../../app/index';
import { queryKeys } from '../../query/index';
import { ConfirmProvider } from '../../ui/index';
import { DownloaderScreen } from './DownloaderScreen';

vi.mock('@tanstack/react-router', async (orig) => ({
  ...(await orig<typeof import('@tanstack/react-router')>()),
  Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => (
    <a href={`#${to}`} className={className}>
      {children}
    </a>
  ),
}));

const bodyOf = (init?: RequestInit) =>
  JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as Record<string, unknown>;

const flushQueries = async () => {
  for (let turn = 0; turn < 2; turn++) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
};

function fill(input: HTMLInputElement, value: string) {
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

async function mountWithPendingSettings({ locked = false, failLog = false } = {}) {
  const request = vi.fn<(path: string, init?: RequestInit) => Promise<unknown>>();
  const runtime = createAppRuntime({
    fetchImpl: async (input, init) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      return Response.json(await request(url, init));
    },
  });
  const release = locked ? runtime.signInLock.begin('ATVP') : undefined;
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  onTestFinished(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.unstubAllGlobals();
    runtime.dispose();
  });

  let resolveSettings!: (payload: unknown) => void;
  const pendingSettings = new Promise((resolve) => {
    resolveSettings = resolve;
  });

  request.mockImplementation((path) => {
    if (path === '/api/status?full=1') {
      return Promise.resolve({
        downloader: {
          ok: true,
          mode: 'local',
          version: '1.0.0',
          services: 1,
          jobs: [{ id: '0f1e2d3c4b5a', title: 'Harbor Lights', service: 'ATVP', status: 'queued' }],
          tools: [],
          caps: [],
          errors: {},
        },
      });
    }
    if (path === '/api/downloader/log') {
      if (failLog) return Promise.reject(new Error('offline'));
      return Promise.resolve({ log: 'ready' });
    }
    if (path === '/api/cookies') {
      return Promise.resolve({ used: ['ATVP'], files: {} });
    }
    if (path === '/api/downloader/settings') {
      return pendingSettings;
    }
    return Promise.resolve({});
  });

  await act(async () => {
    root.render(
      <AppRuntimeProvider runtime={runtime} autoBoot={false}>
        <ConfirmProvider routeKey="/settings/downloader">
          <DownloaderScreen />
        </ConfirmProvider>
      </AppRuntimeProvider>,
    );
    await Promise.resolve();
  });

  return {
    container, runtime, request, release,
    finishLoad: async () => {
      await act(async () => {
        resolveSettings({
          exists: true, read_only: false, base: 'v1',
          settings: {
            tag: '', tag_group_name: false, tag_imdb_tmdb: false, decryption: 'shaka',
            existing_file_policy: 'replace', tvdb_order: '', decrypt_segments: false, merge_segments: false,
            verify_keys_before_download: false, continue_downloads: false, title_cache_enabled: true,
            title_cache_time: 1800, update_checks: true, debug: false, debug_keys: false, debug_requests: false,
          },
          serve: { max_concurrent_downloads: 2, job_retention_hours: 24, history_limit: 100 },
        });
        await pendingSettings;
      });
      await flushQueries();
    },
  };
}

it('keeps keyboard focus on the Connections link when Downloader finishes loading', async () => {
  const { container, finishLoad } = await mountWithPendingSettings();
  const link = container.querySelector<HTMLAnchorElement>('a.back');
  expect(link?.textContent).toContain('Connections');
  link?.focus();
  expect(document.activeElement).toBe(link);

  await finishLoad();

  expect(container.querySelector('[data-restart]')).not.toBeNull();
  expect(link?.isConnected).toBe(true);
  expect(document.activeElement).toBe(link);
});

it('waits for the sign-in owner to finish before reading full status', async () => {
  const { request, release, runtime, finishLoad } = await mountWithPendingSettings({ locked: true });
  await finishLoad();
  const fullReads = () => request.mock.calls.filter(([url]) => url === '/api/status?full=1');
  expect(fullReads()).toHaveLength(0);
  expect(runtime.queryClient.getQueryData(queryKeys.services.cookies)).toMatchObject({ used: ['ATVP'] });
  release?.();
  await act(async () => {
    await vi.waitFor(() => {
      expect(runtime.queryClient.getQueryData(queryKeys.services.status('full'))).toMatchObject({ downloader: { ok: true } });
    });
  });
  expect(fullReads()).toHaveLength(1);
});

it('refreshes activity and service caches after maintenance without stealing sign-in results', async () => {
  const { container, runtime, request, finishLoad } = await mountWithPendingSettings();
  await finishLoad();
  const client = runtime.queryClient;
  const exclusive = [queryKeys.busy, queryKeys.services.status('auth')];
  const shared = [queryKeys.state, queryKeys.services.status(), queryKeys.runs.list, queryKeys.runs.live];
  for (const key of [...exclusive, ...shared]) client.setQueryData(key, {});
  expect(client.getQueryData(queryKeys.services.cookies)).toMatchObject({ used: ['ATVP'] });
  const run = async (action: string) => {
    const button = container.querySelector<HTMLButtonElement>(`[data-upkeep="${action}"]`);
    if (!button) throw new Error(`Missing ${action}`);
    act(() => { button.click(); });
    await flushQueries();
    expect(request).toHaveBeenCalledWith(`/api/downloader/maintenance/${action}`, expect.objectContaining({ method: 'POST' }));
  };
  const fullReads = () => request.mock.calls.filter(([url]) => url === '/api/status?full=1');
  const release = runtime.signInLock.begin('ATVP');
  await run('refresh-services');
  for (const key of shared) expect(client.getQueryState(key)?.isInvalidated).toBe(true);
  for (const key of [...exclusive, queryKeys.services.status('full')]) {
    expect(client.getQueryState(key)?.isInvalidated).toBe(false);
  }
  expect(fullReads()).toHaveLength(1);
  release();
  const respond = request.getMockImplementation();
  request.mockImplementation((url, init) => {
    if (url === '/api/cookies') return Promise.resolve({ used: [], files: {} });
    return respond?.(url, init) ?? Promise.resolve({});
  });
  await run('clear-finished');
  for (const key of exclusive) expect(client.getQueryState(key)?.isInvalidated).toBe(true);
  expect(fullReads()).toHaveLength(2);
  await act(async () => {
    await vi.waitFor(() => {
      expect(client.getQueryData(queryKeys.services.cookies)).toEqual({ used: [], files: {} });
    });
  });
});

it('keeps the saved settings base when an older read finishes late', async () => {
  const { container, runtime, request, finishLoad } = await mountWithPendingSettings();
  await finishLoad();
  const key = ['downloader', 'settings'];
  const old = runtime.queryClient.getQueryData(key);
  let resolveRead!: (value: unknown) => void;
  request.mockImplementationOnce(() => new Promise((resolve) => { resolveRead = resolve; }));
  const reading = runtime.queryClient.refetchQueries({ queryKey: key });
  request.mockResolvedValueOnce({ exists: true, base: 'v2', settings: { tag: 'saved' }, serve: {} });
  const submit = async () => {
    act(() => {
      container.querySelector<HTMLButtonElement>('#f-dlset button[type="submit"]')?.click();
    });
    await flushQueries();
  };
  await submit();
  expect(request).toHaveBeenCalledWith('/api/downloader/settings', expect.objectContaining({ method: 'PUT' }));
  expect(runtime.queryClient.getQueryData(key)).toMatchObject({ base: 'v2' });
  await act(async () => { resolveRead(old); await reading; });
  expect(runtime.queryClient.getQueryData(key)).toMatchObject({ base: 'v2' });
  await submit();
  const bases = request.mock.calls.filter(([, init]) => init?.method === 'PUT')
    .map(([, init]) => bodyOf(init)['base']);
  expect(bases).toEqual(['v1', 'v2']);
});

it('does not queue a job cancellation for a later reconnect', async () => {
  const { container, request, finishLoad } = await mountWithPendingSettings();
  await finishLoad();
  const cancels = () => request.mock.calls.filter(([url]) => url.endsWith('/cancel'));
  request.mockRejectedValueOnce(new Error('offline'));
  onlineManager.setOnline(false);
  try {
    act(() => { container.querySelector<HTMLButtonElement>('[data-cancel]')?.click(); });
    await flushQueries();
    expect(cancels()).toHaveLength(1);
    expect(container.querySelector('[data-cancel]')?.getAttribute('aria-busy')).not.toBe('true');
  } finally {
    onlineManager.setOnline(true);
    await flushQueries();
  }
  expect(cancels()).toHaveLength(1);
});

it('keeps the password and advanced fields out of query and mutation state', async () => {
  const { container, runtime, request, finishLoad } = await mountWithPendingSettings();
  await finishLoad();
  const cache = runtime.queryClient.getMutationCache();
  const states: unknown[] = [];
  onTestFinished(cache.subscribe(({ mutation }) => {
    if (mutation) states.push(mutation.state);
  }));
  const submitPassword = async () => {
    const input = document.querySelector<HTMLInputElement>('dialog input[name="password"]');
    if (!input) throw new Error('Missing password prompt');
    fill(input, 'fixture-password');
    act(() => { input.form?.requestSubmit(); });
    await flushQueries();
  };

  act(() => { container.querySelector<HTMLButtonElement>('[aria-labelledby="un-s"] button')?.click(); });
  expect(request.mock.calls.some(([url]) => url.endsWith('/fields'))).toBe(false);
  const fields = { serve: { api_secret: 'fixture-secret' } };
  request.mockResolvedValueOnce({ fields, versions: [], base: 'file-base' });
  onlineManager.setOnline(false);
  try {
    await submitPassword();
    expect(request.mock.calls.filter(([url]) => url.endsWith('/fields'))).toHaveLength(1);
  } finally {
    onlineManager.setOnline(true);
    await flushQueries();
  }
  expect(request).toHaveBeenCalledWith(
    '/api/downloader/config-file/fields',
    expect.objectContaining({ method: 'POST', body: JSON.stringify({ password: 'fixture-password' }) }),
  );
  act(() => { container.querySelector<HTMLButtonElement>('[aria-labelledby="advanced-settings"] button[type="submit"]')?.click(); });
  request.mockResolvedValueOnce({ exists: true, base: 'v2', settings: {}, serve: {} });
  await submitPassword();
  const apply = request.mock.calls.find(([url]) => url.endsWith('/config-file/apply'));
  expect(bodyOf(apply?.[1])).toMatchObject({ password: 'fixture-password', base: 'file-base', fields });
  expect(runtime.queryClient.getQueryData(['downloader', 'settings'])).toMatchObject({ base: 'v2' });
  expect(states).toContainEqual(expect.objectContaining({ status: 'pending' }));
  expect(JSON.stringify(states)).not.toMatch(/fixture-password|fixture-secret/);
  expect(JSON.stringify(runtime.queryClient.getQueryCache().getAll().map((q) => q.state)))
    .not.toMatch(/fixture-password|fixture-secret/);
});

it('keeps unsaved changes visible if a maintenance status refresh fails', async () => {
  const { container, request, finishLoad } = await mountWithPendingSettings();
  await finishLoad();
  const tag = container.querySelector<HTMLInputElement>('input[name="tag"]');
  if (!tag) throw new Error('Missing Group Tag');
  fill(tag, 'draft');
  const respond = request.getMockImplementation();
  request.mockImplementation((url, init) => url === '/api/status?full=1'
    ? Promise.reject(new Error('offline'))
    : respond?.(url, init) ?? Promise.resolve({}));
  act(() => { container.querySelector<HTMLButtonElement>('[data-upkeep="clear-temp"]')?.click(); });
  await flushQueries();
  expect(container.textContent).toContain('DownStream stopped answering');
  expect(container.querySelector<HTMLInputElement>('input[name="tag"]')?.value).toBe('draft');
});

it('keeps a cancellation busy until fresh status replaces the job and refreshes activity on restart', async () => {
  const { runtime, request, container, finishLoad } = await mountWithPendingSettings();
  await finishLoad();
  const client = runtime.queryClient;
  const activity = [queryKeys.busy, queryKeys.state, queryKeys.runs.live, queryKeys.runs.list];
  const seed = () => { for (const key of activity) client.setQueryData(key, {}); };
  const respond = request.getMockImplementation();
  let finishStatus!: (value: unknown) => void;
  const held = new Promise((resolve) => { finishStatus = resolve; });
  request.mockImplementation((url, init) => url === '/api/status?full=1' ? held : respond?.(url, init) ?? Promise.resolve({}));
  seed();
  act(() => { container.querySelector<HTMLButtonElement>('[data-cancel]')?.click(); });
  await flushQueries();
  expect(request).toHaveBeenCalledWith('/api/downloader/jobs/0f1e2d3c4b5a/cancel', expect.objectContaining({ method: 'POST' }));
  for (const key of activity) expect(client.getQueryState(key)?.isInvalidated).toBe(true);
  expect(container.querySelector('[data-cancel]')?.getAttribute('aria-busy')).toBe('true');
  await act(async () => { finishStatus({ downloader: { ok: true, mode: 'local', jobs: [] } }); await held; });
  await flushQueries();
  expect(container.textContent).toContain('No Jobs');

  seed();
  const settingsKey = ['downloader', 'settings'] as const;
  expect(client.getQueryData(settingsKey)).toMatchObject({ base: 'v1' });
  const respondAfterRestart = request.getMockImplementation();
  request.mockImplementation((url, init) => {
    if (url === '/api/downloader/settings') {
      return Promise.resolve({
        exists: true, read_only: false, base: 'v3',
        settings: { tag: '' }, serve: { max_concurrent_downloads: 2, job_retention_hours: 24, history_limit: 100 },
      });
    }
    return respondAfterRestart?.(url, init) ?? Promise.resolve({});
  });
  act(() => { container.querySelector<HTMLButtonElement>('[data-restart]')?.click(); });
  act(() => { container.querySelector<HTMLButtonElement>('dialog.confirm button[value="yes"]')?.click(); });
  await flushQueries();
  expect(request).toHaveBeenCalledWith('/api/downloader/restart', expect.objectContaining({ method: 'POST' }));
  for (const key of activity) expect(client.getQueryState(key)?.isInvalidated).toBe(true);
  expect(request.mock.calls.filter(([url]) => url === '/api/status?full=1')).toHaveLength(3);
  await act(async () => {
    await vi.waitFor(() => {
      expect(client.getQueryData(settingsKey)).toMatchObject({ base: 'v3' });
    });
  });
});

it('clears one service cache through the tagged clear endpoint', async () => {
  const { container, request, finishLoad } = await mountWithPendingSettings();
  await finishLoad();
  const button = container.querySelector<HTMLButtonElement>('[data-cache="ATVP"]');
  expect(button).not.toBeNull();
  act(() => { button?.click(); });
  await flushQueries();
  expect(request).toHaveBeenCalledWith(
    '/api/downloader/cache/ATVP/clear',
    expect.objectContaining({ method: 'POST' }),
  );
});

it('opens a previous config version while keeping the saved base for the next apply', async () => {
  const { container, runtime, request, finishLoad } = await mountWithPendingSettings();
  await finishLoad();
  const submitPassword = async () => {
    const input = document.querySelector<HTMLInputElement>('dialog input[name="password"]');
    if (!input) throw new Error('Missing password prompt');
    fill(input, 'fixture-password');
    act(() => { input.form?.requestSubmit(); });
    await flushQueries();
  };

  act(() => { container.querySelector<HTMLButtonElement>('[aria-labelledby="un-s"] button')?.click(); });
  const fields = { serve: { api_secret: 'fixture-secret' } };
  request.mockResolvedValueOnce({
    fields,
    versions: [{ id: 'v-old', at: '2026-01-01T00:00:00Z' }],
    base: 'file-base',
  });
  await submitPassword();
  expect(request).toHaveBeenCalledWith(
    '/api/downloader/config-file/fields',
    expect.objectContaining({ method: 'POST', body: JSON.stringify({ password: 'fixture-password' }) }),
  );

  const versionButton = container.querySelector<HTMLButtonElement>('button[aria-label^="Open version"]');
  expect(versionButton).not.toBeNull();
  act(() => { versionButton?.click(); });
  request.mockResolvedValueOnce({
    fields: { serve: { api_secret: 'fixture-old' } },
    versions: [{ id: 'v-old', at: '2026-01-01T00:00:00Z' }],
    base: 'other-base',
  });
  await submitPassword();
  expect(request).toHaveBeenCalledWith(
    '/api/downloader/config-file/fields',
    expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ password: 'fixture-password', id: 'v-old' }),
    }),
  );

  act(() => { container.querySelector<HTMLButtonElement>('[aria-labelledby="advanced-settings"] button[type="submit"]')?.click(); });
  request.mockResolvedValueOnce({ exists: true, base: 'v2', settings: {}, serve: {} });
  await submitPassword();
  const apply = request.mock.calls.find(([url]) => url.endsWith('/config-file/apply'));
  expect(bodyOf(apply?.[1])).toMatchObject({
    password: 'fixture-password',
    base: 'file-base',
    id: 'v-old',
    fields: { serve: { api_secret: 'fixture-old' } },
  });
  expect(runtime.queryClient.getQueryData(['downloader', 'settings'])).toMatchObject({ base: 'v2' });
});

it('keeps the settings form mounted while a previously unavailable log retries', async () => {
  const { container, request, finishLoad } = await mountWithPendingSettings({ failLog: true });
  await finishLoad();
  const tag = container.querySelector<HTMLInputElement>('input[name="tag"]');
  if (!tag) throw new Error('Missing Group Tag');
  fill(tag, 'draft');
  const respond = request.getMockImplementation();
  let finishLog!: (value: unknown) => void;
  const held = new Promise((resolve) => { finishLog = resolve; });
  request.mockImplementation((url, init) => url === '/api/downloader/log' ? held : respond?.(url, init) ?? Promise.resolve({}));
  act(() => { container.querySelector<HTMLButtonElement>('[data-upkeep="clear-temp"]')?.click(); });
  await flushQueries();
  expect(tag.isConnected).toBe(true);
  await act(async () => { finishLog({ log: 'recovered' }); await held; });
  await flushQueries();
  expect(container.querySelector('[role="log"]')?.textContent).toBe('recovered');
  expect(container.querySelector<HTMLInputElement>('input[name="tag"]')?.value).toBe('draft');
});
