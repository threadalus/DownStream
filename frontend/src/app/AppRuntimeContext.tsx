import { QueryClientProvider, replaceEqualDeep, useQuery, type InvalidateOptions, type InvalidateQueryFilters, type QueryClient, type QueryKey } from '@tanstack/react-query';
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import {
  createLiveController,
  createSessionController,
  createSyncController,
  parseMoviesPayload,
  parseSessionPayload,
  parseStatePayload,
  type ConfigSnapshot,
  type CountsPayload,
  type HttpClient,
  type LiveConnectionState,
  type LiveController,
  type LiveRunCard,
  type SessionController,
  type SessionPayload,
  type SessionSnapshot,
  type SignOutResult,
  type SyncController,
  type SyncState,
} from '../api/index';
import {
  clearSessionStorageKeys,
  countsQueryOptions,
  createAppQueryClient,
  createSetupDraftStore,
  createSignInLock,
  invalidateQueriesSafely,
  queryKeys,
  stampSessionStorageIdentity,
  stateQueryOptions,
  verifySessionStorageIdentity,
  type MoviesPayload,
  type SetupDraftStore,
  type SignInLock,
  type StatePayload,
} from '../query/index';
import { isRecord } from '../api/schemas/primitives';
import { RETURN_TITLE_STORAGE_KEY } from '../api/session';
import { say } from '../ui/announcer';

const SYNC_REFRESH_ROOTS = new Set<unknown>([queryKeys.state[0], queryKeys.missing[0], queryKeys.calendar[0], queryKeys.movies[0], queryKeys.runs.all[0]]);
const isSyncRefreshKey = (k: QueryKey): boolean =>
  SYNC_REFRESH_ROOTS.has(k[0]) ||
  (k[0] === 'home' && (k[1] === 'missing' || k[1] === 'calendar')) ||
  (k[0] === 'search' && (k[1] === 'missing' || (typeof k[1] === 'string' && k[1].startsWith('/api/calendar'))));

function movieRunIds(cards: readonly LiveRunCard[]): string {
  return cards
    .filter((card) => card['tvdbId'] == null && card['episodeId'] == null)
    .map((card) => card.id)
    .sort()
    .join(',');
}

function movieEndedMarker(queue: string): string {
  const separator = queue.indexOf('~');
  return separator === -1 ? '' : queue.slice(separator + 1);
}

export interface LiveRunsState {
  readonly runs: LiveRunCard[] | null;
  readonly queue: string;
}

export interface AppRuntime {
  readonly session: SessionController;
  readonly http: HttpClient;
  readonly queryClient: QueryClient;
  readonly signInLock: SignInLock;
  readonly drafts: SetupDraftStore;
  readonly live: LiveController;
  readonly sync: SyncController;
  getLiveRunsSnapshot(): LiveRunsState;
  getSyncSnapshot(): SyncState;
  fetchState(signal?: AbortSignal): Promise<StatePayload>;
  fetchMovies(refresh?: boolean): Promise<MoviesPayload>;
  invalidateQueries<TQueryKey extends QueryKey = QueryKey>(filters?: InvalidateQueryFilters<TQueryKey>, options?: InvalidateOptions): Promise<void>;
  updateSignIns(authentication: Record<string, Record<string, unknown>>): void;
  saveConfig: HttpClient['saveConfig'];
  configRestored(): void;
  registerResetHook(hook: () => void): () => void;
  registerConfigRestoreHook(hook: () => void): () => void;
  resetSession(
    nextSession?: SessionPayload | null,
    options?: { preserveReturnTitle?: boolean },
  ): Promise<void>;
  checkSessionOnResume(): Promise<boolean>;
  dispose(): void;
}

export interface CreateAppRuntimeOptions {
  session?: SessionController;
  queryClient?: QueryClient;
  signInLock?: SignInLock;
  drafts?: SetupDraftStore;
  fetchImpl?: typeof fetch;
}

