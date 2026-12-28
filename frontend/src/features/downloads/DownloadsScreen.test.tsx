import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { RouterProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from '@tanstack/react-router';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { AppRuntimeProvider, createAppRuntime } from '../../app/index';
import { queryKeys, type StatePayload } from '../../query/index';
import { ConfirmProvider, resetAnnouncer } from '../../ui/index';
import { parseRunsPage } from './queries';
import { DownloadsScreen } from './DownloadsScreen';
import type { DownloadRun, PaginatedRunsResponse } from './downloadsModel';

const res = (b: unknown, status = 200) => new Response(typeof b === 'string' ? b : JSON.stringify(b), { status, headers: { 'Content-Type': typeof b === 'string' ? 'text/plain' : 'application/json' } });
const json = (b: unknown, s = 200) => Promise.resolve(res(b, s));
const urlOf = (i: Parameters<typeof fetch>[0]) => (typeof i === 'string' ? i : i instanceof URL ? `${i.pathname}${i.search}` : i.url);
const jsonBody = (init?: RequestInit) => (typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : undefined);
const BASE: DownloadRun = { id: 'run-fail-1', series: 'Harbor Lights', tvdbId: 900001, sxxeyy: 'S01E03', title: 'Low Tide', service: 'ATVP', outcome: 'failed', episodeId: 1003, batch: 'job-1', cause: 'Service timed out (ref 123abc)', started: '2026-12-05T09:00:00+00:00', ended: '2026-12-05T09:01:00+00:00' };
const ASK: DownloadRun = { id: 'run-live-1', series: 'Harbor Lights', tvdbId: 900001, sxxeyy: 'S01E04', title: 'High Tide', service: 'ATVP', outcome: 'running', step: 'downloading', batch: 'job-1', prompt: { id: 'p1', service: 'ATVP', text: 'Enter 6-digit code', run: 'run-live-1' } };
const STATE: StatePayload = { service_names: { ATVP: 'Apple TV+' }, series: [{ tvdbId: 900001, title: 'Harbor Lights' }], dl_options: [{ flag: '--acodec-priority', clearable: true }] };

class FakeES {
  static latest: FakeES | null = null;
  onmessage: ((e: { data: string; lastEventId?: string }) => void) | null = null;
  onerror: ((e: Event) => void) | null = null;
  close = vi.fn();
  constructor() { FakeES.latest = this; }
  emit(cards: DownloadRun[]) { this.onmessage?.({ data: JSON.stringify(cards), lastEventId: '' }); }
}
const setInput = (el: HTMLInputElement | null, v: string) => { act(() => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(el, v); el?.dispatchEvent(new Event('input', { bubbles: true })); el?.dispatchEvent(new Event('change', { bubbles: true })); }); };
const flush = async () => { for (let i = 0; i < 4; i += 1) await act(async () => { for (let j = 0; j < 4; j += 1) await Promise.resolve(); await new Promise((r) => window.setTimeout(r, 0)); }); };
const click = (el: Element | null, sel: string) => { act(() => { el?.querySelector<HTMLButtonElement>(sel)?.click(); }); };

function mountDownloads(fetchImpl: typeof fetch, initialNode: ReactNode) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); FakeES.latest = null;
  vi.stubGlobal('EventSource', FakeES); vi.stubGlobal('WebSocket', class { close = vi.fn(); addEventListener = vi.fn(); removeEventListener = vi.fn(); });
  const container = document.createElement('div'), liveEl = document.createElement('div'), mainEl = document.createElement('div');
  container.id = 'app'; liveEl.id = 'live'; mainEl.id = 'main'; container.append(mainEl); document.body.append(container, liveEl); resetAnnouncer();
  const runtime = createAppRuntime({ fetchImpl }); runtime.session.enterApp(); runtime.queryClient.setQueryData(queryKeys.state, STATE);
  let root = createRoot(mainEl);
  const render = (node: ReactNode, path = '/downloads') => {
    const rootRoute = createRootRoute({ component: () => <AppRuntimeProvider runtime={runtime} autoBoot={false}><ConfirmProvider routeKey={path}>{node}</ConfirmProvider></AppRuntimeProvider> });
    const router = createRouter({ routeTree: rootRoute.addChildren([createRoute({ getParentRoute: () => rootRoute, path: '/downloads', component: () => null }), createRoute({ getParentRoute: () => rootRoute, path: '/downloads/log/$run', component: () => null })]), history: createMemoryHistory({ initialEntries: [path] }) });
    act(() => { root.render(<RouterProvider router={router} />); });
  };
  render(initialNode);
  const remount = (node: ReactNode, path = '/downloads') => { act(() => { root.unmount(); }); root = createRoot(mainEl); render(node, path); };
  onTestFinished(() => { act(() => { root.unmount(); }); runtime.dispose(); container.remove(); liveEl.remove(); vi.unstubAllGlobals(); });
  return { container, runtime, remount };
}

