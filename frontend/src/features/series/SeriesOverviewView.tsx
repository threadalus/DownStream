import { RiMoreFill, RiDownloadLine } from '@remixicon/react';
import { Button } from '../../ui/journeys/Board';
import '../../styles/title-details.css';
import { EyeToggle } from '../../ui/journeys/MonitorButton';
import { TrackReview, episodeTrackOptions, type Tracks } from '../../ui/journeys/TrackReview';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type SyntheticEvent,
} from 'react';
import { useNavigate } from '@tanstack/react-router';
import { useAppRuntime, useAppState, useMovedOn, useNavigation } from '../../app/index';
import { queryKeys, type StatePayload } from '../../query/index';
import {
  formatDiskPills,
  offerActionLabel,
  upgradeChange,
} from '../../ui/AvailabilityParts';
import {
  DetailPoster,
  Glyph,
  Icon,
  Skeleton,
  plural,
  qualityName,
  say,
  seat,
  unseatFrom,
  upgradeDescription,
  type UpgradeCandidate,
} from '../../ui/index';
import { EpisodeOffers, type EpisodeChoice } from './EpisodeOffers';
import { SeasonQuality, getEpisodeTrailNode } from './SeriesHero';
import { AvailableServices } from './AvailableServices';
import { SeriesSettingsSheet } from './SeriesSettingsSheet';
import {
  due,
  code,
  episodesPath,
  isManaged,
  later,
  listed,
  release,
  sameUpgrade,
  upgradeBatches,
  sonarrPageUrl,
  unmonitored,
  upgradeLabel,
} from './seriesHelpers';
import type {
  AppStateData,
  MergedRunCard,
  ProbeResult,
  SeriesConfigEntry,
  SeriesEpisode,
  SeriesHealthEntry,
  SeriesItem,
  UpgradesAllResponse,
  UpgradesSeriesResponse,
} from './types';
import { useDownloadAsk, type AskDownloadOptions } from './useDownloadAsk';
import { useLiveMergedRuns } from './useLiveMergedRuns';
import { useReleaseClock } from './useReleaseClock';
import { epAtMs } from '../schedule/scheduleHelpers';
import { useQualityTracker } from './useQualityTracker';

export interface SeriesOverviewViewProps {
  state: AppStateData;
  series: SeriesItem;
  config: SeriesConfigEntry | undefined;
  focusServices?: boolean;
}

type EpRowKind = 'busy' | 'up' | 'disk' | 'unaired' | 'miss';
type SelectableEpKind = 'miss' | 'up' | 'disk';

interface EpisodeRowStatus {
  readonly kind: EpRowKind;
  readonly selectable: boolean;
  readonly upgrade: UpgradeCandidate | null;
  readonly trail: ReturnType<typeof getEpisodeTrailNode>;
}

interface QuickPickerState {
  readonly episode: SeriesEpisode;
  readonly preview: EpisodeChoice | null;
}

type BatchModalMode = 'closed' | 'all-seasons' | 'review';

function openDialog(dialog: HTMLDialogElement): void {
  if (dialog.open) {
    return;
  }
  if (typeof dialog.showModal === 'function') {
    dialog.showModal();
  } else {
    dialog.setAttribute('open', '');
  }
}

function closeDialog(dialog: HTMLDialogElement): void {
  if (!dialog.open) {
    return;
  }
  if (typeof dialog.close === 'function') {
    dialog.close();
  } else {
    dialog.removeAttribute('open');
  }
}

const EMPTY_CONFIG: SeriesConfigEntry = {};

interface AutoDownloadButtonProps {
  config: AppStateData['config'];
  tvdbId: number;
  title: string;
  managed: boolean;
  onSaved: () => void;
}

function AutoDownloadButton({
  config,
  tvdbId,
  title,
  managed,
  onSaved,
}: AutoDownloadButtonProps) {
  const runtime = useAppRuntime();
  const [pending, setPending] = useState(false);
  const [errorState, setErrorState] = useState<{ forManaged: boolean; message: string } | null>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const error = errorState && errorState.forManaged === managed ? errorState.message : '';

  const toggle = async () => {
    if (pending) return;
    const next = !managed;
    setPending(true);
    setErrorState(null);
    try {
      await runtime.saveConfig(config, 'series:' + String(tvdbId), { managed: next });
      if (!mounted.current) return;
      say(next ? `Managing ${title}` : `Stopped managing ${title}`);
      onSaved();
    } catch (cause) {
      if (!mounted.current) return;
      setErrorState({
        forManaged: managed,
        message:
          cause instanceof Error
            ? cause.message
            : 'DownStream could not save this change. Try again.',
      });
    } finally {
      if (mounted.current) setPending(false);
    }
  };

  return (
    <EyeToggle
      active={managed}
      label={managed ? 'Auto-downloads on' : 'Auto-downloads off'}
      pending={pending}
      error={error}
      onToggle={() => {
        void toggle();
      }}
    />
  );
}

