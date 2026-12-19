import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useAppRuntime } from '../../app/index';
import {
  seriesAvailability,
  type SeriesAvailabilityResult,
  type UpgradeCandidate,
} from '../../ui/index';
import { aired, isManaged, missingQualSeasons } from './seriesHelpers';
import type { AvailabilityResponse, ProbeResult, SeriesConfigEntry, SeriesEpisode, SeriesItem } from './types';

export interface QualityTrackerOptions {
  series: SeriesItem;
  config: SeriesConfigEntry;
  episodes: readonly SeriesEpisode[] | null;
  discover?: boolean;
}

export interface QualityTrackerHandle {
  listing: SeriesAvailabilityResult;
  availability: AvailabilityResponse | null;
  refresh: (query?: string) => void;
  refreshing: boolean;
  error: string;
  checking: ReadonlySet<number>;
  /** Both saved answers have been read, or a check asked for here has stood in for the listing. */
  ready: boolean;
  /** The seasons no saved check settles. */
  unchecked: ReadonlySet<number>;
  /** The last check left something out: `unchecked` is not simply new. */
  incomplete: boolean;
  /** A check was asked for here. */
  checked: boolean;
  check: () => void;
  readListing: () => Promise<ProbeResult | null>;
  setUpgrades: (items: UpgradeCandidate[]) => void;
  onProbeLoaded: (probe: ProbeResult | null) => void;
  onProbeChecked: (probe: ProbeResult) => void;
}

