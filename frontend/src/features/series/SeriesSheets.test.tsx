import { act, useEffect, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { RouterProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from '@tanstack/react-router';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { AppRuntimeProvider, NavigationProvider, createAppRuntime, useNavigation, type BellSubview, type BellTab } from '../../app/index';
import { NotificationBell } from '../../app/NotificationBell';
import { queryKeys, type InboxPayload, type StatePayload, type UiConfigPayload } from '../../query/index';
import { resetAnnouncer } from '../../ui/index';
import { RemoteAskBanner } from './RemoteAskBanner';
import { SeriesSettingsSheet } from './SeriesSettingsSheet';
import { TrackPickerSheet } from './TrackPickerSheet';
import { seriesQueryKeys } from './queries';
import type { SeriesConfigEntry, SeriesEpisode, SeriesItem, TrackPlan } from './types';

const SERIES: SeriesItem = { id: 12, tvdbId: 900001, title: 'Severance', year: 2022, seasonCount: 2 };
const CFG: SeriesConfigEntry = { service: 'ATVP', title: 'Severance', since: '2025-01-01' };
const EPS: SeriesEpisode[] = [{ id: 101, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', hasFile: false, monitored: true }];
const ASK = { id: 'ask-1', at: '2026-12-25T10:05:00Z', title: 'Enter code', service: 'ATVP', action: { id: 'rl-1', kind: 'input', login: 'login-1', service: 'ATVP', text: 'Enter 6-digit code', done: false } };
const res = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const json = (body: unknown, status = 200) => Promise.resolve(res(body, status));
const urlOf = (i: Parameters<typeof fetch>[0]) => (typeof i === 'string' ? i : i instanceof URL ? i.pathname : i.url);
const jsonBody = (init?: RequestInit) => (typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : undefined);
const makeInbox = (items: Array<Record<string, unknown>> = [], unread = 0): InboxPayload => ({ lastSync: '2026-12-25T10:00:00Z', nextSync: '2026-12-25T11:00:00Z', read_at: '', unread, items });
const makeState = (hidden: number[] = []): StatePayload => ({ config: { versions: { 'series:900001': 'v1' }, settings: {}, series: { '900001': CFG }, hidden_series: hidden }, series: [SERIES], services: ['ATVP', 'AMZN'], service_names: { ATVP: 'Apple TV+', AMZN: 'Prime Video' }, health: {} });
const makeUiCfg = (hidden: number[] = []): UiConfigPayload => ({ config: { versions: { 'series:900001': 'v1' }, settings: {}, series: { '900001': CFG }, hidden_series: hidden }, backups: { saved: [] }, dl_options: [], services: ['ATVP', 'AMZN'], service_names: { ATVP: 'Apple TV+', AMZN: 'Prime Video' } });
const setVal = (el: HTMLInputElement | HTMLSelectElement | null, value: string, ev: 'input' | 'change' = 'input') => {
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  act(() => { Object.getOwnPropertyDescriptor(proto, 'value')?.set?.call(el, value); el?.dispatchEvent(new Event(ev, { bubbles: true })); });
};
const flush = async () => {
  for (let i = 0; i < 3; i += 1) await act(async () => {
    for (let j = 0; j < 4; j += 1) await Promise.resolve();
    if (vi.isFakeTimers()) await vi.advanceTimersByTimeAsync(0);
    else await new Promise((r) => window.setTimeout(r, 0));
  });
};

function BellOpener({ open, tab = 'requests', subview = 'main' }: { open: boolean; tab?: BellTab; subview?: BellSubview }) {
  const { openBell, closeBell } = useNavigation();
  useEffect(() => { if (open) openBell({ tab, subview }); else closeBell({ restoreFocus: false, restoreScroll: false }); }, [open, tab, subview, openBell, closeBell]);
  return null;
}

function mountApp(fetchImpl: typeof fetch, node: ReactNode, seed = false) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('EventSource', class { onmessage: unknown = null; onerror: unknown = null; close = vi.fn(); });
  const container = document.createElement('div'), liveEl = document.createElement('div');
  container.id = 'app'; liveEl.id = 'live';
  document.body.append(container, liveEl);
  resetAnnouncer();
  const runtime = createAppRuntime({ fetchImpl });
  runtime.session.enterApp();
  if (seed) { runtime.queryClient.setQueryData(queryKeys.state, makeState([])); runtime.queryClient.setQueryData(queryKeys.config, makeUiCfg([])); }
  let root = createRoot(container);
  const render = (next: ReactNode) => {
    const rootRoute = createRootRoute({ component: () => <AppRuntimeProvider runtime={runtime} autoBoot={false}><NavigationProvider>{next}</NavigationProvider></AppRuntimeProvider> });
    const router = createRouter({ routeTree: rootRoute.addChildren([createRoute({ getParentRoute: () => rootRoute, path: '/', component: () => null })]), history: createMemoryHistory({ initialEntries: ['/'] }) });
    act(() => { root.render(<RouterProvider router={router} />); });
  };
  render(node);
  const remount = (next: ReactNode) => { act(() => { root.unmount(); }); root = createRoot(container); render(next); };
  onTestFinished(() => { vi.useRealTimers(); act(() => { root.unmount(); }); runtime.dispose(); container.remove(); liveEl.remove(); vi.unstubAllGlobals(); });
  return { container, runtime, remount };
}

describe('Shared Inbox query and Series sheets', () => {
  it('skips malformed remote questions without hiding the next valid login', async () => {
    const broken = [{ login: 42 }, { text: {} }, { remote: [] }].map((fields, i) => ({
      ...ASK, id: `broken-${String(i)}`, action: { ...ASK.action, login: 'wrong', ...fields },
    }));
    const inbox = makeInbox([...broken, ASK]);
    const { container, runtime } = mountApp(
      (input) => json(urlOf(input) === '/api/inbox' ? inbox : makeState()),
      <RemoteAskBanner active series={SERIES} services={['ATVP']} waitingLabel="Checking match" />,
    );
    await flush();
    expect(container.querySelector('form')?.dataset['remote']).toBe(ASK.action.login);
    expect(container.querySelector('[data-ask] h2')?.textContent).toBe(ASK.action.text);

    const badService = { ...ASK, id: 'broken-service', action: { ...ASK.action, service: 1 } };
    act(() => { runtime.queryClient.setQueryData(queryKeys.inbox, makeInbox([badService])); });
    await flush();
    expect(container.querySelector('[data-ask]')).toBeNull();
  });

  it('shares queryKeys.inbox across NotificationBell (15s) and RemoteAskBanner (2s) with deduplicated reads', async () => {
    vi.useFakeTimers();
    let inboxCalls = 0, resolveFirst: ((r: Response) => void) | null = null;
    const data = makeInbox([ASK], 1);
    const { container, runtime, remount } = mountApp(vi.fn<typeof fetch>((input) => {
      const url = urlOf(input);
      if (url === '/api/inbox') return ++inboxCalls === 1 ? new Promise<Response>((r) => { resolveFirst = r; }) : json(data);
      return json(url === '/api/state' ? makeState([]) : {});
    }), <><BellOpener open /><NotificationBell /><RemoteAskBanner active series={SERIES} services={['ATVP']} waitingLabel="Checking match" /></>);
    await flush();
    act(() => { resolveFirst?.(res(data)); });
    await flush();
    expect([inboxCalls, runtime.queryClient.getQueryData<InboxPayload>(queryKeys.inbox)?.items.length, container.querySelector('dialog.bell-panel')?.textContent.includes('Enter code'), container.querySelector('[data-ask]')?.textContent.includes('Enter 6-digit code')]).toEqual([1, 1, true, true]);
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
    expect(inboxCalls).toBe(2);
    remount(<><BellOpener open /><NotificationBell /><RemoteAskBanner active={false} series={SERIES} services={['ATVP']} waitingLabel="Checking match" /></>);
    await flush();
    const afterReopen = inboxCalls;
    await act(async () => { await vi.advanceTimersByTimeAsync(4_000); });
    expect(inboxCalls).toBe(afterReopen);
    await act(async () => { await vi.advanceTimersByTimeAsync(11_000); });
    expect(inboxCalls).toBe(afterReopen + 1);
  });

  it('cancels a mid-POST GET /api/inbox poll in onSuccess so stale data cannot overwrite the mutation result', async () => {
    vi.useFakeTimers();
    const stale = makeInbox([ASK], 1);
    const fresh: InboxPayload = { ...stale, lastSync: '2026-12-25T10:10:00Z', read_at: '2026-12-25T10:10:00Z', unread: 0 };
    let postInFlight = false, resolvePost: ((r: Response) => void) | null = null, resolveMidGet: ((r: Response) => void) | null = null;
    let midSignal: AbortSignal | null | undefined;
    const { container, runtime } = mountApp(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/inbox') {
        if (!postInFlight) return json(stale);
        midSignal = init?.signal;
        return new Promise<Response>((r) => { resolveMidGet = r; });
      }
      if (url === '/api/inbox/read') { postInFlight = true; return new Promise<Response>((r) => { resolvePost = r; }); }
      return json(url === '/api/state' ? makeState([]) : {});
    }), <><BellOpener open /><NotificationBell /><RemoteAskBanner active series={SERIES} services={['ATVP']} waitingLabel="Checking match" /></>);
    await flush();
    act(() => { container.querySelector<HTMLButtonElement>('[data-read]')?.click(); });
    await flush();
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
    expect(resolveMidGet).not.toBeNull();
    act(() => { resolvePost?.(res(fresh)); });
    await flush();
    act(() => { resolveMidGet?.(res(stale)); });
    await flush();
    expect([midSignal?.aborted, runtime.queryClient.getQueryData<InboxPayload>(queryKeys.inbox)?.unread, runtime.queryClient.getQueryData<InboxPayload>(queryKeys.inbox)?.lastSync]).toEqual([true, 0, '2026-12-25T10:10:00Z']);
  });

  it('loads /api/status via queryKeys.services.status and mutates inbox read/clear and remote-login input', async () => {
    const calls: Array<{ method: string; url: string; body: Record<string, unknown> | undefined }> = [];
    let box = makeInbox([ASK, { id: 'upd-1', at: '2026-12-25T10:01:00Z', title: 'Download finished', level: 'success' }], 2);
    const { container, runtime } = mountApp(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input), method = init?.method ?? 'GET';
      calls.push({ method, url, body: jsonBody(init) });
      if (url === '/api/inbox') return json(box);
      if (url === '/api/inbox/read') { box = { ...box, read_at: '2026-12-25T10:10:00Z', unread: 0 }; return json(box); }
      if (url === '/api/inbox/clear') { box = { ...box, items: box.items.slice(0, 1) }; return json(box); }
      if (url === '/api/status') return json({ sonarr: { ok: true, version: '4.0.1' }, radarr: { ok: false, error: 'Refused' }, downloader: { ok: true } });
      return json(url === '/api/state' ? makeState([]) : { ok: true });
    }), <><BellOpener open tab="requests" /><NotificationBell /><RemoteAskBanner active series={SERIES} services={['ATVP']} waitingLabel="Checking match" /></>);
    await flush();
    act(() => { container.querySelector<HTMLButtonElement>('[data-read]')?.click(); });
    await flush();
    expect([calls.some((c) => c.method === 'POST' && c.url === '/api/inbox/read'), runtime.queryClient.getQueryData<InboxPayload>(queryKeys.inbox)?.unread]).toEqual([true, 0]);
    act(() => { [...container.querySelectorAll<HTMLButtonElement>('.bell-tab')].find((b) => b.textContent.includes('Updates'))?.click(); });
    act(() => { container.querySelector<HTMLButtonElement>('[data-clear]')?.click(); });
    await flush();
    expect([calls.some((c) => c.method === 'POST' && c.url === '/api/inbox/clear'), runtime.queryClient.getQueryData<InboxPayload>(queryKeys.inbox)?.items.length]).toEqual([true, 1]);
    setVal(container.querySelector<HTMLInputElement>('form[data-remote="login-1"] input[name="answer"]'), ' 123456 ');
    act(() => { container.querySelector<HTMLFormElement>('form[data-remote="login-1"]')?.requestSubmit(); });
    await flush();
    expect(calls).toContainEqual({ method: 'POST', url: '/api/remote-logins/login-1/input', body: { response: '123456' } });
    expect(container.querySelector('[data-ask] .wait')?.textContent).toContain('Checking match');
    act(() => { container.querySelector<HTMLButtonElement>('.bell-sync-footer')?.click(); });
    act(() => { [...container.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent === 'View log')?.click(); });
    await flush();
    expect(runtime.queryClient.getQueryData(queryKeys.services.status('default'))).toMatchObject({ sonarr: { ok: true, version: '4.0.1' } });
    expect([container.querySelector('dialog.bell-panel')?.textContent.includes('Connected · 4.0.1'), container.querySelector('dialog.bell-panel')?.textContent.includes('Refused')]).toEqual([true, true]);
  });

  it('uses typed queries in SeriesSettingsSheet, updates state and config on POST /api/hidden, and keeps leave guard', async () => {
    const calls: Array<{ method: string; url: string }> = [], onClose = vi.fn(), onSaved = vi.fn();
    const { container, runtime } = mountApp(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input), method = init?.method ?? 'GET';
      calls.push({ method, url });
      if (url === '/api/state') return json(makeState([]));
      if (url === '/api/series/900001/release') return json({ suggestion: { time: '21:00', day: -1 }, seen: 4 });
      if (url === '/api/series/900001/release?zone=Australia%2FMelbourne') return json({ suggestion: { time: '14:00', day: 0 }, seen: 4 });
      if (url === '/api/profiles/ATVP') return json({ profiles: ['4K', 'HDR'] });
      if (url === '/api/services/ATVP') return json([{ flag: '--region' }, { flag: '--alang' }]);
      if (url === '/api/series/900001/language') return json({ language: 'English' });
      if (url === '/api/ui/config' && method === 'PUT') return json({ versions: { 'series:900001': 'v2' }, settings: {}, series: { '900001': { ...CFG, since: '2025-02-01' } }, hidden_series: [] });
      return json(url === '/api/hidden' && method === 'POST' ? [900001] : {});
    }), <SeriesSettingsSheet open series={SERIES} config={CFG} available={['ATVP']} onClose={onClose} onSaved={onSaved} />, true);
    await flush();
    expect([runtime.queryClient.getQueryData(seriesQueryKeys.release(900001)), runtime.queryClient.getQueryData(seriesQueryKeys.profiles('ATVP')), runtime.queryClient.getQueryData(seriesQueryKeys.services('ATVP'))]).toEqual([
      { suggestion: { time: '21:00', day: -1 }, seen: 4 }, { profiles: ['4K', 'HDR'] }, [{ flag: '--region' }, { flag: '--alang' }],
    ]);
    expect([container.textContent.includes('Known: 4K, HDR'), container.textContent.includes('Flags: --region, --alang')]).toEqual([true, true]);
    setVal(container.querySelector<HTMLInputElement>('input[name="release_zone"]'), 'Australia/Melbourne');
    act(() => { container.querySelector<HTMLButtonElement>('[data-apply-rel]')?.click(); });
    await flush();
    expect([container.querySelector<HTMLInputElement>('input[name="release_time"]')?.value, runtime.queryClient.getQueryData(seriesQueryKeys.release(900001, 'Australia/Melbourne'))]).toEqual(['14:00', { suggestion: { time: '14:00', day: 0 }, seen: 4 }]);
    act(() => { container.querySelector<HTMLButtonElement>('[data-local-lang]')?.click(); });
    await flush();
    expect(calls.some((c) => c.method === 'POST' && c.url === '/api/series/900001/language')).toBe(true);
    act(() => { container.querySelector<HTMLButtonElement>('[data-close]')?.click(); });
    expect(container.textContent).toContain('Save Changes to Series Settings?');
    act(() => { container.querySelector<HTMLButtonElement>('[data-keep-editing]')?.click(); });
    await flush();
    expect(onClose).not.toHaveBeenCalled();
    act(() => { container.querySelector<HTMLInputElement>('input[name="hide_schedule"]')?.click(); });
    act(() => { container.querySelector<HTMLFormElement>('dialog.sheet form')?.requestSubmit(); });
    await flush();
    expect([calls.some((c) => c.method === 'POST' && c.url === '/api/hidden'), runtime.queryClient.getQueryData<StatePayload>(queryKeys.state)?.config?.hidden_series, runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.hidden_series, onClose.mock.calls.length, onSaved.mock.calls.length]).toEqual([true, [900001], [900001], 1, 1]);
  });

  it('clears only the corrected series option error and saves custom and empty overrides', async () => {
    const dlOptions = ['--range-priority', '--audio-quality-priority'].map((flag) => ({
      flag, kind: 'list', explicit_empty: true,
    }));
    const saves: unknown[] = [];
    const { container } = mountApp((input, init) => {
      const url = urlOf(input);
      if (url === '/api/state') return json({ ...makeState(), dl_options: dlOptions });
      if (url === '/api/ui/config' && init?.method === 'PUT') {
        saves.push(jsonBody(init));
        return json(makeUiCfg().config);
      }
      return json(url.startsWith('/api/services/') ? [] : {});
    }, <SeriesSettingsSheet open series={SERIES} config={CFG} available={['ATVP']} onClose={vi.fn()} onSaved={vi.fn()} />, true);
    await flush();

    const rangeMode = container.querySelector<HTMLSelectElement>('[name="ser_m_range-priority"]');
    const range = container.querySelector<HTMLInputElement>('[name="ser_v_range-priority"]');
    const channelMode = container.querySelector<HTMLSelectElement>('[name="ser_m_audio-quality-priority"]');
    const channels = container.querySelector<HTMLInputElement>('[name="ser_v_audio-quality-priority"]');
    if (!rangeMode || !range || !channelMode || !channels) throw new Error('Missing series priority controls');
    range.closest('details')?.querySelector('summary')?.click();
    expect([rangeMode.value, range.hidden, range.disabled]).toEqual(['inherit', true, true]);
    setVal(channelMode, 'custom', 'change');
    setVal(rangeMode, 'custom', 'change');
    await flush();
    expect(document.activeElement).toBe(range);
    expect([range.hidden, range.disabled]).toEqual([false, false]);

    const cell = range.closest<HTMLElement>('.fcell');
    if (cell) cell.scrollIntoView = vi.fn();
    act(() => { range.form?.requestSubmit(); });
    await flush();
    expect(saves).toEqual([]);
    expect(range.getAttribute('aria-invalid')).toBe('true');
    expect(range.getAttribute('aria-describedby')).toBe('ee-ser-range-priority-v-error');
    expect(container.querySelector('#ee-ser-range-priority-v-error[role="alert"]')?.textContent)
      .toBe('Range Priority needs a value, or choose Clear (empty)');

    setVal(range, 'HDR10,SDR');
    expect(range.value).toBe('HDR10,SDR');
    expect(range.hasAttribute('aria-invalid')).toBe(false);
    expect(range.hasAttribute('aria-describedby')).toBe(false);
    expect(container.querySelector('#ee-ser-range-priority-v-error')).toBeNull();
    expect(channels.getAttribute('aria-invalid')).toBe('true');
    setVal(channelMode, 'clear', 'change');
    expect([channels.hidden, channels.disabled]).toEqual([true, true]);
    expect(channels.hasAttribute('aria-invalid')).toBe(false);
    expect(container.querySelector('#ee-ser-audio-quality-priority-v-error')).toBeNull();

    act(() => { range.form?.requestSubmit(); });
    await flush();
    expect(saves).toEqual([{
      changed: ['series:900001'],
      base: { 'series:900001': 'v1' },
      series: { '900001': { ...CFG, options: { '--range-priority': 'HDR10,SDR', '--audio-quality-priority': { clear: true } } } },
    }]);
  });

  it('preserves two-step partial failure semantics when POST /api/hidden rejects after saveConfig succeeds', async () => {
    const onClose = vi.fn();
    const { container, runtime } = mountApp(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input), method = init?.method ?? 'GET';
      if (url === '/api/state') return json(makeState([]));
      if (url === '/api/ui/config' && method === 'PUT') return json({ versions: { 'series:900001': 'v2' }, settings: {}, series: { '900001': CFG }, hidden_series: [] });
      if (url === '/api/hidden' && method === 'POST') return Promise.resolve(new Response('Disk read-only', { status: 500 }));
      return json(url.startsWith('/api/services/') ? [] : {});
    }), <SeriesSettingsSheet open series={SERIES} config={CFG} available={['ATVP']} onClose={onClose} onSaved={vi.fn()} />, true);
    await flush();
    act(() => { container.querySelector<HTMLInputElement>('input[name="hide_schedule"]')?.click(); });
    act(() => { container.querySelector<HTMLFormElement>('dialog.sheet form')?.requestSubmit(); });
    await flush();
    expect([onClose.mock.calls.length, container.querySelector('#sheet-err')?.textContent.includes('Series settings saved, but Hide from Schedule failed: Disk read-only'), runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.hidden_series]).toEqual([0, true, []]);
  });

  it('probes tracks via mutation in TrackPickerSheet with stale-response sequencing and submits TrackPlan', async () => {
    const onConfirm = vi.fn<(plans: TrackPlan[]) => void>();
    let resolveSwitch: ((r: Response) => void) | null = null, trackCall = 0;
    const tracks = (service: string, videoId: string, label: string) => ({
      services: [{ tag: 'ATVP', name: 'Apple TV+' }, { tag: 'AMZN', name: 'Prime Video' }],
      seasons: { '1': { service, episode: 'S01E01', video: [{ id: videoId, label, codec: 'HEVC', height: 2160 }], audio: [{ id: 'a1', language: 'en', language_name: 'English', codec: 'EAC3' }], subtitles: [], defaults: { video: videoId, audio: ['a1'], subtitles: [] } } },
    });
    const { container } = mountApp(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/state') return json(makeState([]));
      if (url === '/api/series/900001/tracks' && init?.method === 'POST') {
        if (++trackCall === 1) return json(tracks('ATVP', 'v-atvp', '2160p ATVP'));
        if (jsonBody(init)?.['service'] === 'AMZN') return new Promise<Response>((r) => { resolveSwitch = r; });
        return json(tracks('ATVP', 'v-atvp-2', '1080p ATVP Fresh'));
      }
      return json({});
    }), <TrackPickerSheet open series={SERIES} config={CFG} selectedEps={EPS} onConfirm={onConfirm} onClose={vi.fn()} />);
    await flush();
    expect(container.textContent).toContain('2160p ATVP');
    const svcSelect = container.querySelector<HTMLSelectElement>('[data-trk-svc]');
    setVal(svcSelect, 'AMZN', 'change');
    setVal(svcSelect, 'ATVP', 'change');
    await flush();
    expect(container.textContent).toContain('1080p ATVP Fresh');
    act(() => { resolveSwitch?.(res(tracks('AMZN', 'v-amzn', 'Stale AMZN'))); });
    await flush();
    expect([container.textContent.includes('1080p ATVP Fresh'), container.textContent.includes('Stale AMZN')]).toEqual([true, false]);
    act(() => { container.querySelector<HTMLButtonElement>('[data-trk-submit]')?.click(); });
    expect([onConfirm.mock.calls.length, onConfirm.mock.calls[0]?.[0]?.[0]]).toEqual([1, expect.objectContaining({ season: 1, service: 'ATVP', episodeIds: [101] })]);
  });
});