export function createAppRuntime(options: CreateAppRuntimeOptions = {}): AppRuntime {
  const session =
    options.session ??
    createSessionController(
      options.fetchImpl === undefined ? {} : { fetchImpl: options.fetchImpl },
    );
  const queryClient = options.queryClient ?? createAppQueryClient();
  const signInLock = options.signInLock ?? createSignInLock();
  const drafts = options.drafts ?? createSetupDraftStore();
  const resetHooks = new Set<() => void>();
  const configRestoreHooks = new Set<() => void>();

  let saveSeq = 0;
  let appliedSaveSeq = 0;
  let hasSeenLiveFrame = false;
  let prevRunIds = '';
  let prevPromptSig = '';
  let prevQueue = '';
  let prevMovieIds = '';
  let prevMovieEnded = '';
  let seenMovieEnded: number | null = null;
  let lastLiveMovieEnded: number | null = null;
  let recheckedMovieEnded: number | null = null;
  let checkingResume: Promise<boolean> | null = null;
  let resumeSeq = 0;
  let disposed = false;

  let cachedLiveRuns: LiveRunsState = { runs: null, queue: '' };
  let cachedSyncState: SyncState = { syncing: false, synced: false, err: '' };

  function resetLiveTrackers(): void {
    hasSeenLiveFrame = false;
    prevRunIds = '';
    prevPromptSig = '';
    prevQueue = '';
    prevMovieIds = '';
    prevMovieEnded = '';
    seenMovieEnded = null;
    lastLiveMovieEnded = null;
    recheckedMovieEnded = null;
    cachedLiveRuns = { runs: null, queue: '' };
  }

  function applyLiveFrame(frame: LiveRunCard[], queue: string): void {
    // Cards that did not change keep their identity, so only what shows a changed one draws again.
    const cards = replaceEqualDeep(cachedLiveRuns.runs, frame);
    if (cards !== cachedLiveRuns.runs || queue !== cachedLiveRuns.queue) {
      cachedLiveRuns = { runs: cards, queue };
    }
    const cardById = new Map<string, LiveRunCard>(cards.map((card) => [card.id, card]));

    queryClient.setQueryData<Array<Record<string, unknown>>>(
      queryKeys.runs.list,
      (previous) => {
        if (!previous) {
          return previous;
        }
        let patched = false;
        const next: Array<Record<string, unknown>> = [];
        for (const row of previous) {
          const rowId = typeof row['id'] === 'string' ? row['id'] : '';
          const liveCard = rowId ? cardById.get(rowId) : undefined;
          if (liveCard) {
            patched = true;
            next.push({ ...row, ...liveCard });
          } else {
            next.push(row);
          }
        }
        return patched ? next : previous;
      },
    );

    queryClient.setQueryData<LiveRunCard[]>(queryKeys.runs.live, (previous) => {
      if (!previous) {
        return [...cards];
      }
      const waitingOnly = previous.filter(
        (row) => Boolean(row['waiting']) && !cardById.has(row.id),
      );
      return [...cards, ...waitingOnly];
    });

    const nextRunIds = cards
      .map((card) => card.id)
      .sort()
      .join(',');
    const nextPromptSig = cards
      .map((card) => `${card.id}:${card.prompt?.id ?? ''}`)
      .sort()
      .join(',');
    const nextMovieIds = movieRunIds(cards);
    const nextMovieEnded = movieEndedMarker(queue);
    const nextMovieEndedNum = Number(nextMovieEnded || 0);
    lastLiveMovieEnded = nextMovieEndedNum;

    if (hasSeenLiveFrame) {
      const runIdsChanged = nextRunIds !== prevRunIds;
      const promptChanged = nextPromptSig !== prevPromptSig;
      const queueChanged = queue !== prevQueue;
      const movieChanged = nextMovieIds !== prevMovieIds || nextMovieEnded !== prevMovieEnded;

      if (runIdsChanged || queueChanged) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.runs.list, exact: true });
        void queryClient.invalidateQueries({ queryKey: queryKeys.runs.live, exact: true });
        void queryClient.invalidateQueries({ queryKey: queryKeys.counts, exact: true });
        void queryClient.invalidateQueries({ queryKey: queryKeys.leftovers, exact: true });
        void invalidateQueriesSafely(queryClient, signInLock, { queryKey: queryKeys.busy, exact: true });
      }
      if (promptChanged || runIdsChanged || queueChanged) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.inbox, exact: true });
        if (promptChanged) {
          void queryClient.invalidateQueries({ queryKey: queryKeys.counts, exact: true });
        }
      }
      if (movieChanged) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.movies, exact: true });
      }
    } else {
      if (nextRunIds !== '' || queue !== '') {
        void queryClient.invalidateQueries({ queryKey: queryKeys.runs.live, exact: true });
      }
      if (seenMovieEnded !== null ? nextMovieEndedNum !== seenMovieEnded : nextMovieEndedNum > 0 && moviesAsked > 0) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.movies, exact: true });
      }
    }

    hasSeenLiveFrame = true;
    prevRunIds = nextRunIds;
    prevPromptSig = nextPromptSig;
    prevQueue = queue;
    prevMovieIds = nextMovieIds;
    prevMovieEnded = nextMovieEnded;
  }

  const live = createLiveController({
    session,
    fetchCounts: () => queryClient.query(countsQueryOptions(session.http)),
    canProbeBusy: () => !signInLock.isActive(),
    onRuns: (cards, queue) => {
      applyLiveFrame(cards, queue);
    },
    onCounts: (nextCounts) => {
      if (nextCounts !== null) {
        queryClient.setQueryData(queryKeys.counts, nextCounts);
      }
    },
    onBusy: (nextBusy) => { queryClient.setQueryData(queryKeys.busy, nextBusy); },
  });

  const sync = createSyncController({
    session,
    onAnnounce: (message) => {
      say(message);
    },
    onChange: (next) => {
      cachedSyncState = next;
    },
    onSyncLog: (log) => { queryClient.setQueryData(queryKeys.syncLog, log); },
    onComplete: () => {
      void invalidateQueriesSafely(queryClient, signInLock, { refetchType: 'active', predicate: (q) => isSyncRefreshKey(q.queryKey) });
    },
  });
  cachedSyncState = sync.getState();

  let signInsEpoch = 0;
  let latestSignIns: Record<string, Record<string, unknown>> | null = null;

  async function fetchState(signal?: AbortSignal): Promise<StatePayload> {
    const startedEpoch = signInsEpoch;
    const data = await session.http.request(
      '/api/state',
      { validate: parseStatePayload, reuseUnchanged: true, ...(signal === undefined ? {} : { signal }) },
    );
    if (latestSignIns !== null && signInsEpoch > startedEpoch) {
      return { ...data, authentication: latestSignIns };
    }
    return data;
  }

  let moviesAsked = 0;
  let moviesSaved = 0;

  /** Every screen that shares the movie list asks here: once a newer answer is saved, an older one gives that instead. */
  async function fetchMovies(refresh = false): Promise<MoviesPayload> {
    const startGen = session.getGeneration();
    const mine = ++moviesAsked;
    const newer = () =>
      mine < moviesSaved ? queryClient.getQueryData<MoviesPayload>(queryKeys.movies) : undefined;
    try {
      const answer: MoviesPayload = await session.http.request(
        refresh ? '/api/movies?refresh=1' : '/api/movies',
        { validate: parseMoviesPayload, reuseUnchanged: !refresh },
      );
      if (!session.isCurrent(startGen)) {
        return answer;
      }
      const saved = newer();
      if (saved) {
        return saved;
      }
      moviesSaved = mine;
      seenMovieEnded = answer.ended ?? 0;
      queryClient.setQueryData(queryKeys.movies, answer);
      if (
        lastLiveMovieEnded !== null &&
        seenMovieEnded !== lastLiveMovieEnded &&
        recheckedMovieEnded !== lastLiveMovieEnded
      ) {
        recheckedMovieEnded = lastLiveMovieEnded;
        queueMicrotask(() => {
          if (session.isCurrent(startGen)) {
            void queryClient.invalidateQueries({ queryKey: queryKeys.movies, exact: true });
          }
        });
      }
      return answer;
    } catch (error: unknown) {
      if (!session.isCurrent(startGen)) {
        throw error;
      }
      const saved = newer();
      if (saved) {
        return saved;
      }
      throw error;
    }
  }

  function updateSignIns(authentication: Record<string, Record<string, unknown>>): void {
    signInsEpoch += 1;
    latestSignIns = authentication;
    queryClient.setQueryData<StatePayload | undefined>(queryKeys.state, (prev) =>
      prev ? { ...prev, authentication } : prev,
    );
  }

  async function saveConfig(
    config: ConfigSnapshot,
    unit: string | Record<string, unknown>,
    edits?: unknown,
    extra: Record<string, unknown> = {},
  ): Promise<ConfigSnapshot> {
    const startGen = session.getGeneration();
    const mySaveSeq = ++saveSeq;
    const saved = await session.http.saveConfig(config, unit, edits, extra);
    if (!session.isCurrent(startGen) || mySaveSeq < appliedSaveSeq) {
      return saved;
    }
    appliedSaveSeq = mySaveSeq;
    queryClient.setQueryData<StatePayload | undefined>(queryKeys.state, (prev) =>
      prev ? { ...prev, config: saved } : prev,
    );
    queryClient.setQueryData(queryKeys.config, (prev: unknown) =>
      isRecord(prev) ? { ...prev, config: saved } : prev,
    );
    void queryClient.cancelQueries({ queryKey: queryKeys.config, exact: true });
    void queryClient.invalidateQueries({ queryKey: ['home', 'calendar'], refetchType: 'none' });
    void queryClient.invalidateQueries({ queryKey: queryKeys.calendar, refetchType: 'none' });
    return saved;
  }

  // A restore replaces every setting, so saves and state answers from before it are out of date.
  function configRestored(): void {
    appliedSaveSeq = ++saveSeq;
    for (const hook of [...configRestoreHooks]) {
      try { hook(); } catch { /* keep restore atomic */ }
    }
    // Cancelled first: a refetch joins a first load still running instead of replacing it.
    void queryClient.cancelQueries({ queryKey: queryKeys.state, exact: true });
    void queryClient.invalidateQueries({ queryKey: queryKeys.state, exact: true });
    void queryClient.cancelQueries({ queryKey: queryKeys.config, exact: true });
    void queryClient.invalidateQueries({ queryKey: queryKeys.config, exact: true });
  }

  function registerResetHook(hook: () => void): () => void {
    resetHooks.add(hook);
    return () => {
      resetHooks.delete(hook);
    };
  }

  function registerConfigRestoreHook(hook: () => void): () => void {
    configRestoreHooks.add(hook);
    return () => {
      configRestoreHooks.delete(hook);
    };
  }

  async function resetSession(
    nextSession: SessionPayload | null = null,
    resetOptions: { preserveReturnTitle?: boolean } = {},
  ): Promise<void> {
    let preservedReturnTitle: string | null = null;
    if (resetOptions.preserveReturnTitle && typeof sessionStorage !== 'undefined') {
      try {
        preservedReturnTitle = sessionStorage.getItem(RETURN_TITLE_STORAGE_KEY);
      } catch {
        preservedReturnTitle = null;
      }
    }
    for (const hook of [...resetHooks]) {
      try {
        hook();
      } catch {
        // Keep session reset atomic even if a screen hook throws.
      }
    }
    signInLock.reset();
    saveSeq = 0;
    appliedSaveSeq = 0;
    moviesAsked = 0;
    moviesSaved = 0;
    signInsEpoch = 0;
    latestSignIns = null;
    resetLiveTrackers();
    cachedSyncState = sync.getState();
    await queryClient.cancelQueries();
    queryClient.clear();
    drafts.clearSetupDrafts();
    clearSessionStorageKeys();
    if (preservedReturnTitle !== null && typeof sessionStorage !== 'undefined') {
      try {
        sessionStorage.setItem(RETURN_TITLE_STORAGE_KEY, preservedReturnTitle);
      } catch {
        // Ignore storage write errors.
      }
    }
    if (nextSession !== null) {
      stampSessionStorageIdentity(nextSession);
    }
  }

  function checkSessionOnResume(): Promise<boolean> {
    if (disposed || session.getSnapshot().status !== 'app') {
      return Promise.resolve(false);
    }
    if (checkingResume !== null) {
      return checkingResume;
    }
    const startGen = session.getGeneration();
    const mySeq = ++resumeSeq;
    const promise = session.http
      .request('/api/session', {
        abortWithSession: false,
        validate: parseSessionPayload,
      })
      .then(
        (payload) => {
          if (disposed || mySeq !== resumeSeq || !session.isCurrent(startGen)) {
            return false;
          }
          const transitioned = session.reconcileSession(payload, {
            detectIdentityChange: true,
          });
          if (!transitioned) {
            verifySessionStorageIdentity(payload);
          }
          return transitioned;
        },
        () => false,
      )
      .finally(() => {
        if (checkingResume === promise) {
          checkingResume = null;
        }
      });
    checkingResume = promise;
    return promise;
  }

  const onVisibilityChange = () => {
    if (
      typeof document !== 'undefined' &&
      !document.hidden &&
      session.getSnapshot().status === 'app'
    ) {
      void checkSessionOnResume();
    }
  };

  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', onVisibilityChange);
  }

  return {
    session,
    http: session.http,
    queryClient,
    signInLock,
    drafts,
    live,
    sync,
    getLiveRunsSnapshot: () => cachedLiveRuns,
    getSyncSnapshot: () => cachedSyncState,
    fetchState,
    fetchMovies,
    invalidateQueries: (filters, invalidateOptions) =>
      invalidateQueriesSafely(queryClient, signInLock, filters, invalidateOptions),
    updateSignIns,
    saveConfig,
    configRestored,
    registerResetHook,
    registerConfigRestoreHook,
    resetSession,
    checkSessionOnResume,
    dispose(): void {
      if (disposed) {
        return;
      }
      disposed = true;
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisibilityChange);
      }
      sync.dispose();
      live.dispose();
      signInLock.reset();
      drafts.clearSetupDrafts();
      resetHooks.clear();
      configRestoreHooks.clear();
      session.dispose();
    },
  };
}

