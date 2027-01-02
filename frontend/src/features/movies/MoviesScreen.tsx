import { useMutation, useQuery } from '@tanstack/react-query';
import { useRouter } from '@tanstack/react-router';
import { useCallback, useMemo, useRef, useState } from 'react';
import { HttpError } from '../../api/index';
import { useAppRuntime, useAppState } from '../../app/index';
import { moviesQueryOptions, queryKeys, unlessAskedAhead } from '../../query/index';
import {
  EmptyState,
  FailedScreen,
  Skeleton,
  day,
  displayServiceName,
  displayServiceTag,
  plural,
  qualityName,
  resolutionOf,
  say,
} from '../../ui/index';
import {
  BatchReviewDialog,
  LibraryContextMenu,
  LibraryHeader,
  LibraryItem,
  LibraryToolbar,
  MOVIES_STORAGE_KEY,
  MOVIE_STATUS_OPTIONS,
  QuickPickerDialog,
  SortFilterDialog,
  buildActiveFilterChips,
  parseReleaseTimestamp,
  parseReleaseYear,
  sortServiceTagsAlphabetically,
  useLibraryController,
  type BatchReviewItem,
  type LibrarySortableItem,
  type MovieStatusFilter,
  type QuickPickerTarget,
} from '../library/index';
import { MovieDetailScreen } from './MovieDetailScreen';
import {
  asMoviesPayload,
  bestHit,
  parseMovieReleaseDate,
  isUpgradeHit,
  searchCoversFile,
  statusWord,
  type MovieItem,
} from './movieHelpers';

export interface MoviesScreenProps {
  tmdb?: string;
}

const VALID_MOVIE_STATUSES: readonly string[] = MOVIE_STATUS_OPTIONS.map((o) => o.value);

function formatMovieDate(movie: MovieItem): string {
  const raw = movie.digitalRelease || movie.physicalRelease || movie.inCinemas;
  if (raw) {
    const parsed = parseMovieReleaseDate(raw);
    if (Number.isFinite(parsed.getTime())) {
      return day(parsed, { day: 'numeric', month: 'short', year: 'numeric' });
    }
  }
  return movie.year ? String(movie.year) : '—';
}

interface MovieStatusBadge {
  readonly label: string;
  readonly tone: 'default' | 'ok' | 'warn' | 'bad';
  readonly rank: number;
  readonly hasUpgrade: boolean;
}

function movieStatusSummary(movie: MovieItem): MovieStatusBadge {
  const hit = bestHit(movie);
  const upgrade = isUpgradeHit(hit);
  if (movie.why && movie.status === 'missing') {
    return { label: 'Failed', tone: 'bad', rank: 0, hasUpgrade: false };
  }
  if (movie.status === 'downloading') {
    return { label: 'Downloading', tone: 'ok', rank: 2, hasUpgrade: false };
  }
  if (movie.status === 'imported') {
    const height = movie.file?.height ?? null;
    const baseRes =
      height != null && height > 0
        ? height >= 2160
          ? '4K'
          : `${String(height)}p`
        : resolutionOf(movie.file?.video);
    const label = baseRes || 'On disk';
    return {
      label: upgrade ? `${label} · Upgrade` : label,
      tone: 'ok',
      rank: upgrade ? 3 : 5,
      hasUpgrade: upgrade,
    };
  }
  return { label: 'Missing', tone: 'warn', rank: 1, hasUpgrade: false };
}

interface MovieLibraryRecord extends LibrarySortableItem {
  readonly movie: MovieItem;
  readonly badge: MovieStatusBadge;
  readonly dateLabel: string;
}

function NoRadarrView({ hasRadarr }: { readonly hasRadarr: boolean }) {
  return (
    <div className="lib-root">
      <LibraryHeader activeTab="movies" hasRadarr={hasRadarr} />
      <EmptyState
        icon="play"
        title="Radarr Isn’t Set Up"
        action={
          <a className="btn primary" href="#/settings/connections">
            Set Up Radarr
          </a>
        }
      />
    </div>
  );
}

