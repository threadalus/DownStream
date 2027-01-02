import { useRouter, useRouterState } from '@tanstack/react-router';
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { HttpError } from '../../api/index';
import { useAppRuntime, useAppState } from '../../app/index';
import {
  EmptyState,
  FailedScreen,
  Skeleton,
  displayServiceName,
  plural,
  say,
} from '../../ui/index';
import {
  BatchReviewDialog,
  LibraryContextMenu,
  LibraryHeader,
  LibraryItem,
  LibraryToolbar,
  QuickPickerDialog,
  SERIES_STATUS_OPTIONS,
  SERIES_STORAGE_KEY,
  SortFilterDialog,
  buildActiveFilterChips,
  parseReleaseTimestamp,
  parseReleaseYear,
  sortServiceTagsAlphabetically,
  useLibraryController,
  type BatchReviewItem,
  type LibraryItemProps,
  type LibrarySortableItem,
  type QuickPickerTarget,
  type SeriesStatusFilter,
} from '../library/index';
import {
  due,
  asAppState,
  displayUses,
  held,
  isManaged,
  nextReleaseMs,
  pct,
  progress,
  queued,
  release,
  running,
  soon,
  unmonitored,
  uses,
} from './seriesHelpers';
import type {
  AppStateData,
  MergedRunCard,
  SeriesConfigEntry,
  SeriesItem,
} from './types';
import { seriesEpisodesQueryOptions } from './queries';
import { useDownloadAsk } from './useDownloadAsk';
import { useLiveMergedRunsValue, useReadLiveRuns, useSeriesRuns } from './useLiveMergedRuns';
import { useReleaseClock } from './useReleaseClock';

const VALID_SERIES_STATUSES: readonly string[] = SERIES_STATUS_OPTIONS.map((o) => o.value);

function signInForSeries(state: AppStateData, s: SeriesItem): string {
  const mine = uses(state.config.series?.[String(s.tvdbId)]);
  const auth = state.authentication ?? {};
  return (
    Object.keys(auth).find((k) => {
      const tag = k.split('@')[0] ?? '';
      return mine.includes(tag) && Boolean(auth[k]?.needs_user_action);
    }) ?? ''
  );
}

const premiereDate = new Intl.DateTimeFormat('en-AU', {
  day: 'numeric',
  month: 'short',
  year: 'numeric',
});

interface SeriesStatusBadge {
  readonly showQuality?: boolean;
  readonly label: string;
  readonly tone: 'default' | 'ok' | 'warn' | 'bad';
  readonly rank: number;
  readonly sub: string;
}

function seriesStatusSummary(
  state: AppStateData,
  s: SeriesItem,
  config: SeriesConfigEntry | undefined,
  mine: readonly MergedRunCard[],
  svc: (tag: string) => string,
  now: number,
): SeriesStatusBadge {
  const managed = isManaged(config);
  const run = mine.find(running);
  const rel = release(nextReleaseMs(s));
  const nextLabel = rel && rel.at.getTime() > now ? soon(rel) : '';
  const missingCount = managed && !unmonitored(s) ? (s.missing ?? 0) : 0;

  if (mine.some((c) => Boolean(c.prompt))) {
    return { label: 'Question', tone: 'warn', rank: 0, sub: 'Needs your answer' };
  }
  if (managed && signInForSeries(state, s)) {
    return { label: 'Needs sign-in', tone: 'bad', rank: 1, sub: 'Sign-in required' };
  }
  if (managed && state.health[String(s.tvdbId)]) {
    return {
      label: 'Failing',
      tone: 'bad',
      rank: 2,
      sub: state.health[String(s.tvdbId)]?.cause || 'Failing downloads',
    };
  }
  if (held(state, s)) {
    return { label: 'Held', tone: 'warn', rank: 3, sub: 'New episodes held' };
  }
  if (run) {
    const p = pct(progress(run));
    return { label: `Downloading · ${p}`, tone: 'ok', rank: 4, sub: `Downloading · ${p}` };
  }
  if (mine.some((c) => !queued(c))) {
    return { label: 'Finishing', tone: 'ok', rank: 4, sub: 'Finishing' };
  }
  if (mine.length > 0) {
    if (mine.some((c) => c.paused)) {
      return { label: 'Paused', tone: 'warn', rank: 5, sub: 'Paused' };
    }
    return { label: 'Queued', tone: 'default', rank: 5, sub: 'Queued' };
  }
  if (!managed) {
    return {
      label: 'Available',
      tone: 'default',
      rank: 8,
      sub: s.network || 'Available to manage',
    };
  }
  if (unmonitored(s)) {
    return { label: 'Unmonitored', tone: 'default', rank: 7, sub: 'Unmonitored' };
  }
  const primaryService = displayServiceName(displayUses(config)[0] || config, svc);
  if (missingCount > 0) {
    return {
      label: `${String(missingCount)} missing`,
      tone: 'warn',
      rank: 3,
      sub: nextLabel || primaryService || s.network || '',
    };
  }
  return {
    label: 'Managed',
    showQuality: true,
    tone: 'ok',
    rank: 6,
    sub: nextLabel || primaryService || s.network || '',
  };
}

