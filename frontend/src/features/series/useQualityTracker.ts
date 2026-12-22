import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useAppRuntime } from '../../app/index';
import {
  displayServiceTag,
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
  liveAvailability?: boolean;
  saveEpoch?: number;
  deferRefresh?: boolean;
}

interface ProbeFailure {
  message: string;
  retry: () => void;
}

interface AvailabilityFailure {
  message: string;
  retryQuery: string;
}

export interface QualityTrackerHandle {
  listing: SeriesAvailabilityResult;
  availability: AvailabilityResponse | null;
  refresh: (query?: string) => void;
  refreshing: boolean;
  availabilityError: AvailabilityFailure | null;
  probeError: ProbeFailure | null;
  error: string;
  checking: boolean;
  /** Both saved answers have been read, or a check asked for here has stood in for the listing. */
  ready: boolean;
  /** The seasons no saved check settles. */
  unchecked: ReadonlySet<number>;
  /** The last check left something out: `unchecked` is not simply new. */
  incomplete: boolean;
  /** A check was asked for here. */
  checked: boolean;
  check: () => void;
  probe: ProbeResult | null;
  setUpgrades: (items: UpgradeCandidate[]) => void;
  onProbeChecked: (result: ProbeResult | ProbeFailure | null) => void;
  resetForSave: () => void;
}