function MoviesShelfView() {
  const router = useRouter();
  const runtime = useAppRuntime();
  const { svc, hasRadarr } = useAppState();

  const [pickerTmdb, setPickerTmdb] = useState<number | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  const moviesQuery = useQuery({
    ...moviesQueryOptions(runtime.http),
    queryFn: () => runtime.fetchMovies(),
    refetchOnMount: unlessAskedAhead(runtime.queryClient),
  });
  const payload = asMoviesPayload(moviesQuery.data) ?? null;
  const loadError = moviesQuery.error instanceof Error ? moviesQuery.error : null;

  const movies = payload?.radarr ? payload.movies : null;

  const resolveDisplayName = useCallback((tag: string) => displayServiceName(tag, svc), [svc]);

  const records = useMemo<MovieLibraryRecord[]>(() => {
    if (!movies) {
      return [];
    }
    return movies.map((m, idx) => {
      const matchTags = sortServiceTagsAlphabetically(
        (m.search?.matches ?? []).map((hit) => displayServiceTag(hit)),
        resolveDisplayName,
      );
      const badge = movieStatusSummary(m);
      const dateLabel = formatMovieDate(m);
      const releaseYear =
        parseReleaseYear(m.digitalRelease) ??
        parseReleaseYear(m.physicalRelease) ??
        parseReleaseYear(m.inCinemas) ??
        parseReleaseYear(m.year);
      const releaseTimestamp = parseReleaseTimestamp([
        m.digitalRelease,
        m.physicalRelease,
        m.inCinemas,
        m.year,
      ]);

      return {
        key: String(m.tmdbId),
        title: m.title,
        searchText: [m.title, m.year != null ? String(m.year) : '']
          .join(' ')
          .toLocaleLowerCase(),
        services: matchTags,
        releaseYear,
        releaseTimestamp,
        addedOrder: idx,
        statusRank: badge.rank,
        matchesStatus: (statusKey: string) => {
          const st = statusKey as MovieStatusFilter;
          if (!st) {
            return true;
          }
          if (st === 'upgrades') {
            return badge.hasUpgrade;
          }
          return m.status === st;
        },
        movie: m,
        badge,
        dateLabel,
      };
    });
  }, [movies, resolveDisplayName]);

  const recordByKey = useMemo(
    () => new Map<string, MovieLibraryRecord>(records.map((r) => [r.key, r])),
    [records],
  );

  const serviceOptions = useMemo(() => {
    const tags = records.flatMap((r) => r.services);
    return sortServiceTagsAlphabetically(tags, resolveDisplayName).map((tag) => ({
      value: tag,
      label: resolveDisplayName(tag),
    }));
  }, [records, resolveDisplayName]);

  const getTitleByKey = useCallback(
    (key: string) => recordByKey.get(key)?.title,
    [recordByKey],
  );

  const openDetailsByKey = useCallback(
    (key: string) => {
      void router.navigate({ to: `/movies/${key}`, viewTransition: true });
    },
    [router],
  );

  const openPickerByKey = useCallback((key: string) => {
    const id = Number(key);
    if (Number.isFinite(id)) {
      setPickerTmdb(id);
    }
  }, []);

  const controller = useLibraryController({
    kind: 'movies',
    routePath: '/movies',
    storageKey: MOVIES_STORAGE_KEY,
    validStatuses: VALID_MOVIE_STATUSES,
    ready: movies !== null,
    records,
    serviceOptions,
    rootRef,
    listRef,
    searchInputRef,
    getTitleByKey,
    onOpenDetails: openDetailsByKey,
    onOpenQuickPicker: openPickerByKey,
  });

  const { criteria, visibleRecords } = controller;

  const activeChips = useMemo(
    () =>
      buildActiveFilterChips(criteria, {
        statusOptions: MOVIE_STATUS_OPTIONS,
        resolveServiceName: resolveDisplayName,
      }),
    [criteria, resolveDisplayName],
  );

  const batchItems = useMemo<BatchReviewItem[]>(() => {
    const out: BatchReviewItem[] = [];
    for (const key of controller.selectedIds) {
      const rec = recordByKey.get(key);
      if (!rec) {
        continue;
      }
      const hit = bestHit(rec.movie);
      const downloading = rec.movie.status === 'downloading';
      const actionable = Boolean(hit) && !downloading;
      const qual = hit
        ? qualityName(hit.quality) || (hit.height ? `${String(hit.height)}p` : '')
        : '';
      const targetSummary = downloading
        ? 'Already downloading'
        : hit
          ? [displayServiceName(displayServiceTag(hit), svc), qual].filter(Boolean).join(' · ')
          : searchCoversFile(rec.movie)
            ? 'Check availability first'
            : 'Check availability for this file first';

      out.push({
        key: rec.key,
        title: rec.title,
        currentStatus: statusWord(rec.movie),
        targetSummary,
        actionable,
      });
    }
    return out;
  }, [controller.selectedIds, recordByKey, svc]);

  const batchDownloadMutation = useMutation<number, Error, readonly BatchReviewItem[]>({
    mutationFn: async (items) => {
      let queuedCount = 0;
      for (const item of items) {
        const rec = recordByKey.get(item.key);
        if (!rec) continue;
        const hit = bestHit(rec.movie);
        if (!hit || rec.movie.status === 'downloading') continue;
        const imported = rec.movie.status === 'imported';
        const body: Record<string, unknown> = {
          service: hit.service,
          title: hit.title,
          ...(hit.catalog ? { catalog: hit.catalog } : {}),
          ...(hit.track_stamp ? { track_stamp: hit.track_stamp } : {}),
          ...(hit.decision?.stamp !== undefined ? { profile_stamp: hit.decision.stamp } : {}),
          ...(imported
            ? { replace: true, movieFileId: hit.decision?.movieFileId ?? rec.movie.search?.movie_file_id }
            : {}),
          ...(isUpgradeHit(hit) ? { profile_upgrade: true } : {}),
        };
        await runtime.http.request(`/api/movies/${String(rec.movie.tmdbId)}/download`, {
          method: 'POST',
          body,
        });
        queuedCount += 1;
      }
      return queuedCount;
    },
    onSuccess: (queuedCount) => {
      controller.clearSelection();
      void runtime.invalidateQueries({ queryKey: queryKeys.movies, exact: true });
      say(
        queuedCount > 0
          ? `Queued ${plural(queuedCount, 'movie', 'movies')}`
          : 'No movies queued',
      );
    },
  });

  const handleQueueBatch = useCallback(
    async (items: readonly BatchReviewItem[]) => {
      await batchDownloadMutation.mutateAsync(items);
    },
    [batchDownloadMutation],
  );

  const pickerTarget = useMemo<QuickPickerTarget | null>(() => {
    if (pickerTmdb === null) {
      return null;
    }
    const rec = recordByKey.get(String(pickerTmdb));
    if (!rec) {
      return null;
    }
    return {
      kind: 'movie',
      movie: rec.movie,
    };
  }, [pickerTmdb, recordByKey]);

  const showSelectionControls = controller.selecting || controller.selectedIds.size > 0;
  const { handleOpenTitleAnchor } = controller;
  const openFromShelf = useCallback(
    (key: string) => {
      handleOpenTitleAnchor(key);
      openDetailsByKey(key);
    },
    [handleOpenTitleAnchor, openDetailsByKey],
  );

  if (payload && !payload.radarr) {
    return <NoRadarrView hasRadarr={hasRadarr} />;
  }

  if (!payload && loadError) {
    const status = loadError instanceof HttpError ? loadError.status : 0;
    return (
      <FailedScreen
        label="Library"
        title={status === 502 ? 'Can’t Reach Radarr' : 'Can’t Load Movies'}
        message={loadError.message}
        onRetry={() => {
          void moviesQuery.refetch();
        }}
      />
    );
  }

  const trimmedQuery = controller.query.trim();

  const items = controller.drawnRecords.map((rec, index, all) => (
    <LibraryItem
      key={rec.key}
      kind="movies"
      view={controller.view}
      itemKey={rec.key}
      title={rec.title}
      poster={rec.movie.poster}
      eager={controller.isEager(index)}
      dateLabel={rec.dateLabel}
      tileLine={rec.dateLabel !== '—' ? rec.dateLabel : ''}
      tileNote=""
      rowLine={rec.movie.year ? String(rec.movie.year) : ''}
      tone={rec.badge.tone}
      tileStatus={rec.badge.label}
      rowStatus={rec.badge.label}
      services={rec.services.join(',')}
      selected={controller.selectedIds.has(rec.key)}
      showSelection={showSelectionControls}
      svc={svc}
      observe={index === all.length - 1 ? controller.observeLastItem : undefined}
      onOpen={openFromShelf}
      onChoose={openPickerByKey}
      onToggleSelected={controller.toggleSelected}
      onMenu={controller.handleItemContextMenu}
    />
  ));

  return (
    <div className="lib-root" ref={rootRef}>
      <LibraryHeader activeTab="movies" hasRadarr={hasRadarr} />

      <LibraryToolbar
        filterPlaceholder="Filter Movies"
        filterAriaLabel="Filter Movies"
        query={controller.query}
        onQueryChange={controller.setQuery}
        searchInputRef={searchInputRef}
        activeFilterCount={activeChips.length}
        onOpenSortFilter={() => {
          controller.setSortFilterOpen(true);
        }}
        view={controller.view}
        onViewChange={controller.switchView}
        selecting={controller.selecting}
        selectedCount={controller.selectedIds.size}
        onToggleSelecting={controller.toggleSelecting}
        onClearSelection={controller.clearSelection}
        onOpenBatchReview={() => {
          controller.setBatchReviewOpen(true);
        }}
        chips={activeChips}
        onRemoveChip={(field) => {
          if (field === 'service') {
            controller.setService('');
          } else if (field === 'status') {
            controller.setStatus('');
          } else if (field === 'dateBucket') {
            controller.setDateBucket('');
          } else {
            controller.setSort('title-asc');
          }
        }}
        onResetFilters={controller.resetFilters}
        totalCount={visibleRecords.length}
        position={controller.position}
        onBackToTop={controller.scrollToTop}
      />

      <div ref={listRef} data-body="">
        {!movies ? (
          <Skeleton rows={4} />
        ) : movies.length === 0 ? (
          <EmptyState
            icon="play"
            title="No Movies in Radarr"
            text="Add a movie in Radarr and it appears here."
          />
        ) : visibleRecords.length === 0 ? (
          <EmptyState
            icon="search"
            title={trimmedQuery ? `No Results for “${trimmedQuery}”` : 'No Matching Movies'}
            action={
              <button
                className="btn"
                type="button"
                data-clear=""
                onClick={controller.clearAllFiltersAndQuery}
              >
                Clear filters
              </button>
            }
          />
        ) : controller.view === 'grid' ? (
          <div className="lib-grid">{items}</div>
        ) : (
          <div className="lib-list">
            <div className="lib-row head" aria-hidden="true">
              <span>Title</span>
              <span>Release Date</span>
              <span>On disk</span>
              <span>Services</span>
              <span>Actions</span>
            </div>
            {items}
          </div>
        )}
      </div>

      <SortFilterDialog
        open={controller.sortFilterOpen}
        onClose={() => {
          controller.setSortFilterOpen(false);
        }}
        service={criteria.service}
        onServiceChange={controller.setService}
        serviceOptions={serviceOptions}
        status={controller.status}
        onStatusChange={controller.setStatus}
        statusOptions={MOVIE_STATUS_OPTIONS}
        statusLabel="On disk"
        dateBucket={controller.dateBucket}
        onDateBucketChange={controller.setDateBucket}
        sort={controller.sort}
        onSortChange={controller.setSort}
        filteredCount={visibleRecords.length}
        onReset={controller.resetFilters}
      />

      <QuickPickerDialog
        key={pickerTmdb}
        target={pickerTarget}
        onClose={() => {
          setPickerTmdb(null);
        }}
        onNavigateDetail={(to, key) => {
          controller.handleOpenTitleAnchor(key);
          void router.navigate({ to, viewTransition: true });
        }}
      />

      <BatchReviewDialog
        open={controller.batchReviewOpen}
        items={batchItems}
        onRemove={controller.removeSelected}
        onClearAll={controller.clearSelection}
        onClose={() => {
          controller.setBatchReviewOpen(false);
        }}
        onQueueDownloads={handleQueueBatch}
      />

      <LibraryContextMenu
        menu={controller.contextMenu}
        onClose={controller.closeContextMenu}
        onOpenDetails={(key) => {
          controller.handleOpenTitleAnchor(key);
          openDetailsByKey(key);
        }}
        onDownloadOptions={openPickerByKey}
        onToggleSelect={controller.toggleSelected}
      />
    </div>
  );
}

export function MoviesScreen({ tmdb }: MoviesScreenProps) {
  if (!tmdb) {
    return <MoviesShelfView />;
  }
  return <MovieDetailScreen key={tmdb} tmdb={tmdb} />;
}
