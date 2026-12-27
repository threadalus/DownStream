import { useQuery } from '@tanstack/react-query';
import { useRouter, useRouterState } from '@tanstack/react-router';
import {
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
} from 'react';
import { localDayKey, releaseCalendarPath } from '../features/schedule/scheduleHelpers';
import { queryKeys } from '../query/index';
import {
  Icon,
  SafeImage,
  ServiceLogos,
  displayServiceTag,
  qualityName,
} from '../ui/index';
import { useAppRuntime, useAppState } from './AppRuntimeContext';
import { useMovedOn, useNavigation } from './NavigationContext';

interface SearchResultItem {
  readonly id: string;
  readonly episodeKey?: string;
  readonly kind: 'movie' | 'series' | 'episode';
  readonly title: string;
  readonly searchText: string;
  readonly meta: string;
  readonly quality?: string;
  readonly poster?: string;
  readonly services: readonly string[];
  readonly to: string;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asString(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function asYearText(value: unknown): string {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return String(value);
  }
  return typeof value === 'string' ? value : '';
}

function asUnknownArray(value: unknown): unknown[] {
  return Array.isArray(value) ? (value as unknown[]) : [];
}

function scoreMatch(
  title: string,
  searchText: string,
  query: string,
  tokens: readonly string[],
): number | null {
  const lowerTitle = title.toLowerCase();
  const lowerAll = searchText.toLowerCase();
  for (const token of tokens) {
    if (!lowerAll.includes(token)) {
      return null;
    }
  }
  if (lowerTitle === query) {
    return 0;
  }
  if (lowerTitle.startsWith(query)) {
    return 1;
  }
  const words = lowerAll.split(/[\s\-_:/.,]+/).filter(Boolean);
  const allPrefix = tokens.every((tok) => words.some((word) => word.startsWith(tok)));
  if (allPrefix) {
    return 2;
  }
  return 3;
}

function itemSelector(item: SearchResultItem): string {
  return `[data-gs-item="${CSS.escape(item.id)}"]`;
}

/** The best 24 matches, and the one gone back to even where late results outrank it. */
function rankSearchItems(
  items: readonly SearchResultItem[],
  trimmed: string,
  tokens: readonly string[],
  returnedTo: string | null,
): SearchResultItem[] {
  if (tokens.length === 0) {
    return [];
  }
  const scored: Array<{ item: SearchResultItem; score: number }> = [];
  for (const item of items) {
    const score = scoreMatch(item.title, item.searchText, trimmed, tokens);
    if (score !== null) {
      scored.push({ item, score });
    }
  }
  scored.sort((a, b) => a.score - b.score || a.item.title.localeCompare(b.item.title));
  return scored
    .map((s) => s.item)
    .filter((item, index) => index < 24 || itemSelector(item) === returnedTo);
}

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

function collectSeriesServices(
  tvdbId: string,
  seriesCfg: Record<string, Record<string, unknown> | undefined> | undefined,
): string[] {
  const cfg = seriesCfg?.[tvdbId];
  if (!cfg) {
    return [];
  }
  const tags: string[] = [];
  const addFrom = (rec: Record<string, unknown> | null) => {
    if (!rec) {
      return;
    }
    const tag = displayServiceTag({
      service: asString(rec['service']),
      display_service: asString(rec['display_service']),
      catalog: asString(rec['catalog']),
      service_options: asRecord(rec['service_options']),
    });
    if (tag && !tags.includes(tag)) {
      tags.push(tag);
    }
  };
  const sources = asUnknownArray(cfg['sources']);
  if (sources.length > 0) {
    for (const src of sources) {
      addFrom(asRecord(src));
    }
  } else {
    addFrom(cfg);
  }
  return tags;
}

function extractEpisodeItem(raw: unknown): (SearchResultItem & { episodeKey: string }) | null {
  const rec = asRecord(raw);
  if (!rec) {
    return null;
  }
  const tvdb = asNumber(rec['tvdbId']);
  const epId = asNumber(rec['episodeId']);
  const seriesTitle = asString(rec['series']);
  const code = asString(rec['sxxeyy']);
  const epTitle = asString(rec['title']);
  if (!tvdb || (!epTitle && !code)) {
    return null;
  }
  const episodeKey = `ep:${String(tvdb)}:${String(epId ?? code)}`;
  const displayTitle = epTitle || `${seriesTitle} ${code}`.trim();
  const metaParts = [seriesTitle, code].filter(Boolean);
  const service = asString(rec['service']);
  const qualityRaw = asString(rec['quality']);
  const poster = asString(rec['poster']);
  const to = epId ? `/series/${String(tvdb)}/episodes/${String(epId)}` : `/series/${String(tvdb)}`;
  return {
    episodeKey,
    id: `${episodeKey}:${displayTitle}`,
    kind: 'episode',
    title: displayTitle,
    searchText: [seriesTitle, code, epTitle].filter(Boolean).join(' '),
    meta: metaParts.join(' · '),
    ...(qualityRaw ? { quality: qualityName(qualityRaw) } : {}),
    ...(poster ? { poster } : {}),
    services: service ? [service] : [],
    to,
  };
}

interface GlobalSearchDialogProps {
  query: string;
  savedScrollTop: number;
}

function GlobalSearchDialog({ query, savedScrollTop }: GlobalSearchDialogProps) {
  const router = useRouter();
  const pathname = useRouterState({
    select: (s) => (s.resolvedLocation ?? s.location).pathname,
  });
  const runtime = useAppRuntime();
  const { state, hasRadarr, svc } = useAppState();
  const {
    closeGlobalSearch,
    updateGlobalSearch,
    saveReturnAnchor,
    pendingSearchItemSelector,
    clearPendingSearchItemSelector,
  } = useNavigation();

  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  // Read once: these change while the dialog is open, and reopening it would move focus back to the search box.
  const [restored] = useState({ scrollTop: savedScrollTop, itemSelector: pendingSearchItemSelector });
  const movedOnRef = useMovedOn();

  const moviesQuery = useQuery({
    queryKey: queryKeys.movies,
    queryFn: () => runtime.fetchMovies(),
    enabled: hasRadarr,
    refetchOnMount: false,
  });
  const [calendarPath] = useState(() => releaseCalendarPath(localDayKey(Date.now()), 7));
  const calendarQuery = useQuery({
    queryKey: ['search', calendarPath],
    queryFn: () => runtime.http.request<unknown[]>(calendarPath),
    staleTime: 30_000,
    refetchOnMount: true,
  });
  const missingQuery = useQuery({
    queryKey: ['search', 'missing'],
    queryFn: () => runtime.http.request<{ items: unknown[]; incomplete?: boolean }>('/api/missing'),
    refetchOnWindowFocus: false,
  });
  const missingData = missingQuery.isFetchedAfterMount ? missingQuery.data : undefined;
  const missingError = missingQuery.isFetchedAfterMount ? missingQuery.error : null;
  const problems = [
    hasRadarr && moviesQuery.error?.message,
    calendarQuery.error?.message,
    missingError?.message ??
      (missingData?.incomplete && 'DownStream is still reading episodes from Sonarr. Try again shortly.'),
  ].filter(Boolean);

  const retry = () => {
    if (hasRadarr && moviesQuery.error) void moviesQuery.refetch({ cancelRefetch: false });
    if (calendarQuery.error) void calendarQuery.refetch({ cancelRefetch: false });
    if (missingError || missingData?.incomplete) void missingQuery.refetch({ cancelRefetch: false });
    inputRef.current?.focus();
  };

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) {
      return;
    }
    openDialog(dialog);
    if (bodyRef.current) {
      bodyRef.current.scrollTop = restored.scrollTop;
    }
    if (restored.itemSelector) {
      const target = dialog.querySelector<HTMLElement>(restored.itemSelector);
      if (target) {
        target.focus({ preventScroll: true });
        clearPendingSearchItemSelector();
      } else {
        inputRef.current?.focus({ preventScroll: true });
      }
    } else {
      inputRef.current?.focus({ preventScroll: true });
    }

