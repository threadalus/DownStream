import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  DEFAULT_LIBRARY_SORT,
  MOVIE_STATUS_OPTIONS,
  SERIES_STATUS_OPTIONS,
  buildActiveFilterChips,
  captureShelfWindow,
  closeNativeDialog,
  computeTopVisibleIndex,
  createLibraryPosition,
  filterAndSortLibrary,
  matchesReleaseDateBucket,
  openNativeDialog,
  parseReleaseTimestamp,
  parseReleaseYear,
  readLibraryState,
  sortServiceTagsAlphabetically,
  writeLibraryState,
  type LibraryFilterCriteria,
  type LibrarySortableItem,
} from './libraryState';

interface SampleItem extends LibrarySortableItem {
  readonly statusValue: string;
}

function makeItem(partial: Partial<SampleItem> & { key: string; title: string }): SampleItem {
  const statusValue = partial.statusValue ?? 'on';
  return {
    key: partial.key,
    title: partial.title,
    searchText: partial.searchText ?? partial.title.toLocaleLowerCase(),
    services: partial.services ?? [],
    releaseYear: partial.releaseYear ?? null,
    releaseTimestamp: partial.releaseTimestamp ?? null,
    addedOrder: partial.addedOrder ?? 0,
    statusRank: partial.statusRank ?? 5,
    statusValue,
    matchesStatus: partial.matchesStatus ?? ((s) => s === statusValue),
  };
}

const DEFAULT_CRITERIA: LibraryFilterCriteria = {
  q: '',
  service: '',
  status: '',
  dateBucket: '',
  sort: DEFAULT_LIBRARY_SORT,
};

