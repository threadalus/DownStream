import { useMutation, useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { HttpError, type LiveRunCard } from '../../api/index';
import { useAppRuntime, useAppState, useCounts } from '../../app/index';
import { inboxQueryOptions, queryKeys, uiConfigQueryOptions, type InboxPayload, type UiConfigPayload } from '../../query/index';
import {
  EmptyState,
  FailedScreen,
  Glyph,
  Icon,
  ProfileReviewSheet,
  SafeImage,
  Skeleton,
  language,
  plural,
  say,
  useConfirm,
  when,
  type DownloadPreviewBody,
  type ProfileReport,
} from '../../ui/index';

interface LanguageItem {
  tvdbId: number;
  series: string;
  episodeId: number;
  episodeFileId?: number | null;
  season?: number;
  number?: number;
  sxxeyy: string;
  file: string;
  audio: string[];
  forced: string[];
  lacks: 'accepted' | 'preferred';
  want: string;
  waiting: boolean;
}

interface LanguageScanState {
  running: boolean;
  done?: number;
  total?: number;
  series?: string;
  errors?: number;
}

interface LanguagesPayload {
  scan: LanguageScanState;
  checked?: string | null;
  stopped?: boolean;
  items: LanguageItem[];
}

interface AudioQuestionAction {
  kind: 'confirm-audio';
  done?: boolean;
  episode: number;
  service: string;
  label: string;
  text: string;
}

interface AudioQuestionItem {
  action: AudioQuestionAction;
}

interface AskedState {
  error?: string;
  gone?: string;
  leaving?: boolean;
}

interface SeriesArtEntry {
  tvdbId: number;
  title: string;
  fanart?: string | null;
  poster?: string | null;
  clearlogo?: string | null;
}

interface ProfileReviewPending {
  body: DownloadPreviewBody;
  reports: ProfileReport[];
  resolve: (groups: DownloadPreviewBody[]) => void;
}

const pause = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));

function formatLangNames(codes: readonly string[]): string {
  return codes.map(language).join(', ');
}

function formatWants(items: readonly LanguageItem[]): string {
  return formatLangNames([...new Set(items.map((i) => i.want))]);
}

function asSeriesArt(raw: unknown): SeriesArtEntry[] {
  return Array.isArray(raw) ? (raw as SeriesArtEntry[]) : [];
}

function extractQuestions(inbox: InboxPayload): AudioQuestionItem[] {
  const out: AudioQuestionItem[] = [];
  for (const item of inbox.items) {
    const action = item['action'];
    if (
      action &&
      typeof action === 'object' &&
      !Array.isArray(action) &&
      (action as Record<string, unknown>)['kind'] === 'confirm-audio' &&
      !(action as Record<string, unknown>)['done']
    ) {
      out.push({ action: action as AudioQuestionAction });
    }
  }
  return out;
}

function hasAnyAudioSetting(config: UiConfigPayload['config']): boolean {
  const settings = config['settings'] as Record<string, unknown> | undefined;
  if (settings && (settings['audio_accept'] || settings['audio_prefer'])) {
    return true;
  }
  const series = config.series ?? {};
  return Object.values(series).some((entry) =>
    Boolean(entry && (entry['audio_accept'] || entry['audio_prefer'])),
  );
}

export const languagesQueryKeys = { all: ['languages'] as const, list: ['languages', 'list'] as const } as const;

function removeAudioQuestionFromInbox(inbox: InboxPayload | undefined, episode: number): InboxPayload | undefined {
  if (!inbox) return inbox;
  return {
    ...inbox,
    items: inbox.items.filter((item) => {
      const action = item['action'];
      return !action || typeof action !== 'object' || Array.isArray(action)
        || (action as Record<string, unknown>)['kind'] !== 'confirm-audio'
        || (action as Record<string, unknown>)['episode'] !== episode;
    }),
  };
}

