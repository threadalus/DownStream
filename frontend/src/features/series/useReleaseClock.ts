import { useEffect, useState } from 'react';
import { epAtMs } from '../schedule/scheduleHelpers';
import { seriesReleaseMs } from './seriesHelpers';
import type { SeriesEpisode, SeriesItem } from './types';

// Wake an open page at the next release without polling the API.
export function useReleaseClock(
  episodes: readonly Pick<SeriesEpisode, 'airDateUtc' | 'release'>[] | null | undefined,
  series?: readonly SeriesItem[],
) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    let next = Infinity;
    for (const ep of episodes ?? []) {
      const at = epAtMs(ep);
      if (at > now && at < next) next = at;
    }
    for (const show of series ?? []) {
      const at = seriesReleaseMs(show);
      if (at > now && at < next) next = at;
    }
    if (!Number.isFinite(next)) return;
    const timer = window.setTimeout(() => {
      setNow(Date.now());
    }, Math.min(next - Date.now(), 2_147_483_647));
    return () => { window.clearTimeout(timer); };
  }, [episodes, series, now]);
  return now;
}
