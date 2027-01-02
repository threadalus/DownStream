import { useMutation, useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { isSeriesWithId } from '../../api/index';
import { useAppRuntime, useAppState, useNavigation } from '../../app/index';
import {
  moviesQueryOptions,
  queryKeys,
  unlessAskedAhead,
  type MoviesPayload,
  type StatePayload,
  type UiConfigPayload,
} from '../../query/index';
import {
  EmptyState,
  Icon,
  SafeImage,
  ServiceLogo,
  Sheet,
  Skeleton,
  epLine,
  say,
  type IconName,
} from '../../ui/index';
import { asAppState, displayUses, isManaged as seriesManaged, weekday } from '../series/seriesHelpers';
import type { SeriesItem } from '../series/types';
import { useDownloadAsk } from '../series/useDownloadAsk';
import {
  buildIssueSummary,
  buildWeekBuckets,
  calendarWeekQueryOptions,
  dayHeading,
  epAtMs,
  firstNonEmptyDayIndex,
  formatNextSyncLabel,
  formatReleaseTime,
  formatTimezoneLabel,
  localDayKey,
  movedFromLabel,
  scheduleQueryOptions,
  shiftLocalDayKey,
  spanLabel,
  stripDayNumber,
  stripWeekday,
  type LateEpisode,
  type ReleaseFilter,
  type ScheduleDayBucket,
  type ScheduleMovie,
  type ScheduleViewMode,
} from './scheduleHelpers';

/** Rows that fit the first screen. Their posters are drawn with it, and the rest load as they come near. */
const EAGER_POSTERS = 12;

const FINALE: Record<string, string> = {
  season: 'Season finale',
  series: 'Series finale',
  midseason: 'Mid-Season finale',
};

interface SavedScheduleUiState {
  start: string;
  mode: ScheduleViewMode;
  selectedDayIndex: number;
  releaseFilter: ReleaseFilter;
  issuesExpanded: boolean;
}

let savedUiState: SavedScheduleUiState | null = null;

function readScrollTop(): number {
  if (typeof document === 'undefined') {
    return 0;
  }
  return document.querySelector<HTMLElement>('.scroll')?.scrollTop ?? 0;
}

export function ScheduleScreen() {
  const runtime = useAppRuntime();
  const { state: rawState, hasRadarr } = useAppState();
  const state = asAppState(rawState);
  const {
    goBackTo,
    openBell,
    setNextSyncLabel,
    saveReturnAnchor,
    consumeReturnAnchor,
  } = useNavigation();
  const { ask, reviewSheet } = useDownloadAsk();

  const [today] = useState(() => localDayKey(Date.now()));
  const [start, setStart] = useState(() => savedUiState?.start ?? today);
  const [mode, setMode] = useState<ScheduleViewMode>(() => savedUiState?.mode ?? 'day');
  const [selectedDayIndex, setSelectedDayIndex] = useState(
    () => savedUiState?.selectedDayIndex ?? 0,
  );
  const [releaseFilter, setReleaseFilter] = useState<ReleaseFilter>(
    () => savedUiState?.releaseFilter ?? 'all',
  );
  const [issuesExpanded, setIssuesExpanded] = useState(
    () => savedUiState?.issuesExpanded ?? false,
  );

  const [sentIds, setSentIds] = useState<Set<number>>(() => new Set());
  const [busyId, setBusyId] = useState<number | null>(null);
  const [clockTick, setClockTick] = useState(() => Date.now());

  const [hiddenSheetOpen, setHiddenSheetOpen] = useState(false);
  const [sheetError, setSheetError] = useState('');
  const [pendingSwitchChecked, setPendingSwitchChecked] = useState<Record<number, boolean>>({});

  const mountedRef = useRef(true);
  const savingChainRef = useRef<Promise<void>>(Promise.resolve());
  const lastSeqRef = useRef<Map<number, number>>(new Map());
  const sheetOpenRef = useRef(false);
  const restoredAnchorRef = useRef(false);
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  const hiddenBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    savedUiState = {
      start,
      mode,
      selectedDayIndex,
      releaseFilter,
      issuesExpanded,
    };
  }, [start, mode, selectedDayIndex, releaseFilter, issuesExpanded]);

  useEffect(() => {
    sheetOpenRef.current = hiddenSheetOpen;
  }, [hiddenSheetOpen]);

  useEffect(() => {
    return runtime.registerResetHook(() => {
      savedUiState = null;
    });
  }, [runtime]);

  useEffect(() => {
    mountedRef.current = true;
    const timer = window.setInterval(() => {
      setClockTick(Date.now());
    }, 30_000);
    return () => {
      mountedRef.current = false;
      window.clearInterval(timer);
    };
  }, []);

  const resolveServiceName = useCallback(
    (tag: string) => state?.service_names[tag] ?? tag,
    [state?.service_names],
  );

  const seriesByTvdb = useMemo(
    () => new Map((rawState?.series ?? []).filter(isSeriesWithId).map((s) => [s.tvdbId, s])),
    [rawState?.series],
  );
  const findSeries = useCallback(
    (tvdbId: number, fallbackTitle: string): Partial<SeriesItem> & { title: string } => {
      return seriesByTvdb.get(tvdbId) ?? { title: fallbackTitle };
    },
    [seriesByTvdb],
  );

  const refetchOnMount = unlessAskedAhead(runtime.queryClient);
  const calendarQuery = useQuery({ ...calendarWeekQueryOptions(runtime.http, start), refetchOnMount });
  const scheduleQuery = useQuery({ ...scheduleQueryOptions(runtime.http), refetchOnMount });

  const moviesQuery = useQuery<MoviesPayload>({
    ...moviesQueryOptions(runtime.http),
    queryFn: () => runtime.fetchMovies(),
    // Asked before the settings are in, so that a first visit doesn't wait for them.
    enabled: !rawState || hasRadarr,
    refetchOnMount,
  });

  const weekErrorObj = calendarQuery.error ?? scheduleQuery.error;
  const weekLoading = calendarQuery.isFetching || scheduleQuery.isFetching;
  const error =
    !weekLoading && weekErrorObj
      ? weekErrorObj instanceof Error
        ? weekErrorObj.message
        : String(weekErrorObj)
      : '';

  const announcedErrorRef = useRef('');
  useEffect(() => {
    if (error && error !== announcedErrorRef.current) {
      announcedErrorRef.current = error;
      say(error);
      headingRef.current?.focus({ preventScroll: true });
    } else if (!error) {
      announcedErrorRef.current = '';
    }
  }, [error]);

  const handleRetryWeek = useCallback(() => {
    void calendarQuery.refetch();
    void scheduleQuery.refetch();
  }, [calendarQuery, scheduleQuery]);

  const handleRetryMovies = useCallback(() => {
    void moviesQuery.refetch();
  }, [moviesQuery]);

  const radarrOffline = moviesQuery.isError;
  const moviesRetrying = moviesQuery.isFetching;
  const movies = useMemo<ScheduleMovie[]>(
    () =>
      radarrOffline
        ? []
        : (moviesQuery.data?.movies ?? []).filter((m): m is ScheduleMovie & Record<string, unknown> =>
            typeof m['tmdbId'] === 'number' && typeof m['title'] === 'string' &&
            typeof m['digitalRelease'] === 'string' && m['digitalRelease'].length > 0,
          ),
    [radarrOffline, moviesQuery.data],
  );

  const hiddenSeries = useMemo(
    () => state?.config.hidden_series ?? [],
    [state?.config.hidden_series],
  );

  const hiddenSet = useMemo(() => new Set(hiddenSeries), [hiddenSeries]);

  const activeData = useMemo(
    () =>
      !error && calendarQuery.data && scheduleQuery.data
        ? { start, cal: calendarQuery.data, sch: scheduleQuery.data }
        : null,
    [error, calendarQuery.data, scheduleQuery.data, start],
  );

  const visibleLate = useMemo(
    () => (activeData?.sch.missing ?? []).filter((e) => !hiddenSet.has(e.tvdbId)),
    [activeData?.sch.missing, hiddenSet],
  );

  const effectiveNow = Math.max(clockTick, scheduleQuery.dataUpdatedAt);
  const nextSyncText = useMemo(
    () => formatNextSyncLabel(activeData?.sch.nextSync, effectiveNow),
    [activeData?.sch.nextSync, effectiveNow],
  );

  useEffect(() => {
    if (nextSyncText) {
      setNextSyncLabel(nextSyncText);
    }
  }, [nextSyncText, setNextSyncLabel]);

  const buckets = useMemo(
    () =>
      activeData
        ? buildWeekBuckets({
            start,
            cal: activeData.cal,
            movies: radarrOffline ? [] : movies,
            hiddenSet,
            filter: releaseFilter,
          })
        : [],
    [activeData, start, radarrOffline, movies, hiddenSet, releaseFilter],
  );

  // Restore scroll & focus when returning from a title detail screen.
  useEffect(() => {
    if (!activeData || restoredAnchorRef.current) {
      return;
    }
    restoredAnchorRef.current = true;
    const anchor = consumeReturnAnchor('/schedule');
    if (!anchor) {
      return;
    }
    const scroller = document.querySelector<HTMLElement>('.scroll');
    if (scroller) {
      scroller.scrollTop = anchor.scrollTop;
      requestAnimationFrame(() => {
        if (scroller.isConnected) {
          scroller.scrollTop = anchor.scrollTop;
        }
      });
    }
    if (anchor.focusSelector) {
      const target = document.querySelector<HTMLElement>(anchor.focusSelector);
      target?.focus({ preventScroll: true });
    }
  }, [activeData, consumeReturnAnchor]);

  const handleShiftWeek = (deltaWeeks: number) => {
    setSelectedDayIndex(0);
    setStart((prev) => (deltaWeeks === 0 ? today : shiftLocalDayKey(prev, deltaWeeks * 7)));
  };

  const handleFilterChange = (nextFilter: ReleaseFilter) => {
    setReleaseFilter(nextFilter);
    if (activeData) {
      const nextBuckets = buildWeekBuckets({
        start,
        cal: activeData.cal,
        movies: radarrOffline ? [] : movies,
        hiddenSet,
        filter: nextFilter,
      });
      setSelectedDayIndex(firstNonEmptyDayIndex(nextBuckets));
    } else {
      setSelectedDayIndex(0);
    }
  };

  const toggleHiddenMutation = useMutation<number[], Error, { tvdbId: number; hidden: boolean }>({
    mutationFn: (vars) =>
      runtime.http.request<number[]>('/api/hidden', {
        method: 'POST',
        body: vars,
      }),
    onSuccess: (list) => {
      runtime.queryClient.setQueryData<StatePayload | undefined>(queryKeys.state, (prev) =>
        prev?.config ? { ...prev, config: { ...prev.config, hidden_series: list } } : prev,
      );
      runtime.queryClient.setQueryData<UiConfigPayload | undefined>(queryKeys.config, (prev) =>
        prev?.config ? { ...prev, config: { ...prev.config, hidden_series: list } } : prev,
      );
      void runtime.invalidateQueries({ queryKey: queryKeys.config, exact: true });
    },
  });

  const handleToggleHidden = (tvdbId: number, checked: boolean) => {
    const hidden = !checked;
    const mine = (lastSeqRef.current.get(tvdbId) ?? 0) + 1;
    lastSeqRef.current.set(tvdbId, mine);
    setSheetError('');
    setPendingSwitchChecked((prev) => ({ ...prev, [tvdbId]: checked }));

    savingChainRef.current = savingChainRef.current.then(async () => {
      let saveErr: Error | null = null;
      try {
        await toggleHiddenMutation.mutateAsync({ tvdbId, hidden });
      } catch (caught: unknown) {
        saveErr = caught instanceof Error ? caught : new Error(String(caught));
      }

      if (!mountedRef.current) {
        return;
      }
      if (mine !== lastSeqRef.current.get(tvdbId)) {
        return;
      }

      setPendingSwitchChecked((prev) => {
        const next: Record<number, boolean> = {};
        for (const [k, v] of Object.entries(prev)) {
          if (Number(k) !== tvdbId) {
            next[Number(k)] = v;
          }
        }
        return next;
      });

      if (saveErr) {
        if (sheetOpenRef.current) {
          setSheetError(saveErr.message);
        } else {
          say(saveErr.message);
        }
      } else {
        setSheetError('');
      }
    });
  };

  const handleDownloadLate = (e: LateEpisode) => {
    const id = e.episodeId;
    if (!id || busyId !== null) {
      return;
    }
    setBusyId(id);
    void ask([id])
      .then((res) => {
        if (!mountedRef.current) {
          return;
        }
        if (res.queued.length) {
          setSentIds((prev) => {
            const next = new Set(prev);
            next.add(id);
            return next;
          });
        }
        if (res.words) {
          say(res.words);
        }
      })
      .finally(() => {
        if (mountedRef.current) {
          setBusyId(null);
        }
      });
  };

  const sortedSeriesForSheet = useMemo(
    () => (hiddenSheetOpen ? [...seriesByTvdb.values()].sort((a, b) => a.title.localeCompare(b.title)) : []),
    [hiddenSheetOpen, seriesByTvdb],
  );

  const issueSummary = buildIssueSummary(radarrOffline, visibleLate.length);
  const hasIssues = radarrOffline || visibleLate.length > 0;
  const timezoneLabel = formatTimezoneLabel(state?.config.settings?.timezone);

  const renderPoster = (src: string | null | undefined, icon: IconName, row: number) =>
    src ? (
      <span className="sched-poster">
        <SafeImage src={src} alt="" decoding="async" loading={row < EAGER_POSTERS ? 'eager' : 'lazy'} />
      </span>
    ) : (
      <span className="sched-poster none" aria-hidden="true">
        <Icon name={icon} />
      </span>
    );

  const renderEmptyRow = () => {
    if (radarrOffline && releaseFilter === 'movies') {
      return (
        <div className="sched-empty-row">
          <span>Movie dates unavailable</span>
          <button
            className="btn sm"
            type="button"
            disabled={moviesRetrying}
            onClick={handleRetryMovies}
          >
            {moviesRetrying ? 'Retrying…' : 'Retry'}
          </button>
        </div>
      );
    }
    return <div className="sched-empty-row">No releases scheduled</div>;
  };

  const renderDayBlock = (bucket: ScheduleDayBucket, rowsAbove = 0) => {
    const heading = dayHeading(bucket.key, today);
    const hasRows = bucket.films.length > 0 || bucket.eps.length > 0;

    return (
      <section className="sched-block" aria-labelledby={`d-${bucket.key}`} key={bucket.key}>
        <h2 id={`d-${bucket.key}`}>{heading}</h2>
        <div className="sched-rows">
          {hasRows ? (
            <>
              {bucket.films.map((movie, idx) => {
                const rowKey = `film-${String(movie.tmdbId)}`;
                return (
                  <a
                    className="sched-item"
                    href={`#/movies/${String(movie.tmdbId)}`}
                    data-schedule-key={rowKey}
                    key={rowKey}
                    onClick={() => {
                      saveReturnAnchor('/schedule', {
                        scrollTop: readScrollTop(),
                        focusSelector: `[data-schedule-key="${rowKey}"]`,
                      });
                    }}
                  >
                    <time className="num">All day</time>
                    {renderPoster(movie.poster || movie.fanart, 'play', rowsAbove + idx)}
                    <span className="sched-copy">
                      <b>{movie.title}</b>
                      <small>Digital release</small>
                    </span>
                    <Icon name="chev" className="chev" />
                  </a>
                );
              })}

              {bucket.eps.map((ep, idx) => {
                const series = findSeries(ep.tvdbId, ep.series);
                const seriesConfig = state?.config.series?.[String(ep.tvdbId)];
                const isManaged = state?.config.series
                  ? seriesManaged(seriesConfig)
                  : Boolean(ep.managed);
                const primaryService = displayUses(seriesConfig)[0];
                const movedFrom = movedFromLabel(ep);
                const finaleLabel = ep.finale ? FINALE[ep.finale] : undefined;
                const rowKey = `ep-${String(ep.tvdbId)}-${ep.sxxeyy}-${String(idx)}`;

                const primaryTag: { label: string; tone: 'ok' | 'warn' | 'neutral' } = ep.hasFile
                  ? { label: 'Downloaded', tone: 'ok' }
                  : ep.waitingImport
                    ? { label: 'Ready to Import', tone: 'warn' }
                    : isManaged
                      ? { label: 'Managed', tone: 'ok' }
                      : { label: 'Available to manage', tone: 'neutral' };

                return (
                  <a
                    className="sched-item"
                    href={`#/series/${String(ep.tvdbId)}`}
                    data-schedule-key={rowKey}
                    key={rowKey}
                    onClick={() => {
                      saveReturnAnchor('/schedule', {
                        scrollTop: readScrollTop(),
                        focusSelector: `[data-schedule-key="${rowKey}"]`,
                      });
                    }}
                  >
                    <time className="num">{formatReleaseTime(epAtMs(ep))}</time>
                    {renderPoster(series.poster || series.fanart, 'series', rowsAbove + bucket.films.length + idx)}
                    <span className="sched-copy">
                      <b>{series.title}</b>
                      <small>{epLine(ep.sxxeyy, ep.title)}</small>
                      <span className="sched-tags">
                        <small className={`sched-tag ${primaryTag.tone}`}>
                          {primaryTag.label}
                        </small>
                        {finaleLabel ? (
                          <small className="sched-tag neutral">{finaleLabel}</small>
                        ) : null}
                      </span>
                      {movedFrom ? <small className="change-tag">{movedFrom}</small> : null}
                    </span>
                    {primaryService ? (
                      <ServiceLogo
                        tag={primaryService}
                        resolveServiceName={resolveServiceName}
                        decorative
                      />
                    ) : null}
                    <Icon name="chev" className="chev" />
                  </a>
                );
              })}
            </>
          ) : (
            renderEmptyRow()
          )}
        </div>
      </section>
    );
  };

  const selectedBucket = buckets[selectedDayIndex] ?? buckets[0];
  const nonEmptyBuckets = buckets.filter((b) => b.films.length + b.eps.length > 0);

  return (
    <div className="sched-page">
      <div className="sched-top">
        <button
          className="back"
          type="button"
          onClick={() => {
            goBackTo('/');
          }}
        >
          <Icon name="back" />
          Home
        </button>
        <h1 ref={headingRef} className="large" id="view-h" tabIndex={-1}>
          Schedule
        </h1>
      </div>

      <div className="sched-bar">
        <div className="sched-range" role="group" aria-label="Week">
          <button
            className="sched-range-btn"
            type="button"
            data-week="-1"
            aria-label="Previous week"
            disabled={Boolean(error)}
            onClick={() => {
              handleShiftWeek(-1);
            }}
          >
            <Icon name="back" />
          </button>
          <b className="num" aria-live="polite" data-span="">
            {spanLabel(start)}
          </b>
          <button
            className="sched-range-btn"
            type="button"
            data-week="1"
            aria-label="Next week"
            disabled={Boolean(error)}
            onClick={() => {
              handleShiftWeek(1);
            }}
          >
            <Icon name="back" className="fwd" />
          </button>
          <button
            className="sched-range-today"
            type="button"
            data-week="0"
            disabled={Boolean(error)}
            onClick={() => {
              handleShiftWeek(0);
            }}
          >
            Today
          </button>
        </div>

        <div className="sched-controls">
          <div className="sched-switch" role="group" aria-label="Schedule view">
            <button
              type="button"
              aria-pressed={mode === 'day'}
              onClick={() => {
                setMode('day');
              }}
            >
              Day
            </button>
            <button
              type="button"
              aria-pressed={mode === 'week'}
              onClick={() => {
                setMode('week');
              }}
            >
              Week
            </button>
          </div>

          <select
            className="sched-select"
            aria-label="Filter releases"
            value={releaseFilter}
            onChange={(event) => {
              handleFilterChange(event.target.value as ReleaseFilter);
            }}
          >
            <option value="all">All releases</option>
            <option value="tv">TV Shows</option>
            <option value="movies">Movies</option>
            <option value="changes">Date changes</option>
          </select>

          <button
            ref={hiddenBtnRef}
            className="sched-pill-btn"
            type="button"
            data-sheet=""
            disabled={!state}
            onClick={() => {
              setSheetError('');
              setHiddenSheetOpen(true);
            }}
          >
            {`Hidden series · ${state ? String(hiddenSeries.length) : '0'}`}
          </button>
        </div>
      </div>

      {!error ? (
        <section className="sched-status-wrap" aria-label="Schedule status">
          <div className="sched-summary">
            <button
              type="button"
              className={hasIssues ? 'sched-issues-toggle has-issues' : 'sched-issues-toggle'}
              aria-expanded={issuesExpanded}
              onClick={() => {
                setIssuesExpanded((prev) => !prev);
              }}
            >
              <span>{issueSummary}</span>
              <span aria-hidden="true">{issuesExpanded ? '−' : '+'}</span>
            </button>

            <button
              type="button"
              className="sched-next-btn"
              onClick={() => {
                openBell({ tab: 'activity' });
              }}
            >
              <span className="num">{nextSyncText ?? 'Next sync'}</span>
              <Icon name="chev" />
            </button>
          </div>

          {issuesExpanded ? (
            <div className="sched-issues">
              {radarrOffline ? (
                <div className="sched-issue-row" role="alert">
                  <div className="sched-issue-copy">
                    <b>Movie releases unavailable</b>
                    <small>Can’t reach Radarr. TV is up to date.</small>
                  </div>
                  <div className="sched-issue-acts">
                    <button
                      className="btn sm"
                      type="button"
                      disabled={moviesRetrying}
                      onClick={handleRetryMovies}
                    >
                      {moviesRetrying ? 'Retrying…' : 'Retry'}
                    </button>
                  </div>
                </div>
              ) : null}

              {visibleLate.map((ep, idx) => {
                const series = findSeries(ep.tvdbId, ep.series);
                const isSent = ep.episodeId != null && sentIds.has(ep.episodeId);
                const isBusy = busyId === ep.episodeId;
                const runHref = ep.run
                  ? `#/downloads/log/${encodeURIComponent(ep.run)}`
                  : `#/series/${String(ep.tvdbId)}`;

                return (
                  <div className="sched-issue-row" key={`${String(ep.episodeId ?? '')}-${String(idx)}`}>
                    <div className="sched-issue-copy">
                      <b>{`${series.title} · ${ep.sxxeyy}`}</b>
                      <small>{`Late since ${weekday(epAtMs(ep))}`}</small>
                    </div>
                    <div className="sched-issue-acts">
                      <a
                        className="btn sm"
                        href={runHref}
                        onClick={() => {
                          saveReturnAnchor('/schedule', { scrollTop: readScrollTop() });
                        }}
                      >
                        Run log
                      </a>
                      {ep.episodeId ? (
                        isSent ? (
                          <span className="status">Queued</span>
                        ) : (
                          <button
                            className="btn sm primary"
                            type="button"
                            data-dl={ep.episodeId}
                            aria-busy={isBusy ? 'true' : undefined}
                            aria-label={
                              isBusy ? 'Downloading' : `Download ${series.title} ${ep.sxxeyy}`
                            }
                            onClick={() => {
                              handleDownloadLate(ep);
                            }}
                          >
                            {isBusy ? <span className="spin" /> : 'Download'}
                          </button>
                        )
                      ) : null}
                    </div>
                  </div>
                );
              })}

              {!radarrOffline && visibleLate.length === 0 ? (
                <div className="sched-issue-row clear">
                  <div className="sched-issue-copy">
                    <span className="sched-issue-clear">All clear</span>
                    <small>No outages or late episodes.</small>
                  </div>
                </div>
              ) : null}
            </div>
          ) : null}
        </section>
      ) : null}

      <div data-body="">
        {error ? (
          <EmptyState
            icon="alert"
            title="Can’t Load the Schedule"
            text={error}
            bad
            action={
              <button
                className="btn primary"
                type="button"
                data-again=""
                onClick={handleRetryWeek}
              >
                Try Again
              </button>
            }
          />
        ) : !activeData ? (
          <>
            <div className="sched-strip" aria-hidden="true">
              {Array.from({ length: 7 }, (_, i) => (
                <div className="sched-strip-sk" key={i}>
                  <i className="sk" />
                </div>
              ))}
            </div>
            <Skeleton rows={4} />
            <span className="sr" role="status">
              Loading the schedule
            </span>
          </>
        ) : mode === 'day' ? (
          <>
            <div className="sched-strip" role="group" aria-label="Days of the week">
              {buckets.map((bucket, idx) => {
                const count = bucket.films.length + bucket.eps.length;
                return (
                  <button
                    key={bucket.key}
                    type="button"
                    data-day={idx}
                    aria-pressed={idx === selectedDayIndex}
                    onClick={() => {
                      setSelectedDayIndex(idx);
                    }}
                  >
                    <span>{stripWeekday(bucket.key)}</span>
                    <strong className="num">{stripDayNumber(bucket.key)}</strong>
                    <small className="num">{count}</small>
                  </button>
                );
              })}
            </div>
            {selectedBucket ? renderDayBlock(selectedBucket) : null}
          </>
        ) : nonEmptyBuckets.length > 0 ? (
          nonEmptyBuckets.map((bucket, idx) => renderDayBlock(bucket, idx === 0 ? 0 : EAGER_POSTERS))
        ) : (
          <div className="sched-rows">{renderEmptyRow()}</div>
        )}
      </div>

      <footer className="sched-meta">{timezoneLabel}</footer>

      <Sheet
        open={hiddenSheetOpen}
        title="Shown in Schedule"
        action="Done"
        cancel=""
        error={sheetError || null}
        onSubmit={() => {
          setHiddenSheetOpen(false);
          window.setTimeout(() => {
            hiddenBtnRef.current?.focus({ preventScroll: true });
          }, 0);
        }}
        onClose={() => {
          setHiddenSheetOpen(false);
          window.setTimeout(() => {
            hiddenBtnRef.current?.focus({ preventScroll: true });
          }, 0);
        }}
      >
        <div className="group">
          {sortedSeriesForSheet.map((s) => {
            const isChecked =
              s.tvdbId in pendingSwitchChecked
                ? Boolean(pendingSwitchChecked[s.tvdbId])
                : !hiddenSeries.includes(s.tvdbId);
            return (
              <label className="cell lead" key={s.tvdbId}>
                <span
                  className={s.poster ? 'thumb mini' : 'thumb mini none'}
                  aria-hidden="true"
                >
                  {s.poster ? (
                    <SafeImage src={s.poster} alt="" decoding="async" loading="lazy" />
                  ) : (
                    <Icon name="series" />
                  )}
                </span>
                <span className="ell">{s.title}</span>
                <input
                  className="switch"
                  type="checkbox"
                  role="switch"
                  data-tvdb={s.tvdbId}
                  checked={isChecked}
                  onChange={(event) => {
                    handleToggleHidden(s.tvdbId, event.target.checked);
                  }}
                />
              </label>
            );
          })}
        </div>
      </Sheet>
      {reviewSheet}
    </div>
  );
}