describe('libraryState filtering, sorting, and date bucketing', () => {
  afterEach(() => {
    sessionStorage.clear();
  });

  it('parses release years and timestamps from numbers, ISO dates, and formatted strings', () => {
    expect(parseReleaseYear(2024)).toBe(2024);
    expect(parseReleaseYear('2022-02-18')).toBe(2022);
    expect(parseReleaseYear('16 Apr 2024')).toBe(2024);
    expect(parseReleaseYear('')).toBeNull();
    expect(parseReleaseYear(null)).toBeNull();

    const tsIso = parseReleaseTimestamp(['2024-04-16']);
    const tsYear = parseReleaseTimestamp([null, 2021]);
    expect(tsIso).not.toBeNull();
    expect(tsYear).not.toBeNull();
    expect((tsIso ?? 0) > (tsYear ?? 0)).toBe(true);
    expect(parseReleaseTimestamp([null, ''])).toBeNull();
  });

  it('matches release date buckets accurately across boundary years and unknown dates', () => {
    expect(matchesReleaseDateBucket(2025, '')).toBe(true);
    expect(matchesReleaseDateBucket(null, '')).toBe(true);

    expect(matchesReleaseDateBucket(2020, '2020+')).toBe(true);
    expect(matchesReleaseDateBucket(2019, '2020+')).toBe(false);
    expect(matchesReleaseDateBucket(null, '2020+')).toBe(false);

    expect(matchesReleaseDateBucket(2019, '2010s')).toBe(true);
    expect(matchesReleaseDateBucket(2010, '2010s')).toBe(true);
    expect(matchesReleaseDateBucket(2009, '2010s')).toBe(false);
    expect(matchesReleaseDateBucket(2020, '2010s')).toBe(false);

    expect(matchesReleaseDateBucket(2009, 'pre2010')).toBe(true);
    expect(matchesReleaseDateBucket(2010, 'pre2010')).toBe(false);
    expect(matchesReleaseDateBucket(null, 'pre2010')).toBe(false);

    expect(matchesReleaseDateBucket(null, 'unknown')).toBe(true);
    expect(matchesReleaseDateBucket(2022, 'unknown')).toBe(false);
  });

  it('filters by query, service, status, and release date bucket together', () => {
    const items: SampleItem[] = [
      makeItem({
        key: '1',
        title: 'Severance',
        services: ['ATVP'],
        releaseYear: 2022,
        releaseTimestamp: new Date(2022, 1, 18).getTime(),
        statusValue: 'on',
      }),
      makeItem({
        key: '2',
        title: 'The Dark Knight',
        services: ['NF', 'AMZN'],
        releaseYear: 2008,
        releaseTimestamp: new Date(2008, 6, 18).getTime(),
        statusValue: 'missing',
      }),
      makeItem({
        key: '3',
        title: 'Interstellar',
        services: ['AMZN'],
        releaseYear: 2014,
        releaseTimestamp: new Date(2014, 10, 7).getTime(),
        statusValue: 'imported',
      }),
      makeItem({
        key: '4',
        title: 'Unknown Classic',
        services: ['AMZN'],
        releaseYear: null,
        releaseTimestamp: null,
        statusValue: 'missing',
      }),
    ];

    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, q: 'dark' }).map((i) => i.key),
    ).toEqual(['2']);
    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, service: 'AMZN' }).map((i) => i.key),
    ).toEqual(['3', '2', '4']);
    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, service: 'AMZN', status: 'missing' }).map(
        (i) => i.key,
      ),
    ).toEqual(['2', '4']);
    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, dateBucket: '2010s' }).map((i) => i.key),
    ).toEqual(['3']);
    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, dateBucket: 'unknown' }).map((i) => i.key),
    ).toEqual(['4']);
  });

  it('sorts across all 6 sort modes with missing dates placed last for date sorts', () => {
    const items: SampleItem[] = [
      makeItem({
        key: 'a',
        title: 'Beta',
        addedOrder: 0,
        statusRank: 5,
        releaseTimestamp: new Date(2015, 0, 1).getTime(),
      }),
      makeItem({
        key: 'b',
        title: 'Alpha',
        addedOrder: 2,
        statusRank: 1,
        releaseTimestamp: new Date(2024, 0, 1).getTime(),
      }),
      makeItem({
        key: 'c',
        title: 'Gamma',
        addedOrder: 1,
        statusRank: 3,
        releaseTimestamp: null,
      }),
    ];

    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, sort: 'title-asc' }).map((i) => i.key),
    ).toEqual(['b', 'a', 'c']);
    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, sort: 'title-desc' }).map((i) => i.key),
    ).toEqual(['c', 'a', 'b']);
    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, sort: 'added' }).map((i) => i.key),
    ).toEqual(['b', 'c', 'a']);
    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, sort: 'newest' }).map((i) => i.key),
    ).toEqual(['b', 'a', 'c']);
    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, sort: 'oldest' }).map((i) => i.key),
    ).toEqual(['a', 'b', 'c']);
    expect(
      filterAndSortLibrary(items, { ...DEFAULT_CRITERIA, sort: 'status' }).map((i) => i.key),
    ).toEqual(['b', 'c', 'a']);
  });

  it('sorts service tags alphabetically by full display name', () => {
    const names: Record<string, string> = {
      NF: 'Netflix',
      ATVP: 'Apple TV+',
      AMZN: 'Prime Video',
      BINGE: 'Binge',
    };
    const resolve = (tag: string) => names[tag] ?? tag;
    expect(sortServiceTagsAlphabetically(['AMZN', 'NF', 'ATVP', 'BINGE', 'NF'], resolve)).toEqual([
      'ATVP',
      'BINGE',
      'NF',
      'AMZN',
    ]);
  });

  it('builds active filter chips only for non-default criteria', () => {
    const resolve = (tag: string) => (tag === 'ATVP' ? 'Apple TV+' : tag);
    expect(
      buildActiveFilterChips(DEFAULT_CRITERIA, {
        statusOptions: SERIES_STATUS_OPTIONS,
        resolveServiceName: resolve,
      }),
    ).toEqual([]);

    expect(
      buildActiveFilterChips(
        {
          q: 'ignored-in-chips',
          service: 'ATVP',
          status: 'upgrades',
          dateBucket: '2020+',
          sort: 'newest',
        },
        {
          statusOptions: MOVIE_STATUS_OPTIONS,
          resolveServiceName: resolve,
        },
      ),
    ).toEqual([
      { field: 'service', label: 'Apple TV+' },
      { field: 'status', label: 'Upgrades' },
      { field: 'dateBucket', label: '2020 onwards' },
      { field: 'sort', label: 'Newest first' },
    ]);
  });

  it('round-trips persisted library state and ignores the retired filter field', () => {
    const key = 'ds:test:state';
    const validStatuses = SERIES_STATUS_OPTIONS.map((o) => o.value);
    writeLibraryState(key, {
      q: 'silo',
      service: 'ATVP',
      status: 'miss',
      dateBucket: '2020+',
      sort: 'newest',
      view: 'list',
      selectedIds: ['101', '202'],
      scroll: 412,
      renderLimit: 96,
    });
    expect(readLibraryState(key, validStatuses)).toEqual({
      q: 'silo',
      service: 'ATVP',
      status: 'miss',
      dateBucket: '2020+',
      sort: 'newest',
      view: 'list',
      selectedIds: ['101', '202'],
      scroll: 412,
      renderLimit: 96,
    });

    sessionStorage.setItem(
      key,
      JSON.stringify({
        q: 'bear',
        filter: 'on',
        dateBucket: 'bogus',
        sort: 'bogus',
        renderLimit: -10,
        view: 'grid',
      }),
    );
    expect(readLibraryState(key, validStatuses)).toEqual({
      q: 'bear',
      service: '',
      status: '',
      dateBucket: '',
      sort: DEFAULT_LIBRARY_SORT,
      view: 'grid',
      selectedIds: [],
      scroll: 0,
    });
  });
});

