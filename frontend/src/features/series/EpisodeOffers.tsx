import type { TrackChoices } from '../../ui/journeys/TrackReview';
import { useEffect, useState, type ReactNode } from 'react';
import { useAppRuntime, useAppState } from '../../app/index';
import {
  ServiceOfferList,
  offerDisplayService,
  offerTracks,
  qualityName,
  upgradeOffer,
  type ServiceOfferActionKind,
} from '../../ui/AvailabilityParts';
import {
  displayServiceName,
  displayServiceTag,
  type UpgradeCandidate,
} from '../../ui/index';
import type { AvailabilityResponse, EpisodeCheck, SeriesEpisode } from './types';

export interface EpisodeChoice extends TrackChoices {
  fileId: number | null;
  tag: string;
  listingId: string;
  serviceName: string;
  kind: ServiceOfferActionKind;
  targetQuality: string;
  upgrade: UpgradeCandidate | null;
}

interface Props {
  /** The heading, with the check's button in it. Without one, the button comes last. */
  heading?: (check: ReactNode) => ReactNode;
  /** What is shown until a check is asked for. Without it, one starts at once. */
  saved?: ReactNode;
  refreshOnMount?: boolean;
  tvdb: number;
  episode: SeriesEpisode;
  upgrade: UpgradeCandidate | null;
  onSelect: (choice: EpisodeChoice) => void;
  variant: 'cards' | 'list';
  disabled?: boolean;
  busyTag?: string | null;
}

export function EpisodeOffers({
  heading,
  saved,
  refreshOnMount = false,
  tvdb,
  episode,
  upgrade,
  onSelect,
  variant,
  disabled,
  busyTag,
}: Props) {
  const runtime = useAppRuntime();
  const { svc } = useAppState();
  const [report, setReport] = useState<EpisodeCheck | null>(null);
  // None until asked. The first may use each service's last answer, later ones ask again.
  const [checks, setChecks] = useState(refreshOnMount ? 2 : saved ? 0 : 1);
  useEffect(() => {
    if (!checks) return;
    let active = true;
    const query = new URLSearchParams({ episode: String(episode.id) });
    if (checks > 1) query.set('refresh', '1');
    void runtime.http
      .request<AvailabilityResponse>(
        '/api/series/' + String(tvdb) + '/availability?' + query.toString(),
      )
      .then(
        (result) => {
          if (active)
            setReport(result.episode ?? { state: 'Check incomplete', offers: [], failures: [] });
        },
        () => {
          if (active) setReport({ state: 'Check incomplete', offers: [], failures: [] });
        },
      );
    return () => {
      active = false;
    };
  }, [runtime, episode.id, tvdb, checks]);

  const busy = checks > 0 && !report;
  // One button, kept mounted in one place: a check takes the focus off nothing.
  const check = (
    <button
      className="btn sm"
      type="button"
      data-check=""
      aria-busy={busy ? 'true' : undefined}
      aria-label={busy ? 'Checking' : undefined}
      onClick={() => {
        if (busy) return;
        setReport(null);
        setChecks((n) => n + 1);
      }}
    >
      {busy ? (
        <span className="spin" />
      ) : !report ? (
        'Check Episode'
      ) : report.failures.length || report.state === 'Check incomplete' ? (
        'Retry'
      ) : (
        'Check again'
      )}
    </button>
  );
  const offers = report?.offers ?? [];
  const winner = offers[0];
  const target = episode.hasFile && upgradeOffer(upgrade, offers);
  const items = offers.map((offer) => {
    const tag = offer.service;
    const displayTag = offerDisplayService(offer);
    const listingId = offer.listing_id;
    const serviceName = displayServiceName(offer, svc);
    const targetQuality = qualityName(offer.video);
    const tracks = offerTracks(offer);
    const isUpgrade = target === offer;
    const kind: ServiceOfferActionKind = !episode.hasFile
      ? 'download'
      : isUpgrade
        ? 'upgrade'
        : 'replace';
    const actionBusy = Boolean(
      busyTag &&
        (busyTag === listingId ||
          busyTag === displayTag ||
          (!listingId && busyTag === tag)),
    );
    return {
      key: listingId,
      tag,
      displayTag,
      serviceName,
      facts: [targetQuality, ...tracks.formats, offer.code],
      extraContent: tracks.details,
      actionKind: kind,
      actionDisabled: Boolean(disabled || busyTag || (episode.hasFile && !episode.episodeFileId)),
      actionBusy,
      onAction: () => {
        onSelect({
          fileId: episode.episodeFileId ?? null,
          audio: offer.audio ?? [],
          subtitles: offer.subtitles ?? [],
          tag,
          serviceName,
          kind,
          targetQuality,
          listingId,
          upgrade: isUpgrade ? upgrade : null,
        });
      },
    };
  });
  return (
    <>
      {heading?.(check)}
      {checks ? (
        <p role="status">
          {winner
            ? 'Available · ' +
              (items[0]?.serviceName ?? displayServiceName(winner, svc)) +
              ' · ' +
              qualityName(winner.video)
            : (report?.state ?? 'Checking episode access and quality')}
        </p>
      ) : (
        saved
      )}
      {items.length > 0 && (
        <ServiceOfferList items={items} variant={variant} resolveServiceName={svc} />
      )}
      {report?.failures.map((failure, i) => (
        <p key={displayServiceTag(failure) + String(i)}>
          {displayServiceName(failure, svc)} · {failure.reason}
        </p>
      ))}
      {!heading && check}
    </>
  );
}
