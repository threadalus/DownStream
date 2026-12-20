import { useEffect, useState } from 'react';
import { useAppRuntime, useLiveRuns } from '../../app/index';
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

/** Calls onCards with the downloads going on and waiting, each time either changes. */
export function useLiveRunCards(onCards: (cards: MergedRunCard[]) => void): void {
  const runtime = useAppRuntime();

  useEffect(() => {
    let alive = true;
    let polls = 0;
    let timer = 0;
    let waiting: MergedRunCard[] = [];
    let left: MergedRunCard[] = [];
    let streamed: MergedRunCard[] = runtime.getLiveRunsSnapshot().runs ?? [];

    const emit = () => {
      if (alive) {
        onCards(mergeCards(streamed, waiting, left));
      }
    };

    const poll = () => {
      const mine = ++polls;
      window.clearTimeout(timer);
      const scheduleMore = (hadError = false) => {
        if (alive && mine === polls && (hadError || waiting.length > 0 || left.length > 0)) {
          timer = window.setTimeout(poll, 3000);
        }
      };

      void runtime.http.request('/api/runs?live=1').then(
        (raw) => {
          if (!alive || mine !== polls) {
            return;
          }
          const cards = Array.isArray(raw) ? (raw as MergedRunCard[]) : [];
          const now = cards.filter((c) => Boolean(c.waiting));
          const nowIds = new Set(now.map((c) => c.id));
          left = waiting.filter((w) => !nowIds.has(w.id));
          waiting = now;
          emit();
          scheduleMore(false);
        },
        () => {
          scheduleMore(true);
        },
      );
    };

    let lastIds: string | null = null;
    const stop = runtime.live.subscribe((cards, nextQueue) => {
      const nextSig = [nextQueue, ...cards.map((c) => c.id).sort()].join(',');
      streamed = cards;
      if (nextSig !== lastIds) {
        lastIds = nextSig;
        poll();
      }
      emit();
    });

    // subscribe calls back at once when the stream has already spoken, and that read is enough.
    if (polls === 0) {
      poll();
    }

    return () => {
      alive = false;
      polls += 1;
      window.clearTimeout(timer);
      stop();
    };
  }, [runtime, onCards]);
}

export function useLiveMergedRuns(): MergedRunCard[] {
  const { runs } = useLiveRuns();
  const [merged, setMerged] = useState<MergedRunCard[]>(() => runs ?? []);
  useLiveRunCards(setMerged);
  return merged;
}