export function useQualityTracker({
  series,
  config,
  episodes,
  liveAvailability = false,
  saveEpoch = 0,
  deferRefresh = false,
}: QualityTrackerOptions): QualityTrackerHandle {
  const runtime = useAppRuntime();
  const managed = isManaged(config);
  const [probe, setProbe] = useState<ProbeResult | null>(null);
  const [cached, setCached] = useState<AvailabilityResponse | null>(null);
  const [refreshing, setRefreshing] = useState(true);
  const [availabilityError, setAvailabilityError] = useState<AvailabilityFailure | null>(null);
  const [probeError, setProbeError] = useState<ProbeFailure | null>(null);
  const [upgrades, setUpgrades] = useState<UpgradeCandidate[]>([]);
  const [checking, setChecking] = useState(false);
  const [probeLoaded, setProbeLoaded] = useState(false);
  const [checked, setChecked] = useState(false);

  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const listingSeqRef = useRef(0);
  const lookupRef = useRef(0);
  const probeRef = useRef<ProbeResult | null>(null);
  const handledSaveEpochRef = useRef(saveEpoch);
  const lastLoadedRef = useRef<{
    loadServices: (query?: string) => Promise<void>;
    liveAvailability: boolean;
  } | null>(null);
  const handledListingEpochRef = useRef(saveEpoch);
  const lastListingRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    probeRef.current = probe;
  }, [probe]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      lastLoadedRef.current = null;
      lastListingRef.current = null;
    };
  }, []);

  const loadServices = useCallback(
    (query = '') => {
      const mine = ++lookupRef.current;
      setAvailabilityError(null);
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
              setAvailabilityError({
                message: cause instanceof Error ? cause.message : 'Check incomplete',
                retryQuery: !query || query === '?cached=1' ? '?refresh=1' : query,
              });
            }
          },
        ).finally(() => {
          if (mountedRef.current && mine === lookupRef.current) setRefreshing(false);
        });
    },
    [runtime, series.tvdbId],
  );

  const fetchQualities = useCallback(
    async function checkQualities(refresh: boolean) {
      const mySeq = ++seqRef.current;
      setProbeError(null);
      setChecking(true);

      await runtime.http
        .request<Partial<ProbeResult>>('/api/probe/qualities', {
          method: 'POST',
          body: {
            tvdbId: series.tvdbId,
            show: config,
            seriesId: series.id,
            title: series.title,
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
        .catch((cause: unknown) => {
          if (mountedRef.current && mySeq === seqRef.current) {
            setProbeError({
              message: cause instanceof Error ? cause.message : String(cause),
              retry: () => void checkQualities(refresh),
            });
          }
        })
        .finally(() => {
          if (mySeq !== seqRef.current || !mountedRef.current) {
            return;
          }
          setChecking(false);
        });
    },
    [config, runtime, series.id, series.title, series.tvdbId],
  );

  const readListing = useCallback(function loadListing() {
    const mine = ++listingSeqRef.current;
    const before = probeRef.current;
    const asked = seqRef.current;
    setProbeError(null);
    if (managed) {
      setProbeLoaded(false);
    }
    const listing = managed
      ? runtime.http.request<ProbeResult | null>(`/api/probe/${String(series.tvdbId)}`)
      : Promise.resolve(null);
    void listing.then(
      (saved) => {
        if (mountedRef.current && mine === listingSeqRef.current) {
          // A check asked for since may have answered first: its listing is the newer one.
          setProbe((now) => {
            const next = now === before ? saved : now;
            probeRef.current = next;
            return next;
          });
          setProbeLoaded(true);
        }
      },
      (cause: unknown) => {
        if (mountedRef.current && mine === listingSeqRef.current && asked === seqRef.current) {
          setProbeError({
            message: cause instanceof Error ? cause.message : String(cause),
            retry: loadListing,
          });
        }
      },
    );
  }, [managed, runtime, series.tvdbId]);

  useEffect(() => {
    if (deferRefresh) {
      return;
    }
    const isAfterSave = saveEpoch > handledSaveEpochRef.current;
    const depsChanged =
      lastLoadedRef.current?.loadServices !== loadServices ||
      lastLoadedRef.current.liveAvailability !== liveAvailability;
    if (!isAfterSave && !depsChanged) {
      return;
    }
    handledSaveEpochRef.current = saveEpoch;
    lastLoadedRef.current = { loadServices, liveAvailability };
    void loadServices(isAfterSave || liveAvailability ? '' : '?cached=1');
  }, [saveEpoch, liveAvailability, loadServices, deferRefresh]);

  useEffect(() => {
    if (deferRefresh) {
      return;
    }
    const isAfterSave = saveEpoch > handledListingEpochRef.current;
    const listingChanged = lastListingRef.current !== readListing;
    if (!isAfterSave && !listingChanged) {
      return;
    }
    handledListingEpochRef.current = saveEpoch;
    lastListingRef.current = readListing;
    readListing();
  }, [readListing, saveEpoch, deferRefresh]);

  const resetForSave = useCallback(() => {
    seqRef.current += 1;
    listingSeqRef.current += 1;
    lookupRef.current += 1;
    probeRef.current = null;
    setProbe(null);
    setCached(null);
    setRefreshing(true);
    setAvailabilityError(null);
    setProbeError(null);
    setChecking(false);
    setProbeLoaded(false);
    setChecked(false);
  }, []);

  const onProbeChecked = useCallback(
    (checkedProbe: ProbeResult | ProbeFailure | null) => {
      setChecked(true);
      if (!checkedProbe || 'retry' in checkedProbe) {
        setProbeError(checkedProbe);
        return;
      }
      const merged: ProbeResult = {
        ...checkedProbe,
        qualities: checkedProbe.qualities ?? probeRef.current?.qualities ?? null,
      };
      probeRef.current = merged;
      setProbe(merged);
      setProbeLoaded(true);
      void fetchQualities(true);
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
        (row) => displayServiceTag(row) === winner && row.seasons?.[String(n)]?.quality_stale,
      );
    };
    return new Set(seasons.filter((n) => !settled(n)));
  }, [ready, episodes, probe, searched, listing, cached]);

  const refresh = (query?: string) => {
    setRefreshing(true);
    return loadServices(query);
  };

  return {
    listing,
    availability: cached,
    refresh(query) {
      void refresh(query);
    },
    refreshing,
    availabilityError,
    probeError,
    error: probeError?.message || availabilityError?.message || '',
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
      void fetchQualities(!unchecked.size);
      // That asks for the match's listing alone. A failure saved for a service stands until it is asked again.
      const again = [...new Set(failed.map((row) => row.service))].join(',');
      void refresh(again ? `?refresh=1&service=${again}` : '?cached=1');
    },
    probe,
    setUpgrades,
    onProbeChecked,
    resetForSave,
  };
}
