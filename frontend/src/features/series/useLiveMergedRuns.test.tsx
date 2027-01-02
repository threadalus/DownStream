import { act, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRuntimeProvider, createAppRuntime, type AppRuntime } from '../../app/AppRuntimeContext';
import { queryKeys } from '../../query/index';
import type { MergedRunCard } from './types';
import { useLiveMergedRuns, useLiveRunCards, useSeriesRuns } from './useLiveMergedRuns';

declare global { var IS_REACT_ACT_ENVIRONMENT: boolean | undefined; }
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

interface FakeSource {
  onmessage: ((event: { data: string; lastEventId?: string }) => void) | null;
  onerror: ((event: Event) => void) | null;
  close: ReturnType<typeof vi.fn>;
}

const jsonRes = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const urlOf = (input: RequestInfo | URL) =>
  typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;

let container: HTMLDivElement;
let root: Root | null = null;
let runtime: AppRuntime | null = null;
let sources: FakeSource[] = [];

const flush = () => act(async () => { for (let i = 0; i < 6; i += 1) await Promise.resolve(); });
const advance = async (ms: number) => {
  await act(async () => { vi.advanceTimersByTime(ms); await Promise.resolve(); });
  await flush();
};

function Probe({ onUpdate }: { onUpdate: (cards: MergedRunCard[]) => void }) {
  const cards = useLiveMergedRuns();
  useEffect(() => { onUpdate(cards); }, [cards, onUpdate]);
  return null;
}

function CallbackProbe({ onUpdate }: { onUpdate: (cards: MergedRunCard[]) => void }) {
  useLiveRunCards(onUpdate);
  return null;
}

function setupRuntime(queue: Array<() => Response>) {
  let liveHits = 0;
  runtime = createAppRuntime({
    fetchImpl: vi.fn<typeof fetch>().mockImplementation((input) => {
      if (urlOf(input) === '/api/runs?live=1') {
        liveHits += 1;
        return Promise.resolve((queue.shift() ?? (() => jsonRes([])))());
      }
      return Promise.resolve(jsonRes({ running: 0, queued: 0, approvals: [], audio_questions: 0 }));
    }),
  });
  runtime.session.enterApp();
  return { rt: runtime, hits: () => liveHits };
}

beforeEach(() => {
  vi.useFakeTimers();
  sources = [];
  vi.stubGlobal('EventSource', class {
    onmessage: FakeSource['onmessage'] = null;
    onerror: FakeSource['onerror'] = null;
    close = vi.fn();
    constructor() { sources.push(this); }
  });
  document.body.replaceChildren();
  container = document.createElement('div');
  document.body.append(container);
});

