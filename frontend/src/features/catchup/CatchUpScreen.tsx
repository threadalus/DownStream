import { useMutation, useQuery } from '@tanstack/react-query';
import { parseRunsListPayload } from '../../api/index';
import { queryKeys } from '../../query/index';
import { invalidateMissing, useDownloadMutation, useProfilePreviewMutation } from '../downloads/downloadMutations';
import { BulkReview, BulkTabs } from '../../ui/journeys/BulkReview';
import { Button } from '../../ui/journeys/Board';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useAppRuntime, useAppState } from '../../app/index';
import {
  EmptyState,
  FailedScreen,
  Glyph,
  Icon,
  ProfileReviewSheet,
  SafeImage,
  Skeleton,
  day,
  plural,
  say,
  type DownloadPreviewBody,
  type ProfileReport,
} from '../../ui/index';
import type { MergedRunCard } from '../series/types';
import { useLiveRunCards } from '../series/useLiveMergedRuns';

const CHECKING = 'DownStream is still checking episodes from Sonarr. This list will update automatically.';

interface MissingEpisode {
  tvdbId: number;
  series: string;
  episodeId: number;
  sxxeyy: string;
  title?: string | null;
  aired: string;
}

interface MissingResponse {
  items: MissingEpisode[];
  incomplete?: boolean;
}

interface RunCardLike {
  id: string;
  episodeId?: number | null;
  waiting?: boolean;
  batch?: string | null;
  outcome?: string | null;
}

interface SeriesArtItem {
  tvdbId: number;
  title?: string;
  fanart?: string | null;
  poster?: string | null;
  clearlogo?: string | null;
}

interface ProfileReviewPending {
  body: DownloadPreviewBody;
  reports: ProfileReport[];
  resolve: (groups: DownloadPreviewBody[]) => void;
}

const DAYS: readonly (readonly [string, string])[] = [
  ['', 'All Time'],
  ['7', 'Last 7 Days'],
  ['30', 'Last 30 Days'],
  ['90', 'Last 90 Days'],
];

function asSeriesList(raw: unknown): SeriesArtItem[] {
  return Array.isArray(raw) ? (raw as SeriesArtItem[]) : [];
}

