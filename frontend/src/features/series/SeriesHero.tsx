import type { ReactNode } from 'react';
import { Glyph, SeasonPills, fullFile, type ServiceNameResolver } from '../../ui/index';
import { mux, pct, progress, queued, running } from './seriesHelpers';
import type { MergedRunCard, SeriesEpisode } from './types';
import type { QualityTrackerHandle } from './useQualityTracker';

export function SeasonQuality({
  tracker, season, checking, svc,
}: {
  tracker: QualityTrackerHandle;
  season: number;
  checking: boolean;
  svc: ServiceNameResolver;
}) {
  const unchecked = tracker.unchecked.has(season);
  return (
    <span data-sq={season}>
      {unchecked && !checking ? (
        <span className="qpill muted">{tracker.incomplete ? 'Check incomplete' : 'Not Checked Yet'}</span>
      ) : (
        <SeasonPills
          season={tracker.listing.seasons.get(season)}
          checking={checking && unchecked}
          resolveServiceName={svc}
        />
      )}
    </span>
  );
}

export function OnDiskMeta({
  episode,
  hasPill = false,
}: {
  episode: SeriesEpisode;
  hasPill?: boolean;
}) {
  const details = fullFile(episode.file);
  if (!episode.hasFile || (hasPill && !details)) {
    return null;
  }
  return (
    <span className="qmeta">
      <strong>On disk</strong>
      {details ? ` · ${details}` : ''}
    </span>
  );
}

export function getEpisodeTrailNode(
  episode: SeriesEpisode,
  cardMap: ReadonlyMap<number, MergedRunCard>,
  sent: ReadonlySet<number>,
): ReactNode {
  const c = cardMap.get(episode.id);
  if (c?.prompt) {
    return (
      <span className="status warn">
        <Glyph tone="warn" icon="ask" />
        Needs your answer
      </span>
    );
  }
  if (c && running(c)) {
    const p = Math.max(0, Math.min(100, progress(c)));
    return (
      <>
        <span className="num">{pct(p)}</span>
        <svg className="ring" viewBox="0 0 24 24" role="img" aria-label={`Downloading ${pct(p)}`}>
          <circle className="ring-track" cx="12" cy="12" r="9.5" />
          <circle
            className="ring-fill"
            cx="12"
            cy="12"
            r="9.5"
            pathLength={100}
            strokeDasharray={`${String(p)} 100`}
          />
        </svg>
      </>
    );
  }
  if (c) {
    return (
      <span className="status">
        {queued(c) ? (c.paused ? 'Paused' : 'Queued') : mux(c) ? 'Muxing' : 'Finishing'}
      </span>
    );
  }
  return sent.has(episode.id) ? <span className="status">Queued</span> : null;
}
