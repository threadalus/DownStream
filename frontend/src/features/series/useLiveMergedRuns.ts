import { useQuery } from '@tanstack/react-query';
import { useEffect, useMemo, useSyncExternalStore } from 'react';
import { parseRunsLivePayload, type LiveRunCard } from '../../api/index';
import { useAppRuntime, useLiveRuns, type AppRuntime } from '../../app/index';
import { queryKeys, runsLiveQueryOptions } from '../../query/index';
import type { MergedRunCard } from './types';

function mergeCards(
  streamed: readonly MergedRunCard[],
  waiting: readonly MergedRunCard[],
  left: readonly MergedRunCard[],
): MergedRunCard[] {
  const idsNow = new Set(streamed.map((c) => c.id));
  const episodeIds = new Set(streamed.map((c) => c.episodeId));
  return [
    ...streamed,
    ...waiting.filter((w) => !idsNow.has(w.id)),
    ...left.filter((l) => !episodeIds.has(l.episodeId)),
  ];
}

interface LiveRunsSnapshot {
  readonly waiting: readonly MergedRunCard[];
  readonly left: readonly MergedRunCard[];
  readonly fetched: boolean;
  readonly cleared?: boolean;
}

interface LiveRunsCoordinator {
  readonly activeCount: number;
  getSnapshot: () => LiveRunsSnapshot;
  subscribe: (listener: () => void) => () => void;
  fetchLive: (signal?: AbortSignal) => Promise<LiveRunCard[]>;
}

const EMPTY_SNAP: LiveRunsSnapshot = { waiting: [], left: [], fetched: false };
const CLEARED_SNAP: LiveRunsSnapshot = { waiting: [], left: [], fetched: true, cleared: true };
const coordinators = new WeakMap<AppRuntime, LiveRunsCoordinator>();

function coordinatorFor(runtime: AppRuntime): LiveRunsCoordinator {
  const existing = coordinators.get(runtime);
  if (existing) return existing;

  let snap: LiveRunsSnapshot = EMPTY_SNAP;
  let timer: number | null = null;
  let lastFailed = false;
  const listeners = new Set<() => void>();

  const clearTimer = () => {
    if (timer !== null) {
      window.clearTimeout(timer);
      timer = null;
    }
  };

  const schedulePoll = () => {
    clearTimer();
    timer = window.setTimeout(() => {
      timer = null;
      if (listeners.size > 0) {
        void runtime.queryClient.invalidateQueries({ queryKey: queryKeys.runs.live, exact: true });
      }
    }, 3000);
  };

  const reset = (cleared = false) => {
    clearTimer();
    lastFailed = false;
    const next = cleared ? CLEARED_SNAP : EMPTY_SNAP;
    if (snap !== next) {
      snap = next;
      for (const fn of [...listeners]) fn();
    }
  };

  const coord: LiveRunsCoordinator = {
    get activeCount() {
      return listeners.size;
    },
    getSnapshot: () => snap,
    subscribe: (listener) => {
      listeners.add(listener);
      if (listeners.size === 1 && (snap.waiting.length > 0 || snap.left.length > 0 || lastFailed)) {
        schedulePoll();
      }
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) reset(false);
      };
    },
    fetchLive: async (signal) => {
      clearTimer();
      try {
        const cards = await runtime.http.request('/api/runs?live=1', {
          ...(signal ? { signal } : {}),
          validate: parseRunsLivePayload,
        });
        if (signal?.aborted) return cards;
        const now = (cards as MergedRunCard[]).filter((c) => Boolean(c.waiting));
        const nowIds = new Set(now.map((c) => c.id));
        const left = snap.waiting.filter((w) => !nowIds.has(w.id));
        const idleAgain = snap.fetched && !snap.cleared && !now.length && !left.length && !snap.waiting.length && !snap.left.length;
        lastFailed = false;
        if (!idleAgain) {
          snap = { waiting: now, left, fetched: true };
          for (const fn of [...listeners]) fn();
        }
        if (listeners.size > 0 && (now.length > 0 || left.length > 0)) {
          schedulePoll();
        }
        return cards;
      } catch (caught) {
        if (!signal?.aborted) {
          lastFailed = true;
          if (listeners.size > 0) schedulePoll();
        }
        throw caught;
      }
    },
  };

  runtime.registerResetHook(() => { reset(true); });
  coordinators.set(runtime, coord);
  return coord;
}

export function useLiveMergedRuns(): MergedRunCard[] {
  const runtime = useAppRuntime();
  const coord = coordinatorFor(runtime);
  const { runs } = useLiveRuns();

  const liveQuery = useQuery({
    ...runsLiveQueryOptions(runtime.http),
    queryFn: ({ signal }) => coord.fetchLive(signal),
    refetchOnMount: (query) => coord.activeCount === 0 || query.state.data === undefined,
  });

  const snap = useSyncExternalStore(coord.subscribe, coord.getSnapshot, coord.getSnapshot);

  return useMemo(() => {
    const cached = snap.cleared ? [] : ((liveQuery.data ?? []) as MergedRunCard[]);
    const streamed: readonly MergedRunCard[] = runs ?? cached.filter((c) => !c.waiting);
    const waiting = snap.fetched ? snap.waiting : cached.filter((c) => Boolean(c.waiting));
    return mergeCards(streamed, waiting, snap.left);
  }, [runs, liveQuery.data, snap]);
}

/** Calls onCards with the downloads going on and waiting, each time either changes. */
export function useLiveRunCards(onCards: (cards: MergedRunCard[]) => void): void {
  const merged = useLiveMergedRuns();
  useEffect(() => {
    onCards(merged);
  }, [merged, onCards]);
}
