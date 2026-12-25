import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useAppRuntime } from '../../app/index';
import {
  displayServiceTag,
  seriesAvailability,
  type SeriesAvailabilityResult,
  type UpgradeCandidate,
} from '../../ui/index';
import {
  fetchSeriesAvailability, fetchSeriesProbe, parseSeriesAvailabilityQuery, sameSeriesAvailabilityParams,
  seriesAvailabilitySearch, seriesQueryKeys, useProbeQualitiesMutation, type SeriesAvailabilityParams,
} from './queries';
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
  const [availState, setAvailState] = useState<{ params: SeriesAvailabilityParams; saveEpoch: number; live: boolean }>(() => ({
    params: liveAvailability ? { mode: 'live' } : { mode: 'cached' },
    saveEpoch,
    live: liveAvailability,
  }));
  const [prevManaged, setPrevManaged] = useState(managed);

  let availabilityParams = availState.params;
  if (!deferRefresh && (availState.saveEpoch !== saveEpoch || availState.live !== liveAvailability)) {
    availabilityParams = saveEpoch > availState.saveEpoch || liveAvailability ? { mode: 'live' } : { mode: 'cached' };
    setAvailState({ params: availabilityParams, saveEpoch, live: liveAvailability });
  }
  if (prevManaged !== managed) {
    setPrevManaged(managed);
    if (!managed) setProbe(null);
    setProbeLoaded(false);
  }

  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const listingSeqRef = useRef(0);
  const lookupRef = useRef(0);
  const probeRef = useRef<ProbeResult | null>(null);
  const handledSaveEpochRef = useRef(saveEpoch);

  useEffect(() => {
    probeRef.current = probe;
  }, [probe]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const availabilityQuery = useQuery<AvailabilityResponse>({
    queryKey: seriesQueryKeys.availability(series.tvdbId, availabilityParams),
    enabled: !deferRefresh,
    staleTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
    queryFn: async ({ signal }) => {
      const mine = ++lookupRef.current;
      const requested = availabilityParams;
      try {
        const result = await fetchSeriesAvailability(runtime.http, series.tvdbId, requested, signal);
        if (mountedRef.current && mine === lookupRef.current) {
          setCached(result);
          setAvailabilityError(null);
          setRefreshing(false);
        }
        return result;
      } catch (cause: unknown) {
        if (mountedRef.current && mine === lookupRef.current) {
          setAvailabilityError({
            message: cause instanceof Error ? cause.message : 'Check incomplete',
            retryQuery: requested.mode === 'cached' || requested.mode === 'live' ? '?refresh=1' : seriesAvailabilitySearch(requested),
          });
          setRefreshing(false);
        }
        throw cause;
      }
    },
  });
  const refetchAvailability = availabilityQuery.refetch;

  const loadServices = useCallback(
    (query = '') => {
      const next = parseSeriesAvailabilityQuery(query);
      setAvailabilityError(null);
      setRefreshing(true);
      if (sameSeriesAvailabilityParams(availabilityParams, next)) {
        if (!deferRefresh) {
          void runtime.queryClient.cancelQueries({ queryKey: seriesQueryKeys.availability(series.tvdbId, next), exact: true }, { silent: true });
          void refetchAvailability();
        }
        return;
      }
      setAvailState({ params: next, saveEpoch, live: liveAvailability });
    },
    [availabilityParams, deferRefresh, liveAvailability, refetchAvailability, runtime.queryClient, saveEpoch, series.tvdbId],
  );

  const qualitiesMutation = useProbeQualitiesMutation(runtime.http);
  const mutateQualities = qualitiesMutation.mutateAsync;

  const fetchQualities = useCallback(
    async function checkQualities(refresh: boolean) {
      const mySeq = ++seqRef.current;
      setProbeError(null);
      setChecking(true);

      await mutateQualities({
        tvdbId: series.tvdbId,
        show: config,
        seriesId: series.id,
        title: series.title,
        ...(refresh ? { refresh: true } : {}),
      })
        .then((res) => {
          if (mySeq !== seqRef.current || !mountedRef.current) {
            return;
          }
          listingSeqRef.current += 1;
          void runtime.queryClient.cancelQueries({ queryKey: seriesQueryKeys.probe(series.tvdbId), exact: true }, { silent: true });
          setProbe((prev) => {
            const next: ProbeResult = prev?.available
              ? { ...prev, qualities: res.qualities ?? {} }
              : { ...(prev ?? { titles: [] }), ...res, titles: prev?.titles ?? res.titles ?? [] };
            probeRef.current = next;
            runtime.queryClient.setQueryData<ProbeResult | null>(seriesQueryKeys.probe(series.tvdbId), next);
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
    [config, mutateQualities, runtime.queryClient, series.id, series.title, series.tvdbId],
  );

  const probeQuery = useQuery<ProbeResult | null>({
    queryKey: seriesQueryKeys.probe(series.tvdbId),
    enabled: managed && !deferRefresh,
    staleTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
    queryFn: async ({ signal }) => {
      const mine = ++listingSeqRef.current;
      const before = probeRef.current;
      const asked = seqRef.current;
      try {
        const saved = await fetchSeriesProbe(runtime.http, series.tvdbId, signal);
        if (mountedRef.current && mine === listingSeqRef.current) {
          // A check asked for since may have answered first: its listing is the newer one.
          setProbe((now) => {
            const next = now === before ? saved : now;
            probeRef.current = next;
            return next;
          });
          setProbeLoaded(true);
        }
        return saved;
      } catch (cause: unknown) {
        if (mountedRef.current && mine === listingSeqRef.current && asked === seqRef.current) {
          setProbeError({
            message: cause instanceof Error ? cause.message : String(cause),
            retry: () => { setProbeError(null); void probeQuery.refetch(); },
          });
        }
        throw cause;
      }
    },
  });
  const refetchProbe = probeQuery.refetch;

  useEffect(() => {
    if (deferRefresh || saveEpoch <= handledSaveEpochRef.current) {
      return;
    }
    handledSaveEpochRef.current = saveEpoch;
    void refetchAvailability({ cancelRefetch: false });
    if (managed) {
      void refetchProbe({ cancelRefetch: false });
    }
  }, [deferRefresh, saveEpoch, managed, refetchAvailability, refetchProbe]);

  const resetForSave = useCallback(() => {
    seqRef.current += 1;
    listingSeqRef.current += 1;
    lookupRef.current += 1;
    probeRef.current = null;
    void runtime.queryClient.cancelQueries({ queryKey: seriesQueryKeys.availabilityAll(series.tvdbId) }, { silent: true });
    void runtime.queryClient.cancelQueries({ queryKey: seriesQueryKeys.probe(series.tvdbId), exact: true }, { silent: true });
    setProbe(null);
    setCached(null);
    setRefreshing(true);
    setAvailabilityError(null);
    setProbeError(null);
    setChecking(false);
    setProbeLoaded(false);
    setChecked(false);
  }, [runtime.queryClient, series.tvdbId]);

  const onProbeChecked = useCallback(
    (checkedProbe: ProbeResult | ProbeFailure | null) => {
      setChecked(true);
      if (!checkedProbe || 'retry' in checkedProbe) {
        setProbeError(checkedProbe);
        return;
      }
      listingSeqRef.current += 1;
      void runtime.queryClient.cancelQueries({ queryKey: seriesQueryKeys.probe(series.tvdbId), exact: true }, { silent: true });
      const merged: ProbeResult = {
        ...checkedProbe,
        qualities: checkedProbe.qualities ?? probeRef.current?.qualities ?? null,
      };
      probeRef.current = merged;
      setProbe(merged);
      setProbeLoaded(true);
      runtime.queryClient.setQueryData<ProbeResult | null>(seriesQueryKeys.probe(series.tvdbId), merged);
      void fetchQualities(true);
      loadServices();
    },
    [fetchQualities, loadServices, runtime.queryClient, series.tvdbId],
  );

  const listing = useMemo(
    () => seriesAvailability(config, episodes, probe, cached, upgrades),
    [config, episodes, probe, cached, upgrades],
  );

  const ready = (!managed || probeLoaded || checked) && cached !== null;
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
    loadServices(query);
  };

  return {
    listing,
    availability: cached,
    refresh,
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
        refresh('?refresh=1');
        return;
      }
      void fetchQualities(!unchecked.size);
      // That asks for the match's listing alone. A failure saved for a service stands until it is asked again.
      const again = [...new Set(failed.map((row) => row.service))].join(',');
      refresh(again ? `?refresh=1&service=${again}` : '?cached=1');
    },
    probe,
    setUpgrades,
    onProbeChecked,
    resetForSave,
  };
}
