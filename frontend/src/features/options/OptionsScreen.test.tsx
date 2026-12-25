import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import type { ConfigOptionsMap, ConfigServiceDefaultEntry } from '../../api/index';
import { AppRuntimeProvider, createAppRuntime } from '../../app/index';
import { queryKeys, type StatePayload, type UiConfigPayload } from '../../query/index';
import { OptionsScreen } from './OptionsScreen';

vi.mock('@tanstack/react-router', async (orig) => ({ ...(await orig<typeof import('@tanstack/react-router')>()), Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => <a href={`#${to}`} className={className}>{children}</a> }));

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
const text = (body: string, status: number, statusText = '') => Promise.resolve(new Response(body, { status, statusText, headers: { 'Content-Type': 'text/plain; charset=utf-8' } }));
const must = <T,>(v: T | null | undefined): T => { if (v == null) throw new Error('missing'); return v; };
const urlOf = (i: Parameters<typeof fetch>[0]) => (typeof i === 'string' ? i : i instanceof URL ? i.toString() : i.url);
const jsonBody = (init?: RequestInit) => JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as Record<string, unknown>;
const setTa = (el: HTMLTextAreaElement, value: string) => { Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set?.call(el, value); el.dispatchEvent(new Event('input', { bubbles: true })); };
const setSel = (el: HTMLSelectElement, value: string) => { Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set?.call(el, value); el.dispatchEvent(new Event('change', { bubbles: true })); };
const flush = async () => { for (let i = 0; i < 4; i += 1) await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };
const step = async (fn: () => void) => { act(fn); await flush(); };
const uiCfg = (opts: { defaults?: ConfigOptionsMap; service_defaults?: Record<string, ConfigServiceDefaultEntry | undefined>; versions?: Record<string, string> } = {}): UiConfigPayload => ({
  config: { versions: { defaults: 'd1', service_defaults: 's1', ...opts.versions }, defaults: opts.defaults ?? { '--quality': '1080' }, service_defaults: opts.service_defaults ?? { ATVP: { worker: 'eu', options: { '--quality': '720' }, service_options: { '--region': 'us' } } } },
  backups: { saved: [] }, services: ['ATVP', 'DSNP'], service_names: { ATVP: 'Apple TV+', DSNP: 'Disney+' },
  dl_options: [{ flag: '--range-priority', short: '', help: 'Range priority', is_flag: false, choices: [], kind: 'list', explicit_empty: true }],
});

function mountOptions(fetchImpl: typeof fetch) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('EventSource', class { onmessage: unknown = null; onerror: unknown = null; close = vi.fn(); });
  const runtime = createAppRuntime({ fetchImpl }), container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  onTestFinished(() => { act(() => { root.unmount(); }); container.remove(); runtime.dispose(); vi.unstubAllGlobals(); });
  act(() => { root.render(<AppRuntimeProvider runtime={runtime} autoBoot={false}><OptionsScreen /></AppRuntimeProvider>); });
  return { container, runtime };
}

