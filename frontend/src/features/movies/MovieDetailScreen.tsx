import { useMutation, useQuery } from '@tanstack/react-query';
import { Button, Card } from '../../ui/journeys/Board';
import '../../styles/title-details.css';
import { MonitorButton } from '../../ui/journeys/MonitorButton';
import { TrackReview, type Tracks } from '../../ui/journeys/TrackReview';
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type SyntheticEvent,
} from 'react';
import { HttpError } from '../../api/index';
import { useAppRuntime, useAppState, useNavigation } from '../../app/index';
import { moviesQueryOptions, queryKeys } from '../../query/index';
import {
  ServiceOfferList,
  buildServiceOfferItems,
  formatDiskPills,
  offerActionLabel,
  type ServiceOfferActionKind,
  type ServiceOfferInput,
} from '../../ui/AvailabilityParts';
import {
  Banner,
  DecisionView,
  DetailPoster,
  EmptyState,
  FailedScreen,
  Icon,
  Skeleton,
  day,
  displayServiceName,
  qualityName,
  say,
  seat,
  unseatFrom,
  when,
} from '../../ui/index';
import { closeNativeDialog, openNativeDialog } from '../library/libraryState';
import { asAppState } from '../series/seriesHelpers';
import {
  UNSEARCHED_FILE,
  asMoviesPayload,
  displayTag,
  isUpgradeHit,
  searchCoversFile,
  searchedAnotherFile,
  statusWord,
  suggestionHit,
  type MovieItem,
  type MovieSearchInfo,
  type MovieSearchMatch,
  type MovieSetup,
} from './movieHelpers';

export interface MovieDetailScreenProps {
  tmdb: string;
}

interface PendingMovieAction {
  readonly fileId: number | null;
  readonly key: string;
  readonly hit: MovieSearchMatch;
  readonly kind: ServiceOfferActionKind;
}

function formatCalendarDate(raw: string): string {
  const dateOnly = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw);
  const parsed = dateOnly
    ? new Date(Number(dateOnly[1]), Number(dateOnly[2]) - 1, Number(dateOnly[3]))
    : new Date(raw);
  if (!Number.isFinite(parsed.getTime())) {
    return raw;
  }
  return day(parsed, { day: 'numeric', month: 'short', year: 'numeric' });
}

function preferredReleaseDate(movie: MovieItem): string | null {
  return movie.digitalRelease || movie.physicalRelease || movie.inCinemas || null;
}

function NoRadarrDetailView() {
  return (
    <>
      <div className="titlebar">
        <h1 className="large" id="view-h" tabIndex={-1}>
          Movies
        </h1>
      </div>
      <EmptyState
        icon="play"
        title="Radarr Isn’t Set Up"
        action={
          <a className="btn primary" href="#/settings/connections">
            Set Up Radarr
          </a>
        }
      />
    </>
  );
}