    const onCancel = (event: Event) => {
      event.preventDefault();
      closeGlobalSearch();
    };
    dialog.addEventListener('cancel', onCancel);
    // The second press of the double-click that opened this was meant for the page before.
    // A layout effect listens before useMovedOn does, so that press isn't taken for moving on.
    const ignoreSecondPress = (event: UIEvent) => {
      if (event.detail > 1 && !movedOnRef.current) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    };
    window.addEventListener('mousedown', ignoreSecondPress, true);
    window.addEventListener('click', ignoreSecondPress, true);
    return () => {
      dialog.removeEventListener('cancel', onCancel);
      window.removeEventListener('mousedown', ignoreSecondPress, true);
      window.removeEventListener('click', ignoreSecondPress, true);
      closeDialog(dialog);
    };
  }, [restored, movedOnRef, clearPendingSearchItemSelector, closeGlobalSearch]);

  const search = (next: string) => {
    if (bodyRef.current) {
      bodyRef.current.scrollTop = 0;
    }
    updateGlobalSearch({ query: next, scrollTop: 0 });
  };

  const { seriesItems, movieItems, episodeItems, suggestions } = useMemo(() => {
    const seriesCfg = state?.config?.series;
    const shows: SearchResultItem[] = [];
    for (const raw of state?.series ?? []) {
      const rec = asRecord(raw);
      const tvdb = asNumber(rec?.['tvdbId']);
      const title = asString(rec?.['title']);
      if (!tvdb || !title) {
        continue;
      }
      const yearText = asYearText(rec?.['year']);
      const missing = asNumber(rec?.['missing']) ?? 0;
      const meta = [
        yearText,
        missing > 0 ? `${String(missing)} missing` : 'Up to date',
      ]
        .filter(Boolean)
        .join(' · ');
      const poster = asString(rec?.['poster']);
      const ladder = asString(seriesCfg?.[String(tvdb)]?.['ladder']);
      shows.push({
        id: `series:${String(tvdb)}`,
        kind: 'series',
        title,
        searchText: `${title} ${yearText}`.trim(),
        meta,
        ...(ladder && ladder !== 'off' ? { quality: ladder } : {}),
        ...(poster ? { poster } : {}),
        services: collectSeriesServices(String(tvdb), seriesCfg),
        to: `/series/${String(tvdb)}`,
      });
    }

    const movies: SearchResultItem[] = [];
    const moviesObj = asRecord(moviesQuery.data);
    if (moviesObj && moviesObj['radarr'] !== false && Array.isArray(moviesObj['movies'])) {
      for (const raw of asUnknownArray(moviesObj['movies'])) {
        const rec = asRecord(raw);
        const tmdb = asNumber(rec?.['tmdbId']);
        const title = asString(rec?.['title']);
        if (!tmdb || !title) {
          continue;
        }
        const yearText = asYearText(rec?.['year']);
        const status = asString(rec?.['status']);
        const statusLabel =
          status === 'imported'
            ? 'On Disk'
            : status === 'downloading'
              ? 'Downloading'
              : status === 'missing'
                ? 'Missing'
                : status;
        const poster = asString(rec?.['poster']);
        const searchObj = asRecord(rec?.['search']);
        const matches = asUnknownArray(searchObj?.['matches']);
        const tags: string[] = [];
        let bestQuality = '';
        for (const m of matches) {
          const mRec = asRecord(m);
          const tag = displayServiceTag({
            service: asString(mRec?.['service']),
            display_service: asString(mRec?.['display_service']),
            catalog: asString(mRec?.['catalog']),
          });
          if (tag && !tags.includes(tag)) {
            tags.push(tag);
          }
          if (!bestQuality) {
            bestQuality = asString(mRec?.['quality']);
          }
        }
        movies.push({
          id: `movie:${String(tmdb)}`,
          kind: 'movie',
          title,
          searchText: `${title} ${yearText}`.trim(),
          meta: [yearText, statusLabel].filter(Boolean).join(' · '),
          ...(bestQuality ? { quality: qualityName(bestQuality) } : {}),
          ...(poster ? { poster } : {}),
          services: tags,
          to: `/movies/${String(tmdb)}`,
        });
      }
    }

    const epMap = new Map<string, SearchResultItem>();
    for (const raw of [...asUnknownArray(missingData?.items), ...asUnknownArray(calendarQuery.data)]) {
      const item = extractEpisodeItem(raw);
      if (!item) {
        continue;
      }
      const existing = epMap.get(item.episodeKey);
      if (!existing) {
        epMap.set(item.episodeKey, item);
      } else if (item.services.length > 0) {
        epMap.set(item.episodeKey, { ...existing, services: item.services });
      }
    }

    const chips: string[] = [];
    for (const item of [...shows.slice(0, 4), ...movies.slice(0, 4)]) {
      if (chips.length < 6 && !chips.includes(item.title)) {
        chips.push(item.title);
      }
    }

    return {
      seriesItems: shows,
      movieItems: movies,
      episodeItems: [...epMap.values()],
      suggestions: chips,
    };
  }, [state, moviesQuery.data, calendarQuery.data, missingData]);

  const trimmed = query.trim().toLowerCase();
  const tokens = useMemo(() => trimmed.split(/\s+/).filter(Boolean), [trimmed]);

  const matchedMovies = useMemo(
    () => rankSearchItems(movieItems, trimmed, tokens, restored.itemSelector),
    [movieItems, trimmed, tokens, restored],
  );
  const matchedSeries = useMemo(
    () => rankSearchItems(seriesItems, trimmed, tokens, restored.itemSelector),
    [seriesItems, trimmed, tokens, restored],
  );
  const matchedEpisodes = useMemo(
    () => rankSearchItems(episodeItems, trimmed, tokens, restored.itemSelector),
    [episodeItems, trimmed, tokens, restored],
  );

  // Late results can move the one gone back to, or bring it: return to it each time until the person moves on.
  useLayoutEffect(() => {
    const body = bodyRef.current;
    if (!body || !restored.itemSelector || movedOnRef.current) {
      return;
    }
    body.scrollTop = restored.scrollTop;
    const target = body.querySelector<HTMLElement>(restored.itemSelector);
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: 'nearest' });
  }, [restored, movedOnRef, matchedMovies, matchedSeries, matchedEpisodes]);

  const handleOpenItem = (event: MouseEvent<HTMLAnchorElement>, item: SearchResultItem) => {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    event.preventDefault();
    const currentScrollTop = bodyRef.current?.scrollTop ?? 0;
    updateGlobalSearch({ scrollTop: currentScrollTop });
    saveReturnAnchor(item.to, {
      scrollTop: 0,
      fromGlobalSearch: {
        query,
        scrollTop: currentScrollTop,
        itemSelector: itemSelector(item),
        originPath: pathname,
      },
    });
    closeGlobalSearch({ restoreFocus: false });
    void router.navigate({ to: item.to, viewTransition: true });
  };

  const totalCount = matchedMovies.length + matchedSeries.length + matchedEpisodes.length;

  const renderSection = (heading: string, items: readonly SearchResultItem[]) => {
    if (items.length === 0) {
      return null;
    }
    return (
      <section className="gs-sec">
        <div className="gs-sec-h">
          <span>{heading}</span>
          <span className="num">· {items.length}</span>
        </div>
        <div className="gs-list">
          {items.map((item) => (
            <a
              key={item.episodeKey ?? item.id}
              className="gs-row"
              href={`#${item.to}`}
              data-gs-item={item.id}
              onClick={(event) => {
                handleOpenItem(event, item);
              }}
            >
              <div className="gs-thumb">
                {item.poster ? (
                  <SafeImage src={item.poster} alt="" />
                ) : (
                  <Icon name={item.kind === 'movie' ? 'play' : 'series'} />
                )}
              </div>
              <div className="gs-copy">
                <div className="t ell">{item.title}</div>
                <div className="s ell">
                  {[item.meta, item.quality].filter(Boolean).join(' · ')}
                </div>
              </div>
              {item.services.length > 0 ? (
                <div className="gs-svcs">
                  <ServiceLogos tags={[...item.services]} resolveServiceName={svc} />
                </div>
              ) : null}
            </a>
          ))}
        </div>
      </section>
    );
  };

  return (
    <dialog
      ref={dialogRef}
      className="global-search"
      aria-label="Search everything"
      onClick={(event) => {
        if (event.target === dialogRef.current) {
          closeGlobalSearch();
        }
      }}
    >
      <div className="gs-head">
        <label className="gs-input-wrap">
          <Icon name="search" />
          <input
            ref={inputRef}
            type="search"
            className="gs-input"
            placeholder="Movies, TV and episodes"
            value={query}
            onChange={(event) => {
              search(event.target.value);
            }}
          />
          {query ? (
            <button
              type="button"
              className="icon-btn gs-clear"
              aria-label="Clear search"
              onClick={() => {
                search('');
                inputRef.current?.focus();
              }}
            >
              <Icon name="x" />
            </button>
          ) : null}
        </label>
        <button
          type="button"
          className="btn sm"
          onClick={() => {
            closeGlobalSearch();
          }}
        >
          Close
        </button>
      </div>

      {problems.length > 0 ? (
        <div className="gs-sec-h">
          <span role="status">Results are incomplete. {[...new Set(problems)].join(' ')}</span>
          <button type="button" className="btn sm" onClick={retry}>Retry</button>
        </div>
      ) : null}
      <div
        ref={bodyRef}
        className="gs-body"
        onScroll={(event) => {
          updateGlobalSearch({ scrollTop: event.currentTarget.scrollTop });
        }}
      >
        {tokens.length === 0 ? (
          <div className="gs-empty">
            <div className="t">Try a search</div>
            {suggestions.length > 0 ? (
              <div className="gs-chips">
                {suggestions.map((chip) => (
                  <button
                    key={chip}
                    type="button"
                    className="btn sm"
                    onClick={() => {
                      search(chip);
                      inputRef.current?.focus();
                    }}
                  >
                    {chip}
                  </button>
                ))}
              </div>
            ) : (
              <p className="quiet">Type a movie, TV show, or episode title.</p>
            )}
          </div>
        ) : totalCount === 0 ? (
          <div className="gs-empty">
            <div className="t">No matches</div>
            <p className="quiet">Try a different title or keyword.</p>
          </div>
        ) : (
          <>
            {renderSection('Movies', matchedMovies)}
            {renderSection('TV Shows', matchedSeries)}
            {renderSection('Episodes', matchedEpisodes)}
          </>
        )}
      </div>
    </dialog>
  );
}

export function GlobalSearchModal() {
  const { overlay } = useNavigation();
  if (overlay.kind !== 'global-search') {
    return null;
  }
  return <GlobalSearchDialog query={overlay.query} savedScrollTop={overlay.scrollTop} />;
}
