import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRuntimeProvider, createAppRuntime, type AppRuntime } from '../../app/index';
import { queryKeys, type InboxPayload } from '../../query/index';
import { ConfirmProvider } from '../../ui/index';
import { LanguagesScreen, languagesQueryKeys } from './LanguagesScreen';

declare global { var IS_REACT_ACT_ENVIRONMENT: boolean | undefined; }
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const text = (body: string, status: number) => new Response(body, { status, headers: { 'Content-Type': 'text/plain' } });
const urlOf = (input: RequestInfo | URL) => (typeof input === 'string' ? input : input instanceof URL ? input.href : input.url);
const STATE = {
  config: { versions: { settings: 'v1' }, settings: { audio_accept: 'en', audio_prefer: 'fr' }, quality_ladders: [{ name: '1080p', profile: '1080p-web' }] },
  series: [{ tvdbId: 900001, title: 'Harbor Lights' }], authentication: {}, service_names: { ATVP: 'Apple TV+' }, health: {},
};
const UI_CONFIG = { config: { versions: { settings: 'v1' }, settings: { audio_accept: 'en', audio_prefer: 'fr' }, series: {} }, backups: { saved: [] }, dl_options: [], services: [], service_names: {} };
const makeInbox = (withQuestion = true): InboxPayload => ({
  items: withQuestion ? [
    { id: 'audio:1004', action: { kind: 'confirm-audio', done: false, episode: 1004, service: 'ATVP', label: 'Harbor Lights S01E04', text: 'The French audio is on Apple TV+' } },
    { id: 'audio:1005', action: { kind: 'confirm-audio', done: false, episode: 1005, service: 'ATVP', label: 'Harbor Lights S01E05', text: 'The German audio is on Apple TV+' } },
    { id: 'note:1', text: 'Download finished' },
  ] : [],
});
const ACCEPTED = { tvdbId: 900001, series: 'Harbor Lights', episodeId: 1001, episodeFileId: 5001, season: 1, number: 1, sxxeyy: 'S01E01', file: 'Harbor Lights - S01E01.mkv', audio: ['ja'], forced: [], lacks: 'accepted' as const, want: 'en, fr', waiting: false };
const PREFERRED = { tvdbId: 900001, series: 'Harbor Lights', episodeId: 1002, episodeFileId: 5002, season: 1, number: 2, sxxeyy: 'S01E02', file: 'Harbor Lights - S01E02.mkv', audio: ['en'], forced: [], lacks: 'preferred' as const, want: 'fr', waiting: false };
const makeLangs = (overrides: Record<string, unknown> = {}) => ({ scan: { running: false, done: 1, total: 1, series: '', errors: 0 }, checked: '2026-11-02T01:00:00+00:00', stopped: false, items: [ACCEPTED, PREFERRED], ...overrides });

let container: HTMLDivElement;
let root: Root | null = null;
let runtime: AppRuntime | null = null;
const flush = () => act(async () => { for (let i = 0; i < 4; i += 1) await new Promise((r) => setTimeout(r, 0)); });
const mount = (rt: AppRuntime, el: ReactNode) => { act(() => { root = createRoot(container); root.render(<AppRuntimeProvider runtime={rt} autoBoot={false}><ConfirmProvider routeKey="/downloads/languages">{el}</ConfirmProvider></AppRuntimeProvider>); }); };

beforeEach(() => {
  vi.stubGlobal('EventSource', class { onmessage = null; onerror = null; close = vi.fn(); });
  document.body.replaceChildren();
  const main = document.createElement('main'); main.id = 'main';
  container = document.createElement('div'); main.append(container);
  const live = document.createElement('div'); live.id = 'live';
  document.body.append(main, live);
});
afterEach(() => {
  if (root) { const cur = root; root = null; act(() => { cur.unmount(); }); }
  runtime?.dispose(); runtime = null;
  vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals();
});