export function MovieDetailScreen({ tmdb }: MovieDetailScreenProps) {
  const runtime = useAppRuntime();
  const { state: rawState, svc } = useAppState();
  const { setActiveTitleLabel, goBackTo } = useNavigation();
  const state = asAppState(rawState);

  const numericTmdb = Number(tmdb);
  const moviesQuery = useQuery({
    ...moviesQueryOptions(runtime.http),
    queryFn: () => runtime.fetchMovies(),
  });
  const payload = asMoviesPayload(moviesQuery.data);
  const radarrConfigured = payload ? payload.radarr : true;
  const movie = payload?.radarr
    ? (payload.movies.find((x) => x.tmdbId === numericTmdb) ?? null)
    : null;
  const notFound = Boolean(payload?.radarr && !movie);
  const loadError = !payload && moviesQuery.error instanceof Error ? moviesQuery.error : null;

  const [ladderValue, setLadderValue] = useState<string>(() => movie?.setup?.ladder ?? '');
  const [formDirty, setFormDirty] = useState(false);
  const [errorSlot, setErrorSlot] = useState<{
    where: 'hero' | 'found' | 'setup';
    message: string;
  } | null>(null);
  const [pendingAction, setPendingAction] = useState<PendingMovieAction | null>(null);

  const formRef = useRef<HTMLFormElement | null>(null);
  const previewDialogRef = useRef<HTMLDialogElement | null>(null);
  const formDirtyRef = useRef(formDirty);
  const forceSyncDraftRef = useRef(false);
  useEffect(() => {
    formDirtyRef.current = formDirty;
  }, [formDirty]);

  const refreshMovies = (forceRefresh = false) => {
    if (forceRefresh) {
      void runtime.fetchMovies(true).catch(() => {});
    } else {
      void runtime.invalidateQueries({ queryKey: queryKeys.movies, exact: true });
    }
  };

  const serverLadder = movie?.setup?.ladder ?? '';
  useEffect(() => {
    if (!movie) return;
    const force = forceSyncDraftRef.current;
    const hold =
      formDirtyRef.current || (!force && Boolean(formRef.current?.matches(':focus-within')));
    if (!hold) {
      forceSyncDraftRef.current = false;
      setLadderValue(serverLadder);
      setFormDirty(false);
    }
  }, [movie, serverLadder, moviesQuery.dataUpdatedAt]);

  useEffect(() => {
    if (moviesQuery.error) {
      forceSyncDraftRef.current = false;
    }
  }, [moviesQuery.error, moviesQuery.errorUpdatedAt]);

  const downloadMutation = useMutation<
    unknown,
    Error,
    { key: string; where: 'hero' | 'found'; tmdbId: number; title: string; retry: boolean; body: Record<string, unknown> }
  >({
    mutationFn: ({ tmdbId, body }) =>
      runtime.http.request(`/api/movies/${String(tmdbId)}/download`, { method: 'POST', body }),
    onSuccess: (_answer, vars) => {
      say(`${vars.title} ${vars.retry ? 'handed to Radarr' : 'queued'}`);
      refreshMovies(false);
    },
    onError: (caught, vars) => {
      setErrorSlot({ where: vars.where, message: caught.message });
      if (caught instanceof HttpError && caught.status === 409) refreshMovies(true);
    },
  });

  const searchMutation = useMutation<MovieSearchInfo | null, Error, MovieItem>({
    mutationFn: (target) =>
      runtime.http.request<MovieSearchInfo | null>(`/api/movies/${String(target.tmdbId)}/search`, {
        method: 'POST',
        body: {},
      }),
    onSuccess: (answer, target) => {
      const matches = answer?.matches ?? [];
      say(
        matches.length
          ? `Found on ${String(matches.length)} service${matches.length === 1 ? '' : 's'}`
          : 'Not found',
      );
      refreshMovies(searchedAnotherFile(answer, target));
    },
    onError: (caught) => {
      setErrorSlot({ where: 'found', message: caught.message });
      if (caught instanceof HttpError && caught.status === 409) refreshMovies(true);
    },
  });

  const savePrefsMutation = useMutation<MovieSetup, Error, { tmdbId: number; ladder: string }>({
    mutationFn: ({ tmdbId, ladder }) =>
      runtime.http.request<MovieSetup>(`/api/movies/${String(tmdbId)}`, {
        method: 'PUT',
        body: { ladder },
      }),
    onSuccess: (saved, vars) => {
      forceSyncDraftRef.current = true;
      formDirtyRef.current = false;
      setFormDirty(false);
      setLadderValue(saved.ladder ?? vars.ladder);
      say('Saved');
      refreshMovies(false);
      void runtime.invalidateQueries({ queryKey: queryKeys.config, exact: true });
    },
    onError: (caught) => {
      setErrorSlot({ where: 'setup', message: caught.message });
      if (caught instanceof HttpError && caught.status === 409) refreshMovies(true);
    },
  });

  const busyAction = downloadMutation.isPending
    ? downloadMutation.variables.key
    : searchMutation.isPending
      ? 'search'
      : savePrefsMutation.isPending
        ? 'save'
        : null;

  useEffect(() => {
    if (movie?.title) {
      setActiveTitleLabel(movie.title);
    }
  }, [movie?.title, setActiveTitleLabel]);

  const closePreview = () => {
    setPendingAction(null);
  };

  useLayoutEffect(() => {
    const dialog = previewDialogRef.current;
    if (!dialog) {
      return undefined;
    }
    if (!pendingAction) {
      unseatFrom(dialog);
      closeNativeDialog(dialog);
      seat();
      return undefined;
    }
    const returnFocus =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    openNativeDialog(dialog);
    seat();
    const onCancel = (event: Event) => {
      event.preventDefault();
      setPendingAction(null);
    };
    dialog.addEventListener('cancel', onCancel);
    return () => {
      dialog.removeEventListener('cancel', onCancel);
      unseatFrom(dialog);
      closeNativeDialog(dialog);
      seat();
      if (returnFocus?.isConnected) {
        queueMicrotask(() => {
          if (returnFocus.isConnected) {
            returnFocus.focus({ preventScroll: true });
          }
        });
      }
    };
  }, [pendingAction]);

  const imported = movie?.status === 'imported';
  const diskPills = useMemo(() => formatDiskPills(movie?.file), [movie?.file]);

  if (!radarrConfigured) {
    return <NoRadarrDetailView />;
  }

  if (!movie && loadError) {
    const status = loadError instanceof HttpError ? loadError.status : 0;
    return (
      <FailedScreen
        label="Movies"
        title={status === 502 ? 'Can’t Reach Radarr' : 'Can’t Load Movies'}
        message={loadError.message}
        onRetry={() => {
          void moviesQuery.refetch();
        }}
      />
    );
  }

  if (notFound) {
    return (
      <FailedScreen
        label="Movies"
        title="Can’t Find This Movie"
        message="Radarr doesn’t list it any more."
        onRetry={() => {
          void moviesQuery.refetch();
        }}
      />
    );
  }

  if (!movie) {
    return (
      <>
        <h1 className="sr" id="view-h" tabIndex={-1}>
          Movies
        </h1>
        <div className="sk feature-sk" aria-hidden="true" />
        <Skeleton rows={3} />
      </>
    );
  }

  const retry = movie.status !== 'downloading' && Boolean(movie.waiting);
  const ladders: Array<[string, string]> = [
    ['', 'Default'],
    ['off', 'Off'],
    ...(state?.config.quality_ladders ?? []).map((l): [string, string] => [l.name, l.name]),
  ];

  const triggerDownload = (
    key: string,
    where: 'hero' | 'found',
    hit: MovieSearchMatch | undefined,
    tracks?: Tracks,
    fileId?: number | null,
  ) => {
    if (busyAction !== null) return;
    setErrorSlot(null);
    const body: Record<string, unknown> = {
      ...(hit
        ? {
            service: hit.service,
            title: hit.title,
            ...(hit.catalog ? { catalog: hit.catalog } : {}),
            ...(hit.track_stamp ? { track_stamp: hit.track_stamp } : {}),
            ...(hit.decision?.stamp !== undefined ? { profile_stamp: hit.decision.stamp } : {}),
            ...(fileId ? { movieFileId: hit.decision?.movieFileId ?? movie.search?.movie_file_id } : {}),
            ...(tracks?.audio || tracks?.subtitles ? { tracks: {
              ...(tracks.audio ? { audio: tracks.audio } : {}),
              ...(tracks.subtitles ? { subtitles: tracks.subtitles } : {}),
            } } : {}),
            ...(isUpgradeHit(hit) ? { profile_upgrade: true } : {}),
          }
        : imported
          ? { retry: true, movieFileId: movie.movieFileId }
          : {}),
      ...(imported ? { replace: true } : {}),
    };
    downloadMutation.mutate({ key, where, tmdbId: movie.tmdbId, title: movie.title, retry, body });
  };

  const handleSearch = () => {
    if (busyAction !== null) return;
    setErrorSlot(null);
    searchMutation.mutate(movie);
  };

  const handleSavePrefs = (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busyAction !== null) return;
    setErrorSlot(null);
    savePrefsMutation.mutate({ tmdbId: movie.tmdbId, ladder: ladderValue });
  };

  const handleBackClick = (event: SyntheticEvent<HTMLAnchorElement>) => {
    event.preventDefault();
    goBackTo('/movies');
  };

  const search = movie.search;
  const covered = searchCoversFile(movie);
  const recommended = search
    ? imported
      ? suggestionHit(search)
      : search.matches.find((h) => Boolean(h.ladder_fit))
    : undefined;

  const returnHash = `#/movies/${String(movie.tmdbId)}`;
  const movieOffers: ServiceOfferInput[] = (search?.matches ?? []).map((h, i) => {
    const tag = displayTag(h);
    const actionKey = `get-${String(i)}`;
    const retryCheck = !h.ladder_fit && !!h.track_error && !h.track_error.startsWith('Outside quality ladder ');
    const extraContent = h.track_error ? null : h.decision ? (
      <DecisionView
        decision={h.decision}
        recommended={h === recommended}
        resolveServiceName={svc}
      />
    ) : h.step_label ? (
      <span className="detail-pill">
        {`Step ${String(h.ladder_step ?? '')}: ${qualityName(h.step_label)}`}
      </span>
    ) : !h.ladder_fit && search?.ladder_name ? (
      <span className="detail-pill">
        {`Outside quality ladder ${search.ladder_name}`}
      </span>
    ) : null;
    return {
      key: `${tag}-${String(i)}`, tag: h.service, displayTag: tag, quality: h.quality, height: h.height,
      tracks: h, errorText: h.track_error ?? null, extraContent, isUpgrade: isUpgradeHit(h),
      disabled: !h.ladder_fit, busy: busyAction === actionKey, retry: retryCheck,
      onAction: ({ kind }) => {
        setPendingAction({ key: actionKey, hit: h, kind, fileId: movie.movieFileId ?? null });
      },
    };
  });
  const offerItems = buildServiceOfferItems({
    offers: movieOffers, failures: search?.failures, hasFile: imported, hasFileId: Boolean(movie.movieFileId),
    actionsDisabled: busyAction !== null || movie.status === 'downloading' || Boolean(movie.waiting) || !covered,
    retryDisabled: busyAction !== null, authentication: state?.authentication, returnHash, resolveServiceName: svc,
  });

  const bestDate = preferredReleaseDate(movie);
  const subtitle = bestDate
    ? formatCalendarDate(bestDate)
    : movie.year
      ? String(movie.year)
      : '';

  const previewTargetQuality = pendingAction
    ? qualityName(
        pendingAction.hit.quality ??
          (pendingAction.hit.height ? `${String(pendingAction.hit.height)}p` : ''),
      )
    : '';
  const previewServiceName = pendingAction
    ? displayServiceName(displayTag(pendingAction.hit), svc)
    : '';
  const previewDiffLine = pendingAction
    ? imported
      ? `Replace ${diskPills.summary || 'file on disk'} with ${previewTargetQuality || previewServiceName}`
      : `Download ${previewTargetQuality || previewServiceName}`
    : '';

  return (
    <div className="board-screen title-detail">
      <div className="detail-nav">
        <a className="back" href="#/movies" onClick={handleBackClick}>
          <Icon name="back" />
          <span><span className="sr">Back to </span>Movies</span>
        </a>
        <MonitorButton key={movie.tmdbId} url={`/api/movies/${String(movie.tmdbId)}/monitored`} id={movie.id}
          monitored={movie.monitored} refresh={() => { refreshMovies(false); }} />
      </div>

      <DetailPoster src={movie.poster} title={movie.title} titleId={movie.tmdbId} />
      <section className="detail-head" aria-labelledby="view-h">
        <div className="detail-head-body">
          <h1 id="view-h" tabIndex={-1}>
            {movie.title}
          </h1>
          {subtitle && (
            <p className="detail-meta">
              {bestDate && <span className="sr">Release Date · </span>}
              {subtitle}
            </p>
          )}
          <div className="detail-pills">
            {imported ? (
              <>
                <span className="detail-pill good">On disk</span>
                {diskPills.video ? <span className="detail-pill">{diskPills.video}</span> : null}
                {diskPills.audio ? <span className="detail-pill">{diskPills.audio}</span> : null}
                {diskPills.size ? <span className="detail-pill">{diskPills.size}</span> : null}
              </>
            ) : movie.status === 'downloading' ? (
              <span className="detail-pill">Downloading</span>
            ) : (
              <span className={movie.why ? 'detail-pill bad' : 'detail-pill warn'}>
                {statusWord(movie)}
              </span>
            )}
          </div>
          {movie.status === 'downloading' || retry ? (
            <div className="detail-head-actions">
              {movie.status === 'downloading' ? (
                <a className="btn sm" href="#/downloads">
                  Open Downloads
                </a>
              ) : null}
              {retry ? (
                <button
                  className="btn sm primary"
                  type="button"
                  data-dl=""
                  aria-busy={busyAction === 'dl-hero' ? 'true' : undefined}
                  aria-label={busyAction === 'dl-hero' ? 'Importing' : undefined}
                  onClick={() => {
                    triggerDownload('dl-hero', 'hero', undefined);
                  }}
                >
                  {busyAction === 'dl-hero' ? (
                    <span className="spin" />
                  ) : (
                    <>
                      <Icon name="retry" />
                      Retry Import
                    </>
                  )}
                </button>
              ) : null}
            </div>
          ) : null}
          {movie.overview ? <p className="detail-overview clamp3">{movie.overview}</p> : null}
        </div>
      </section>

      <div className="detail-content">
        {errorSlot?.where === 'hero' ? (
          <p className="fnote bad" data-err="" role="alert">
            <Icon name="alert" />
            {errorSlot.message}
          </p>
        ) : null}

        {movie.why ? (
          <Banner
            tone="bad"
            icon="bang"
            title={movie.waiting ? 'Last Import Failed' : 'Last Download Failed'}
            text={movie.why}
          />
        ) : null}

        <section data-found="" aria-labelledby="mv-found">
          <div className="sec">
            <h2 id="mv-found">Available On</h2>
            <Button
              variant="ghost"
              data-search=""
              aria-busy={busyAction === 'search' ? 'true' : undefined}
              aria-label={busyAction === 'search' ? 'Checking' : search ? 'Check Again' : 'Search Services'}
              onClick={handleSearch}
            >
              {busyAction === 'search' ? <span className="spin" /> : search ? (
                <><Icon name="retry" /> Check Again</>
              ) : <Icon name="search" />}
            </Button>
          </div>

          {search ? (
            offerItems.length > 0 ? (
              <ServiceOfferList items={offerItems} variant="cards" resolveServiceName={svc} onRetry={handleSearch} />
            ) : search.searched.length > 0 ? (
              <EmptyState icon="tray" title="Not Found on Configured Services" />
            ) : (
              <EmptyState
                icon="key"
                title="No Services to Search"
                action={
                  <a className="btn primary" href="#/services">
                    Connect a Service
                  </a>
                }
              />
            )
          ) : (
            <EmptyState
              icon="clock"
              title="Not Checked Yet"
              text="Check your connected services to see available versions."
            />
          )}

          {errorSlot?.where === 'found' ? (
            <div className="fnote bad" data-err="">
              <Icon name="alert" />
              <span role="alert">{errorSlot.message}</span>
              <button type="button" className="btn sm" onClick={handleSearch} disabled={busyAction !== null}>Review again</button>
            </div>
          ) : covered ? null : (
            <p className="fnote">{UNSEARCHED_FILE}</p>
          )}

          {search && search.searched.length > 0 ? (
            <p className="fnote">
              {`Searched ${String(search.searched.length)} service${
                search.searched.length === 1 ? '' : 's'
              } · ${when(search.searched_at * 1000)}`}
            </p>
          ) : null}
        </section>

        <section aria-labelledby="mv-dates">
          <div className="sec">
            <h2 id="mv-dates">Release Dates</h2>
          </div>
          <Card className="movie-dates">
            {(
              [
                ['Digital', movie.digitalRelease],
                ['Physical', movie.physicalRelease],
                ['Theatrical', movie.inCinemas],
              ] as const
            ).map(([label, dateStr]) => (
              <div className="cell" key={label}>
                <span>{label}</span>{' '}
                <span className="trail num">
                  {dateStr ? formatCalendarDate(dateStr) : 'Unknown'}
                </span>
              </div>
            ))}
          </Card>
        </section>

        <form ref={formRef} data-setup="" noValidate onSubmit={handleSavePrefs}>
          <div className="sec">
            <h2 id="mv-setup">Preferences</h2>
          </div>
          <Card>
            <div className="movie-prefs" role="group" aria-labelledby="mv-setup">
              <label htmlFor="mv-ladder">Quality</label>
              <select
                className="board-select"
                id="mv-ladder"
                name="ladder"
                value={ladderValue}
                onChange={(event) => {
                  forceSyncDraftRef.current = false;
                  formDirtyRef.current = true;
                  setLadderValue(event.target.value);
                  setFormDirty(true);
                }}
              >
                {ladders.map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
              <Button
                variant="secondary"
                type="submit"
                aria-busy={busyAction === 'save' || undefined}
                aria-label={busyAction === 'save' ? 'Saving' : undefined}
              >
                {busyAction === 'save' ? <span className="spin" /> : 'Save'}
              </Button>
            </div>
          </Card>
          {errorSlot?.where === 'setup' ? (
            <p className="fnote bad" data-err="" role="alert">
              <Icon name="alert" />
              {errorSlot.message}
            </p>
          ) : null}
        </form>
      </div>

      <dialog
        ref={previewDialogRef}
        className="detail-dialog"
        aria-labelledby="mv-preview-title"
        onClick={(event) => {
          if (event.target === previewDialogRef.current) {
            closePreview();
          }
        }}
      >
        {pendingAction ? (
          <TrackReview title={movie.title} titleId="mv-preview-title" choices={pendingAction.hit}
            service={[previewServiceName, previewTargetQuality].filter(Boolean).join(' · ')}
            action={offerActionLabel(pendingAction.kind)} confirmAttr="data-confirm-download"
            review={<><p>{previewDiffLine}</p><small>{pendingAction.hit.decision?.comparison?.reason}</small></>}
            onBack={closePreview} onClose={closePreview} onQueue={(tracks) => {
              closePreview();
              if (pendingAction.fileId !== (movie.movieFileId ?? null) || movie.status === 'downloading' || movie.waiting) {
                setErrorSlot({ where: 'found', message: 'This movie changed. Review it again.' });
                return;
              }
              triggerDownload(pendingAction.key, 'found', pendingAction.hit, tracks, pendingAction.fileId);
            }} />
        ) : null}
      </dialog>
    </div>
  );
}