interface AppRuntimeContextValue {
  readonly runtime: AppRuntime;
  readonly sessionSnapshot: SessionSnapshot;
  readonly bootError: string | null;
  readonly retryBoot: () => void;
}

const AppRuntimeContext = createContext<AppRuntimeContextValue | null>(null);

export interface AppRuntimeProviderProps {
  runtime?: AppRuntime;
  autoBoot?: boolean;
  children: ReactNode;
}

export function AppRuntimeProvider({
  runtime: providedRuntime,
  autoBoot = true,
  children,
}: AppRuntimeProviderProps) {
  const [runtime] = useState<AppRuntime>(() => providedRuntime ?? createAppRuntime());
  const ownsRuntime = providedRuntime === undefined;

  const subscribeSession = useCallback(
    (onStoreChange: () => void) => runtime.session.subscribe(onStoreChange),
    [runtime],
  );
  const getSessionSnapshot = useCallback(
    () => runtime.session.getSnapshot(),
    [runtime],
  );

  const sessionSnapshot = useSyncExternalStore(
    subscribeSession,
    getSessionSnapshot,
    getSessionSnapshot,
  );

  const [bootError, setBootError] = useState<string | null>(null);
  const [bootAttempt, setBootAttempt] = useState(0);
  const prevSessionRef = useRef<{ status: SessionSnapshot['status']; generation: number }>({
    status: sessionSnapshot.status,
    generation: sessionSnapshot.generation,
  });

  const retryBoot = useCallback(() => {
    setBootError(null);
    setBootAttempt((n) => n + 1);
  }, []);

  useEffect(() => {
    if (!autoBoot) {
      return;
    }
    let cancelled = false;
    void runtime.session.loadSession().catch((caught: unknown) => {
      if (!cancelled) {
        setBootError(caught instanceof Error ? caught.message : String(caught));
      }
    });
    return () => {
      cancelled = true;
    };
  }, [autoBoot, bootAttempt, runtime]);

  useEffect(() => {
    const prev = prevSessionRef.current;
    if (
      prev.generation === sessionSnapshot.generation &&
      prev.status === sessionSnapshot.status
    ) {
      return;
    }
    prevSessionRef.current = {
      status: sessionSnapshot.status,
      generation: sessionSnapshot.generation,
    };

    if (sessionSnapshot.status === 'app') {
      if (prev.status === 'app') {
        void runtime.resetSession(sessionSnapshot.session);
      } else if (prev.status === 'loading' || sessionSnapshot.session !== null) {
        verifySessionStorageIdentity(sessionSnapshot.session);
      } else {
        void runtime.session.http
          .request('/api/session', {
            abortWithSession: false,
            validate: parseSessionPayload,
          })
          .then((payload) => {
            if (!runtime.session.reconcileSession(payload, { detectIdentityChange: false })) {
              stampSessionStorageIdentity(payload);
            }
          })
          .catch(() => {});
      }
    } else if (sessionSnapshot.status === 'signin' || sessionSnapshot.status === 'setup') {
      void runtime.resetSession(null, {
        preserveReturnTitle: sessionSnapshot.status === 'signin' && sessionSnapshot.expired,
      });
    }
  }, [runtime, sessionSnapshot]);

  const disposeTimerRef = useRef<number | null>(null);
  useEffect(() => {
    if (disposeTimerRef.current !== null) {
      window.clearTimeout(disposeTimerRef.current);
      disposeTimerRef.current = null;
    }
    return () => {
      if (ownsRuntime) {
        disposeTimerRef.current = window.setTimeout(() => {
          disposeTimerRef.current = null;
          runtime.dispose();
        }, 0);
      }
    };
  }, [ownsRuntime, runtime]);

  const value = useMemo(
    () => ({ runtime, sessionSnapshot, bootError, retryBoot }),
    [runtime, sessionSnapshot, bootError, retryBoot],
  );

  return (
    <AppRuntimeContext.Provider value={value}>
      <QueryClientProvider client={runtime.queryClient}>{children}</QueryClientProvider>
    </AppRuntimeContext.Provider>
  );
}