describe('LanguagesScreen query and mutation integration', () => {
  it('shares queryKeys.inbox and queryKeys.config, loads /api/languages via useQuery, and runs all mutations', async () => {
    let fail = true;
    const posts: string[] = [];
    let stalePollResolve: ((res: Response) => void) | null = null;
    let langCalls = 0;
    runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input, init) => {
        const url = urlOf(input);
        if ((init?.method ?? 'GET') === 'POST') posts.push(url);
        if (url === '/api/state') return Promise.resolve(json(STATE));
        if (url === '/api/inbox') return Promise.resolve(json(makeInbox(true)));
        if (url === '/api/ui/config') return Promise.resolve(json(UI_CONFIG));
        if (url === '/api/runs?live=1') return Promise.resolve(json([]));
        if (url === '/api/profiles/preview') return Promise.resolve(json([]));
        if (url === '/api/languages') {
          if (fail) return Promise.resolve(text('Could not read languages_found.json', 503));
          langCalls += 1;
          if (langCalls === 1) return Promise.resolve(json(makeLangs()));
          if (langCalls === 2) return Promise.resolve(json(makeLangs({ scan: { running: true, done: 1, total: 2, series: 'Harbor Lights' }, checked: null })));
          if (langCalls === 3) return new Promise<Response>((r) => { stalePollResolve = r; });
          if (langCalls === 4) return Promise.resolve(json(makeLangs({ scan: { running: true, done: 1, total: 2, series: 'Harbor Lights' }, checked: null, items: [ACCEPTED, { ...PREFERRED, waiting: true }] })));
          return Promise.resolve(json(makeLangs({ items: [ACCEPTED, { ...PREFERRED, waiting: true }], stopped: true })));
        }
        return Promise.resolve(json({ running: 0, queued: 0, approvals: [], audio_questions: 0 }));
      }),
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.session.enterApp();

    mount(runtime, <LanguagesScreen />); await flush();
    expect(container.textContent).toContain('Could not read languages_found.json');
    fail = false;
    act(() => { Array.from(container.querySelectorAll<HTMLButtonElement>('button')).find((b) => b.textContent.includes('Try Again'))?.click(); }); await flush();
    expect([
      runtime.queryClient.getQueryCache().find({ queryKey: languagesQueryKeys.list })?.getObserversCount(),
      runtime.queryClient.getQueryCache().find({ queryKey: queryKeys.inbox })?.getObserversCount(),
      runtime.queryClient.getQueryCache().find({ queryKey: queryKeys.config })?.getObserversCount(),
    ].every((n) => (n ?? 0) > 0)).toBe(true);
    expect(container.textContent).toContain('The French audio is on Apple TV+');

    act(() => { container.querySelector<HTMLButtonElement>('[data-audio="1004"] button[data-aq="add"]')?.click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 260)); });
    expect(posts).toContain('/api/audio-upgrade/1004');
    const inbox = runtime.queryClient.getQueryData<InboxPayload>(queryKeys.inbox);
    expect(inbox?.items.map((item) => item.id)).toEqual(['audio:1005', 'note:1']);

    act(() => { container.querySelector<HTMLInputElement>('input[data-pick="1001"]')?.click(); container.querySelector<HTMLButtonElement>('button[data-go="accepted"]')?.click(); }); await flush();
    act(() => { Array.from(document.querySelectorAll<HTMLButtonElement>('dialog button')).find((b) => b.textContent === 'Replace')?.click(); }); await flush();
    expect(posts).toEqual(expect.arrayContaining(['/api/profiles/preview', '/api/ui/download']));
    expect(container.querySelector('input[data-pick="1001"]')).toBeNull();

    act(() => { container.querySelector<HTMLButtonElement>('button[data-check]')?.click(); }); await flush();
    expect(posts).toContain('/api/languages/check');

    act(() => { container.querySelector<HTMLInputElement>('input[data-pick="1002"]')?.click(); });
    void runtime.queryClient.refetchQueries({ queryKey: languagesQueryKeys.list }); await flush();
    act(() => { container.querySelector<HTMLButtonElement>('button[data-go="preferred"]')?.click(); }); await flush();
    expect(posts).toContain('/api/languages/wait'); expect(container.textContent).toContain('Watching');
    act(() => { stalePollResolve?.(json(makeLangs({ scan: { running: true, done: 1, total: 2 } }))); }); await flush();
    expect(container.textContent).toContain('Watching');

    const stopBtn = container.querySelector<HTMLButtonElement>('button[data-stop]');
    expect(stopBtn).not.toBeNull();
    act(() => { stopBtn?.click(); }); await flush();
    expect(posts).toContain('/api/languages/stop');
    expect(container.querySelector('button[data-stop]')).toBeNull();
    expect(container.textContent).toContain('Stopped');
  });

  it('preserves 1000 ms scan.running polling across 503 errors and reads /api/runs?live=1 on completion', async () => {
    vi.useFakeTimers();
    let langCalls = 0; let runsCalls = 0;
    runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input) => {
        const url = urlOf(input);
        if (url === '/api/state') return Promise.resolve(json(STATE));
        if (url === '/api/inbox') return Promise.resolve(json(makeInbox(false)));
        if (url === '/api/ui/config') return Promise.resolve(json(UI_CONFIG));
        if (url === '/api/runs?live=1') { runsCalls += 1; return Promise.resolve(json(runsCalls === 1 ? [] : [{ id: 'run-1', episodeId: 1001 }])); }
        if (url === '/api/languages') {
          langCalls += 1;
          if (langCalls === 1) return Promise.resolve(json(makeLangs({ scan: { running: true, done: 1, total: 3, series: 'Harbor Lights' }, checked: null })));
          return langCalls === 2 ? Promise.resolve(text('DownStream stopped answering', 503)) : Promise.resolve(json(makeLangs()));
        }
        return Promise.resolve(json({ running: 0, queued: 0, approvals: [], audio_questions: 0 }));
      }),
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.session.enterApp();

    mount(runtime, <LanguagesScreen />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); }); expect(container.textContent).toContain('Checking Harbor Lights');
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); }); expect(container.textContent).toContain('DownStream stopped answering');
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect([runsCalls, container.textContent.includes('DownStream stopped answering'), container.querySelector('input[data-pick="1001"]'), Boolean(container.querySelector('input[data-pick="1002"]'))]).toEqual([2, false, null, true]);
  });

  it('initializes dataRef from warm languages cache on remount so ended-run detection and post-Watch refresh work', async () => {
    let runsCalls = 0;
    let langCalls = 0;
    let failLangs = false;
    runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input) => {
        const url = urlOf(input);
        if (url === '/api/state') return Promise.resolve(json(STATE));
        if (url === '/api/inbox') return Promise.resolve(json(makeInbox(false)));
        if (url === '/api/ui/config') return Promise.resolve(json(UI_CONFIG));
        if (url === '/api/runs?live=1') { runsCalls += 1; return Promise.resolve(json(runsCalls === 1 ? [] : [{ id: 'run-2', episodeId: 1001 }])); }
        if (url === '/api/languages') {
          langCalls += 1;
          return failLangs ? Promise.resolve(text('Temporary 503', 503)) : Promise.resolve(json(makeLangs()));
        }
        return Promise.resolve(json({}));
      }),
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.queryClient.setQueryData(queryKeys.inbox, makeInbox(false));
    runtime.queryClient.setQueryData(queryKeys.config, UI_CONFIG);
    runtime.queryClient.setQueryData(languagesQueryKeys.list, makeLangs({ scan: { running: true, done: 1, total: 2, series: 'Harbor Lights' }, checked: null }));
    runtime.session.enterApp();

    mount(runtime, <LanguagesScreen />); await flush();
    await act(async () => { await new Promise((r) => setTimeout(r, 60)); });
    expect(runsCalls).toBe(2);
    expect(container.querySelector('input[data-pick="1001"]')).toBeNull();
    expect(document.getElementById('live')?.textContent).toContain('1 episode without their audio');

    act(() => { root?.unmount(); root = null; });
    failLangs = true; langCalls = 0;
    runtime.queryClient.setQueryData(languagesQueryKeys.list, makeLangs({ scan: { running: true, done: 1, total: 2, series: 'Harbor Lights' }, checked: null }));
    mount(runtime, <LanguagesScreen />); await flush();
    expect(langCalls).toBe(1);
    act(() => { container.querySelector<HTMLInputElement>('input[data-pick="1002"]')?.click(); });
    act(() => { container.querySelector<HTMLButtonElement>('button[data-go="preferred"]')?.click(); }); await flush();
    expect(langCalls).toBe(2);
  });

  it.each(['opening', 'completion'])('offers only episodes outside the latest queue when the %s read finishes last', async (last) => {
    const reads: Array<(response: Response) => void> = [];
    runtime = createAppRuntime({
      fetchImpl: (input) => {
        const url = urlOf(input);
        if (url === '/api/languages') return Promise.resolve(json(makeLangs()));
        if (url === '/api/runs?live=1') return new Promise<Response>((resolve) => { reads.push(resolve); });
        if (url === '/api/inbox') return Promise.resolve(json(makeInbox(false)));
        if (url === '/api/ui/config') return Promise.resolve(json(UI_CONFIG));
        return Promise.resolve(json(STATE));
      },
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.queryClient.setQueryData(languagesQueryKeys.list, makeLangs({ scan: { running: true, done: 1, total: 2 } }));
    runtime.session.enterApp();
    mount(runtime, <LanguagesScreen />); await flush();
    expect(reads).toHaveLength(2);

    const opening = () => reads[0]?.(json([{ id: 'old', episodeId: 1002 }]));
    const completion = () => reads[1]?.(json([{ id: 'new', episodeId: 1001 }]));
    const order = last === 'opening' ? [completion, opening] : [opening, completion];
    for (const respond of order) {
      respond();
      await flush();
    }

    expect(container.querySelector('input[data-pick="1001"]')).toBeNull();
    expect(container.querySelector('input[data-pick="1002"]')).not.toBeNull();
  });

  it('re-runs /api/runs?live=1 on Try Again after an initial outage so active downloads stay excluded', async () => {
    let outage = true;
    let runsCalls = 0;
    runtime = createAppRuntime({
      fetchImpl: vi.fn<typeof fetch>().mockImplementation((input) => {
        const url = urlOf(input);
        if (url === '/api/state') return Promise.resolve(json(STATE));
        if (url === '/api/inbox') return Promise.resolve(json(makeInbox(false)));
        if (url === '/api/ui/config') return Promise.resolve(json(UI_CONFIG));
        if (url === '/api/runs?live=1') {
          runsCalls += 1;
          return outage ? Promise.resolve(text('Server offline', 503)) : Promise.resolve(json([{ id: 'run-9', episodeId: 1001 }]));
        }
        if (url === '/api/languages') {
          return outage ? Promise.resolve(text('Server offline', 503)) : Promise.resolve(json(makeLangs()));
        }
        return Promise.resolve(json({}));
      }),
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.session.enterApp();

    mount(runtime, <LanguagesScreen />); await flush();
    expect(container.textContent).toContain('Server offline');
    expect(runsCalls).toBe(1);

    outage = false;
    act(() => { Array.from(container.querySelectorAll<HTMLButtonElement>('button')).find((b) => b.textContent.includes('Try Again'))?.click(); }); await flush();
    expect(runsCalls).toBe(2);
    expect(container.querySelector('input[data-pick="1001"]')).toBeNull();
    expect(container.querySelector('input[data-pick="1002"]')).not.toBeNull();
  });

  it('keeps Stop and one-second polling when reopened during the Check refresh', async () => {
    vi.useFakeTimers();
    let reads = 0;
    let resolveRead!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { resolveRead = resolve; });
    const running = makeLangs({ scan: { running: true, done: 1, total: 2, series: 'Harbor Lights' } });
    runtime = createAppRuntime({
      fetchImpl: (input) => {
        const url = urlOf(input);
        if (url === '/api/state') return Promise.resolve(json(STATE));
        if (url === '/api/inbox') return Promise.resolve(json(makeInbox(false)));
        if (url === '/api/ui/config') return Promise.resolve(json(UI_CONFIG));
        if (url === '/api/runs?live=1') return Promise.resolve(json([]));
        if (url === '/api/languages') {
          reads += 1;
          if (reads === 2) return pending;
          return Promise.resolve(json(reads === 1 ? makeLangs() : running));
        }
        return Promise.resolve(json({}));
      },
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.session.enterApp();
    const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    mount(runtime, <LanguagesScreen />);
    await advance(10);
    act(() => { container.querySelector<HTMLButtonElement>('button[data-check]')?.click(); });
    await advance(10);
    expect(reads).toBe(2);

    act(() => { root?.unmount(); });
    mount(runtime, <LanguagesScreen />);
    resolveRead(json(running));
    await advance(10);
    expect(container.querySelector('button[data-stop]')).not.toBeNull();
    const beforePoll = reads;
    await advance(1000);
    expect(reads).toBe(beforePoll + 1);
  });

  it.each([
    ['with languages set', UI_CONFIG, 'Harbor Lights - S01E01.mkv'],
    ['with no languages set', { ...UI_CONFIG, config: { ...UI_CONFIG.config, settings: {} } }, 'No Languages Set'],
  ])('shows the screen and the inbox error %s when the first inbox read fails', async (_, config, shown) => {
    const error = 'DownStream couldn’t read the inbox. Refresh the page to try again.';
    const langs = config === UI_CONFIG ? makeLangs() : makeLangs({ checked: null, items: [] });
    runtime = createAppRuntime({
      fetchImpl: (input) => {
        const url = urlOf(input);
        if (url === '/api/inbox') return Promise.resolve(text(error, 503));
        if (url === '/api/ui/config') return Promise.resolve(json(config));
        if (url === '/api/runs?live=1') return Promise.resolve(json([]));
        if (url === '/api/languages') return Promise.resolve(json(langs));
        return Promise.resolve(json(STATE));
      },
    });
    runtime.queryClient.setQueryData(queryKeys.state, STATE);
    runtime.session.enterApp();

    mount(runtime, <LanguagesScreen />); await flush();
    expect(container.textContent).toContain(shown);
    expect(container.textContent).not.toContain('Can’t Load Languages');
    expect(Array.from(container.querySelectorAll('[role="alert"]'), (el) => el.textContent)).toEqual([error]);
  });
});