export function CatchUpScreen() {
  const runtime = useAppRuntime();
  const { state: appState, svc } = useAppState();

  const [days, setDays] = useState('');
  const [refusal, setRefusal] = useState('');
  const [selected, setSelected] = useState<Set<number>>(() => new Set());
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set());
  const [going, setGoing] = useState<Set<number>>(() => new Set());
  const [sent, setSent] = useState<Map<number, string | undefined>>(() => new Map());
  const [downloading, setDownloading] = useState(false);
  const [review, setReview] = useState<MissingEpisode[] | null>(null);
  const [result, setResult] = useState('');
  const [reviewPending, setReviewPending] = useState<ProfileReviewPending | null>(null);

  const mountedRef = useRef(true);
  const isMounted = () => mountedRef.current;
  const askedRef = useRef(0);
  const endedRef = useRef(0);
  const goingRef = useRef<Set<number>>(new Set());
  const sentRef = useRef<Map<number, string | undefined>>(new Map());
  const seenDuringDownloadRef = useRef<Set<number> | null>(null);
  const filterRef = useRef<HTMLSelectElement | null>(null);
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  const pendingFilter = useRef<{ focus: boolean } | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const path = `/api/missing${days ? `?days=${encodeURIComponent(days)}` : ''}`;
  const queryKey = [...queryKeys.missing, days] as const;
  const { data, error, isFetching, refetch } = useQuery<MissingResponse>({
    queryKey,
    queryFn: async ({ signal }) => {
      // A run ending during the first read can make that entire snapshot obsolete.
      let answer: MissingResponse;
      let ended: number;
      do {
        ended = endedRef.current;
        askedRef.current += 1;
        answer = await runtime.http.request<MissingResponse>(path, { signal });
        signal.throwIfAborted();
      } while (ended !== endedRef.current);
      return answer;
    },
    refetchInterval: ({ state }) => {
      if (downloading || state.fetchStatus !== 'idle' || state.error || !state.data?.incomplete) return false;
      return askedRef.current === 1 ? 1000 : 30_000;
    },
    refetchIntervalInBackground: true,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const verify = useMutation({
    mutationFn: () => runtime.http.request<MissingResponse>(path),
  });
  const check = useMutation({
    mutationFn: (episodeIds: number[]) => runtime.http.request<{ episodeIds: number[] }>('/api/missing/check', {
      method: 'POST', body: { episodeIds },
    }),
    onSuccess: () => { invalidateMissing(runtime); },
  });
  const { mutateAsync: preview } = useProfilePreviewMutation(runtime);
  const { mutateAsync: download } = useDownloadMutation(runtime);
  const loadError = !isFetching && error?.message;
  const incomplete = data?.incomplete === true;
  const offered = useMemo(() => {
    if (!data) return null;
    return (Array.isArray(data.items) ? data.items : []).filter((e) => !sent.has(e.episodeId) && !going.has(e.episodeId));
  }, [data, going, sent]);

  function changeDays(next: string, focus: boolean) {
    pendingFilter.current = { focus };
    setSelected(new Set());
    setRefusal('');
    setDays(next);
  }

  useEffect(() => {
    if (!pendingFilter.current || isFetching || !offered || error) return;
    if (pendingFilter.current.focus) filterRef.current?.focus();
    pendingFilter.current = null;
    say(incomplete ? CHECKING : plural(offered.length, 'missing episode'));
  }, [error, incomplete, isFetching, offered]);

  const reloadAfterRun = useCallback(() => {
    endedRef.current += 1;
    void refetch({ cancelRefetch: false });
  }, [refetch]);

  const batches = [...new Set(sent.values())].filter((b): b is string => Boolean(b));
  // Give the live stream two seconds to report a job before consulting history.
  useQuery<RunCardLike[]>({
    queryKey: queryKeys.runs.batch(batches),
    enabled: sent.size > 0,
    initialData: [],
    staleTime: 'static',
    gcTime: 0,
    refetchOnMount: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchInterval: ({ state }) => state.fetchStatus === 'idle' ? 2000 : false,
    refetchIntervalInBackground: true,
    queryFn: async ({ signal }) => {
      const url = batches.length ? `/api/runs?batch=${batches.map(encodeURIComponent).join(',')}` : '/api/runs';
      const cards = await runtime.http.request<RunCardLike[]>(url, { signal, validate: parseRunsListPayload });
      signal.throwIfAborted();
      let ended = false;
      for (const [id, job] of sentRef.current) {
        const matching = cards.filter((c) => c.batch === job && c.episodeId === id);
        if (matching.length && !matching.some((c) => c.outcome === 'running')) {
          sentRef.current.delete(id);
          ended = true;
        }
      }
      if (ended) {
        setSent(new Map(sentRef.current));
        reloadAfterRun();
      }
      return cards;
    },
  });

  // What is going on or waiting is not offered, and the list is read again when a download ends.
  const takeLiveRuns = useCallback((combined: readonly MergedRunCard[]) => {
    const now = new Set<number>();
    for (const c of combined) {
      if (typeof c.episodeId === 'number') {
        now.add(c.episodeId);
      }
    }
    const prevGoing = goingRef.current;
    const ended = [...prevGoing].some((id) => !now.has(id));
    let sentChanged = false;
    for (const id of now) {
      if (sentRef.current.delete(id)) {
        sentChanged = true;
      }
      seenDuringDownloadRef.current?.add(id);
    }
    if (sentChanged) {
      setSent(new Map(sentRef.current));
    }

    const prevSig = [...prevGoing].join(',');
    const nextSig = [...now].join(',');
    if (prevSig === nextSig) {
      return;
    }
    goingRef.current = now;
    setGoing(now);
    setSelected((prev) => {
      let changed = false;
      const next = new Set<number>();
      for (const id of prev) {
        if (!now.has(id)) {
          next.add(id);
        } else {
          changed = true;
        }
      }
      return changed ? next : prev;
    });
    if (ended) reloadAfterRun();
  }, [reloadAfterRun]);
  useLiveRunCards(takeLiveRuns);

  const seriesByTvdb = useMemo(() => {
    const map = new Map<number, SeriesArtItem>();
    for (const s of asSeriesList(appState?.series)) {
      map.set(s.tvdbId, s);
    }
    return map;
  }, [appState?.series]);

  const effectiveSelected = useMemo(() => {
    if (!offered) {
      return selected;
    }
    const offeredIds = new Set(offered.map((e) => e.episodeId));
    let changed = false;
    const pruned = new Set<number>();
    for (const id of selected) {
      if (offeredIds.has(id)) {
        pruned.add(id);
      } else {
        changed = true;
      }
    }
    return changed ? pruned : selected;
  }, [offered, selected]);

  const groupedSeries = useMemo(() => {
    const map = new Map<number, MissingEpisode[]>();
    for (const ep of offered ?? []) {
      const list = map.get(ep.tvdbId) ?? [];
      list.push(ep);
      map.set(ep.tvdbId, list);
    }
    return [...map.values()];
  }, [offered]);

  const hasProfileLadder = useMemo(() => {
    const ladders = appState?.config?.quality_ladders;
    return (
      Array.isArray(ladders) &&
      ladders.some((l) => Boolean(l && typeof l === 'object' && (l as Record<string, unknown>)['profile']))
    );
  }, [appState?.config?.quality_ladders]);

  const reviewDownload = useCallback(
    async (body: DownloadPreviewBody): Promise<DownloadPreviewBody[]> => {
      const reports = await preview(body);
      if (!Array.isArray(reports) || reports.length === 0) {
        return [body];
      }
      return new Promise<DownloadPreviewBody[]>((resolve) => {
        setReviewPending({ body, reports, resolve });
      });
    },
    [preview],
  );

  const handleDownload = async (approved: MissingEpisode[]) => {
    if (downloading || !approved.length) {
      return;
    }
    setReview(null);
    setResult('');
    setDownloading(true);
    const ran = new Set(goingRef.current);
    seenDuringDownloadRef.current = ran;
    const episodeIds = approved.map((item) => item.episodeId);
    const queued: number[] = [];
    const jobById = new Map<number, string | undefined>();
    let no = '';
    let invalidCount = 0;

    try {
      const mine = ++askedRef.current;
      await runtime.queryClient.cancelQueries({ queryKey, exact: true });
      if (!isMounted()) return;
      const current = await verify.mutateAsync();
      if (!isMounted()) return;
      const missing = new Set(current.items.map((item) => item.episodeId));
      const selectedIds = episodeIds.filter((id) => missing.has(id) && !ran.has(id) && !sentRef.current.has(id));
      const checked = selectedIds.length
        ? await check.mutateAsync(selectedIds)
        : { episodeIds: [] };
      if (!isMounted()) return;
      const valid = checked.episodeIds;
      invalidCount = episodeIds.length - valid.length;
      if (mine === askedRef.current) {
        const skippedIds = new Set(selectedIds);
        for (const id of valid) skippedIds.delete(id);
        const remaining = current.items.filter((item) => !skippedIds.has(item.episodeId));
        runtime.queryClient.setQueryData(queryKey, { ...current, items: remaining });
      }
      const body: DownloadPreviewBody = { episodeIds: valid };
      const groups = !valid.length ? [] : hasProfileLadder ? await reviewDownload(body) : [body];
      for (const group of groups) {
        if (!mountedRef.current) return;
        if (group.episodeIds.some((id) => ran.has(Number(id)) || sentRef.current.has(Number(id)))) {
          throw new Error('The selection changed. Review the missing episodes again.');
        }
        const res = await download({ body: { ...group, catchup: true } });
        for (const id of group.episodeIds) {
          jobById.set(Number(id), res?.job_id);
          queued.push(Number(id));
        }
      }
    } catch (caught: unknown) {
      no = caught instanceof Error ? caught.message : String(caught);
    }

    seenDuringDownloadRef.current = null;
    if (!mountedRef.current) {
      return;
    }

    let sentMutated = false;
    for (const id of queued) {
      if (!ran.has(id)) {
        sentRef.current.set(id, jobById.get(id));
        sentMutated = true;
      }
    }
    if (sentMutated) {
      setSent(new Map(sentRef.current));
    }
    setSelected((prev) => {
      const next = new Set<number>();
      for (const id of prev) {
        if (!sentRef.current.has(id) && !goingRef.current.has(id)) {
          next.add(id);
        }
      }
      return next;
    });
    const skipped = (review?.length ?? approved.length) - approved.length + invalidCount;
    if (queued.length || skipped) setResult(`${String(queued.length)} queued · ${String(skipped)} skipped`);
    setRefusal(no);
    setDownloading(false);

    // Compute remaining selection after hiding queued items.
    const nextSent = sentRef.current;
    const nextGoing = goingRef.current;
    const remaining = new Set<number>();
    for (const id of selected) {
      if (!nextSent.has(id) && !nextGoing.has(id)) {
        remaining.add(id);
      }
    }
    if (remaining.size === 0) {
      queueMicrotask(() => {
        headingRef.current?.focus();
      });
    }
    const words = [queued.length ? `${plural(queued.length, 'episode')} queued` : '', no]
      .filter(Boolean)
      .join('. ');
    if (words) {
      say(words);
    }
  };

  const backNav = (
    <div className="navrow narrow-only">
      <a className="back" href="#/downloads">
        <Icon name="back" />
        Downloads
      </a>
    </div>
  );

  if (loadError) {
    return (
      <>
        {backNav}
        <FailedScreen
          label="Catch-Up"
          title="Can’t Load Missing Episodes"
          message={loadError}
          onRetry={() => {
            void refetch();
          }}
        />
      </>
    );
  }

  const eligible = offered ?? [];
  const showToolbar = eligible.length > 0 || downloading;
  const chosen = eligible.filter((item) => effectiveSelected.has(item.episodeId));
  const selCount = chosen.length;
  const daysLabel = DAYS.find(([v]) => v === days)?.[1] ?? 'All Time';

  return (
    <div className="board-screen">
      {backNav}
      <BulkTabs tab="Catch-up" />
      {result && <div role="status" className="board-note">{result}</div>}
      <div className="titlebar">
        <h1 ref={headingRef} className="large" id="view-h" tabIndex={-1}>
          Catch-Up
        </h1>
        <div data-k="bar">
          {showToolbar ? (
            <div className="selbar material" role="toolbar" aria-label="Selection">
              <span data-count="" role="status">
                {selCount > 0 ? `${String(selCount)} Selected` : 'Select Episodes'}
              </span>
              <Button variant="secondary" disabled={!eligible.length || downloading}
                onClick={() => { setSelected(new Set(selCount === eligible.length ? [] : eligible.map((row) => row.episodeId))); }}>
                {selCount === eligible.length && selCount > 0 ? 'Clear selection' : 'Select eligible'}
              </Button>
              <Button data-get="" disabled={selCount === 0 || downloading}
                aria-busy={downloading} onClick={() => { setReview(chosen); }}>
                {downloading ? 'Queueing…' : `Review ${String(selCount)}`}
              </Button>
            </div>
          ) : null}
        </div>
      </div>

      <div className="filter fcell">
        <label htmlFor="cu-days">Aired</label>
        <select
          ref={filterRef}
          className="field"
          id="cu-days"
          disabled={!data}
          value={days}
          onChange={(e) => {
            changeDays(e.target.value, document.activeElement === e.currentTarget);
          }}
        >
          {DAYS.map(([v, lbl]) => (
            <option value={v} key={v}>
              {lbl}
            </option>
          ))}
        </select>
      </div>

      <div data-k="note">
        {refusal ? (
          <div className="group callout">
            <div className="banner">
              <Glyph tone="bad" large icon="x" />
              <div>
                <div className="t">Not Queued</div>
                <div className="s">{refusal}</div>
              </div>
              <span />
            </div>
          </div>
        ) : null}
        {incomplete && offered && offered.length > 0 ? (
          <div className="board-note" role="status">
            {CHECKING}
          </div>
        ) : null}
      </div>

      <div data-k="list">
        {offered === null ? (
          <>
            <div className="scards" aria-hidden="true">
              {[3, 2].map((n, idx) => (
                <div className="scard" key={idx}>
                  <div className="sc-h sk" />
                  <div className="sc-rows">
                    <Skeleton rows={n} />
                  </div>
                </div>
              ))}
            </div>
            <span className="sr" role="status">
              Loading missing episodes
            </span>
          </>
        ) : offered.length > 0 ? (
          <div className="scards">
            {groupedSeries.map((eps) => {
              const first = eps[0];
              if (!first) {
                return null;
              }
              const { tvdbId, series: title } = first;
              const s = seriesByTvdb.get(tvdbId);
              const art = Boolean(s?.fanart);
              const allChecked = eps.every((e) => effectiveSelected.has(e.episodeId));
              const isOpen = expanded.has(tvdbId);
              const backdrop = s?.fanart || s?.poster || null;
              return (
                <section
                  className="scard"
                  aria-labelledby={`sc-${String(tvdbId)}`}
                  data-tvdb={String(tvdbId)}
                  key={tvdbId}
                >
                  <div className={`${art ? 'stage' : 'noart'} sc-h`}>
                    {art ? (
                      <>
                        {backdrop ? (
                          <div className="amb" aria-hidden="true">
                            <SafeImage src={backdrop} alt="" />
                          </div>
                        ) : null}
                        <div className="sc-art">
                          <SafeImage src={s?.fanart} alt="" />
                        </div>
                      </>
                    ) : null}
                    <div className="sc-in">
                      {!art ? (
                        <span className="sc-ph" aria-hidden="true">
                          <Icon name="series" />
                        </span>
                      ) : null}
                      <div className="sc-name">
                        <h2 className="sc-t" id={`sc-${String(tvdbId)}`}>
                          {art && s?.clearlogo ? (
                            <SafeImage src={s.clearlogo} alt={title} />
                          ) : (
                            <span className="tt">{title}</span>
                          )}
                        </h2>
                        <div className="sc-n">{plural(eps.length, 'Episode')}</div>
                      </div>
                      <div className="sc-acts">
                        <button
                          className="btn sm"
                          type="button"
                          data-expand={String(tvdbId)}
                          aria-expanded={isOpen}
                          aria-controls={`cu-${String(tvdbId)}`}
                          onClick={() => {
                            setExpanded((prev) => {
                              const next = new Set(prev);
                              if (next.has(tvdbId)) {
                                next.delete(tvdbId);
                              } else {
                                next.add(tvdbId);
                              }
                              return next;
                            });
                          }}
                        >
                          <span className="swap lbl">
                            <span className={isOpen ? '' : 'on'}>Episodes</span>
                            <span className={isOpen ? 'on' : ''}>Hide</span>
                          </span>
                          <Icon name="chev" className="chev" />
                        </button>
                        {eps.length > 1 ? (
                          <button
                            className="btn sm"
                            type="button"
                            data-all={title}
                            aria-label={`${allChecked ? 'Deselect' : 'Select'} All of ${title}`}
                            onClick={() => {
                              const next = new Set(effectiveSelected);
                              const turnOn = !allChecked;
                              for (const ep of eps) {
                                if (turnOn) {
                                  next.add(ep.episodeId);
                                } else {
                                  next.delete(ep.episodeId);
                                }
                              }
                              setSelected(next);
                              say(`${String(next.size)} selected`);
                            }}
                          >
                            {allChecked ? 'Deselect All' : 'Select All'}
                          </button>
                        ) : null}
                      </div>
                    </div>
                  </div>
                  <div className="sc-rows" id={`cu-${String(tvdbId)}`} hidden={!isOpen}>
                    {eps.map((ep) => (
                      <label className="cell lead pickrow" key={ep.episodeId}>
                        <input
                          className="tick"
                          type="checkbox"
                          value={String(ep.episodeId)}
                          checked={effectiveSelected.has(ep.episodeId)}
                          onChange={(e) => {
                            const on = e.target.checked;
                            setSelected((prev) => {
                              const next = new Set(prev);
                              if (on) {
                                next.add(ep.episodeId);
                              } else {
                                next.delete(ep.episodeId);
                              }
                              return next;
                            });
                          }}
                        />
                        <div>
                          <div className="t">
                            <span className="sr">{title} </span>
                            {ep.title || 'TBA'}
                          </div>
                          <div className="s">
                            {ep.sxxeyy} · Aired {day(ep.aired)}
                          </div>
                        </div>
                        <span />
                      </label>
                    ))}
                  </div>
                </section>
              );
            })}
          </div>
        ) : incomplete ? (
          <EmptyState
            icon="clock"
            title="Still Checking"
            text={CHECKING}
          />
        ) : days ? (
          <EmptyState
            icon="check"
            title="Nothing Missing"
            text={`Nothing aired in the ${daysLabel.toLowerCase()} is missing.`}
            action={
              <button
                className="btn"
                type="button"
                data-alltime=""
                onClick={() => {
                  changeDays('', true);
                }}
              >
                Show All Time
              </button>
            }
          />
        ) : (
          <EmptyState
            icon="check"
            title="Caught Up"
            text="Every aired episode of the series DownStream manages is in Sonarr."
          />
        )}
      </div>

      {review && <BulkReview items={review} onBack={() => { setReview(null); }}
        onQueue={(valid) => { void handleDownload(valid); }}
        poster={(item) => seriesByTvdb.get(item.tvdbId)?.poster}
        detail={() => 'Available to download'}
        skipped={(item) => effectiveSelected.has(item.episodeId) ? null : 'No longer missing or already queued'}
      />}
      <ProfileReviewSheet
        open={reviewPending !== null}
        body={reviewPending?.body ?? null}
        reports={reviewPending?.reports ?? []}
        resolveServiceName={svc}
        onConfirm={(groups) => {
          const pending = reviewPending;
          setReviewPending(null);
          pending?.resolve(groups);
        }}
        onClose={() => {
          const pending = reviewPending;
          setReviewPending(null);
          pending?.resolve([]);
        }}
      />
    </div>
  );
}