afterEach(() => {
  if (root) {
    const current = root;
    root = null;
    act(() => { current.unmount(); });
  }
  runtime?.dispose();
  runtime = null;
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('useLiveMergedRuns', () => {
  it('deduplicates /api/runs?live=1 fetches and 3s waiting polls across mounted consumers via queryKeys.runs.live', async () => {
    const { rt, hits } = setupRuntime([
      () => jsonRes([{ id: 'wait-1', episodeId: 1004, waiting: true }]),
      () => jsonRes([]),
      () => jsonRes([]),
    ]);
    const seenA: MergedRunCard[][] = [], seenB: MergedRunCard[][] = [], seenC: MergedRunCard[][] = [], seenD: MergedRunCard[][] = [];
    const onC = (cards: MergedRunCard[]) => { seenC.push(cards); };

    act(() => {
      root = createRoot(container);
      root.render(
        <AppRuntimeProvider runtime={rt} autoBoot={false}>
          <Probe onUpdate={(c) => seenA.push(c)} />
          <Probe onUpdate={(c) => seenB.push(c)} />
          <CallbackProbe onUpdate={onC} />
        </AppRuntimeProvider>,
      );
    });
    await flush();

    expect(hits()).toBe(1);
    expect(rt.queryClient.getQueryData(queryKeys.runs.live)).toEqual([{ id: 'wait-1', episodeId: 1004, waiting: true }]);
    expect(seenA.at(-1)?.map((c) => c.id)).toEqual(['wait-1']);
    expect(seenB.at(-1)?.map((c) => c.id)).toEqual(['wait-1']);
    expect(seenC.at(-1)?.map((c) => c.id)).toEqual(['wait-1']);

    // Adding another consumer while active shares the cache without extra fetches.
    act(() => {
      root?.render(
        <AppRuntimeProvider runtime={rt} autoBoot={false}>
          <Probe onUpdate={(c) => seenA.push(c)} />
          <Probe onUpdate={(c) => seenB.push(c)} />
          <CallbackProbe onUpdate={onC} />
          <Probe onUpdate={(c) => seenD.push(c)} />
        </AppRuntimeProvider>,
      );
    });
    await flush();
    expect(hits()).toBe(1);
    expect(seenD.at(-1)?.map((c) => c.id)).toEqual(['wait-1']);

    // First 3s tick runs ONE shared poll; waiting card stays merged via `left` for one cycle.
    await advance(3000);
    expect(hits()).toBe(2);
    expect(seenA.at(-1)?.map((c) => c.id)).toEqual(['wait-1']);

    // Second 3s tick clears `left` and stops scheduling timers.
    await advance(3000);
    expect(hits()).toBe(3);
    expect(seenA.at(-1)).toEqual([]);

    await advance(9000);
    expect(hits()).toBe(3);
  });

  it('refetches on first non-empty SSE frame, merges streamed and waiting cards, retries after 500, and stops polling on unmount', async () => {
    const { rt, hits } = setupRuntime([
      () => jsonRes([]),
      () => new Response('boom', { status: 500 }),
      () => jsonRes([{ id: 'wait-2', episodeId: 2002, waiting: true }]),
    ]);
    const seen: MergedRunCard[][] = [];

    act(() => {
      root = createRoot(container);
      root.render(
        <AppRuntimeProvider runtime={rt} autoBoot={false}>
          <Probe onUpdate={(c) => seen.push(c)} />
        </AppRuntimeProvider>,
      );
    });
    await flush();
    expect(hits()).toBe(1);

    act(() => {
      sources.at(-1)?.onmessage?.({
        data: JSON.stringify([{ id: 'run-1', episodeId: 1001, outcome: 'running' }]),
        lastEventId: 'q1',
      });
    });
    await flush();
    expect(hits()).toBe(2);
    expect(seen.at(-1)?.map((c) => c.id)).toEqual(['run-1']);

    await advance(3000);
    expect(hits()).toBe(3);
    expect(seen.at(-1)?.map((c) => c.id)).toEqual(['run-1', 'wait-2']);

    // Unmounting all consumers cancels the shared 3s timer.
    act(() => { root?.unmount(); root = null; });
    await advance(9000);
    expect(hits()).toBe(3);
  });

  it('notifies mounted consumers to clear waiting cards on session reset', async () => {
    const { rt } = setupRuntime([
      () => jsonRes([{ id: 'wait-old', episodeId: 3001, waiting: true }]),
    ]);
    const seen: MergedRunCard[][] = [];
    act(() => {
      root = createRoot(container);
      root.render(
        <AppRuntimeProvider runtime={rt} autoBoot={false}>
          <Probe onUpdate={(c) => seen.push(c)} />
        </AppRuntimeProvider>,
      );
    });
    await flush();
    expect(seen.at(-1)?.map((c) => c.id)).toEqual(['wait-old']);

    await act(async () => { await rt.resetSession(); });
    expect(seen.at(-1)).toEqual([]);
  });

  it('fetches /api/runs?live=1 on first mount even after an empty SSE frame seeded queryKeys.runs.live', async () => {
    const { rt, hits } = setupRuntime([
      () => jsonRes([{ id: 'wait-seeded', episodeId: 4001, waiting: true }]),
    ]);
    const seen: MergedRunCard[][] = [];

    // Open SSE and deliver an empty frame before any live-run consumer mounts.
    const unsub = rt.live.subscribe(() => {});
    act(() => { sources.at(-1)?.onmessage?.({ data: '[]', lastEventId: '' }); });
    expect(rt.queryClient.getQueryData(queryKeys.runs.live)).toEqual([]);
    expect(hits()).toBe(0);

    // First consumer mounting must still fetch waiting runs instead of trusting the seeded empty array.
    act(() => {
      root = createRoot(container);
      root.render(
        <AppRuntimeProvider runtime={rt} autoBoot={false}>
          <Probe onUpdate={(c) => seen.push(c)} />
        </AppRuntimeProvider>,
      );
    });
    await flush();
    unsub();

    expect(hits()).toBe(1);
    expect(seen.at(-1)?.map((c) => c.id)).toEqual(['wait-seeded']);
  });

  it('draws a series again for its own progress and for no other', async () => {
    const { rt } = setupRuntime([]);
    const drawn: Record<number, number[]> = { 1: [], 2: [], 3: [] };
    function SeriesProbe({ tvdbId }: { tvdbId: number }) {
      const cards = useSeriesRuns(tvdbId);
      useEffect(() => { drawn[tvdbId]?.push(cards[0]?.live?.progress ?? -1); });
      return null;
    }
    act(() => {
      root = createRoot(container);
      root.render(
        <AppRuntimeProvider runtime={rt} autoBoot={false}>
          <SeriesProbe tvdbId={1} />
          <SeriesProbe tvdbId={2} />
          <SeriesProbe tvdbId={3} />
        </AppRuntimeProvider>,
      );
    });
    await flush();
    const tick = async (one: number, two: number) => {
      act(() => {
        sources.at(-1)?.onmessage?.({
          data: JSON.stringify([
            { id: 'a', tvdbId: 1, episodeId: 11, live: { progress: one } },
            { id: 'b', tvdbId: 2, episodeId: 21, live: { progress: two } },
          ]),
          lastEventId: 'q1',
        });
      });
      await flush();
    };
    await tick(10, 50);
    await tick(20, 50);
    await tick(20, 50);
    expect(drawn).toEqual({ 1: [-1, 10, 20], 2: [-1, 50], 3: [-1] });
  });
});