function useAppRuntimeContext(): AppRuntimeContextValue {
  const ctx = useContext(AppRuntimeContext);
  if (!ctx) {
    throw new Error('AppRuntime hooks must be used within AppRuntimeProvider');
  }
  return ctx;
}

export function useAppRuntime(): AppRuntime {
  return useAppRuntimeContext().runtime;
}

export interface UseSessionResult {
  readonly snapshot: SessionSnapshot;
  readonly bootError: string | null;
  readonly retryBoot: () => void;
  readonly login: (password: string) => Promise<boolean>;
  readonly signOut: () => Promise<SignOutResult>;
  readonly enterApp: (session?: SessionPayload | null) => void;
  readonly enterSetup: (session?: SessionPayload | null) => void;
  readonly enterSignIn: SessionController['enterSignIn'];
}

export function useSession(): UseSessionResult {
  const { runtime, sessionSnapshot, bootError, retryBoot } = useAppRuntimeContext();
  const login = useCallback((password: string) => runtime.session.login(password), [runtime]);
  const signOut = useCallback(() => runtime.session.signOut(), [runtime]);
  const enterApp = useCallback(
    (payload?: SessionPayload | null) => {
      runtime.session.enterApp(payload);
    },
    [runtime],
  );
  const enterSetup = useCallback(
    (payload?: SessionPayload | null) => {
      runtime.session.enterSetup(payload);
    },
    [runtime],
  );
  const enterSignIn = useCallback<SessionController['enterSignIn']>(
    (opts) => {
      runtime.session.enterSignIn(opts);
    },
    [runtime],
  );

  return {
    snapshot: sessionSnapshot,
    bootError,
    retryBoot,
    login,
    signOut,
    enterApp,
    enterSetup,
    enterSignIn,
  };
}

