import { QueryObserver, replaceEqualDeep } from '@tanstack/react-query';
import { useEffect, useSyncExternalStore } from 'react';
import { parseRunsLivePayload, type LiveRunCard } from '../../api/index';
import { useAppRuntime, type AppRuntime } from '../../app/index';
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
  getCards: () => MergedRunCard[];
  getSeriesCards: (tvdbId: number | null) => MergedRunCard[];
  subscribe: (listener: () => void) => () => void;
}

const EMPTY_SNAP: LiveRunsSnapshot = { waiting: [], left: [], fetched: false };
const CLEARED_SNAP: LiveRunsSnapshot = { waiting: [], left: [], fetched: true, cleared: true };
const NO_CARDS: MergedRunCard[] = [];
const coordinators = new WeakMap<AppRuntime, LiveRunsCoordinator>();

/** The list already held while it has the same cards, so a reader can tell by identity that nothing changed. */
function keepList(held: MergedRunCard[], next: MergedRunCard[]): MergedRunCard[] {
  return held.length === next.length && held.every((card, i) => card === next[i]) ? held : next;
}

function coordinatorFor(runtime: AppRuntime): LiveRunsCoordinator {
  const existing = coordinators.get(runtime);
  if (existing) return existing;

  let snap: LiveRunsSnapshot = EMPTY_SNAP;
  let timer: number | null = null;
  let lastFailed = false;
  const listeners = new Set<() => void>();
  let stopSources: (() => void) | null = null;

  let cards = NO_CARDS;
  let cardsFrom: readonly unknown[] = [];
  let bySeries = new Map<number, MergedRunCard[]>();
  let bySeriesFrom = NO_CARDS;
  let announced = NO_CARDS;

  const getCards = (): MergedRunCard[] => {
    const { runs } = runtime.getLiveRunsSnapshot();
    const cached = snap.cleared || (runs && snap.fetched)
      ? undefined
      : runtime.queryClient.getQueryData<LiveRunCard[]>(queryKeys.runs.live);
    const from = [runs, snap, cached];
    if (from.some((source, i) => source !== cardsFrom[i])) {
      cardsFrom = from;
      const streamed: readonly MergedRunCard[] = runs ?? (cached ?? []).filter((c) => !c.waiting);
      const waiting = snap.fetched ? snap.waiting : (cached ?? []).filter((c) => Boolean(c.waiting));
      cards = keepList(cards, mergeCards(streamed, waiting, snap.left));
    }
    return cards;
  };

  const getSeriesCards = (tvdbId: number | null): MergedRunCard[] => {
    const all = getCards();
    if (all !== bySeriesFrom) {
      bySeriesFrom = all;
      const next = new Map<number, MergedRunCard[]>();
      for (const card of all) {
        if (card.tvdbId == null) continue;
        const mine = next.get(card.tvdbId);
        if (mine) mine.push(card);
        else next.set(card.tvdbId, [card]);
      }
      for (const [id, mine] of next) next.set(id, keepList(bySeries.get(id) ?? NO_CARDS, mine));
      bySeries = next;
    }
    return (tvdbId === null ? undefined : bySeries.get(tvdbId)) ?? NO_CARDS;
  };

  const announce = () => {
    const next = getCards();
    if (next === announced) return;
    announced = next;
    for (const fn of [...listeners]) fn();
  };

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
    snap = cleared ? CLEARED_SNAP : EMPTY_SNAP;
    announce();
  };

  const fetchLive = async (signal: AbortSignal): Promise<LiveRunCard[]> => {
    clearTimer();
    try {
      const answer = await runtime.http.request('/api/runs?live=1', { signal, validate: parseRunsLivePayload });
      if (signal.aborted) return answer;
      const now = answer.filter((c) => Boolean(c.waiting));
      const nowIds = new Set(now.map((c) => c.id));
      const left = snap.waiting.filter((w) => !nowIds.has(w.id));
      lastFailed = false;
      snap = { waiting: replaceEqualDeep(snap.waiting, now), left, fetched: true };
      announce();
      if (listeners.size > 0 && (now.length > 0 || left.length > 0)) {
        schedulePoll();
      }
      return answer;
    } catch (caught) {
      if (!signal.aborted) {
        lastFailed = true;
        if (listeners.size > 0) schedulePoll();
      }
      throw caught;
    }
  };

  const startSources = () => {
    const stopStream = runtime.live.subscribe(announce);
    const stopReads = new QueryObserver(runtime.queryClient, {
      ...runsLiveQueryOptions(runtime.http),
      queryFn: ({ signal }) => fetchLive(signal),
      refetchOnMount: 'always',
      notifyOnChangeProps: ['data'],
    }).subscribe(announce);
    return () => {
      stopStream();
      stopReads();
    };
  };

  const coord: LiveRunsCoordinator = {
    getCards,
    getSeriesCards,
    subscribe: (listener) => {
      listeners.add(listener);
      if (listeners.size === 1) {
        announced = getCards();
        stopSources = startSources();
        if (snap.waiting.length > 0 || snap.left.length > 0 || lastFailed) schedulePoll();
      }
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) {
          stopSources?.();
          stopSources = null;
          reset(false);
        }
      };
    },
  };

  runtime.registerResetHook(() => { reset(true); });
  coordinators.set(runtime, coord);
  return coord;
}

/** Draws again only when select's answer changes. Give back a number, a word or a list the cards already hold. */
export function useLiveMergedRunsValue<T>(select: (cards: MergedRunCard[]) => T): T {
  const coord = coordinatorFor(useAppRuntime());
  return useSyncExternalStore(coord.subscribe, () => select(coord.getCards()));
}

const allCards = (cards: MergedRunCard[]): MergedRunCard[] => cards;

export function useLiveMergedRuns(): MergedRunCard[] {
  return useLiveMergedRunsValue(allCards);
}

/** One series' downloads. Progress on another series draws nothing here. */
export function useSeriesRuns(tvdbId: number | null): MergedRunCard[] {
  const coord = coordinatorFor(useAppRuntime());
  return useSyncExternalStore(coord.subscribe, () => coord.getSeriesCards(tvdbId));
}

/** Reads the downloads when asked, for a handler that needs them as they are at the press. */
export function useReadLiveRuns(): () => MergedRunCard[] {
  return coordinatorFor(useAppRuntime()).getCards;
}

/** Calls onCards with the downloads going on and waiting, each time either changes. It draws nothing itself. */
export function useLiveRunCards(onCards: (cards: MergedRunCard[]) => void): void {
  const coord = coordinatorFor(useAppRuntime());
  useEffect(() => {
    const push = () => { onCards(coord.getCards()); };
    push();
    return coord.subscribe(push);
  }, [coord, onCards]);
}
