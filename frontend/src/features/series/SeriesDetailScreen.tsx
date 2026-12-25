import { useRouterState } from '@tanstack/react-router';
import { useEffect, useRef } from 'react';
import { HttpError } from '../../api/index';
import { useAppRuntime, useAppState } from '../../app/index';
import { queryKeys } from '../../query/index';
import { FailedScreen, Icon, Skeleton, say } from '../../ui/index';
import { SeriesEpisodesView } from './SeriesEpisodesView';
import { SeriesOverviewView } from './SeriesOverviewView';
import { asAppState, isManaged } from './seriesHelpers';

export interface SeriesDetailScreenProps {
  tvdb: string;
  view?: 'episodes' | 'setup';
}

export function SeriesDetailScreen({ tvdb, view }: SeriesDetailScreenProps) {
  const runtime = useAppRuntime();
  const isLeaving = useRouterState({
    select: (s) =>
      s.status === 'pending' && (s.resolvedLocation?.pathname ?? '') !== s.location.pathname,
  });
  const hadInflightStateOnMountRef = useRef(
    runtime.queryClient.getQueryState(queryKeys.state)?.fetchStatus === 'fetching',
  );
  const { state: rawState, isError: rawIsError, error, errorUpdatedAt, refetch } = useAppState();
  const isError = rawIsError && !isLeaving;
  const state = asAppState(rawState);
  const lastAnnouncedErrAtRef = useRef(0);

  // Announce background state refresh errors when cached state is already on screen.
  useEffect(() => {
    if (state && isError && errorUpdatedAt > lastAnnouncedErrAtRef.current) {
      lastAnnouncedErrAtRef.current = errorUpdatedAt;
      say(error instanceof Error ? error.message : String(error));
    }
  }, [state, isError, error, errorUpdatedAt]);

  // If navigating here while an older /api/state request is still in-flight (e.g. hung on #/series,
  // or a sibling screen's state refresh still running after a config change), cancel that older
  // query and start a fresh fetchState call through TanStack Query so the older answer cannot win.
  useEffect(() => {
    if (!hadInflightStateOnMountRef.current) {
      return;
    }
    hadInflightStateOnMountRef.current = false;
    void runtime.queryClient.cancelQueries(
      { queryKey: queryKeys.state, exact: true },
      { silent: true },
    );
    void refetch();
  }, [runtime, refetch]);

  const numericTvdb = Number(tvdb);
  const series = state?.series.find((s) => s.tvdbId === numericTvdb);

  if (!state && isError) {
    const status = error instanceof HttpError ? error.status : 0;
    const message = error instanceof Error ? error.message : String(error);
    return (
      <FailedScreen
        label="Series"
        title={status === 502 ? 'Can’t Reach Sonarr' : 'Can’t Load Series'}
        message={message}
        onRetry={() => {
          void refetch();
        }}
      />
    );
  }

  if (!state || (isLeaving && !series)) {
    if (view === 'episodes') {
      return (
        <>
          <div className="eptop">
            <div className="navrow">
              <a className="back" href={`#/series/${tvdb}`}>
                <Icon name="back" />
                Series
              </a>
            </div>
            <div className="titlebar">
              <h1 className="large" id="view-h" tabIndex={-1}>
                Episodes
              </h1>
            </div>
          </div>
          <div className="eplist">
            <div className="sec" aria-hidden="true">
              <i className="sk" />
            </div>
            <div className="eps" aria-hidden="true">
              {Array.from({ length: 6 }, (_, idx) => (
                <div className="ep" key={idx}>
                  <span />
                  <div className="thumb sk" />
                  <div>
                    <i className="sk sk-t" />
                    <i className="sk sk-s" />
                  </div>
                  <span />
                </div>
              ))}
            </div>
            <span className="sr" role="status">
              Loading episodes
            </span>
          </div>
          <div className="selbar material" role="toolbar" aria-label="Selection">
            <span className="sel-info">
              <span data-count="" role="status">
                Select Episodes
              </span>
              <span className="sel-spans num" data-spans="" hidden />
            </span>
            <span className="sel-acts">
              <button className="btn primary" type="button" data-get="" disabled>
                <Icon name="down" />
                Download
              </button>
              <button className="btn" type="button" data-tracks="" disabled>
                Choose Tracks
              </button>
              <button
                className="btn sm"
                type="button"
                data-clear-sel=""
                aria-label="Clear selection"
                hidden
              >
                Clear
              </button>
            </span>
          </div>
        </>
      );
    }

    return (
      <>
        <h1 className="sr" id="view-h" tabIndex={-1}>
          Series
        </h1>
        <div className="sk feature-sk" aria-hidden="true" />
        <div className="sec" aria-hidden="true">
          <i className="sk" />
        </div>
        <Skeleton rows={3} />
      </>
    );
  }

  if (!series) {
    return (
      <FailedScreen
        label="Series"
        title="Can’t Find This Series"
        message="Sonarr doesn’t list it any more."
        onRetry={() => {
          void refetch();
        }}
      />
    );
  }

  const seriesConfig = state.config.series?.[tvdb];

  if (view === 'episodes' && seriesConfig && isManaged(seriesConfig)) {
    return (
      <SeriesEpisodesView
        key={`episodes-${tvdb}`}
        series={series}
        config={seriesConfig}
      />
    );
  }

  return (
    <SeriesOverviewView
      key={`overview-${tvdb}`}
      state={state}
      series={series}
      config={seriesConfig}
      focusServices={view === 'setup'}
    />
  );
}