describe('DownloadsScreen queries, mutations, prompt state, and retry origins', () => {
  it('rejects malformed history rows before rendering or paging them', () => {
    for (const invalid of [
      [null], { items: {}, total: 1 }, { items: [BASE], total: '1' },
      { items: [], total: 0, queued: [null] }, { items: [], total: 0, selected: { id: 1 } },
    ]) expect(() => parseRunsPage(invalid)).toThrow();
  });

  it('cancels a closed error log and can reopen or switch to another reference', async () => {
    const pendingLogs: Array<{ ref: string; signal: AbortSignal; resolve: (response: Response) => void }> = [];
    const other = { ...BASE, id: 'run-fail-2', sxxeyy: 'S01E04', episodeId: 1004, cause: 'Service timed out (ref 456def)' };
    const { container } = mountDownloads(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url.startsWith('/api/runs?')) return json([BASE, other]);
      if (url === '/api/leftovers') return json({ items: [], days: 7 });
      if (url === '/api/busy') return json({ running: 0, queued: 0, approvals: [] });
      if (url.startsWith('/api/downloader/log?ref=')) {
        const ref = new URL(url, 'http://localhost').searchParams.get('ref') ?? '';
        return new Promise<Response>((resolve) => {
          pendingLogs.push({ ref, signal: init?.signal as AbortSignal, resolve });
        });
      }
      return json(url === '/api/log' ? { running: false, updated: null } : url === '/api/state' ? STATE : {});
    }), <DownloadsScreen run={BASE.id} />);

    await flush();
    click(container, '[data-error-ref="123abc"]'); await flush();
    expect(pendingLogs).toHaveLength(1);
    const first = pendingLogs[0];
    if (!first) throw new Error('Expected the first downloader log request');
    click(container, 'dialog.sheet [data-close]'); await flush();
    expect(first.signal.aborted).toBe(true);
    first.resolve(res({ log: 'late trace' })); await flush();
    expect(container.querySelector('dialog.sheet pre')?.textContent).toBe('Loading…');

    click(container, '[data-error-ref="123abc"]'); await flush();
    const reopened = pendingLogs.filter(({ ref }) => ref === '123abc')[1];
    if (!reopened) throw new Error('Expected the reopened downloader log request');
    reopened.resolve(res({ log: 'loaded trace' })); await flush();
    expect(container.querySelector('dialog.sheet pre')?.textContent).toBe('loaded trace');

    click(container, 'dialog.sheet [data-close]'); await flush();
    click(container, 'a[href="#/downloads/log/run-fail-2"]'); await flush();
    click(container, '[data-error-ref="456def"]'); await flush();
    expect(container.querySelector('dialog.sheet')?.getAttribute('aria-label')).toBe('Error ref 456def');
    expect(pendingLogs.at(-1)?.ref).toBe('456def');
    pendingLogs.at(-1)?.resolve(res({ log: 'second trace' })); await flush();
    expect(container.querySelector('dialog.sheet pre')?.textContent).toBe('second trace');
  });

  it('uses parameterized queries for runs, leftovers, job options, and downloader log, and guards /api/busy during SignInLock', async () => {
    const urls: string[] = [];
    const p1: PaginatedRunsResponse = { items: Array.from({ length: 20 }, (_, i) => ({ ...BASE, id: `r-${String(i)}`, sxxeyy: `S01E${String(i + 1).padStart(2, '0')}`, episodeId: 2000 + i })), total: 22, queued: [], counts: { all: 22, failed: 22 }, selected: null };
    const p2: PaginatedRunsResponse = { items: [{ ...BASE, id: 'r-20', sxxeyy: 'S01E21', episodeId: 2020 }, { ...BASE, id: 'r-21', sxxeyy: 'S01E22', episodeId: 2021 }], total: 22, queued: [], counts: { all: 22, failed: 22 }, selected: null };
    const { container, runtime, remount } = mountDownloads(vi.fn<typeof fetch>((input) => {
      const url = urlOf(input); urls.push(url);
      if (url.startsWith('/api/runs?')) return json(url.includes('offset=20') ? p2 : p1);
      if (url === '/api/leftovers') return json({ items: [{ folder: 'ep-1', series: 'Harbor Lights', sxxeyy: 'S01E02', size: 1e9, since: 1700000000 }], days: 7 });
      if (url === '/api/busy') return json({ running: 0, queued: 0, approvals: [] });
      if (url === '/api/jobs/job-1/options') return json({ options: { '--quality': '1080' }, service_options: { '--region': 'au' } });
      if (url === '/api/downloader/log?ref=123abc') return json({ log: 'Error ref 123abc: <b>missing</b>' });
      return json(url === '/api/log' ? { running: false, updated: null } : url === '/api/state' ? STATE : {});
    }), <DownloadsScreen run="r-0" />);
    await flush();
    expect([runtime.queryClient.getQueryData(queryKeys.leftovers), runtime.queryClient.getQueriesData({ queryKey: queryKeys.runs.all }).length > 0, urls.some((u) => u.includes('run_id=r-0'))]).toEqual([expect.objectContaining({ items: [expect.objectContaining({ folder: 'ep-1' })] }), true, true]);
    click(container, '[data-more]'); await flush(); expect([urls.some((u) => u.includes('offset=20')), container.querySelectorAll('.hrow').length]).toEqual([true, 22]);
    click(container, '[data-hfilter="failed"]'); await flush(); click(container, '[data-error-ref="123abc"]'); await flush();
    expect([urls.some((u) => u.includes('outcome=failed')), container.querySelector('dialog pre[role="log"]')?.textContent.includes('<b>missing</b>'), runtime.queryClient.getQueriesData({ predicate: (q) => q.queryKey.includes('123abc') }).length > 0]).toEqual([true, true, true]);
    act(() => { FakeES.latest?.emit([{ ...ASK, prompt: null }]); }); await flush(); click(container, '[data-job-opts="job-1"]'); await flush();
    expect(runtime.queryClient.getQueriesData({ predicate: (q) => q.queryKey.includes('job-1') }).length).toBeGreaterThan(0);
    const release = runtime.signInLock.begin('ATVP'), busyBefore = urls.filter((u) => u === '/api/busy').length;
    runtime.queryClient.setQueryData(queryKeys.busy, { running: 1, queued: 0, approvals: [{ run: 'run-live-1', service: 'ATVP', message: 'Approve device\nCode: ZZZZ-9999' }] });
    remount(<DownloadsScreen />); await flush();
    act(() => { FakeES.latest?.emit([{ ...ASK, prompt: null }]); window.dispatchEvent(new Event('online')); }); await flush();
    expect([urls.filter((u) => u === '/api/busy').length, container.textContent.includes('ZZZZ-9999')]).toEqual([busyBefore, true]);
    release();
  });

  it('keeps prompt drafts across refetches and route switches but never caches settled answers', async () => {
    const calls: Array<{ method: string; url: string; body: Record<string, unknown> | undefined }> = [];
    let failInput = true;
    const { container, runtime, remount } = mountDownloads(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input); calls.push({ method: init?.method ?? 'GET', url, body: jsonBody(init) });
      if (url.startsWith('/api/runs?')) return json([ASK, BASE]);
      if (url === '/api/leftovers') return json({ items: [], days: 7 });
      if (url === '/api/busy') return json({ running: 1, queued: 0, approvals: [] });
      if (url === '/api/runs/run-live-1/input' && failInput) { failInput = false; return json('Try again', 500); }
      return json(url === '/api/log' ? { running: false, updated: null } : url === '/api/state' ? STATE : { sent: true });
    }), <DownloadsScreen />);
    await flush(); act(() => { FakeES.latest?.emit([ASK]); }); await flush();
    const ans = () => container.querySelector<HTMLInputElement>('form[data-answer="run-live-1"] input[name="answer"]');
    setInput(ans(), '481516');
    await act(async () => { await runtime.invalidateQueries({ queryKey: queryKeys.runs.all }); });
    remount(<DownloadsScreen run={BASE.id} />, `/downloads/log/${BASE.id}`); await flush(); expect(ans()?.value).toBe('481516');
    remount(<DownloadsScreen />, '/downloads'); await flush(); expect(ans()?.value).toBe('481516');
    act(() => { FakeES.latest?.emit([{ ...ASK, prompt: { id: 'p2', service: 'ATVP', text: 'Enter PIN', run: 'run-live-1' } }]); }); await flush(); expect(ans()?.value).toBe('');
    act(() => { FakeES.latest?.emit([ASK]); }); await flush();
    const cachedMutations = () => JSON.stringify(runtime.queryClient.getMutationCache().getAll().map((m) => m.state));
    const submit = () => { act(() => { ans()?.form?.requestSubmit(); }); };
    submit(); await flush();
    expect(container.textContent).toContain('Try again');
    expect(ans()?.value).toBe('481516');
    expect.soft(cachedMutations()).not.toContain('481516');

    const release = runtime.signInLock.begin('ATVP');
    const beforeRetry = calls.length;
    setInput(ans(), '234567');
    submit(); await flush();
    const sent = calls.filter((c) => c.method === 'POST' && c.url === '/api/runs/run-live-1/input');
    expect(sent.map((c) => c.body?.['response'])).toEqual(['481516', '234567']);
    expect(ans()?.value).toBe('');
    const refreshed = calls.slice(beforeRetry).map((c) => c.url);
    expect(refreshed).not.toContain('/api/busy');
    expect(refreshed).toContainEqual(expect.stringMatching(/^\/api\/runs\?/));
    release();
    expect.soft(cachedMutations()).not.toContain('234567');
    remount(null); await flush();
    expect(cachedMutations()).not.toMatch(/481516|234567/);
  });

  it('keeps retry origins outside invalidateQueries and runs mutations with SignInLock-safe invalidation', async () => {
    const calls: Array<{ method: string; url: string; body: Record<string, unknown> | undefined }> = [];
    const rows: DownloadRun[] = [BASE, { ...BASE, id: 'w-1', sxxeyy: 'S01E05', episodeId: 1005, waiting: true, outcome: 'running', paused: false }, { ...BASE, id: 'w-2', sxxeyy: 'S01E08', episodeId: 1008, waiting: true, outcome: 'running', paused: false }, { ...BASE, id: 'p-1', sxxeyy: 'S01E06', episodeId: 1006, waiting: true, outcome: 'running', paused: true, batch: 'job-2', pause_all: true }, { ...BASE, id: 'c-1', sxxeyy: 'S01E09', episodeId: 1009, outcome: 'cancelled', batch: 'job-3' }];
    let resolveRetry: ((r: Response) => void) | null = null;
    const { container, runtime, remount } = mountDownloads(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input), method = init?.method ?? 'GET'; calls.push({ method, url, body: jsonBody(init) });
      if (url.startsWith('/api/runs?')) return json(rows);
      if (url === '/api/leftovers') return json({ items: [{ folder: 'ep-1', series: 'Harbor Lights', sxxeyy: 'S01E02', size: 1e9, since: 1700000000 }], days: 7 });
      if (url === '/api/busy') return json({ running: 0, queued: 3, approvals: [] });
      if (url === '/api/ui/download' && method === 'POST') return new Promise<Response>((r) => { resolveRetry = r; });
      return json(url === '/api/log' ? { running: false, updated: null } : url === '/api/state' ? STATE : { ok: true });
    }), <DownloadsScreen run={BASE.id} />);
    await flush(); click(container, `[data-retry="${BASE.id}"]`); await flush();
    await act(async () => { await runtime.queryClient.invalidateQueries(); }); expect(container.textContent).toContain('Retrying…');
    const release = runtime.signInLock.begin('ATVP'), busyBefore = calls.filter((c) => c.url === '/api/busy').length;
    act(() => { resolveRetry?.(res({ outcome: 'added' })); }); await flush();
    await act(async () => { await runtime.queryClient.invalidateQueries(); });
    remount(<DownloadsScreen run={BASE.id} />, `/downloads/log/${BASE.id}`); await flush();
    expect([container.textContent.includes('Retry queued'), calls.filter((c) => c.url === '/api/busy').length]).toEqual([true, busyBefore]);
    act(() => { for (const sel of ['[data-pause-all]', '[data-resume-all]', '[data-resume="job-2"]', '[data-requeue="c-1"]', '[data-import="ep-1"]']) container.querySelector<HTMLButtonElement>(sel)?.click(); });
    await flush();
    for (const p of ['/api/jobs/pause-all', '/api/jobs/resume-all', '/api/jobs/job-2/resume', '/api/queue/1009/add', '/api/leftovers/import']) expect(calls.some((c) => c.method === 'POST' && c.url === p)).toBe(true);
    expect(calls.filter((c) => c.url === '/api/busy').length).toBe(busyBefore);
    release();
    await act(async () => { await runtime.resetSession(); runtime.session.enterApp(); }); runtime.queryClient.setQueryData(queryKeys.state, STATE);
    remount(<DownloadsScreen run={BASE.id} />, `/downloads/log/${BASE.id}`); await flush(); expect(container.querySelector(`[data-retry="${BASE.id}"]`)).not.toBeNull();
  });

  it('isolates prompts sharing a promptId across different runs and clears them on resetSession', async () => {
    const ask2: DownloadRun = { ...ASK, id: 'run-live-2', sxxeyy: 'S01E05', prompt: { id: 'p1', service: 'ATVP', text: 'Enter 6-digit code', run: 'run-live-2' } };
    const { container, runtime, remount } = mountDownloads(vi.fn<typeof fetch>((input) => {
      const url = urlOf(input);
      if (url.startsWith('/api/runs?')) return json([ASK, ask2]);
      if (url === '/api/leftovers') return json({ items: [], days: 7 });
      if (url === '/api/busy') return json({ running: 1, queued: 0, approvals: [] });
      return json(url === '/api/log' ? { running: false, updated: null } : url === '/api/state' ? STATE : {});
    }), <DownloadsScreen />);
    await flush(); act(() => { FakeES.latest?.emit([ASK]); }); await flush();
    const inputFor = (id: string) => container.querySelector<HTMLInputElement>(`form[data-answer="${id}"] input[name="answer"]`);
    setInput(inputFor('run-live-1'), '111222');
    act(() => { FakeES.latest?.emit([ask2]); }); await flush();
    expect(inputFor('run-live-2')?.value).toBe('');
    setInput(inputFor('run-live-2'), '999888');
    act(() => { FakeES.latest?.emit([ASK]); }); await flush();
    expect(inputFor('run-live-1')?.value).toBe('111222');
    await act(async () => { await runtime.resetSession(); runtime.session.enterApp(); });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    remount(<DownloadsScreen />); await flush(); act(() => { FakeES.latest?.emit([ASK]); }); await flush();
    expect(inputFor('run-live-1')?.value).toBe('');
  });

  it('rolls back retry origins on error and runs remaining run, job, queue, leftover, and options mutations with SignInLock-inactive busy refresh', async () => {
    const calls: Array<{ method: string; url: string; body: Record<string, unknown> | undefined }> = [];
    const confirmYes = () => { act(() => { document.querySelector<HTMLButtonElement>('dialog.confirm button[value="yes"]')?.click(); }); };
    const unavailable: DownloadRun = { ...BASE, id: 'run-unavail-1', sxxeyy: 'S01E07', episodeId: 1007, outcome: 'unavailable', cause: 'Service unavailable' };
    const queued: DownloadRun = { ...BASE, id: 'w-q1', sxxeyy: 'S01E05', episodeId: 1005, waiting: true, outcome: 'running', paused: false };
    const liveNoPrompt: DownloadRun = { ...ASK, prompt: null };
    let releaseRefresh!: () => void;
    const refresh = new Promise<void>((resolve) => { releaseRefresh = resolve; });
    const { container } = mountDownloads(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input), method = init?.method ?? 'GET'; calls.push({ method, url, body: jsonBody(init) });
      if (url.startsWith('/api/runs?')) return json([BASE, unavailable, queued]);
      if (url === '/api/leftovers') return json({ items: [{ folder: 'ep-del', series: 'Harbor Lights', sxxeyy: 'S01E02', size: 1e9, since: 1700000000 }], days: 7 });
      if (url === '/api/busy') return json({ running: 1, queued: 1, approvals: [] });
      if (url === '/api/jobs/job-1/options' && method === 'GET') {
        if (calls.some((c) => c.url === url && c.method === 'POST')) {
          return refresh.then(() => res({ options: { '--quality': '720' }, service_options: {} }));
        }
        return json({ options: { '--quality': '1080' }, service_options: { '--region': 'au' } });
      }
      if (url === '/api/ui/download' && method === 'POST') {
        const body = jsonBody(init);
        return body?.['defer'] ? json({ retry_at: Math.floor(Date.now() / 1000) + 1800 }) : json('Retry refused', 500);
      }
      return json(url === '/api/log' ? { running: false, updated: null } : url === '/api/state' ? STATE : { ok: true });
    }), <DownloadsScreen run={BASE.id} />);
    await flush(); act(() => { FakeES.latest?.emit([liveNoPrompt]); }); await flush();
    const busyBefore = calls.filter((c) => c.url === '/api/busy').length;
    click(container, `[data-retry="${BASE.id}"]`); await flush();
    expect([container.querySelector(`[data-retry="${BASE.id}"]`) !== null, container.textContent.includes('Retry refused')]).toEqual([true, true]);
    click(container, '[data-job-opts="job-1"]'); await flush();
    act(() => { document.querySelector<HTMLFormElement>('dialog.sheet form')?.requestSubmit(); }); await flush();
    releaseRefresh(); await flush();
    expect(document.querySelector('dialog.sheet form')).toBeNull();
    click(container, '[data-job-opts="job-1"]'); await flush();
    expect(document.querySelector<HTMLTextAreaElement>('dialog.sheet textarea[name="options"]')?.value).toContain('720');
    act(() => { document.querySelector('dialog.sheet')?.dispatchEvent(new Event('cancel')); }); await flush();
    click(container, '[data-job-pause="job-1"]'); await flush();
    click(container, `[data-stop="${liveNoPrompt.id}"]`); confirmYes(); await flush();
    click(container, '[data-job-stop="job-1"]'); confirmYes(); await flush();
    click(container, '[data-job-del="job-1"]'); confirmYes(); await flush();
    click(container, `[data-unqueue="${queued.id}"]`); confirmYes(); await flush();
    click(container, '[data-delete="ep-del"]'); confirmYes(); await flush();
    click(container, '[data-clear-hist]'); confirmYes(); await flush();
    click(container, `[data-key="h:${unavailable.id}"] a.t`); await flush();
    click(container, `[data-retry-later="${unavailable.id}"]`); await flush();
    for (const [method, url] of [
      ['POST', '/api/jobs/job-1/options'],
      ['POST', '/api/jobs/job-1/pause'],
      ['POST', `/api/runs/${liveNoPrompt.id}/stop`],
      ['POST', '/api/jobs/job-1/stop'],
      ['DELETE', '/api/jobs/job-1'],
      ['POST', `/api/queue/${String(queued.episodeId)}/remove`],
      ['POST', '/api/leftovers/delete'],
      ['POST', '/api/runs/clear'],
    ] as const) {
      expect(calls.some((c) => c.method === method && c.url === url), `${method} ${url}`).toBe(true);
    }
    expect(calls.some((c) => c.method === 'POST' && c.url === '/api/ui/download' && c.body?.['defer'] === true)).toBe(true);
    expect(calls.filter((c) => c.url === '/api/busy').length).toBeGreaterThan(busyBefore);
  });
});