export function useAppState() {
  const { runtime, sessionSnapshot } = useAppRuntimeContext();
  // Read field by field: spreading the result would draw every reader again each time a refetch starts or ends.
  const { data, error, errorUpdatedAt, isError, refetch } = useQuery({
    ...stateQueryOptions(runtime.http),
    queryFn: ({ signal }) => runtime.fetchState(signal),
    staleTime: 0,
    refetchOnMount: 'always',
    enabled: sessionSnapshot.status === 'app',
  });
  const serviceNames = data?.service_names;

  const svc = useCallback(
    (tag: string): string => serviceNames?.[tag] ?? tag,
    [serviceNames],
  );

  const updateSignIns = useCallback(
    (authentication: Record<string, Record<string, unknown>>) => {
      runtime.updateSignIns(authentication);
    },
    [runtime],
  );

  const hasRadarr = Boolean(data?.config?.settings?.['radarr_url']);

  return {
    error,
    errorUpdatedAt,
    isError,
    refetch,
    state: data,
    svc,
    hasRadarr,
    updateSignIns,
  };
}

export function useCounts(): {
  counts: CountsPayload | null;
  askCounts: () => Promise<CountsPayload | null>;
} {
  const runtime = useAppRuntime();
  const subscribe = useCallback(
    (onStoreChange: () => void) => runtime.live.subscribeCounts(onStoreChange),
    [runtime],
  );
  const getSnapshot = useCallback(() => runtime.live.getCounts(), [runtime]);
  const counts = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const askCounts = useCallback(() => runtime.live.askCounts(), [runtime]);

  return {
    counts,
    askCounts,
  };
}