export function useQualityTracker({
  series,
  config,
  episodes,
  discover = false,
}: QualityTrackerOptions): QualityTrackerHandle {
  const runtime = useAppRuntime();
  const managed = isManaged(config);
  const [probe, setProbe] = useState<ProbeResult | null>(null);
  const [cached, setCached] = useState<AvailabilityResponse | null>(null);
  const [refreshing, setRefreshing] = useState(true);
  const [error, setError] = useState('');
  const [upgrades, setUpgrades] = useState<UpgradeCandidate[]>([]);
  const [checking, setChecking] = useState<Set<number>>(() => new Set());
  const [probeLoaded, setProbeLoaded] = useState(false);
  const [checked, setChecked] = useState(false);

  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const lookupRef = useRef(0);
  const autoDoneRef = useRef(false);
  const probeRef = useRef<ProbeResult | null>(null);
  const episodesRef = useRef<readonly SeriesEpisode[] | null>(episodes);

  useEffect(() => {
    probeRef.current = probe;
  }, [probe]);

  useEffect(() => {
    episodesRef.current = episodes;
  }, [episodes]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadServices = useCallback(
    (query = '') => {
      const mine = ++lookupRef.current;
      return runtime.http
        .request<AvailabilityResponse>(
          `/api/series/${String(series.tvdbId)}/availability${query}`,
        )
        .then(
          (a) => {
            if (!mountedRef.current || mine !== lookupRef.current) {
              return;
            }
            setCached(a);
          },
          (cause: unknown) => {
            if (mountedRef.current && mine === lookupRef.current) {
              setError(cause instanceof Error ? cause.message : 'Check incomplete');
            }
          },
        ).finally(() => {
          if (mountedRef.current && mine === lookupRef.current) setRefreshing(false);
        });
    },
    [runtime, series.tvdbId],
  );

  useEffect(() => {
    void loadServices(discover ? '' : '?cached=1');
  }, [discover, loadServices]);

  const fetchQualities = useCallback(
    async (seasons: number[] = [], refresh = false) => {
      const p = probeRef.current;
      const eps = episodesRef.current;
      if (!config.service && !config.sources?.length) {
        return;
      }
      const avail = p?.available;
      const targets = seasons.length
        ? seasons
        : eps
          ? [
              ...new Set(
                eps
                  .filter(
                    (e) =>
                      e.seasonNumber > 0 &&
                      (!avail || Object.prototype.hasOwnProperty.call(avail, String(e.id))),
                  )
                  .map((e) => e.seasonNumber),
              ),
            ]
          : [
              ...new Set(
                (p?.titles ?? [])
                  .map((t) => t.page ?? Number(t.key?.match(/^S(\d+)/)?.[1]))
                  .filter((n): n is number => Number.isFinite(n) && n > 0),
              ),
            ];
      const mySeq = ++seqRef.current;
      setChecking(new Set(targets));

      await runtime.http
        .request<Partial<ProbeResult>>('/api/probe/qualities', {
          method: 'POST',
          body: {
            tvdbId: series.tvdbId,
            show: config,
            seriesId: series.id,
            title: series.title,
            ...(seasons.length ? { seasons } : {}),
            ...(refresh ? { refresh: true } : {}),
          },
        })
        .then((res) => {
          if (mySeq !== seqRef.current || !mountedRef.current) {
            return;
          }
          setProbe((prev) => {
            const next: ProbeResult = prev?.available
              ? { ...prev, qualities: res.qualities ?? {} }
              : { ...(prev ?? { titles: [] }), ...res, titles: prev?.titles ?? res.titles ?? [] };
            probeRef.current = next;
            return next;
          });
        })
        .finally(() => {
          if (mySeq !== seqRef.current || !mountedRef.current) {
            return;
          }
          setChecking(new Set());
        });
    },
    [config, runtime, series.id, series.title, series.tvdbId],
  );

  // Only the series page looks up the seasons its listing lacks. Episode pages wait for check().
  useEffect(() => {
    if (!discover || autoDoneRef.current || !episodes || !probeLoaded) {
      return;
    }
    const p = probeRef.current;
    const miss = missingQualSeasons(p, episodes, Boolean(p?.available));
    if (!miss.length) {
      return;
    }
    autoDoneRef.current = true;
    void fetchQualities(miss, false).catch(() => {});
  }, [discover, episodes, probeLoaded, fetchQualities]);

  const readListing = useCallback((): Promise<ProbeResult | null> => {
    return runtime.http.request<ProbeResult | null>(`/api/probe/${String(series.tvdbId)}`);
  }, [runtime, series.tvdbId]);

  // The series page reads its listing itself, in turn with its own check.
  useEffect(() => {
    if (discover) {
      return;
    }
    const before = probeRef.current;
    const asked = lookupRef.current;
    void (managed ? readListing() : Promise.resolve(null)).then(
      (saved) => {
        if (mountedRef.current) {
          // A check asked for since may have answered first: its listing is the newer one.
          setProbe((now) => (now === before ? saved : now));
          setProbeLoaded(true);
        }
      },
      (cause: unknown) => {
        if (mountedRef.current && asked === lookupRef.current) {
          setError(cause instanceof Error ? cause.message : String(cause));
        }
      },
    );
  }, [discover, managed, readListing]);

  const onProbeLoaded = useCallback((loadedProbe: ProbeResult | null) => {
    probeRef.current = loadedProbe;
    setProbe(loadedProbe);
    setProbeLoaded(true);
  }, []);

  const onProbeChecked = useCallback(
    (checkedProbe: ProbeResult) => {
      autoDoneRef.current = true;
      const merged: ProbeResult = {
        ...checkedProbe,
        qualities: checkedProbe.qualities ?? probeRef.current?.qualities ?? null,
      };
      probeRef.current = merged;
      setProbe(merged);
      setProbeLoaded(true);
      void fetchQualities([], true).catch(() => {});
      void loadServices();
    },
    [fetchQualities, loadServices],
  );

  const listing = useMemo(
    () => seriesAvailability(config, episodes, probe, cached, upgrades),
    [config, episodes, probe, cached, upgrades],
  );

  const ready = (probeLoaded || checked) && cached !== null;
  const rows = (cached?.services ?? []).filter((row) => !row.excluded);
  const failed = rows.filter((row) => row.eligibility === 'check_incomplete');
  const searched = rows.length > 0 && !failed.length;
  const unchecked = useMemo(() => {
    if (!ready || !episodes) {
      return new Set<number>();
    }
    const seasons = probe
      ? missingQualSeasons(probe, episodes, Boolean(probe.available))
      : searched
        ? []
        : episodes.filter((e) => e.seasonNumber > 0 && aired(e)).map((e) => e.seasonNumber);
    const settled = (n: number) => {
      const winner = listing.seasons.get(n)?.winner;
      return winner && !cached.services.some(
        (row) => (row.display_service || row.service) === winner && row.seasons?.[String(n)]?.quality_stale,
      );
    };
    return new Set(seasons.filter((n) => !settled(n)));
  }, [ready, episodes, probe, searched, listing, cached]);

  const refresh = (query?: string) => {
    setRefreshing(true);
    setError('');
    return loadServices(query);
  };

  return {
    listing,
    availability: cached,
    refresh(query) {
      void refresh(query);
    },
    refreshing,
    error,
    checking,
    ready,
    unchecked,
    incomplete: checked || failed.length > 0,
    checked,
    check() {
      setChecked(true);
      if (!config.service && !config.sources?.length) {
        void refresh('?refresh=1');
        return;
      }
      void fetchQualities([], !unchecked.size).catch((cause: unknown) => {
        if (mountedRef.current) {
          setError(cause instanceof Error ? cause.message : String(cause));
        }
      });
      // That asks for the match's listing alone. A failure saved for a service stands until it is asked again.
      const again = failed.map((row) => row.service).join(',');
      void refresh(again ? `?refresh=1&service=${again}` : '?cached=1');
    },
    readListing,
    setUpgrades,
    onProbeLoaded,
    onProbeChecked,
  };
}