interface SeriesLibraryRecord extends LibrarySortableItem {
  readonly series: SeriesItem;
  readonly config: SeriesConfigEntry | undefined;
  readonly badge: SeriesStatusBadge;
  readonly dateLabel: string;
  readonly quality: string;
}

const NO_RUNS: readonly MergedRunCard[] = [];

/** Which series are downloading and how far along the queue each is, without progress: what can move a title on the shelf. */
function shelfShape(cards: readonly MergedRunCard[]): string {
  return cards
    .filter((card) => card.tvdbId != null)
    .map((card) => [card.tvdbId, Boolean(card.prompt), running(card), queued(card), Boolean(card.paused)].join(':'))
    .join(',');
}

function groupRuns(cards: readonly MergedRunCard[]): Map<number, MergedRunCard[]> {
  const map = new Map<number, MergedRunCard[]>();
  for (const card of cards) {
    if (card.tvdbId == null) continue;
    const mine = map.get(card.tvdbId);
    if (mine) mine.push(card);
    else map.set(card.tvdbId, [card]);
  }
  return map;
}

interface SeriesShelfItemProps
  extends Pick<
    LibraryItemProps,
    'view' | 'eager' | 'selected' | 'showSelection' | 'svc' | 'observe' | 'onOpen' | 'onChoose' | 'onToggleSelected' | 'onMenu'
  > {
  readonly rec: SeriesLibraryRecord;
  readonly describe: (rec: SeriesLibraryRecord, runs: readonly MergedRunCard[]) => SeriesStatusBadge;
}

/** Follows its own series' downloads, so progress draws this title and no other. */
const SeriesShelfItem = memo(function SeriesShelfItem({ rec, describe, ...shared }: SeriesShelfItemProps) {
  const badge = describe(rec, useSeriesRuns(rec.series.tvdbId));
  const { firstAired } = rec.series;
  const note = badge.sub !== badge.label ? badge.sub : '';
  return (
    <LibraryItem
      {...shared}
      kind="series"
      itemKey={rec.key}
      title={rec.title}
      poster={rec.series.poster}
      dateLabel={rec.dateLabel}
      tileLine={[
        rec.dateLabel !== '—' ? rec.dateLabel : '',
        firstAired ? '' : note,
        badge.showQuality ? '' : rec.quality,
      ]
        .filter(Boolean)
        .join(' · ')}
      tileNote={firstAired ? note : ''}
      rowLine={badge.sub}
      tone={badge.tone}
      tileStatus={rec.quality && badge.showQuality ? rec.quality : badge.label}
      rowStatus={badge.label}
      services={rec.services.join(',')}
    />
  );
});