export function useLiveRuns(): LiveRunsState {
  return useLiveRunsValue(wholeLiveRuns);
}

const wholeLiveRuns = (state: LiveRunsState): LiveRunsState => state;

/** Draws again only when select's answer changes. Give back a number, a word or an object the state already holds. */
export function useLiveRunsValue<T>(select: (state: LiveRunsState) => T): T {
  const runtime = useAppRuntime();
  const subscribe = useCallback(
    (onStoreChange: () => void) => runtime.live.subscribe(onStoreChange),
    [runtime],
  );
  const getSnapshot = () => select(runtime.getLiveRunsSnapshot());
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

export function useLiveConnection(): LiveConnectionState {
  const runtime = useAppRuntime();
  const subscribe = useCallback(
    (onStoreChange: () => void) => runtime.live.subscribeConnection(onStoreChange),
    [runtime],
  );
  const getSnapshot = useCallback(() => runtime.live.getConnectionState(), [runtime]);
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

export interface UseSyncResult {
  readonly state: SyncState;
  readonly syncing: boolean;
  readonly synced: boolean;
  readonly error: string;
  readonly triggerSync: () => Promise<void>;
  readonly checkSync: () => Promise<void>;
  readonly clearError: () => void;
}

export function useSync(): UseSyncResult {
  const runtime = useAppRuntime();
  const subscribe = useCallback(
    (onStoreChange: () => void) => runtime.sync.onSync(onStoreChange),
    [runtime],
  );
  const getSnapshot = useCallback(() => runtime.getSyncSnapshot(), [runtime]);
  const state = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const triggerSync = useCallback(() => runtime.sync.triggerSync(), [runtime]);
  const checkSync = useCallback(() => runtime.sync.checkSync(), [runtime]);
  const clearError = useCallback(() => {
    runtime.sync.clearError();
  }, [runtime]);

  return {
    state,
    syncing: state.syncing,
    synced: state.synced,
    error: state.err,
    triggerSync,
    checkSync,
    clearError,
  };
}

export function useSignInLock(): SignInLock {
  return useAppRuntime().signInLock;
}

export function useSetupDrafts(): SetupDraftStore {
  return useAppRuntime().drafts;
}
