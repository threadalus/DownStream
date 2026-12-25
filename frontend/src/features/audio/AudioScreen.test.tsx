import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { AppRuntimeProvider, createAppRuntime } from '../../app/index';
import { queryKeys, type StatePayload, type UiConfigPayload } from '../../query/index';
import { AudioScreen } from './AudioScreen';

vi.mock('@tanstack/react-router', async (orig) => ({
  ...(await orig<typeof import('@tanstack/react-router')>()),
  Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => <a href={`#${to}`} className={className}>{children}</a>,
}));

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
const text = (body: string, status: number, statusText = '') => Promise.resolve(new Response(body, { status, statusText, headers: { 'Content-Type': 'text/plain; charset=utf-8' } }));
const must = <T,>(v: T | null | undefined): T => { if (v == null) throw new Error('missing'); return v; };
const urlOf = (i: Parameters<typeof fetch>[0]) => (typeof i === 'string' ? i : i instanceof URL ? i.toString() : i.url);
const jsonBody = (init?: RequestInit) => JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as Record<string, unknown>;
const setInput = (el: HTMLInputElement, value: string) => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(el, value); el.dispatchEvent(new Event('input', { bubbles: true })); };
const flush = async () => { for (let i = 0; i < 4; i += 1) await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };
const uiCfg = (overrides: Record<string, unknown> = {}, version = 'v1'): UiConfigPayload => ({
  config: {
    versions: { settings: version },
    settings: { audio_accept: 'en', audio_prefer: 'en', subs_accept: 'en', upgrade_days: 14, upgrade_mode: 'redownload', add_track_other_source: 'ask', library_sonarr_root: '/tv', library_local_root: '/library', ...overrides },
  },
  backups: { saved: [] }, dl_options: [], services: ['ATVP'], service_names: { ATVP: 'Apple TV+' },
});

function mountAudio(fetchImpl: typeof fetch) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('EventSource', class { onmessage: unknown = null; onerror: unknown = null; close = vi.fn(); });
  const runtime = createAppRuntime({ fetchImpl }), container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  onTestFinished(() => { act(() => { root.unmount(); }); container.remove(); runtime.dispose(); vi.unstubAllGlobals(); });
  act(() => { root.render(<AppRuntimeProvider runtime={runtime} autoBoot={false}><AudioScreen /></AppRuntimeProvider>); });
  return { container, runtime };
}