describe('openNativeDialog and closeNativeDialog', () => {
  it('uses showModal and close when available and falls back to open attribute', () => {
    const dialog = document.createElement('dialog');
    const showModal = vi.fn(() => { dialog.setAttribute('open', ''); });
    const close = vi.fn(() => { dialog.removeAttribute('open'); });
    dialog.showModal = showModal;
    dialog.close = close;
    openNativeDialog(dialog); openNativeDialog(dialog); expect(showModal).toHaveBeenCalledTimes(1);
    closeNativeDialog(dialog); closeNativeDialog(dialog); expect(close).toHaveBeenCalledTimes(1);
    Object.defineProperty(dialog, 'showModal', { value: undefined, configurable: true });
    Object.defineProperty(dialog, 'close', { value: undefined, configurable: true });
    openNativeDialog(dialog); expect(dialog.hasAttribute('open')).toBe(true);
    closeNativeDialog(dialog); expect(dialog.hasAttribute('open')).toBe(false);
  });
});

describe('shelf window', () => {
  const ROW = 100;
  const COLUMNS = 3;

  /** A 3-column grid of 30 titles, 100px a row, in a 250px tall scroller. The browser would measure it the same way. */
  function shelf(scrollTop: number, count = 30) {
    const sc = document.createElement('div');
    const list = document.createElement('div');
    const grid = document.createElement('div');
    grid.className = 'lib-grid';
    grid.style.gridTemplateColumns = '10px 10px 10px';
    sc.append(list);
    list.append(grid);
    document.body.replaceChildren(sc);
    sc.scrollTop = scrollTop;
    Object.defineProperty(sc, 'clientHeight', { value: 250 });
    sc.getBoundingClientRect = () => new DOMRect(0, 0, 30, 250);
    for (let i = 0; i < count; i++) {
      const item = document.createElement('article');
      item.dataset['itemKey'] = String(i);
      item.getBoundingClientRect = () => new DOMRect(0, Math.floor(i / COLUMNS) * ROW - sc.scrollTop, 10, ROW);
      grid.append(item);
    }
    return { sc, list };
  }

  it('keeps whole rows around the screen and the exact height of the rest', () => {
    const { sc, list } = shelf(430);
    expect(computeTopVisibleIndex(sc, list)).toBe(12);
    expect(captureShelfWindow(sc, list, { start: 0, above: 0, below: 0 }, 30, '13')).toEqual({
      start: 9, end: 24, columns: 3, above: 300, below: 200, total: 30, width: window.innerWidth,
    });
  });

  it('counts what was not drawn yet when it is left while filling in', () => {
    const { sc, list } = shelf(430);
    expect(captureShelfWindow(sc, list, { start: 60, above: 2000, below: 700 }, 120, null)).toMatchObject({
      start: 69, end: 84, above: 2300, below: 900, total: 120,
    });
  });

  it('draws everything when the opened title is out of view or nothing would be left out', () => {
    const far = shelf(430);
    expect(captureShelfWindow(far.sc, far.list, { start: 0, above: 0, below: 0 }, 30, '29')).toBeNull();
    const short = shelf(10, 9);
    expect(captureShelfWindow(short.sc, short.list, { start: 0, above: 0, below: 0 }, 9, null)).toBeNull();
  });

  it('reads a saved window back and ignores a damaged one', () => {
    const key = 'ds:test:shelf';
    const window_ = { start: 9, end: 24, columns: 3, above: 300, below: 200, total: 30, width: 1280 };
    sessionStorage.setItem(key, JSON.stringify({ scroll: 430, shelf: window_ }));
    expect(readLibraryState(key, []).shelf).toEqual(window_);
    for (const broken of [{ ...window_, end: 9 }, { ...window_, columns: 0 }, { ...window_, above: 'x' }, []]) {
      sessionStorage.setItem(key, JSON.stringify({ scroll: 430, shelf: broken }));
      expect(readLibraryState(key, []).shelf).toBeUndefined();
    }
  });

  it('tells followers of the position only when it moves', () => {
    const position = createLibraryPosition();
    const moved = vi.fn();
    const stop = position.subscribe(moved);
    position.set(0, false);
    expect(moved).not.toHaveBeenCalled();
    position.set(4, true);
    position.set(4, true);
    expect(moved).toHaveBeenCalledTimes(1);
    expect(position.get()).toEqual({ topIndex: 4, scrolled: true });
    stop();
    position.set(5, true);
    expect(moved).toHaveBeenCalledTimes(1);
  });
});