describe('OptionsScreen', () => {
  it('loads into queryKeys.config, fetches service hints via queries, and sends only service_defaults when defaults are untouched', async () => {
    const putBodies: Array<Record<string, unknown>> = [], seenUrls: string[] = [];
    let current = uiCfg();
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      seenUrls.push(`${init?.method ?? 'GET'} ${url}`);
      if (url === '/api/ui/config' && init?.method === 'PUT') {
        const body = jsonBody(init);
        putBodies.push(body);
        const nextDef = (body['defaults'] as ConfigOptionsMap | undefined) ?? current.config.defaults;
        const nextSvc = (body['service_defaults'] as Record<string, ConfigServiceDefaultEntry> | undefined) ?? current.config.service_defaults;
        current = uiCfg({ ...(nextDef ? { defaults: nextDef } : {}), ...(nextSvc ? { service_defaults: nextSvc } : {}), versions: { defaults: 'd1', service_defaults: 's2' } });
        return json(current.config);
      }
      return url === '/api/ui/config' ? json(current) : url === '/api/services/ATVP' ? json([{ flag: '--region' }, { flag: '--alang' }]) : url === '/api/profiles/ATVP' ? json({ profiles: ['Cinema'] }) : json({});
    });
    const { container, runtime } = mountOptions(fetchImpl);
    runtime.queryClient.setQueryData(queryKeys.state, { config: current.config });
    await flush();
    expect(runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['defaults']).toBe('d1');
    await step(() => { setSel(must(container.querySelector<HTMLSelectElement>('select[name="service"]')), 'ATVP'); });
    expect([seenUrls.includes('GET /api/services/ATVP'), seenUrls.includes('GET /api/profiles/ATVP'), container.textContent.includes('--region'), container.textContent.includes('Cinema')]).toEqual([true, true, true, true]);
    const svcOpts = must(container.querySelector<HTMLTextAreaElement>('textarea[name="svc_options"]')), saveBtn = must(container.querySelector<HTMLButtonElement>('button[type="submit"][form="f-opts"]'));
    expect([svcOpts.value, saveBtn.disabled]).toEqual(['--quality 720', true]);
    await step(() => { setTa(svcOpts, '--quality 2160'); });
    await step(() => { must(container.querySelector<HTMLFormElement>('#f-opts')).requestSubmit(); });
    expect(putBodies[0]).toMatchObject({ changed: ['service_defaults'], base: { defaults: 'd1', service_defaults: 's1' }, service_defaults: { ATVP: { worker: 'eu', options: { '--quality': '2160' }, service_options: { '--region': 'us' } } } });
    expect([Object.hasOwn(putBodies[0] ?? {}, 'defaults'), runtime.queryClient.getQueryData<UiConfigPayload>(queryKeys.config)?.config.versions['service_defaults'], saveBtn.disabled]).toEqual([false, 's2', true]);
    expect(runtime.queryClient.getQueryData<StatePayload>(queryKeys.state)?.config?.['versions']).toMatchObject({ service_defaults: 's2' });
  });

  it('preserves in-flight edits, updates untouched defaults from response, and shows Reload on HTTP 409', async () => {
    const putBodies: Array<Record<string, unknown>> = [];
    let releaseFirstPut: (() => void) | null = null, putCount = 0, current = uiCfg();
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config' && init?.method === 'PUT') {
        const body = jsonBody(init);
        putBodies.push(body);
        if (++putCount === 1) return new Promise<Response>((resolve) => {
          releaseFirstPut = () => {
            current = uiCfg({ defaults: { '--quality': '480' }, service_defaults: body['service_defaults'] as Record<string, ConfigServiceDefaultEntry>, versions: { defaults: 'd2', service_defaults: 's2' } });
            resolve(new Response(JSON.stringify(current.config), { status: 200, headers: { 'Content-Type': 'application/json' } }));
          };
        });
        if (putCount === 2) { current = uiCfg({ ...(current.config.defaults ? { defaults: current.config.defaults } : {}), service_defaults: body['service_defaults'] as Record<string, ConfigServiceDefaultEntry>, versions: { defaults: 'd2', service_defaults: 's3' } }); return json(current.config); }
        return putCount === 3 ? text('Unknown option --bogus', 400, 'Bad Request') : text('Service defaults changed elsewhere', 409, 'Conflict');
      }
      return url === '/api/ui/config' ? json(current) : url === '/api/services/ATVP' ? json([]) : json({ profiles: [] });
    });
    const { container } = mountOptions(fetchImpl);
    await flush();
    const defTa = must(container.querySelector<HTMLTextAreaElement>('textarea[name="defaults"]')), form = must(container.querySelector<HTMLFormElement>('#f-opts')), save = must(container.querySelector<HTMLButtonElement>('button[type="submit"][form="f-opts"]'));
    await step(() => { setSel(must(container.querySelector<HTMLSelectElement>('select[name="service"]')), 'ATVP'); });
    const svcTa = must(container.querySelector<HTMLTextAreaElement>('textarea[name="svc_options"]'));
    await step(() => { setTa(svcTa, '--quality 2160'); });
    await step(() => { form.requestSubmit(); });
    act(() => { setTa(svcTa, '--quality 1440'); });
    await step(() => { releaseFirstPut?.(); });
    expect([defTa.value, svcTa.value, save.disabled]).toEqual(['--quality 480', '--quality 1440', false]);
    await step(() => { form.requestSubmit(); });
    expect(putBodies[1]).toMatchObject({ changed: ['service_defaults'], service_defaults: { ATVP: { options: { '--quality': '1440' } } } });
    expect([Object.hasOwn(putBodies[1] ?? {}, 'defaults'), save.disabled]).toEqual([false, true]);
    act(() => { setTa(defTa, '--bogus 1'); });
    await step(() => { form.requestSubmit(); });
    expect([container.querySelector('[data-refused]')?.textContent.includes('Unknown option --bogus'), container.querySelector('[data-reload]')]).toEqual([true, null]);
    act(() => { setTa(defTa, '--quality 1080'); });
    expect(container.querySelector('[data-refused]')?.textContent).toBe('');
    await step(() => { form.requestSubmit(); });
    expect([container.querySelector('[data-refused]')?.textContent.includes('Service defaults changed elsewhere'), container.querySelector('[data-reload]') !== null]).toEqual([true, true]);
  });

  it('retries failed initial load and refuses managed explicit-empty flags typed in textarea', async () => {
    let configCalls = 0, puts = 0;
    const { container } = mountOptions(vi.fn<typeof fetch>((input, init) => {
      const url = urlOf(input);
      if (url === '/api/ui/config' && init?.method === 'PUT') { puts += 1; return json(uiCfg().config); }
      return url === '/api/ui/config' ? (++configCalls === 1 ? text('Could not read config.yaml', 503, 'Service Unavailable') : json(uiCfg())) : json({});
    }));
    await flush();
    expect(container.textContent).toContain('Can’t Load Options');
    await step(() => { Array.from(container.querySelectorAll('button')).find((b) => b.textContent.includes('Try Again'))?.click(); });
    act(() => { setTa(must(container.querySelector<HTMLTextAreaElement>('textarea[name="defaults"]')), '--quality 1080\n--range-priority DV,SDR'); });
    await step(() => { must(container.querySelector<HTMLFormElement>('#f-opts')).requestSubmit(); });
    expect([puts, container.querySelector('[data-refused]')?.textContent.includes('Use the Range Priority control'), container.querySelector('[data-reload]')]).toEqual([0, true, null]);
  });
});