describe('AudioScreen', () => {
  it('loads /api/ui/config into queryKeys.config, saves edits via useConfigUnit, and updates cached state', async () => {
    const putBodies: Array<Record<string, unknown>> = [];
    let current = uiCfg();
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config' && init?.method === 'PUT') {
        const body = jsonBody(init);
        putBodies.push(body);
        current = uiCfg((body['settings'] ?? {}) as Record<string, unknown>, 'v2');
        return json(current.config);
      }
      return url === '/api/ui/config' ? json(current) : json({});
    });
    const { container, runtime } = mountAudio(fetchImpl);
    runtime.queryClient.setQueryData(queryKeys.state, { config: current.config });
    await flush();
    expect(runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['settings']).toBe('v1');
    const accept = must(container.querySelector<HTMLInputElement>('input[name="audio_accept"]'));
    const save = must(container.querySelector<HTMLButtonElement>('button[type="submit"][form="f-audio"]'));
    expect([accept.value, save.disabled]).toEqual(['en', true]);
    act(() => { setInput(accept, 'en, fr'); });
    expect([save.disabled, container.textContent.includes('English, French')]).toEqual([false, true]);
    act(() => { must(container.querySelector<HTMLFormElement>('#f-audio')).requestSubmit(); });
    await flush();
    expect(putBodies[0]).toMatchObject({ changed: ['settings'], base: { settings: 'v1' }, settings: { audio_accept: 'en, fr' } });
    expect(runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['settings']).toBe('v2');
    expect(runtime.queryClient.getQueryData<StatePayload>(queryKeys.state)?.config?.settings?.['audio_accept']).toBe('en, fr');
    expect(save.disabled).toBe(true);
  });

  it('shows Reload banner on any HTTP 409 conflict and clears refusal on edit', async () => {
    let puts = 0;
    const fetchImpl = vi.fn<typeof fetch>((input, init) =>
      urlOf(input) === '/api/ui/config' && init?.method === 'PUT'
        ? ++puts === 1 ? text('Invalid language code', 400, 'Bad Request') : text('Custom conflict text', 409, 'Conflict')
        : urlOf(input) === '/api/ui/config' ? json(uiCfg()) : json({}),
    );
    const { container } = mountAudio(fetchImpl);
    await flush();
    const accept = must(container.querySelector<HTMLInputElement>('input[name="audio_accept"]'));
    const form = must(container.querySelector<HTMLFormElement>('#f-audio'));
    act(() => { setInput(accept, 'en, bad'); });
    act(() => { form.requestSubmit(); });
    await flush();
    expect([container.querySelector('[data-refused]')?.textContent.includes('Invalid language code'), container.querySelector('[data-reload]')]).toEqual([true, null]);
    act(() => { setInput(accept, 'en, fr'); });
    expect(container.querySelector('[data-refused]')?.textContent).toBe('');
    act(() => { form.requestSubmit(); });
    await flush();
    expect(container.querySelector('[data-refused]')?.textContent).toContain('Custom conflict text');
    expect(container.querySelector('[data-reload]')).not.toBeNull();
  });

  it('retries failed initial load and runs typed /api/library/check and /api/library/browse flows', async () => {
    let configCalls = 0;
    const libraryUrls: string[] = [];
    const fetchImpl = vi.fn<typeof fetch>((input) => {
      const url = urlOf(input);
      if (url === '/api/ui/config') return ++configCalls === 1 ? text('Could not read config.yaml', 503, 'Service Unavailable') : json(uiCfg({ upgrade_mode: 'add_track', library_sonarr_root: '/tv', library_local_root: '/wrong' }));
      if (url.startsWith('/api/library/check')) {
        libraryUrls.push(url);
        return url.includes('local_root=%2Fmedia') ? json({ ok: true, local_path: '/media/Show/S01E01.mkv' }) : json({ ok: false, why: 'No file there', guess: { sonarr_root: '/tv', local_root: '/media' } });
      }
      if (url.startsWith('/api/library/browse')) {
        libraryUrls.push(url);
        return url.includes('path=%2Fmedia%2Fshows') ? json({ path: '/media/shows', parent: '/media', dirs: [] }) : json({ path: '/media', parent: '/', dirs: ['/media/shows'] });
      }
      return json({});
    });
    const { container } = mountAudio(fetchImpl);
    await flush();
    expect(container.textContent).toContain('Can’t Load Audio');
    act(() => { Array.from(container.querySelectorAll('button')).find((b) => b.textContent.includes('Try Again'))?.click(); });
    await flush();
    act(() => { must(container.querySelector<HTMLButtonElement>('[data-libcheck]')).click(); });
    await flush();
    expect(container.textContent).toContain('Found It Under /media');
    act(() => { must(container.querySelector<HTMLButtonElement>('[data-libuse]')).click(); });
    await flush();
    expect(container.textContent).toContain('Found an Episode File');
    act(() => { must(container.querySelector<HTMLButtonElement>('[data-browse="local"]')).click(); });
    await flush();
    act(() => { must(container.querySelector<HTMLButtonElement>('dialog [data-to="/media/shows"]')).click(); });
    await flush();
    act(() => { Array.from(container.querySelectorAll<HTMLButtonElement>('dialog button')).find((b) => b.textContent === 'Choose')?.click(); });
    await flush();
    expect(must(container.querySelector<HTMLInputElement>('input[name="library_local_root"]')).value).toBe('/media/shows');
    expect([libraryUrls.some((u) => u.startsWith('/api/library/check?')), libraryUrls.some((u) => u.startsWith('/api/library/browse?'))]).toEqual([true, true]);
  });
});