export function LanguagesScreen() {
  const runtime = useAppRuntime();
  const confirm = useConfirm();
  const { state: appState, svc } = useAppState();
  const { askCounts } = useCounts();

  const [selected, setSelected] = useState<Set<number>>(() => new Set());
  // Listed episodes not offered: queued here, or going on when this last read the downloads.
  // Only this screen's own reads change it, as the app's shared queue can keep a run that has ended.
  const [taken, setTaken] = useState<ReadonlySet<unknown>>(() => new Set());
  const [initialGoingSettled, setInitialGoingSettled] = useState(false);
  const [askedMap, setAskedMap] = useState<Record<number, AskedState>>({});
  const [pollError, setPollError] = useState('');
  const [checkError, setCheckError] = useState('');
  const [goError, setGoError] = useState<{ title: string; text: string; nth: number } | null>(
    null,
  );
  const [busyBtn, setBusyBtn] = useState<string | null>(null);
  const [reviewPending, setReviewPending] = useState<ProfileReviewPending | null>(null);
  const [pendingFocus, setPendingFocus] = useState<{ sel: string; seq: number } | null>(null);

  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const isMounted = useCallback(() => mountedRef.current, []);
  const loadsRef = useRef(0);
  const goingSeqRef = useRef(0);
  const queuedDuringLoadRef = useRef(new Set<number>());
  const focusSeqRef = useRef(0);
  const dataRef = useRef<LanguagesPayload | null>(
    runtime.queryClient.getQueryData<LanguagesPayload>(languagesQueryKeys.list) ?? null,
  );
  const takenRef = useRef(taken);
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  const pendingTriggerRef = useRef<{ at?: string; forceWasRunning?: boolean }>({});
  const pendingLoadFocusRef = useRef<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // One action at a time: the ref refuses a click before the busy redraw, the state one before the redraw after it.
  const begin = useCallback(
    (key: string) => {
      if (busyRef.current || busyBtn !== null) {
        return false;
      }
      busyRef.current = true;
      setBusyBtn(key);
      return true;
    },
    [busyBtn],
  );
  // Only for the action whose begin() said yes.
  const end = useCallback(() => {
    busyRef.current = false;
    setBusyBtn(null);
  }, []);

  const focusSelector = useCallback((selector: string) => {
    focusSeqRef.current += 1;
    setPendingFocus({ sel: selector, seq: focusSeqRef.current });
  }, []);

  useEffect(() => {
    if (!pendingFocus) {
      return;
    }
    const main = document.getElementById('main');
    const target = main?.querySelector<HTMLElement>(pendingFocus.sel);
    if (target && !('disabled' in target && (target as HTMLButtonElement).disabled)) {
      target.focus();
    } else {
      headingRef.current?.focus();
    }
  }, [pendingFocus]);

  const take = useCallback((episodes: ReadonlySet<unknown>) => {
    takenRef.current = episodes;
    setTaken(episodes);
    setSelected((prev) => new Set([...prev].filter((id) => !episodes.has(id))));
  }, []);

  // The episodes queued or downloading now, or null when the server refuses or doesn't answer: the list still shows.
  const readGoing = useCallback(async (): Promise<unknown[] | null> => {
    try {
      const runs = await runtime.http.request<LiveRunCard[]>('/api/runs?live=1', {
        signal: AbortSignal.timeout(5000),
      });
      return runs.map((run) => run['episodeId']);
    } catch {
      return null;
    }
  }, [runtime.http]);

  const inboxQuery = useQuery(inboxQueryOptions(runtime.http));
  const configQuery = useQuery(uiConfigQueryOptions(runtime.http));
  const languagesQuery = useQuery<LanguagesPayload>({
    queryKey: languagesQueryKeys.list,
    queryFn: async ({ signal }) => {
      const mine = ++loadsRef.current;
      const trigger = pendingTriggerRef.current;
      pendingTriggerRef.current = {};
      const at = trigger.at ?? '';
      queuedDuringLoadRef.current.clear();
      const wasRunning = Boolean(trigger.forceWasRunning) || Boolean(dataRef.current?.scan.running);
      const stopHadFocus =
        document.activeElement instanceof HTMLElement &&
        document.activeElement.matches('[data-stop]');
      try {
        const got = await runtime.http.request<LanguagesPayload>('/api/languages', { signal });
        const finished = wasRunning && !got.scan.running;
        const seq = goingSeqRef.current;
        const going = finished && mine === loadsRef.current ? await readGoing() : null;
        if (!mountedRef.current || mine !== loadsRef.current) return dataRef.current ?? got;
        if (going && seq === goingSeqRef.current) {
          goingSeqRef.current += 1;
          take(new Set([...going, ...queuedDuringLoadRef.current]));
          setInitialGoingSettled(true);
        }
        setPollError('');
        dataRef.current = got;
        if (at) pendingLoadFocusRef.current = at;
        else if (stopHadFocus) pendingLoadFocusRef.current = '[data-stop], [data-check]';
        if (!got.scan.running && finished) {
          const free = got.items.filter((item) => !takenRef.current.has(item.episodeId)).length;
          say(
            got.stopped
              ? 'Check stopped'
              : got.scan.errors && got.items.length === 0
                ? 'Not every series could be checked'
                : free === 0 && got.items.length > 0
                  ? `${plural(got.items.length, 'episode')} queued`
                  : `${plural(free, 'episode')} without their audio`,
          );
        }
        return got;
      } catch (caught: unknown) {
        if (!mountedRef.current || mine !== loadsRef.current) {
          if (dataRef.current) return dataRef.current;
          throw caught;
        }
        setPollError(caught instanceof Error ? caught.message : String(caught));
        if (stopHadFocus) pendingLoadFocusRef.current = '[data-stop]';
        throw caught;
      }
    },
    refetchInterval: (query) => (query.state.data?.scan.running ? 1000 : false),
    refetchIntervalInBackground: true,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  useEffect(() => {
    dataRef.current = languagesQuery.data ?? null;
  }, [languagesQuery.data]);

  useEffect(() => {
    const sel = pendingLoadFocusRef.current;
    if (sel) {
      pendingLoadFocusRef.current = null;
      focusSelector(sel);
    }
  }, [focusSelector, languagesQuery.dataUpdatedAt, languagesQuery.errorUpdatedAt]);

  const runInitialGoing = useCallback(() => {
    const seq = ++goingSeqRef.current;
    void readGoing().then((going) => {
      if (!mountedRef.current || seq !== goingSeqRef.current) return;
      if (going) take(new Set(going));
      setInitialGoingSettled(true);
    });
  }, [readGoing, take]);

  useEffect(() => {
    runInitialGoing();
    return () => { goingSeqRef.current += 1; };
  }, [runInitialGoing]);

  const refetchLanguages = languagesQuery.refetch;
  const load = useCallback(
    async (at = '', forceWasRunning = false) => {
      loadsRef.current += 1;
      await runtime.queryClient.cancelQueries({ queryKey: languagesQueryKeys.list, exact: true });
      if (!mountedRef.current) return;
      pendingTriggerRef.current = { at, forceWasRunning };
      await refetchLanguages();
    },
    [refetchLanguages, runtime.queryClient],
  );

  const checkMutation = useMutation({ mutationFn: () => runtime.http.request('/api/languages/check', { method: 'POST', body: {} }) });
  const stopMutation = useMutation({ mutationFn: () => runtime.http.request('/api/languages/stop', { method: 'POST', body: {} }) });
  const waitMutation = useMutation<unknown, Error, { episodeIds: number[] }>({ mutationFn: (body) => runtime.http.request('/api/languages/wait', { method: 'POST', body }) });
  const previewMutation = useMutation<ProfileReport[], Error, DownloadPreviewBody>({ mutationFn: (body) => runtime.http.request<ProfileReport[]>('/api/profiles/preview', { method: 'POST', body }) });
  const downloadMutation = useMutation<unknown, Error, DownloadPreviewBody>({ mutationFn: (body) => runtime.http.request('/api/ui/download', { method: 'POST', body }) });
  const audioUpgradeMutation = useMutation<unknown, Error, { episode: number; choice: 'add' | 'whole' }>({ mutationFn: ({ episode, choice }) => runtime.http.request(`/api/audio-upgrade/${String(episode)}`, { method: 'POST', body: { choice } }) });

  const data = initialGoingSettled && inboxQuery.data && configQuery.data ? (languagesQuery.data ?? null) : null;
  const initialErrorObj = languagesQuery.error ?? inboxQuery.error ?? configQuery.error;
  const loadError = !data && initialErrorObj
    ? (initialErrorObj instanceof Error ? initialErrorObj.message : String(initialErrorObj))
    : null;
  const initialLoad = useCallback(() => {
    setPollError('');
    setInitialGoingSettled(false);
    runInitialGoing();
    if (!languagesQuery.data || languagesQuery.isError) void languagesQuery.refetch();
    if (!inboxQuery.data || inboxQuery.isError) void inboxQuery.refetch();
    if (!configQuery.data || configQuery.isError) void configQuery.refetch();
  }, [configQuery, inboxQuery, languagesQuery, runInitialGoing]);
  const questions = useMemo(() => (inboxQuery.data ? extractQuestions(inboxQuery.data) : []), [inboxQuery.data]);
  const prefer = useMemo(() => {
    const settings = configQuery.data?.config['settings'] as Record<string, unknown> | undefined;
    return typeof settings?.['audio_prefer'] === 'string' ? settings['audio_prefer'] : '';
  }, [configQuery.data]);
  const isSet = useMemo(() => {
    if (!data || !configQuery.data) return true;
    const isNever = data.items.length === 0 && !data.checked && !data.scan.running;
    return !isNever || hasAnyAudioSetting(configQuery.data.config);
  }, [configQuery.data, data]);

  const offered = useMemo(
    () => (data?.items ?? []).filter((item) => !taken.has(item.episodeId)),
    [data, taken],
  );

  // What a button counts and sends: the ticked episodes of its kind, but none already being watched.
  const pickedOf = useCallback(
    (kind: LanguageItem['lacks']) =>
      offered.filter((i) => i.lacks === kind && !i.waiting && selected.has(i.episodeId)),
    [offered, selected],
  );

  const seriesList = useMemo(() => asSeriesArt(appState?.series), [appState?.series]);

  const hasProfileLadder = useMemo(() => {
    const ladders = appState?.config?.quality_ladders;
    return (
      Array.isArray(ladders) &&
      ladders.some((l) => Boolean(l && typeof l === 'object' && (l as Record<string, unknown>)['profile']))
    );
  }, [appState?.config?.quality_ladders]);

  const reviewDownload = useCallback(
    async (body: DownloadPreviewBody): Promise<DownloadPreviewBody[]> => {
      const reports = await previewMutation.mutateAsync(body);
      if (!Array.isArray(reports) || reports.length === 0) {
        return [body];
      }
      return new Promise<DownloadPreviewBody[]>((resolve) => {
        setReviewPending({ body, reports, resolve });
      });
    },
    [previewMutation],
  );

  const handleCheck = useCallback(async () => {
    if (!begin('check')) {
      return;
    }
    try {
      await checkMutation.mutateAsync();
      if (!mountedRef.current) {
        return;
      }
      setCheckError('');
      setGoError(null);
      say('Checking');
      await load('[data-stop], [data-check]', true);
    } catch (caught: unknown) {
      if (!mountedRef.current) {
        return;
      }
      const message = caught instanceof Error ? caught.message : String(caught);
      setCheckError(message);
      setGoError(null);
      say(message);
    } finally {
      if (mountedRef.current) {
        end();
      }
    }
  }, [begin, checkMutation, end, load]);

  const handleStop = useCallback(async () => {
    if (!begin('stop')) {
      return;
    }
    try {
      await stopMutation.mutateAsync();
      if (!mountedRef.current) {
        return;
      }
      setCheckError('');
      await load();
    } catch (caught: unknown) {
      if (!mountedRef.current) {
        return;
      }
      const message = caught instanceof Error ? caught.message : String(caught);
      setCheckError(message);
      say(message);
    } finally {
      if (mountedRef.current) {
        end();
      }
    }
  }, [begin, end, load, stopMutation]);

  const handleGo = useCallback(
    async (kind: 'accepted' | 'preferred') => {
      const picked = pickedOf(kind);
      if (picked.length === 0 || !begin(`go:${kind}`)) {
        return;
      }
      const episodeIds = picked.map((i) => i.episodeId);
      const episodeFileIds: Record<string, number> = {};
      for (const i of picked) {
        if (i.episodeFileId) {
          episodeFileIds[String(i.episodeId)] = i.episodeFileId;
        }
      }

      const queued = new Set<number>();
      try {
        if (kind !== 'preferred') {
          const confirmed = await confirm({
            title: `Replace ${plural(picked.length, 'Episode')}?`,
            action: 'Replace',
            text: `Replaces the file on disk of ${picked.map((i) => `${i.series} ${i.sxxeyy}`).join(', ')}.`,
          });
          if (!confirmed || !mountedRef.current) {
            return;
          }
        }

        let groups: DownloadPreviewBody[] = [{ episodeIds, replace: true, episodeFileIds }];
        if (kind !== 'preferred' && hasProfileLadder) {
          groups = await reviewDownload(groups[0] as DownloadPreviewBody);
          if (groups.length === 0) {
            return;
          }
        }

        if (kind === 'preferred') {
          await waitMutation.mutateAsync({ episodeIds });
        } else {
          for (const group of groups) {
            if (!mountedRef.current) {
              return;
            }
            // One can become watched while the person is asked. The server refuses a download that still
            // has its reviewed tracks, so they are left out too.
            const watched = new Set<unknown>(
              dataRef.current?.items.filter((i) => i.waiting).map((i) => i.episodeId),
            );
            const ids = group.episodeIds.filter((id) => !watched.has(id));
            if (ids.length === 0) {
              continue;
            }
            const stamps = group.profile_stamps;
            await downloadMutation.mutateAsync({
              ...group,
              episodeIds: ids,
              ...(stamps ? { profile_stamps: Object.fromEntries(ids.map((id) => [id, stamps[id]])) } : {}),
            });
            for (const id of ids) {
              queued.add(Number(id));
            }
          }
        }
        if (!mountedRef.current) {
          return;
        }
        setGoError(null);
        if (kind === 'preferred') {
          const idSet = new Set(episodeIds);
          setSelected((prev) => {
            const next = new Set(prev);
            for (const id of idSet) {
              next.delete(id);
            }
            return next;
          });
          const wasRunning = Boolean(dataRef.current?.scan.running);
          loadsRef.current += 1;
          void runtime.queryClient.cancelQueries({ queryKey: languagesQueryKeys.list, exact: true });
          runtime.queryClient.setQueryData<LanguagesPayload | undefined>(languagesQueryKeys.list, (prev) => {
            if (!prev) return prev;
            const updated = { ...prev, items: prev.items.map((item) => (idSet.has(item.episodeId) ? { ...item, waiting: true } : item)) };
            dataRef.current = updated;
            return updated;
          });
          // A refresh already on its way was sent before this, so a new one takes its place.
          if (wasRunning) {
            void load();
          }
        }
        focusSelector('h1');
        say(
          kind === 'preferred'
            ? `Watching ${plural(picked.length, 'episode')} for ${formatWants(picked)}`
            : `${plural(queued.size, 'episode')} queued`,
        );
      } catch (caught: unknown) {
        if (!mountedRef.current) {
          return;
        }
        const message = caught instanceof Error ? caught.message : String(caught);
        setGoError((prev) => ({
          title: kind === 'preferred' ? 'Not Watched' : 'Not Queued',
          text: message,
          nth: (prev?.nth ?? 0) + 1,
        }));
        focusSelector('.callout');
        // The message is an alert: only what it leaves out is said here.
        if (queued.size > 0) {
          say(`${plural(queued.size, 'episode')} queued`);
        }
      } finally {
        if (mountedRef.current) {
          if (queued.size > 0) {
            for (const id of queued) queuedDuringLoadRef.current.add(id);
            take(new Set([...takenRef.current, ...queued]));
          }
          end();
        }
      }
    },
    [begin, confirm, downloadMutation, end, focusSelector, hasProfileLadder, load, pickedOf, reviewDownload, runtime.queryClient, take, waitMutation],
  );

  const handleAnswer = useCallback(
    async (item: AudioQuestionItem, choice: 'add' | 'whole') => {
      const episode = item.action.episode;
      const key = `aq:${String(episode)}:${choice}`;
      // An answered question still shows its buttons while it fades out.
      if (askedMap[episode]?.leaving || !begin(key)) {
        return;
      }
      let caughtErr: unknown = null;
      try {
        await audioUpgradeMutation.mutateAsync({ episode, choice });
      } catch (e: unknown) {
        caughtErr = e;
      }

      if (!isMounted()) {
        return;
      }
      end();
      void askCounts();

      if (caughtErr) {
        const message = caughtErr instanceof Error ? caughtErr.message : 'Request failed';
        const is404 = caughtErr instanceof HttpError && caughtErr.status === 404;
        setAskedMap((prev) => ({
          ...prev,
          [episode]: is404 ? { gone: message } : { error: message },
        }));
        focusSelector(`#aq-${String(episode)}`);
        say(message);
        if (!is404) {
          return;
        }
        await pause(1800);
        if (!isMounted()) {
          return;
        }
      }

      setAskedMap((prev) => ({
        ...prev,
        [episode]: { ...prev[episode], leaving: true },
      }));
      await pause(200);
      if (!isMounted()) {
        return;
      }
      runtime.queryClient.setQueryData<InboxPayload | undefined>(queryKeys.inbox, (prev) =>
        removeAudioQuestionFromInbox(prev, episode),
      );
      void runtime.queryClient.cancelQueries({ queryKey: queryKeys.inbox, exact: true });
      setAskedMap((prev) => {
        const next: Record<number, AskedState> = {};
        for (const [k, v] of Object.entries(prev)) {
          if (Number(k) !== episode) {
            next[Number(k)] = v;
          }
        }
        return next;
      });
      focusSelector('h1');
      if (!caughtErr) {
        say(
          choice === 'add'
            ? `Adding the audio to ${item.action.label}`
            : `${item.action.label} queued to download again`,
        );
      }
    },
    [askCounts, askedMap, audioUpgradeMutation, begin, end, focusSelector, isMounted, runtime.queryClient],
  );

  const backNav = (
    <div className="navrow">
      <a className="back" href="#/downloads">
        <Icon name="back" />
        Downloads
      </a>
    </div>
  );

  if (!data && loadError) {
    return (
      <>
        {backNav}
        <FailedScreen
          label="Languages"
          title="Can’t Load Languages"
          message={loadError}
          onRetry={initialLoad}
        />
      </>
    );
  }

  const never = Boolean(
    data && data.items.length === 0 && !data.checked && !data.scan.running,
  );

  const header = (
    <>
      {backNav}
      <div className="titlebar">
        <h1 ref={headingRef} className="large" id="view-h" tabIndex={-1}>
          Languages
        </h1>
        {data && isSet && !never ? (
          data.scan.running ? (
            <button
              className="btn"
              type="button"
              data-stop=""
              aria-busy={busyBtn === 'stop' ? 'true' : undefined}
              aria-label={busyBtn === 'stop' ? 'Stopping' : undefined}
              onClick={() => {
                void handleStop();
              }}
            >
              {busyBtn === 'stop' ? (
                <span className="spin" />
              ) : (
                <>
                  <Icon name="stop" className="fill" />
                  Stop
                </>
              )}
            </button>
          ) : (
            <button
              className="btn"
              type="button"
              data-check=""
              aria-busy={busyBtn === 'check' ? 'true' : undefined}
              aria-label={busyBtn === 'check' ? 'Checking' : undefined}
              onClick={() => {
                void handleCheck();
              }}
            >
              {busyBtn === 'check' ? (
                <span className="spin" />
              ) : (
                <>
                  <Icon name="sync" />
                  Check
                </>
              )}
            </button>
          )
        ) : null}
      </div>
    </>
  );

  if (!data) {
    return (
      <>
        {header}
        <Skeleton rows={4} />
        <span className="sr" role="status">
          Loading languages
        </span>
      </>
    );
  }

  const total = Math.max(0, Number(data.scan.total) || 0);
  const done = Math.max(0, Number(data.scan.done) || 0);
  const max = total || 1;
  const val = total ? Math.min(done, total) : 0;

  const renderNote = (text: string) =>
    text ? (
      <p className="fnote bad" role="alert">
        <Icon name="alert" />
        {text}
      </p>
    ) : null;

  const renderQuestion = (item: AudioQuestionItem) => {
    const a = item.action;
    const sx = /S\d+E\d+$/.exec(a.label)?.[0] ?? '';
    const title = a.label.slice(0, a.label.length - sx.length).trim();
    const s = seriesList.find((x) => x.title === title);
    const at = askedMap[a.episode] ?? {};
    const backdrop = s?.fanart || s?.poster || null;
    const addKey = `aq:${String(a.episode)}:add`;
    const wholeKey = `aq:${String(a.episode)}:whole`;

    return (
      <section
        className={`stage card ask${at.leaving ? ' leaving' : ''}`}
        aria-labelledby={`aq-${String(a.episode)}`}
        data-audio={String(a.episode)}
        key={a.episode}
      >
        {backdrop ? (
          <div className="amb" aria-hidden="true">
            <SafeImage src={backdrop} alt="" />
          </div>
        ) : null}
        {s?.fanart ? (
          <div className="band">
            <SafeImage src={s.fanart} alt="" />
          </div>
        ) : null}
        <div className="copy">
          <div className="who">
            <Glyph tone="warn" icon="ask" />
            Needs Your Answer
          </div>
          <div className="ttl">
            <b>{title}</b> · {sx} · {svc(a.service)}
          </div>
          <h2 className="q long" id={`aq-${String(a.episode)}`} tabIndex={-1}>
            {a.text}
          </h2>
          {renderNote(at.error ?? '')}
          {at.gone ? (
            <div className="wait" role="status">
              <span className="spin" aria-hidden="true" />
              {at.gone}
            </div>
          ) : (
            <form
              className="acts"
              onSubmit={(e) => {
                e.preventDefault();
              }}
            >
              <button
                className="btn primary"
                type="button"
                data-aq="add"
                data-ep={String(a.episode)}
                aria-busy={busyBtn === addKey ? 'true' : undefined}
                aria-label={busyBtn === addKey ? 'Adding' : `Add the Audio, ${a.label}`}
                onClick={() => {
                  void handleAnswer(item, 'add');
                }}
              >
                {busyBtn === addKey ? <span className="spin" /> : 'Add the Audio'}
              </button>
              <button
                className="btn"
                type="button"
                data-aq="whole"
                data-ep={String(a.episode)}
                aria-busy={busyBtn === wholeKey ? 'true' : undefined}
                aria-label={busyBtn === wholeKey ? 'Queuing' : `Download Again, ${a.label}`}
                onClick={() => {
                  void handleAnswer(item, 'whole');
                }}
              >
                {busyBtn === wholeKey ? <span className="spin" /> : 'Download Again'}
              </button>
            </form>
          )}
        </div>
      </section>
    );
  };

  const renderPart = (kind: 'accepted' | 'preferred') => {
    const items = offered.filter((i) => i.lacks === kind);
    if (items.length === 0) {
      return null;
    }
    const chosen = pickedOf(kind);
    const pickedCount = chosen.length;
    const title =
      kind === 'preferred'
        ? `Without ${formatWants(items)}`
        : 'Without an Accepted Language';
    const act =
      kind === 'preferred'
        ? `Watch for ${formatWants(pickedCount > 0 ? chosen : items)}`
        : 'Download Again';
    const goKey = `go:${kind}`;
    const isBusy = busyBtn === goKey;

    const grouped = new Map<number, LanguageItem[]>();
    for (const item of items) {
      const list = grouped.get(item.tvdbId) ?? [];
      list.push(item);
      grouped.set(item.tvdbId, list);
    }

    return (
      <section className="lsec" aria-labelledby={`lg-${kind}`} key={kind}>
        <div className="sec">
          <h2 id={`lg-${kind}`}>
            {title} <span className="n num">{items.length}</span>
          </h2>
          <button
            className={`btn sm${pickedCount > 0 ? ' primary' : ''}`}
            type="button"
            data-go={kind}
            disabled={pickedCount === 0}
            aria-busy={isBusy ? 'true' : undefined}
            aria-label={isBusy ? (kind === 'preferred' ? 'Watching' : 'Queuing') : undefined}
            onClick={() => {
              void handleGo(kind);
            }}
          >
            {isBusy ? (
              <span className="spin" />
            ) : (
              <>
                {act}
                {pickedCount > 0 ? (
                  <>
                    {' '}
                    <span className="num">{pickedCount}</span>
                  </>
                ) : null}
              </>
            )}
          </button>
        </div>

        <div className="scards">
          {[...grouped.entries()].map(([tvdb, rows]) => {
            const first = rows[0];
            if (!first) {
              return null;
            }
            const s = seriesList.find((x) => x.tvdbId === tvdb);
            const seriesTitle = first.series;
            const freeRows = rows.filter((r) => !r.waiting);
            const allOn =
              freeRows.length > 0 && freeRows.every((r) => selected.has(r.episodeId));
            return (
              <div
                className="scard"
                role="group"
                aria-labelledby={`sc-${kind}-${String(tvdb)}`}
                key={tvdb}
              >
                <div className={`sc-h ${s?.fanart ? 'stage' : 'noart'}`}>
                  {s?.fanart ? (
                    <div className="sc-art">
                      <SafeImage src={s.fanart} alt="" />
                    </div>
                  ) : null}
                  <div className="sc-in">
                    {!s?.fanart ? (
                      <span className="mini" aria-hidden="true">
                        <Icon name="series" />
                      </span>
                    ) : null}
                    <div className="sc-name">
                      <h3 className="sc-t" id={`sc-${kind}-${String(tvdb)}`}>
                        {s?.fanart && s.clearlogo ? (
                          <SafeImage src={s.clearlogo} alt={seriesTitle} />
                        ) : (
                          <span className="tt">{seriesTitle}</span>
                        )}
                      </h3>
                      <div className="sc-n">{plural(rows.length, 'Episode')}</div>
                    </div>
                    {freeRows.length > 1 ? (
                      <button
                        className="btn sm"
                        type="button"
                        data-all={`${kind}:${String(tvdb)}`}
                        aria-label={`${allOn ? 'Deselect' : 'Select'} All of ${seriesTitle}`}
                        onClick={() => {
                          setSelected((prev) => {
                            const next = new Set(prev);
                            const turnOn = !allOn;
                            for (const r of freeRows) {
                              if (turnOn) {
                                next.add(r.episodeId);
                              } else {
                                next.delete(r.episodeId);
                              }
                            }
                            return next;
                          });
                        }}
                      >
                        {allOn ? 'Deselect All' : 'Select All'}
                      </button>
                    ) : null}
                  </div>
                </div>

                <div className="sc-rows">
                  {rows.map((i) => {
                    const has =
                      formatLangNames(i.audio) +
                      (i.forced.length > 0 ? ` · Forced ${formatLangNames(i.forced)}` : '');
                    const wantList = formatLangNames(i.want.split(/[,\s]+/).filter(Boolean));
                    const langsEl = (
                      <div className="langs">
                        <span className="has">{has}</span>
                        <Icon name="chev" />
                        <span>{wantList}</span>
                      </div>
                    );

                    if (i.waiting) {
                      return (
                        <div className="cell lead pickrow" key={i.episodeId}>
                          <span className="tick-ph" />
                          <div>
                            <div className="t">{i.sxxeyy}</div>
                            <div className="s ell" title={i.file}>
                              {i.file}
                            </div>
                            {langsEl}
                          </div>
                          <span className="trail">
                            <span className="status">
                              <Glyph icon="clock" />
                              Watching
                            </span>
                          </span>
                        </div>
                      );
                    }

                    return (
                      <label className="cell lead pickrow" key={i.episodeId}>
                        <input
                          className="tick"
                          type="checkbox"
                          data-pick={String(i.episodeId)}
                          checked={selected.has(i.episodeId)}
                          onChange={(e) => {
                            const on = e.target.checked;
                            setSelected((prev) => {
                              const next = new Set(prev);
                              if (on) {
                                next.add(i.episodeId);
                              } else {
                                next.delete(i.episodeId);
                              }
                              return next;
                            });
                          }}
                        />
                        <div>
                          <div className="t">
                            <span className="sr">{i.series} </span>
                            {i.sxxeyy}
                          </div>
                          <div className="s">
                            <span className="ell-f">{i.file}</span>
                          </div>
                          {langsEl}
                        </div>
                        <span />
                      </label>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      </section>
    );
  };

  if (!isSet) {
    return (
      <>
        {header}
        {questions.map(renderQuestion)}
        <EmptyState
          icon="gear"
          title="No Languages Set"
          text="Languages checks each file’s audio against the languages in Settings › Audio."
          action={
            <a className="btn primary" href="#/settings/audio">
              Open Audio
            </a>
          }
        />
      </>
    );
  }

  return (
    <>
      {header}
      {renderNote(pollError)}
      {data.scan.running ? (
        <div className="scan" role="status">
          <div className="scan-t">
            <span className="status">
              <span className="spin" aria-hidden="true" />
              Checking{data.scan.series ? ` ${data.scan.series}` : ''}
            </span>
            <span className="num quiet">
              {done} of {total}
            </span>
          </div>
          <progress
            className="bar"
            value={val}
            max={max}
            aria-label="Languages check"
            aria-valuenow={val}
            aria-valuemin={0}
            aria-valuemax={max}
          />
        </div>
      ) : (
        <>
          {renderNote(checkError)}
          {renderNote(data.scan.errors ? 'Not every series could be checked' : '')}
          {data.checked ? (
            <p className="quiet">
              {data.stopped ? 'Stopped' : 'Checked'} {when(data.checked)}
            </p>
          ) : null}
        </>
      )}
      {goError ? (
        // Drawn anew for each failure: an alert that doesn't change isn't announced again.
        <div key={goError.nth} className="group callout" role="alert" tabIndex={-1}>
          <div className="banner">
            <Glyph tone="bad" large icon="x" />
            <div>
              <div className="t">{goError.title}</div>
              <div className="s">{goError.text}</div>
            </div>
            <span />
          </div>
        </div>
      ) : null}

      {questions.map(renderQuestion)}

      {offered.length > 0 ? (
        <>
          {renderPart('accepted')}
          {renderPart('preferred')}
        </>
      ) : data.items.length > 0 ? (
        <EmptyState icon="clock" title={`${plural(data.items.length, 'Episode')} Queued`} />
      ) : data.scan.running ? null : !data.checked ? (
        <EmptyState
          icon="lang"
          title="Not Checked Yet"
          action={
            <button
              className="btn primary"
              type="button"
              data-check=""
              aria-busy={busyBtn === 'check' ? 'true' : undefined}
              aria-label={busyBtn === 'check' ? 'Checking' : undefined}
              onClick={() => {
                void handleCheck();
              }}
            >
              {busyBtn === 'check' ? <span className="spin" /> : 'Check Languages'}
            </button>
          }
        />
      ) : data.stopped || data.scan.errors ? null : (
        <EmptyState
          icon="check"
          title="Every File Has Its Audio"
          text={`Each file has an accepted language${prefer ? ` and ${language(prefer)}` : ''}.`}
        />
      )}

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
    </>
  );
}