export function SeriesOverviewView({
  state,
  series,
  config: u,
  focusServices = false,
}: SeriesOverviewViewProps) {
  const runtime = useAppRuntime();
  const { svc } = useAppState();
  const {
    setActiveTitleLabel,
    goBackTo,
    saveReturnAnchor,
    peekReturnAnchor,
    consumeReturnAnchor,
  } = useNavigation();
  const navigate = useNavigate();
  const { ask, reviewSheet } = useDownloadAsk();
  const allLiveCards = useLiveMergedRuns();

  const managed = isManaged(u);
  const trackerConfig = u ?? EMPTY_CONFIG;

  const now = useReleaseClock();
  const [episodes, setEpisodes] = useState<SeriesEpisode[] | null>(null);
  const [episodesError, setEpisodesError] = useState('');
  const [sentIds, setSentIds] = useState<Set<number>>(() => new Set());
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());
  const routeKey = `/series/${String(series.tvdbId)}`;
  const [returnAnchor] = useState(() => peekReturnAnchor(routeKey));
  const [selectedSeason, setSelectedSeason] = useState<number | null>(returnAnchor?.season ?? null);
  const [healthOverride, setHealthOverride] = useState<{
    set: boolean;
    value: SeriesHealthEntry | undefined;
  }>({ set: false, value: undefined });
  const health = healthOverride.set
    ? healthOverride.value
    : state.health[String(series.tvdbId)];

  const [settingsOpen, setSettingsOpen] = useState(false);
  const [batchModal, setBatchModal] = useState<BatchModalMode>('closed');
  const [quickPicker, setQuickPicker] = useState<QuickPickerState | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [inlineError, setInlineError] = useState('');
  const [upgradesAll, setUpgradesAll] = useState<UpgradesAllResponse | null>(null);
  const [upgradesSeries, setUpgradesSeries] = useState<UpgradesSeriesResponse | null>(null);
  const [oursCheckingUpgrades, setOursCheckingUpgrades] = useState(false);
  const [saveEpoch, setSaveEpoch] = useState(0);
  const [recheckEpoch, setRecheckEpoch] = useState(0);
  const [staleConfigAtSave, setStaleConfigAtSave] = useState<AppStateData['config'] | null>(null);

  const mountedRef = useRef(true);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const actionsRef = useRef<HTMLDialogElement | null>(null);
  const batchDialogRef = useRef<HTMLDialogElement | null>(null);
  const pickerDialogRef = useRef<HTMLDialogElement | null>(null);
  const pickerTriggerRef = useRef<HTMLElement | null>(null);
  const didAutoCheckRef = useRef(0);
  const movedOnRef = useMovedOn();
  const episodesSeqRef = useRef(0);
  const probeSeqRef = useRef(0);
  const upgradesSeqRef = useRef(0);
  const upgradesTimerRef = useRef(0);
  const prevCardIdsRef = useRef<MergedRunCard[]>([]);
  const oursRef = useRef(false);
  const prevScanRef = useRef<UpgradesAllResponse['scan'] | undefined>(undefined);

  useEffect(() => {
    setActiveTitleLabel(series.title);
  }, [series.title, setActiveTitleLabel]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      window.clearTimeout(upgradesTimerRef.current);
    };
  }, []);

  const waitingForSavedConfig = staleConfigAtSave !== null && state.config === staleConfigAtSave;
  const qt = useQualityTracker({
    series,
    config: trackerConfig,
    liveAvailability: !managed,
    saveEpoch,
    deferRefresh: waitingForSavedConfig,
    episodes,
  });
  const probeListingText = qt.probe ? listed(qt.probe.titles) : '';
  const checking = busyAction === 'check' || qt.checking || (qt.checked && qt.refreshing);
  const qtRef = useRef(qt);
  useEffect(() => {
    qtRef.current = qt;
  }, [qt]);

  const seriesCards = useMemo(
    () => allLiveCards.filter((card) => card.tvdbId === series.tvdbId),
    [allLiveCards, series.tvdbId],
  );

  const cardMap = useMemo(() => {
    const map = new Map<number, MergedRunCard>();
    for (const c of seriesCards) {
      if (c.episodeId != null && !map.has(c.episodeId)) {
        map.set(c.episodeId, c);
      }
    }
    return map;
  }, [seriesCards]);

  let hasObservedSent = false;
  for (const id of sentIds) {
    if (cardMap.has(id)) {
      hasObservedSent = true;
      break;
    }
  }
  if (hasObservedSent) {
    setSentIds((prev) => {
      const next = new Set<number>();
      for (const id of prev) {
        if (!cardMap.has(id)) {
          next.add(id);
        }
      }
      return next;
    });
  }

  const epUrl = episodesPath(series, u);
  const fetchEpisodes = useCallback((refresh = false) => {
    const mine = ++episodesSeqRef.current;
    const url = refresh ? epUrl + (epUrl.includes('?') ? '&' : '?') + 'refresh=1' : epUrl;
    void runtime.http.request<SeriesEpisode[]>(url).then(
      (answer) => {
        if (!mountedRef.current || mine !== episodesSeqRef.current) {
          return;
        }
        setEpisodesError('');
        setEpisodes(answer);
        setSelectedIds((prev) => {
          if (!prev.size) {
            return prev;
          }
          const valid = new Set(answer.map((e) => e.id));
          let changed = false;
          const next = new Set<number>();
          for (const id of prev) {
            if (valid.has(id)) {
              next.add(id);
            } else {
              changed = true;
            }
          }
          return changed ? next : prev;
        });
      },
      (caught: unknown) => {
        if (!mountedRef.current || mine !== episodesSeqRef.current) {
          return;
        }
        setEpisodes(null);
        setEpisodesError(caught instanceof Error ? caught.message : String(caught));
      },
    );
  }, [runtime, epUrl]);

  const loadHealth = useCallback(() => {
    void runtime.http
      .request<Record<string, SeriesHealthEntry | undefined>>('/api/ui/health')
      .then(
        (allHealth) => {
          if (!mountedRef.current) {
            return;
          }
          setHealthOverride({ set: true, value: allHealth[String(series.tvdbId)] });
          runtime.queryClient.setQueryData<StatePayload | undefined>(queryKeys.state, (prev) =>
            prev ? { ...prev, health: allHealth } : prev,
          );
        },
        () => {},
      );
  }, [runtime, series.tvdbId]);

  const clearUpgrades = useCallback(() => {
    upgradesSeqRef.current += 1;
    window.clearTimeout(upgradesTimerRef.current);
    oursRef.current = false;
    prevScanRef.current = undefined;
    setOursCheckingUpgrades(false);
    setUpgradesSeries(null);
    setUpgradesAll(null);
    qtRef.current.setUpgrades([]);
  }, []);

  const handleSavedForRecheck = useCallback(() => {
    setRecheckEpoch((n) => n + 1);
  }, []);

  const handleConfigUpdated = useCallback(() => {
    probeSeqRef.current += 1;
    setBusyAction((cur) => (cur === 'check' ? null : cur));
    setInlineError('');
    setHealthOverride({ set: false, value: undefined });
    clearUpgrades();
    qtRef.current.resetForSave();
    const cachedConfig = runtime.queryClient.getQueryData<StatePayload>(queryKeys.state)?.config;
    setStaleConfigAtSave(cachedConfig && cachedConfig !== state.config ? state.config : null);
    setSaveEpoch((n) => n + 1);
  }, [clearUpgrades, runtime, state.config]);

  const loadUpgrades = useCallback(() => {
    if (!managed) {
      upgradesSeqRef.current += 1;
      window.clearTimeout(upgradesTimerRef.current);
      oursRef.current = false;
      prevScanRef.current = undefined;
      return Promise.resolve();
    }
    const run = (): Promise<void> => {
      const mine = ++upgradesSeqRef.current;
      window.clearTimeout(upgradesTimerRef.current);
      const oneUrl = `/api/upgrades?tvdb=${String(series.tvdbId)}`;

      return runtime.http
        .request<UpgradesAllResponse>('/api/upgrades')
        .then((whole) =>
          runtime.http.request<UpgradesSeriesResponse>(oneUrl).then((answer) => {
            if (!mountedRef.current || mine !== upgradesSeqRef.current) {
              return;
            }
            const ended = oursRef.current && !whole.scan.running;
            const wasStopping = prevScanRef.current?.stopping;
            prevScanRef.current = whole.scan;
            setUpgradesSeries(answer);
            setUpgradesAll(whole);
            qtRef.current.setUpgrades(answer.items);
            if (ended) {
              oursRef.current = false;
              setOursCheckingUpgrades(false);
              say(
                wasStopping
                  ? 'Check stopped'
                  : answer.items.length
                    ? `${plural(answer.items.length, 'upgrade', 'upgrades')} found`
                    : whole.errors
                      ? 'Check incomplete'
                      : 'No upgrades found',
                rootRef.current,
              );
            }
            if (whole.scan.running) {
              upgradesTimerRef.current = window.setTimeout(() => {
                void run();
              }, 1500);
            }
          }),
        )
        .catch(() => {
          if (mountedRef.current && mine === upgradesSeqRef.current && prevScanRef.current?.running) {
            upgradesTimerRef.current = window.setTimeout(() => {
              void run();
            }, 1500);
          }
        });
    };
    return run();
  }, [managed, runtime, series.tvdbId]);

  useEffect(() => {
    if (saveEpoch >= 0) {
      fetchEpisodes();
    }
  }, [fetchEpisodes, saveEpoch]);

  useEffect(() => {
    if (saveEpoch >= 0) {
      void loadUpgrades();
    }
  }, [loadUpgrades, saveEpoch]);

  useEffect(() => {
    const prev = prevCardIdsRef.current;
    prevCardIdsRef.current = seriesCards;
    const idsNow = new Set(seriesCards.map((c) => c.id));
    const ended = prev.some((o) => !o.waiting && !idsNow.has(o.id));
    if (ended) {
      fetchEpisodes();
      loadHealth();
      void loadUpgrades();
    }
  }, [seriesCards, fetchEpisodes, loadHealth, loadUpgrades]);

  const executeProbeCheck = useCallback(
    function checkEpisodes(manual = false) {
      if (!u?.service) {
        return;
      }
      const myProbe = ++probeSeqRef.current;
      if (manual) {
        setBusyAction('check');
        setInlineError('');
      }
      const payload = {
        show: u,
        seriesId: series.id,
        title: series.title,
        tvdbId: series.tvdbId,
      };
      void runtime.http
        .request<ProbeResult>('/api/probe', { method: 'POST', body: payload })
        .then(
          (p) => {
            if (!mountedRef.current || myProbe !== probeSeqRef.current) {
              return;
            }
            if (manual) {
              setBusyAction((cur) => (cur === 'check' ? null : cur));
            }
            const text = listed(p.titles);
            qtRef.current.onProbeChecked(p);
            say(text || 'No episodes found', rootRef.current);
          },
          (caught: unknown) => {
            if (!mountedRef.current || myProbe !== probeSeqRef.current) {
              return;
            }
            if (manual) {
              setBusyAction((cur) => (cur === 'check' ? null : cur));
              const msg = caught instanceof Error ? caught.message : String(caught);
              const text = `Check Failed: ${msg}`;
              qtRef.current.onProbeChecked({
                message: text,
                retry: () => { checkEpisodes(true); },
              });
              say(text, rootRef.current);
            } else {
              qtRef.current.onProbeChecked(null);
            }
          },
        );
    },
    [runtime, series.id, series.title, series.tvdbId, u],
  );

  useEffect(() => {
    if (!waitingForSavedConfig && managed && u?.service && recheckEpoch > didAutoCheckRef.current) {
      didAutoCheckRef.current = recheckEpoch;
      executeProbeCheck(false);
    }
  }, [waitingForSavedConfig, recheckEpoch, executeProbeCheck, managed, u?.service]);

  // Claim the return before AppShell's next frame can focus a freshly drawn episode.
  useLayoutEffect(() => {
    const selector = returnAnchor?.focusSelector;
    if (!episodes || focusServices || !selector) {
      return;
    }
    // A refetch or effect replay still needs the original position, but must leave newer returns alone.
    if (peekReturnAnchor(routeKey) === returnAnchor) {
      consumeReturnAnchor(routeKey);
      if (returnAnchor.fromGlobalSearch) {
        saveReturnAnchor(routeKey, { scrollTop: 0, fromGlobalSearch: returnAnchor.fromGlobalSearch });
      }
    }
    const root = rootRef.current;
    const container = root?.closest<HTMLElement>('.scroll');
    if (!root || !container || movedOnRef.current) {
      return;
    }
    const restore = () => {
      container.scrollTop = returnAnchor.scrollTop;
      const view = container.getBoundingClientRect();
      // The pinned controls cover the first rows when returning partway down a season.
      const nav = root.querySelector('.detail-nav');
      const batch = root.querySelector('.batch-bar');
      const top = view.top + (nav?.clientHeight ?? 0) + (batch?.clientHeight ?? 0);
      const distanceToView = (link: HTMLElement) => {
        const box = link.getBoundingClientRect();
        return Math.max(0, top - box.top, box.bottom - view.bottom);
      };
      const saved = root.querySelector<HTMLElement>(selector);
      const links = saved ? [saved] : [...root.querySelectorAll<HTMLElement>('[data-ep-link]')];
      let target: HTMLElement | undefined;
      let shortest = Infinity;
      for (const link of links) {
        const distance = distanceToView(link);
        if (distance < shortest) {
          target = link;
          shortest = distance;
        }
        if (distance === 0) {
          break;
        }
      }
      if (target && shortest > 0) {
        target.scrollIntoView({ block: 'nearest' });
        // Scroll padding can bring more than one episode into view.
        if (!saved) {
          target = links.find((link) => distanceToView(link) === 0) ?? target;
        }
      }
      target?.focus({ preventScroll: true });
    };
    if (typeof ResizeObserver === 'undefined') {
      restore();
      return;
    }
    // The upgrade button and service listings can move the episodes after their first layout.
    const observer = new ResizeObserver(() => {
      if (movedOnRef.current) {
        observer.disconnect();
        return;
      }
      restore();
    });
    observer.observe(root);
    return () => { observer.disconnect(); };
  }, [episodes, focusServices, movedOnRef, returnAnchor, routeKey, saveReturnAnchor, peekReturnAnchor, consumeReturnAnchor]);

  const bySeason = useMemo(() => {
    const map = new Map<number, SeriesEpisode[]>();
    for (const e of episodes ?? []) {
      const list = map.get(e.seasonNumber);
      if (list) {
        list.push(e);
      } else {
        map.set(e.seasonNumber, [e]);
      }
    }
    for (const list of map.values()) {
      list.sort((a, b) => a.episodeNumber - b.episodeNumber);
    }
    return map;
  }, [episodes]);

  // Ascending season tabs (1, 2, ...), with Specials (0) at the end.
  const seasonNums = useMemo(() => {
    const keys = [...bySeason.keys()];
    return keys.sort((a, b) => {
      if (a === 0) {
        return 1;
      }
      if (b === 0) {
        return -1;
      }
      return a - b;
    });
  }, [bySeason]);

  const defaultSeason = useMemo(() => {
    const positive = seasonNums.filter((n) => n > 0);
    return positive.length > 0 ? (positive[positive.length - 1] ?? null) : (seasonNums[0] ?? null);
  }, [seasonNums]);

  const activeSeason =
    selectedSeason !== null && bySeason.has(selectedSeason) ? selectedSeason : defaultSeason;

  const epStatusMap = useMemo(() => {
    const map = new Map<number, EpisodeRowStatus>();
    for (const e of episodes ?? []) {
      const upgrade = qt.listing.episodes.get(e.id)?.upgrade ?? null;
      const baseTrail = getEpisodeTrailNode(e, cardMap, sentIds);
      const trail =
        baseTrail ?? (upgrade?.running ? <span className="status">Downloading</span> : null);
      const kind: EpRowKind = trail
        ? 'busy'
        : upgrade
          ? 'up'
          : e.hasFile
            ? 'disk'
            : !due(e, now)
              ? 'unaired'
              : 'miss';
      const selectable = managed && (kind === 'miss' || kind === 'up' || kind === 'disk');
      map.set(e.id, { kind, selectable, upgrade, trail });
    }
    return map;
  }, [episodes, qt.listing, cardMap, sentIds, managed, now]);

  const epMap = useMemo(
    () => new Map<number, SeriesEpisode>((episodes ?? []).map((e) => [e.id, e])),
    [episodes],
  );

  // Prune any selected IDs that are no longer selectable.
  const activeSelected = useMemo(() => {
    const next = new Set<number>();
    for (const id of selectedIds) {
      if (epStatusMap.get(id)?.selectable) {
        next.add(id);
      }
    }
    return next;
  }, [selectedIds, epStatusMap]);

  const summaryCounts = useMemo(() => {
    let onDisk = 0;
    let missing = 0;
    let upgrades = 0;
    for (const ep of episodes ?? []) {
      if (ep.seasonNumber <= 0) {
        continue;
      }
      const st = epStatusMap.get(ep.id);
      if (ep.hasFile) {
        onDisk += 1;
      } else if (ep.monitored && st?.kind === 'miss') {
        missing += 1;
      }
      if (st?.kind === 'up') {
        upgrades += 1;
      }
    }
    return { onDisk, missing, upgrades };
  }, [episodes, epStatusMap]);

  const activeEpisodes = useMemo(
    () => (activeSeason !== null ? (bySeason.get(activeSeason) ?? []) : []),
    [activeSeason, bySeason],
  );

  const allIdleMissingIds = useMemo(
    () =>
      (episodes ?? [])
        .filter((e) => e.seasonNumber > 0 && e.monitored && epStatusMap.get(e.id)?.kind === 'miss')
        .map((e) => e.id),
    [episodes, epStatusMap],
  );

  const seasonMissingIds = useMemo(
    () =>
      activeEpisodes
        .filter((e) => e.monitored && epStatusMap.get(e.id)?.kind === 'miss')
        .map((e) => e.id),
    [activeEpisodes, epStatusMap],
  );

  const seasonUpgradeIds = useMemo(
    () => activeEpisodes.filter((e) => epStatusMap.get(e.id)?.kind === 'up').map((e) => e.id),
    [activeEpisodes, epStatusMap],
  );

  const allSeasonMissingSelected =
    seasonMissingIds.length > 0 && seasonMissingIds.every((id) => activeSelected.has(id));
  const allSeasonUpgradesSelected =
    seasonUpgradeIds.length > 0 && seasonUpgradeIds.every((id) => activeSelected.has(id));

  const toggleGroupSelection = (ids: readonly number[]) => {
    if (!ids.length) {
      return;
    }
    setSelectedIds((prev) => {
      const allOn = ids.every((id) => prev.has(id));
      const next = new Set(prev);
      for (const id of ids) {
        if (allOn) {
          next.delete(id);
        } else {
          next.add(id);
        }
      }
      return next;
    });
  };

  const toggleEpisodeSelection = (id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const closeQuickPicker = useCallback(() => {
    setQuickPicker(null);
    qtRef.current.refresh('?cached=1');
    const trigger = pickerTriggerRef.current;
    pickerTriggerRef.current = null;
    if (trigger?.isConnected) {
      queueMicrotask(() => {
        if (trigger.isConnected) {
          trigger.focus({ preventScroll: true });
        }
      });
    }
  }, []);

  useLayoutEffect(() => {
    const dialog = actionsRef.current;
    if (!dialog) return;
    const restoreAnnouncer = () => { unseatFrom(dialog); };
    dialog.addEventListener('close', restoreAnnouncer);
    return () => {
      dialog.removeEventListener('close', restoreAnnouncer);
      restoreAnnouncer();
    };
  }, [managed]);

  useLayoutEffect(() => {
    const dialog = batchDialogRef.current;
    if (!dialog) {
      return undefined;
    }
    if (batchModal === 'closed') {
      unseatFrom(dialog);
      closeDialog(dialog);
      seat();
      return undefined;
    }
    openDialog(dialog);
    seat();
    const onCancel = (event: Event) => {
      event.preventDefault();
      setBatchModal('closed');
    };
    dialog.addEventListener('cancel', onCancel);
    return () => {
      dialog.removeEventListener('cancel', onCancel);
      unseatFrom(dialog);
      closeDialog(dialog);
      seat();
    };
  }, [batchModal]);

  useLayoutEffect(() => {
    const dialog = pickerDialogRef.current;
    if (!dialog) {
      return undefined;
    }
    if (!quickPicker) {
      unseatFrom(dialog);
      closeDialog(dialog);
      seat();
      return undefined;
    }
    openDialog(dialog);
    seat();
    const onCancel = (event: Event) => {
      event.preventDefault();
      closeQuickPicker();
    };
    dialog.addEventListener('cancel', onCancel);
    return () => {
      dialog.removeEventListener('cancel', onCancel);
      unseatFrom(dialog);
      closeDialog(dialog);
      seat();
    };
  }, [quickPicker, closeQuickPicker]);

  const executeDownloadBatches = async (
    asks: Array<[number[], AskDownloadOptions]>,
    busyKey: string,
  ) => {
    setBusyAction(busyKey);
    setInlineError('');
    const queued: number[] = [];
    let refusal = '';
    for (const [ids, opts] of asks) {
      if (!ids.length) {
        continue;
      }
      const res = await ask(ids, opts);
      queued.push(...res.queued);
      refusal = res.refusal;
      if (refusal) {
        break;
      }
    }
    if (!mountedRef.current) {
      return;
    }
    setBusyAction(null);
    if (refusal) {
      setInlineError(refusal);
      say(refusal, rootRef.current);
    }
    if (queued.length) {
      setSentIds((prev) => {
        const next = new Set(prev);
        for (const id of queued) {
          next.add(id);
        }
        return next;
      });
      setSelectedIds((prev) => {
        const next = new Set(prev);
        for (const id of queued) {
          next.delete(id);
        }
        return next;
      });
      say(
        [`${plural(queued.length, 'episode', 'episodes')} queued`, refusal]
          .filter(Boolean)
          .join('. '),
        rootRef.current,
      );
    }
  };

  const reviewGroups = useMemo(() => {
    const missing: SeriesEpisode[] = [];
    const replaceOrUpgrade: Array<{ ep: SeriesEpisode; kind: 'up' | 'disk'; upgrade: UpgradeCandidate | null }> = [];
    for (const ep of episodes ?? []) {
      if (!activeSelected.has(ep.id)) {
        continue;
      }
      const st = epStatusMap.get(ep.id);
      if (!st || !st.selectable) {
        continue;
      }
      if (st.kind === 'miss') {
        missing.push(ep);
      } else if (st.kind === 'up' || st.kind === 'disk') {
        replaceOrUpgrade.push({ ep, kind: st.kind, upgrade: st.upgrade });
      }
    }
    return { missing, replaceOrUpgrade };
  }, [episodes, activeSelected, epStatusMap]);

  const handleConfirmBatch = async () => {
    const sel: Record<SelectableEpKind, number[]> = { miss: [], up: [], disk: [] };
    for (const ep of reviewGroups.missing) {
      sel.miss.push(ep.id);
    }
    const upgrades = new Map<number, UpgradeCandidate>();
    const diskFiles: Record<string, number> = {};
    const upFiles: Record<string, number> = {};
    for (const item of reviewGroups.replaceOrUpgrade) {
      const latest = epMap.get(item.ep.id);
      const latestSt = epStatusMap.get(item.ep.id);
      if (!latest || !latestSt?.selectable) {
        continue;
      }
      if (item.kind === 'up' && item.upgrade && sameUpgrade(item.upgrade, latestSt.upgrade)) {
        sel.up.push(item.ep.id);
        upgrades.set(item.ep.id, item.upgrade);
        const fid = item.upgrade.episodeFileId || latest.episodeFileId;
        if (fid) {
          upFiles[String(item.ep.id)] = fid;
        }
      } else {
        sel.disk.push(item.ep.id);
        if (latest.episodeFileId) {
          diskFiles[String(item.ep.id)] = latest.episodeFileId;
        }
      }
    }

    const asks: Array<[number[], AskDownloadOptions]> = [
      [sel.miss, { retry: Boolean(health) }],
      [sel.disk, { replace: true, files: () => diskFiles }],
      ...upgradeBatches(sel.up, upgrades).map(
        ({ ids, ...target }): [number[], AskDownloadOptions] => [
          ids,
          {
            replace: true,
            ...target,
            files: (targetIds) => {
              const out: Record<string, number> = {};
              for (const id of targetIds) {
                const fid = upFiles[String(id)];
                if (fid) {
                  out[String(id)] = fid;
                }
              }
              return out;
            },
          },
        ],
      ),
    ];

    setBatchModal('closed');
    await executeDownloadBatches(asks, 'batch');
  };

  const handleUpgradeAction = (kind: 'check' | 'stop') => {
    const busyKey = kind === 'check' ? 'upcheck' : 'upstop';
    if (busyAction === busyKey) {
      return;
    }
    setBusyAction(busyKey);
    setInlineError('');
    const body = kind === 'stop' ? {} : { series: [series.tvdbId] };
    void runtime.http
      .request(`/api/upgrades/${kind}`, { method: 'POST', body })
      .then(
        () => {
          if (!mountedRef.current) {
            return;
          }
          if (kind === 'check') {
            oursRef.current = true;
            setOursCheckingUpgrades(true);
          }
          return loadUpgrades();
        },
        (caught: unknown) => {
          if (!mountedRef.current) {
            return;
          }
          const msg = caught instanceof Error ? caught.message : String(caught);
          setInlineError(msg);
          say(msg, rootRef.current);
        },
      )
      .finally(() => {
        if (mountedRef.current) {
          setBusyAction((cur) => (cur === busyKey ? null : cur));
        }
      });
  };

  const handleConfirmQuickPicker = async (tracks: Tracks) => {
    if (!quickPicker?.preview) {
      return;
    }
    const { episode, preview } = quickPicker;
    const isReplace = episode.hasFile;
    const latestEp = epMap.get(episode.id);
    const latestUp = qtRef.current.listing.episodes.get(episode.id)?.upgrade ?? null;
    if (!latestEp || latestEp.hasFile !== isReplace ||
      (latestEp.episodeFileId ?? null) !== preview.fileId ||
      getEpisodeTrailNode(episode, cardMap, sentIds) || latestUp?.running ||
      (preview.upgrade && !sameUpgrade(preview.upgrade, latestUp))) {
      closeQuickPicker();
      const message = `${code(episode)} changed. Review it again before replacing it.`;
      setInlineError(message);
      say(message, rootRef.current);
      return;
    }
    const fid = preview.upgrade?.episodeFileId || episode.episodeFileId;
    const opts: AskDownloadOptions = {
      ...(isReplace ? { replace: true } : { retry: Boolean(health) }),
      ...episodeTrackOptions(tracks),
      service: preview.tag, listingId: preview.listingId,
      ...(preview.upgrade?.decision ? { upgrade: true } : {}),
      ...(isReplace && fid ? { files: () => ({ [String(episode.id)]: fid }) } : {}),
    };
    closeQuickPicker();
    await executeDownloadBatches([[[episode.id], opts]], `ep-${String(episode.id)}`);
  };

  const handleOpenEpisode = (
    event: SyntheticEvent<HTMLAnchorElement>,
    ep: SeriesEpisode,
  ) => {
    event.preventDefault();
    const scrollTop = document.querySelector<HTMLElement>('.scroll')?.scrollTop ?? 0;
    const fromGlobalSearch = peekReturnAnchor(routeKey)?.fromGlobalSearch;
    saveReturnAnchor(routeKey, {
      scrollTop,
      focusSelector: `[data-ep-link="${String(ep.id)}"]`,
      season: ep.seasonNumber,
      ...(fromGlobalSearch ? { fromGlobalSearch } : {}),
    });
    void navigate({
      to: '/series/$tvdb/episodes/$episodeId',
      params: { tvdb: String(series.tvdbId), episodeId: String(ep.id) },
    });
  };

  const handleBackClick = (event: SyntheticEvent<HTMLAnchorElement>) => {
    event.preventDefault();
    goBackTo('/series');
  };

  const isUnmonitored = unmonitored(series);

  const positiveSeasonsCount =
    seasonNums.filter((n) => n > 0).length || series.seasonCount || 0;
  const totalEpisodesCount = episodes
    ? episodes.filter((e) => e.seasonNumber > 0).length
    : 0;

  const headerSummaryLine = [
    positiveSeasonsCount > 0 ? plural(positiveSeasonsCount, 'season', 'seasons') : '',
    episodes ? plural(totalEpisodesCount, 'episode', 'episodes') : '',
    managed ? 'Managed' : '',
  ]
    .filter(Boolean)
    .join(' · ');

  const scan = upgradesAll?.scan;
  const scanning = scan?.running &&
    (scan.series === series.title || (oursCheckingUpgrades && !scan.series));
  const upgradeCount = (upgradesSeries?.items ?? []).filter(
    (i) =>
      i.episodeId != null &&
      Boolean(qt.listing.episodes.get(i.episodeId)?.upgrade) &&
      !i.running &&
      !sentIds.has(i.episodeId) &&
      !cardMap.has(i.episodeId),
  ).length;
  const canCheckUpgrades = !scanning && !upgradeCount && !u?.skip_upgrades &&
    upgradesSeries && !upgradesSeries.scanned &&
    (!upgradesAll?.checked || (u?.since ?? '') > upgradesAll.checked);

  const sonarrUrl = sonarrPageUrl(state, series);
  const quickPickerDisk = quickPicker ? formatDiskPills(quickPicker.episode.file) : null;

  return (
    <div ref={rootRef} className="board-screen title-detail">
      <div className="detail-nav">
        <a className="back" href="#/series" onClick={handleBackClick}>
          <Icon name="back" />
          TV Shows
        </a>
        <AutoDownloadButton
          key={series.tvdbId}
          config={state.config}
          tvdbId={series.tvdbId}
          title={series.title}
          managed={managed}
          onSaved={handleConfigUpdated}
        />
        {managed && u && (
          <Button
            className="series-actions-trigger"
            variant="ghost"
            aria-label="Series actions"
            aria-haspopup="dialog"
            onClick={(event) => {
              event.currentTarget.focus({ preventScroll: true });
              if (actionsRef.current) openDialog(actionsRef.current);
            }}
          >
            <RiMoreFill size={20} aria-hidden />
          </Button>
        )}
      </div>

      <DetailPoster src={series.poster} title={series.title} titleId={series.tvdbId} />
      <section className="detail-head series-head" aria-labelledby="view-h">
        <div className="detail-head-body">
          <h1 id="view-h" tabIndex={-1}>
            {series.title}
          </h1>
          {headerSummaryLine ? <p className="detail-meta">{headerSummaryLine}</p> : null}
          <div className="detail-pills">
            {episodes ? (
              <>
                <span className="detail-pill good">
                  <Icon name="check" />
                  {`${String(summaryCounts.onDisk)} on disk`}
                </span>
                {summaryCounts.missing > 0 ? (
                  <span className="detail-pill warn">
                    {`${String(summaryCounts.missing)} missing`}
                  </span>
                ) : null}
              </>
            ) : null}
            {probeListingText ? (
              <span className="detail-pill" data-listing="">
                Service listing · {probeListingText}
              </span>
            ) : null}
            {managed && u && (scanning ? (
              <>
                <span className="status">
                  <span className="spin" aria-hidden="true" />
                  {scan.stopping ? 'Stopping' : 'Checking for Upgrades'}
                </span>
                <Button
                  variant="secondary"
                  data-upstop=""
                  disabled={Boolean(scan.stopping)}
                  aria-busy={busyAction === 'upstop' || undefined}
                  aria-label={busyAction === 'upstop' ? 'Stopping' : undefined}
                  onClick={() => { handleUpgradeAction('stop'); }}
                >
                  {busyAction === 'upstop' ? <span className="spin" /> : 'Stop'}
                </Button>
              </>
            ) : upgradeCount > 0 && (
              <a className="detail-pill good" href={`#/series/${String(series.tvdbId)}/episodes`}>
                {plural(upgradeCount, 'Upgrade', 'Upgrades')}
              </a>
            ))}
          </div>
          {qt.probeError && !checking && (
            <p className="fnote bad" role="alert">
              <Icon name="alert" />
              {qt.probeError.message}
              <button className="btn sm" type="button" onClick={qt.probeError.retry}>
                Try Again
              </button>
            </p>
          )}
        </div>
      </section>

      <div className="detail-content">
        {health ? (
          <div className="group d24-mb-14">
            <div className="banner">
              <Glyph tone="bad" large icon="bang" />
              <div>
                <div className="t">{`Last ${String(health.failing)} Downloads Failed`}</div>
                <div className="s">{health.cause ?? ''}</div>
              </div>
              {managed && allIdleMissingIds.length > 0 ? (
                <button
                  className="btn sm primary"
                  type="button"
                  data-retry-all=""
                  disabled={busyAction === 'retry'}
                  aria-busy={busyAction === 'retry' ? 'true' : undefined}
                  aria-label={busyAction === 'retry' ? 'Retrying' : undefined}
                  onClick={() => {
                    void executeDownloadBatches(
                      [[allIdleMissingIds, { retry: true }]],
                      'retry',
                    );
                  }}
                >
                  {busyAction === 'retry' ? <span className="spin" /> : 'Retry'}
                </button>
              ) : (
                <span />
              )}
            </div>
          </div>
        ) : null}

        {isUnmonitored ? (
          <div className="group d24-mb-14">
            <div className="banner">
              <Glyph tone="neutral" large icon="pause" />
              <div>
                <div className="t">Not Monitored in Sonarr</div>
                <div className="s">
                  No episode of it downloads by itself until Sonarr monitors it.
                </div>
              </div>
              {sonarrUrl ? (
                <a className="btn sm" href={sonarrUrl} target="_blank" rel="noreferrer">
                  Open in Sonarr
                </a>
              ) : (
                <span />
              )}
            </div>
          </div>
        ) : null}

        <AvailableServices
          state={state}
          series={series}
          config={u}
          tracker={qt}
          actionsRef={actionsRef}
          actions={
            <>
              {u?.service || qt.unchecked.size || checking || qt.incomplete || qt.error ? (
                <Button
                  variant="ghost"
                  data-check=""
                  disabled={checking}
                  aria-busy={checking || undefined}
                  aria-label={checking ? 'Checking' : undefined}
                  onClick={() => {
                    if (!u?.service || (!qt.checked && qt.probe && qt.unchecked.size)) {
                      qt.check();
                    } else {
                      executeProbeCheck(true);
                    }
                  }}
                >
                  {checking ? <span className="spin" /> : 'Check Episodes'}
                </Button>
              ) : null}
              {canCheckUpgrades && (
                <Button
                  variant="ghost"
                  data-upcheck=""
                  aria-busy={busyAction === 'upcheck' || undefined}
                  aria-label={busyAction === 'upcheck' ? 'Checking' : undefined}
                  onClick={() => { handleUpgradeAction('check'); }}
                >
                  {busyAction === 'upcheck' ? <span className="spin" /> : 'Check for Upgrades'}
                </Button>
              )}
              <Button variant="ghost" data-ser-settings="" onClick={() => { setSettingsOpen(true); }}>
                Series Settings
              </Button>
            </>
          }
          focusServices={focusServices}
          onSaved={handleConfigUpdated}
          onSavedForRecheck={handleSavedForRecheck}
        />

        {inlineError ? (
          <p className="fnote bad d24-mb-12" role="alert">
            <Icon name="alert" />
            {inlineError}
            <button type="button" className="btn sm" onClick={() => {
              setInlineError('');
              fetchEpisodes(true);
              void loadUpgrades();
            }}>Review again</button>
          </p>
        ) : null}

        <section id="episodes" aria-label="Episodes">
          {episodesError ? (
            <div className="group">
              <div className="inline-err">
                <Icon name="alert" />
                <span>{episodesError}</span>
              </div>
              <button
                className="cell go"
                type="button"
                onClick={() => {
                  if (returnAnchor && peekReturnAnchor(routeKey) === returnAnchor) {
                    movedOnRef.current = false;
                  }
                  setEpisodesError('');
                  fetchEpisodes();
                }}
              >
                Try Again
              </button>
            </div>
          ) : !episodes ? (
            <Skeleton rows={4} />
          ) : seasonNums.length === 0 ? (
            <p className="quiet">No Episodes in Sonarr</p>
          ) : (
            <>
              <div className="season-tabs" role="group" aria-label="Seasons">
                {seasonNums.map((sn) => (
                  <Button
                    key={sn}
                    className="season-tab"
                    variant="secondary"
                    data-season-tab={sn}
                    aria-pressed={activeSeason === sn}
                    onClick={() => {
                      setSelectedSeason(sn);
                    }}
                  >
                    {sn > 0 ? `Season ${String(sn)}` : 'Specials'}
                  </Button>
                ))}
                {managed && activeSeason !== null && (
                  <SeasonQuality tracker={qt} season={activeSeason} checking={checking} svc={svc} />
                )}
                <span className="season-count">{plural(activeEpisodes.length, 'episode', 'episodes')}</span>
              </div>

              {managed ? (
                <div className="batch-bar" role="toolbar" aria-label="Episode selection">
                  <Button
                    variant="secondary"
                    data-batch-missing=""
                    aria-pressed={allSeasonMissingSelected}
                    disabled={seasonMissingIds.length === 0}
                    onClick={() => {
                      toggleGroupSelection(seasonMissingIds);
                    }}
                  >
                    {`Missing (${String(seasonMissingIds.length)})`}
                  </Button>
                  <Button
                    variant="secondary"
                    data-batch-upgrades=""
                    aria-pressed={allSeasonUpgradesSelected}
                    disabled={seasonUpgradeIds.length === 0}
                    onClick={() => {
                      toggleGroupSelection(seasonUpgradeIds);
                    }}
                  >
                    {`Upgrades (${String(seasonUpgradeIds.length)})`}
                  </Button>
                  <Button
                    variant="secondary"
                    data-batch-all-seasons=""
                    onClick={() => {
                      setBatchModal('all-seasons');
                    }}
                  >
                    All seasons
                  </Button>
                  <Button
                    variant="primary"
                    data-batch-review=""
                    disabled={activeSelected.size === 0 || busyAction === 'batch'}
                    aria-busy={busyAction === 'batch' ? 'true' : undefined}
                    onClick={() => {
                      setBatchModal('review');
                    }}
                  >
                    {busyAction === 'batch'
                      ? 'Starting…'
                      : `Review (${String(activeSelected.size)})`}
                  </Button>
                </div>
              ) : null}

              <div className="board-card episode-list" role="list">
                {activeEpisodes.map((ep) => {
                  const episodeCode = code(ep);
                  const st = epStatusMap.get(ep.id);
                  const checked = activeSelected.has(ep.id);
                  const epDisk = formatDiskPills(ep.file);
                  const epRel = release(epAtMs(ep));
                  const canPick = managed && st?.selectable;

                  return (
                    <div
                      key={ep.id}
                      className={`ep-row${checked ? ' checked' : ''}${st?.kind === 'unaired' ? ' unaired' : ''}`}
                      role="listitem"
                      data-episode-row={ep.id}
                    >
                      {managed ? (
                        <span className="ep-mark">
                          {st?.selectable ? (
                            <input
                              type="checkbox"
                              aria-label={`Select ${episodeCode} ${ep.title}`}
                              checked={checked}
                              onChange={() => {
                                toggleEpisodeSelection(ep.id);
                              }}
                            />
                          ) : null}
                        </span>
                      ) : null}

                      <a
                        className="ep-name"
                        href={`#/series/${String(series.tvdbId)}/episodes/${String(ep.id)}`}
                        data-ep-link={ep.id}
                        onClick={(event) => {
                          handleOpenEpisode(event, ep);
                        }}
                      >
                        <span className="ep-num">
                          <span className="sr">{episodeCode}</span>
                          <span aria-hidden>{episodeCode.split('E')[1]}</span>
                        </span>
                        <span className="ep-name-title">{ep.title}</span>
                      </a>

                      <span className="ep-state">
                        {st?.trail ? (
                          st.trail
                        ) : st?.kind === 'up' && st.upgrade ? (
                          <>
                            <span className="good">Upgrade</span>
                            <small>{upgradeChange(st.upgrade)}</small>
                          </>
                        ) : ep.hasFile ? (
                          <>
                            <span>{epDisk.video || 'On disk'}</span>
                            {epDisk.audio ? <small>{epDisk.audio}</small> : null}
                          </>
                        ) : st?.kind === 'miss' ? (
                          <span className="detail-pill warn">Missing</span>
                        ) : (
                          <small>{epRel ? later(epRel) : 'TBA'}</small>
                        )}
                      </span>

                      {canPick ? (
                        <Button
                          className="ep-pick"
                          variant="secondary"
                          data-ep-pick={ep.id}
                          aria-label={`Download options for ${episodeCode} ${ep.title}`}
                          onClick={(event) => {
                            pickerTriggerRef.current = event.currentTarget;
                            setQuickPicker({ episode: ep, preview: null });
                          }}
                        >
                          <RiDownloadLine size={18} aria-hidden />
                        </Button>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </section>
      </div>

      {/* Batch All-Seasons / Review Dialog */}
      <dialog
        ref={batchDialogRef}
        className="detail-dialog"
        aria-labelledby="batch-dialog-title"
        onClick={(event) => {
          if (event.target === batchDialogRef.current) {
            setBatchModal('closed');
          }
        }}
      >
        {batchModal === 'all-seasons' ? (
          <>
            <header>
              <div>
                <h2 id="batch-dialog-title">Select episodes</h2>
                <span className="detail-dialog-sub">
                  {`${String(activeSelected.size)} selected across all seasons`}
                </span>
              </div>
              <button
                className="btn sm"
                type="button"
                onClick={() => {
                  setBatchModal('closed');
                }}
              >
                Close
              </button>
            </header>
            <div className="detail-dialog-scroll">
              {seasonNums.map((sn) => {
                const eligible = (bySeason.get(sn) ?? []).filter(
                  (e) => epStatusMap.get(e.id)?.selectable,
                );
                if (!eligible.length) {
                  return null;
                }
                return (
                  <div key={sn}>
                    <h3>{sn > 0 ? `Season ${String(sn)}` : 'Specials'}</h3>
                    {eligible.map((ep) => {
                      const st = epStatusMap.get(ep.id);
                      const statusText =
                        st?.kind === 'miss'
                          ? 'Missing'
                          : st?.kind === 'up' && st.upgrade
                            ? `Upgrade · ${qualityName(st.upgrade.better)}`
                            : formatDiskPills(ep.file).summary || 'On disk';
                      return (
                        <label className="checkrow" key={ep.id}>
                          <input
                            type="checkbox"
                            checked={activeSelected.has(ep.id)}
                            onChange={() => {
                              toggleEpisodeSelection(ep.id);
                            }}
                          />
                          <span className="checkrow-copy">
                            <strong>{`${code(ep)} · ${ep.title}`}</strong>
                            <small>{statusText}</small>
                          </span>
                        </label>
                      );
                    })}
                  </div>
                );
              })}
            </div>
            <div className="detail-dialog-footer split">
              <button
                className="btn sm"
                type="button"
                onClick={() => {
                  setBatchModal('closed');
                }}
              >
                Done
              </button>
              <button
                className="btn sm primary"
                type="button"
                disabled={activeSelected.size === 0}
                onClick={() => {
                  setBatchModal('review');
                }}
              >
                {`Review (${String(activeSelected.size)})`}
              </button>
            </div>
          </>
        ) : batchModal === 'review' ? (
          <>
            <header>
              <div>
                <h2 id="batch-dialog-title">Review downloads</h2>
                <span className="detail-dialog-sub">
                  {plural(activeSelected.size, 'episode', 'episodes')} selected
                </span>
              </div>
              <button
                className="btn sm"
                type="button"
                onClick={() => {
                  setBatchModal('closed');
                }}
              >
                Close
              </button>
            </header>
            <div className="detail-dialog-scroll">
              {reviewGroups.missing.length > 0 ? (
                <div>
                  <h3>Download missing</h3>
                  {reviewGroups.missing.map((ep) => (
                    <div className="checkrow" key={ep.id}>
                      <span className="checkrow-copy">
                        <strong>{`${code(ep)} · ${ep.title}`}</strong>
                        <small>Automatic selection</small>
                      </span>
                      <button
                        className="checkrow-remove"
                        type="button"
                        onClick={() => {
                          toggleEpisodeSelection(ep.id);
                        }}
                      >
                        Remove
                      </button>
                    </div>
                  ))}
                </div>
              ) : null}

              {reviewGroups.replaceOrUpgrade.length > 0 ? (
                <div>
                  <h3>Replace / Upgrade</h3>
                  {reviewGroups.replaceOrUpgrade.map(({ ep, upgrade }) => {
                    const disk = formatDiskPills(ep.file).summary || 'On disk';
                    const target = upgrade
                      ? qualityName(upgrade.better) || (u ? upgradeLabel(upgrade, u, ep, svc) : '')
                      : 'Automatic selection';
                    return (
                      <div className="checkrow" key={ep.id}>
                        <span className="checkrow-copy">
                          <strong>{`${code(ep)} · ${ep.title}`}</strong>
                          <small>{`${disk} → ${target}`}</small>
                        </span>
                        <button
                          className="checkrow-remove"
                          type="button"
                          onClick={() => {
                            toggleEpisodeSelection(ep.id);
                          }}
                        >
                          Remove
                        </button>
                      </div>
                    );
                  })}
                </div>
              ) : null}

              {activeSelected.size === 0 ? (
                <p className="quiet d24-mt-12">
                  No episodes selected.
                </p>
              ) : null}
            </div>
            <div className="detail-dialog-footer split">
              <button
                className="btn sm"
                type="button"
                onClick={() => {
                  setBatchModal('all-seasons');
                }}
              >
                Edit selection
              </button>
              <button
                className="btn sm primary"
                type="button"
                data-batch-confirm=""
                disabled={activeSelected.size === 0}
                onClick={() => {
                  void handleConfirmBatch();
                }}
              >
                {`Start ${plural(activeSelected.size, 'download', 'downloads')}`}
              </button>
            </div>
          </>
        ) : null}
      </dialog>

      {/* Episode Quick Picker Dialog (reuses ServiceOfferList variant="list") */}
      <dialog
        ref={pickerDialogRef}
        className="detail-dialog"
        aria-labelledby="quick-picker-title"
        onClick={(event) => {
          if (event.target === pickerDialogRef.current) {
            closeQuickPicker();
          }
        }}
      >
        {quickPicker ? (
          quickPicker.preview ? (
            <TrackReview title={code(quickPicker.episode)} titleId="quick-picker-title"
              service={`${quickPicker.preview.serviceName} · ${quickPicker.preview.targetQuality}`}
              choices={quickPicker.preview} action={offerActionLabel(quickPicker.preview.kind)}
              confirmAttr="data-quick-confirm"
              review={<p>{quickPicker.preview.upgrade
                ? (u
                    ? upgradeLabel(quickPicker.preview.upgrade, u, quickPicker.episode, svc)
                    : upgradeDescription(quickPicker.preview.upgrade, svc))
                : quickPicker.episode.hasFile
                  ? `Replace ${quickPickerDisk?.summary || 'file on disk'} with ${quickPicker.preview.targetQuality}`
                  : `Download ${quickPicker.preview.targetQuality}`}</p>}
              onBack={() => { setQuickPicker({ ...quickPicker, preview: null }); }} onClose={closeQuickPicker}
              onQueue={(tracks) => { void handleConfirmQuickPicker(tracks); }} />
          ) : (
            <>
              <header>
                <div>
                  <h2 id="quick-picker-title">{series.title}</h2>
                  <span className="detail-dialog-sub">
                    {`${code(quickPicker.episode)} · ${quickPicker.episode.title}`}
                  </span>
                  <span className="detail-dialog-sub">
                    {quickPicker.episode.hasFile
                      ? `On disk${quickPickerDisk?.summary ? ` · ${quickPickerDisk.summary}` : ''}`
                      : 'Missing'}
                  </span>
                </div>
                <button className="btn sm" type="button" onClick={closeQuickPicker}>
                  Close
                </button>
              </header>
              <EpisodeOffers key={quickPicker.episode.id} tvdb={series.tvdbId}
                episode={quickPicker.episode} variant="list"
                upgrade={epStatusMap.get(quickPicker.episode.id)?.upgrade ?? null}
                onSelect={preview => { setQuickPicker(current => current ? { ...current, preview } : null); }} />
            </>
          )
        ) : null}
      </dialog>

      {u ? (
        <SeriesSettingsSheet
          open={settingsOpen}
          available={qt.availability?.services.map(s => s.service) ?? []}
          series={series}
          config={u}
          onClose={() => {
            setSettingsOpen(false);
          }}
          onSaved={handleConfigUpdated}
        />
      ) : null}
      {reviewSheet}
    </div>
  );
}