export function SeriesScreen() {
  const router = useRouter();
  const runtime = useAppRuntime();
  const isLeaving = useRouterState({
    select: (s) =>
      s.status === 'pending' && (s.resolvedLocation?.pathname ?? '') !== s.location.pathname,
  });
  const { state: rawState, svc, hasRadarr, isError: rawIsError, error, refetch } = useAppState();
  const isError = rawIsError && !isLeaving;
  const now = useReleaseClock();
  const state = useMemo(() => asAppState(rawState, now), [rawState, now]);
  const shape = useLiveMergedRunsValue(shelfShape);
  const readLiveRuns = useReadLiveRuns();
  const { ask, reviewSheet } = useDownloadAsk();

  const [pickerTvdb, setPickerTvdb] = useState<number | null>(null);
  const [dlBusyTvdb, setDlBusyTvdb] = useState<number | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  const resolveDisplayName = useCallback((tag: string) => displayServiceName(tag, svc), [svc]);

  const describe = useCallback(
    (rec: SeriesLibraryRecord, runs: readonly MergedRunCard[]): SeriesStatusBadge =>
      state && runs.length > 0 ? seriesStatusSummary(state, rec.series, rec.config, runs, svc, now) : rec.badge,
    [state, svc, now],
  );

  const idleRecords = useMemo<SeriesLibraryRecord[]>(() => {
    if (!state) {
      return [];
    }
    return state.series.map((s, idx) => {
      const entry = state.config.series?.[String(s.tvdbId)];
      const cfg = isManaged(entry) ? entry : undefined;
      const serviceTags = sortServiceTagsAlphabetically(displayUses(cfg), resolveDisplayName);
      const badge = seriesStatusSummary(state, s, cfg, NO_RUNS, svc, now);
      const releaseYear = parseReleaseYear(s.year);
      const releaseTimestamp = parseReleaseTimestamp([s.firstAired, s.year, s.nextAiring]);
      const premiere = s.firstAired ? Date.parse(s.firstAired.slice(0, 10) + 'T12:00:00') : NaN;
      const dateLabel = Number.isFinite(premiere)
        ? premiereDate.format(premiere)
        : s.year ? String(s.year) : '—';
      const heights = s.diskHeights ?? [];
      const quality = heights.length > 1
        ? `${String(heights[0])}p–${String(heights.at(-1))}p`
        : heights.length ? `${String(heights[0])}p` : '';
      const searchText = [s.title, ...(s.altTitles ?? []), s.network ?? '']
        .join(' ')
        .toLocaleLowerCase();

      return {
        key: String(s.tvdbId),
        title: s.title,
        searchText,
        services: serviceTags,
        releaseYear,
        releaseTimestamp,
        addedOrder: idx,
        statusRank: badge.rank,
        matchesStatus: (statusKey: string) => {
          const st = statusKey as SeriesStatusFilter;
          if (!st) {
            return true;
          }
          if (st === 'on') {
            return Boolean(cfg);
          }
          if (st === 'off') {
            return !cfg;
          }
          if (st === 'miss') {
            return Boolean(cfg) && !unmonitored(s) && Boolean(s.missing);
          }
          return (
            Boolean(cfg) &&
            (Boolean(signInForSeries(state, s)) ||
              Boolean(state.health[String(s.tvdbId)]) ||
              held(state, s))
          );
        },
        series: s,
        config: cfg,
        badge,
        dateLabel,
        quality,
      };
    });
  }, [state, svc, resolveDisplayName, now]);

  // The sort and the filters follow downloads too. Titles with none keep the records they had.
  const records = useMemo(() => {
    if (!shape) return idleRecords;
    const runs = groupRuns(readLiveRuns());
    return idleRecords.map((rec) => {
      const mine = runs.get(rec.series.tvdbId);
      if (!mine) return rec;
      const asks = Boolean(rec.config) && mine.some((card) => Boolean(card.prompt));
      return {
        ...rec,
        statusRank: describe(rec, mine).rank,
        matchesStatus: (statusKey: string) =>
          rec.matchesStatus(statusKey) || (asks && !['on', 'off', 'miss'].includes(statusKey)),
      };
    });
  }, [idleRecords, shape, readLiveRuns, describe]);

  const recordByKey = useMemo(
    () => new Map<string, SeriesLibraryRecord>(records.map((r) => [r.key, r])),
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
      void router.navigate({ to: `/series/${key}`, viewTransition: true });
    },
    [router],
  );

  const openPickerByKey = useCallback((key: string) => {
    const id = Number(key);
    if (Number.isFinite(id)) {
      setPickerTvdb(id);
    }
  }, []);

  const controller = useLibraryController({
    kind: 'series',
    routePath: '/series',
    storageKey: SERIES_STORAGE_KEY,
    validStatuses: VALID_SERIES_STATUSES,
    ready: Boolean(state),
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
        statusOptions: SERIES_STATUS_OPTIONS,
        resolveServiceName: resolveDisplayName,
      }),
    [criteria, resolveDisplayName],
  );

  const trimmedQuery = controller.query.trim();
  const noneTitle = trimmedQuery ? `No Results for “${trimmedQuery}”` : 'No Matching TV Shows';

  const hasSeries = Boolean(state && state.series.length > 0);
  useEffect(() => {
    if (hasSeries && visibleRecords.length === 0) {
      say(noneTitle, rootRef.current);
    }
  }, [hasSeries, visibleRecords.length, noneTitle]);

  const missingIds = useCallback(async (series: SeriesItem, config?: SeriesConfigEntry) => {
    const eps = await runtime.queryClient.query(seriesEpisodesQueryOptions(runtime.http, series, config));
    if (!eps) throw new Error('DownStream is loading episodes. Try again in a moment.');
    const active = new Set(readLiveRuns().map((c) => c.episodeId));
    return eps
      .filter((ep) => ep.seasonNumber > 0 && ep.monitored && !ep.hasFile && due(ep) && !active.has(ep.id))
      .map((ep) => ep.id);
  }, [runtime, readLiveRuns]);

  const handleDownloadSeriesMissing = useCallback(
    async (s: SeriesItem, closePicker: () => boolean) => {
      if (!state || dlBusyTvdb !== null) {
        return;
      }
      setDlBusyTvdb(s.tvdbId);
      let pickerClosed = false;
      try {
        const ids = await missingIds(s, state.config.series?.[String(s.tvdbId)]);
        if (!closePicker()) return;
        pickerClosed = true;
        if (!ids.length) {
          say('Nothing missing');
          return;
        }
        const answer = await ask(ids);
        if (answer.words) {
          say(answer.words);
        }
      } catch (caught: unknown) {
        if (pickerClosed) {
          say(caught instanceof Error ? caught.message : String(caught));
        } else {
          throw caught;
        }
      } finally {
        setDlBusyTvdb(null);
      }
    },
    [state, dlBusyTvdb, missingIds, ask],
  );

  const reviewRuns = useLiveMergedRunsValue((cards) => (controller.batchReviewOpen ? cards : NO_RUNS));
  const batchItems = useMemo<BatchReviewItem[]>(() => {
    const out: BatchReviewItem[] = [];
    const runs = groupRuns(reviewRuns);
    for (const key of controller.selectedIds) {
      const rec = recordByKey.get(key);
      if (!rec) {
        continue;
      }
      const missingCount =
        rec.config && !unmonitored(rec.series) ? (rec.series.missing ?? 0) : 0;
      const actionable = Boolean(rec.config) && missingCount > 0;
      out.push({
        key: rec.key,
        title: rec.title,
        currentStatus: describe(rec, runs.get(rec.series.tvdbId) ?? NO_RUNS).label,
        targetSummary: actionable
          ? `Download ${plural(missingCount, 'missing episode', 'missing episodes')}`
          : rec.config
            ? 'No missing episodes to queue'
            : 'Start managing this series first',
        actionable,
      });
    }
    return out;
  }, [controller.selectedIds, recordByKey, reviewRuns, describe]);

  const handleQueueBatch = useCallback(
    async (items: readonly BatchReviewItem[]) => {
      if (!state) {
        return;
      }
      let queuedCount = 0;
      for (const item of items) {
        const rec = recordByKey.get(item.key);
        if (!rec || !rec.config) {
          continue;
        }
        const ids = await missingIds(rec.series, rec.config);
        if (ids.length > 0) {
          const res = await ask(ids);
          if (res.refusal) {
            throw new Error(res.refusal);
          }
          queuedCount += res.queued.length;
        }
      }
      controller.clearSelection();
      say(
        queuedCount > 0
          ? `Queued ${plural(queuedCount, 'episode', 'episodes')}`
          : 'No missing episodes queued',
      );
    },
    [state, recordByKey, missingIds, ask, controller],
  );

  const pickerRuns = useSeriesRuns(pickerTvdb);
  const pickerTarget = useMemo<QuickPickerTarget | null>(() => {
    if (pickerTvdb === null) {
      return null;
    }
    const rec = recordByKey.get(String(pickerTvdb));
    if (!rec) {
      return null;
    }
    const badge = describe(rec, pickerRuns);
    return {
      kind: 'series',
      series: rec.series,
      config: rec.config,
      statusSummary: [badge.label, badge.sub !== badge.label ? badge.sub : '']
        .filter(Boolean)
        .join(' · '),
    };
  }, [pickerTvdb, recordByKey, pickerRuns, describe]);

  const showSelectionControls = controller.selecting || controller.selectedIds.size > 0;
  const { handleOpenTitleAnchor } = controller;
  const openFromShelf = useCallback(
    (key: string) => {
      handleOpenTitleAnchor(key);
      openDetailsByKey(key);
    },
    [handleOpenTitleAnchor, openDetailsByKey],
  );

  if (!state && isError) {
    const status = error instanceof HttpError ? error.status : 0;
    const message = error instanceof Error ? error.message : String(error);
    return (
      <FailedScreen
        label="Library"
        title={status === 502 ? 'Can’t Reach Sonarr' : 'Can’t Load TV Shows'}
        message={message}
        onRetry={() => {
          void refetch();
        }}
      />
    );
  }

  const items = controller.drawnRecords.map((rec, index, all) => (
    <SeriesShelfItem
      key={rec.key}
      rec={rec}
      describe={describe}
      view={controller.view}
      eager={controller.isEager(index)}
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
      <LibraryHeader activeTab="series" hasRadarr={hasRadarr} />

      <LibraryToolbar
        filterPlaceholder="Filter TV Shows"
        filterAriaLabel="Filter TV Shows"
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
        {!state ? (
          <Skeleton rows={4} />
        ) : state.series.length === 0 ? (
          <EmptyState
            icon="series"
            title="No Series in Sonarr"
            text="Add a show in Sonarr and it appears here."
          />
        ) : visibleRecords.length === 0 ? (
          <EmptyState
            icon="search"
            title={noneTitle}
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
        statusOptions={SERIES_STATUS_OPTIONS}
        statusLabel="Status"
        dateBucket={controller.dateBucket}
        onDateBucketChange={controller.setDateBucket}
        sort={controller.sort}
        onSortChange={controller.setSort}
        filteredCount={visibleRecords.length}
        onReset={controller.resetFilters}
      />

      <QuickPickerDialog
        key={pickerTvdb}
        target={pickerTarget}
        onClose={() => {
          setPickerTvdb(null);
        }}
        onDownloadSeriesMissing={handleDownloadSeriesMissing}
        seriesDownloadBusy={dlBusyTvdb !== null}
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

      {reviewSheet}
    </div>
  );
}
