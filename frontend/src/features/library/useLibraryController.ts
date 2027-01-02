import {
  startTransition,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type RefObject,
} from 'react';
import { useNavigation, type CommandAction, type ReturnAnchor } from '../../app/index';
import type { ContextMenuState } from './LibraryContextMenu';
import {
  DEFAULT_LIBRARY_SORT,
  captureScrollAnchor,
  captureShelfWindow,
  computeTopVisibleIndex,
  createLibraryPosition,
  filterAndSortLibrary,
  getViewportBounds,
  itemsFromTop,
  readLibraryState,
  restoreScrollAnchor,
  shelfItems,
  writeLibraryState,
  type LibraryFilterCriteria,
  type LibraryKind,
  type LibraryPosition,
  type LibrarySortKey,
  type LibrarySortableItem,
  type LibraryViewMode,
  type ReleaseDateBucket,
  type ScrollAnchorSnapshot,
  type SelectOption,
} from './libraryState';

const LIBRARY_BATCH_SIZE = 48;
/** Enough posters for the first screen of a large monitor. The rest load as they come near. */
const EAGER_POSTERS = 24;
/** Titles added each side at a time while a returned-to shelf fills in, and the pause that lets scrolling go first. */
const FILL_BATCH_SIZE = 24;
const FILL_PAUSE_MS = 32;

export interface UseLibraryControllerOptions<T extends LibrarySortableItem> {
  readonly kind: LibraryKind;
  readonly routePath: '/series' | '/movies';
  readonly storageKey: string;
  readonly validStatuses: readonly string[];
  readonly ready: boolean;
  readonly records: readonly T[];
  readonly serviceOptions: readonly SelectOption[];
  readonly rootRef: RefObject<HTMLDivElement | null>;
  readonly listRef: RefObject<HTMLDivElement | null>;
  readonly searchInputRef: RefObject<HTMLInputElement | null>;
  readonly getTitleByKey: (key: string) => string | undefined;
  readonly onOpenDetails: (key: string) => void;
  readonly onOpenQuickPicker: (key: string) => void;
}

export interface LibraryController<T extends LibrarySortableItem> {
  /** The filters and sort in force. A service no title has any more counts as no filter. */
  readonly criteria: LibraryFilterCriteria;
  readonly visibleRecords: readonly T[];
  /** The visible titles to draw now. */
  readonly drawnRecords: readonly T[];
  readonly isEager: (drawnIndex: number) => boolean;
  /** For the last title drawn: asks for the next batch as it comes near. */
  readonly observeLastItem: ((item: HTMLElement | null) => (() => void) | undefined) | undefined;
  readonly query: string;
  readonly setQuery: (next: string) => void;
  readonly setService: (next: string) => void;
  readonly status: string;
  readonly setStatus: (next: string) => void;
  readonly dateBucket: ReleaseDateBucket;
  readonly setDateBucket: (next: ReleaseDateBucket) => void;
  readonly sort: LibrarySortKey;
  readonly setSort: (next: LibrarySortKey) => void;
  readonly view: LibraryViewMode;
  readonly switchView: (next: LibraryViewMode) => void;
  readonly selecting: boolean;
  readonly toggleSelecting: () => void;
  readonly selectedIds: ReadonlySet<string>;
  readonly toggleSelected: (key: string) => void;
  readonly removeSelected: (key: string) => void;
  readonly clearSelection: () => void;
  readonly sortFilterOpen: boolean;
  readonly setSortFilterOpen: (open: boolean) => void;
  readonly batchReviewOpen: boolean;
  readonly setBatchReviewOpen: (open: boolean) => void;
  readonly contextMenu: ContextMenuState | null;
  readonly closeContextMenu: () => void;
  readonly handleItemContextMenu: (
    event: MouseEvent<HTMLElement>,
    key: string,
    title: string,
  ) => void;
  readonly handleOpenTitleAnchor: (key: string) => void;
  readonly position: LibraryPosition;
  readonly scrollToTop: () => void;
  readonly resetFilters: () => void;
  readonly clearAllFiltersAndQuery: () => void;
}

export function getScrollContainer(root: HTMLElement | null): HTMLElement | null {
  return (
    root?.closest<HTMLElement>('.scroll') ??
    (typeof document !== 'undefined' ? document.querySelector<HTMLElement>('.scroll') : null)
  );
}

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }
  return Boolean(target.closest('input, textarea, select, [contenteditable]'));
}

function findFirstInViewportLink(
  sc: HTMLElement,
  list: HTMLElement,
): HTMLElement | null {
  const [top, bottom] = getViewportBounds(sc, list);
  const style = getComputedStyle(sc);
  const padTop = parseFloat(style.scrollPaddingTop) || 0;
  const padBottom = parseFloat(style.scrollPaddingBottom) || 0;
  const within = (el: HTMLElement, from: number, to: number) => {
    const r = el.getBoundingClientRect();
    return r.top >= from - 1 && r.bottom <= to + 1;
  };
  const links: HTMLElement[] = [];
  for (const item of itemsFromTop(sc, list)) {
    if (links.length > 0 && item.getBoundingClientRect().top >= bottom) break;
    const link = item.querySelector<HTMLElement>('.lib-open');
    if (!link) continue;
    if (within(item, top + padTop, bottom - padBottom)) return link;
    links.push(link);
  }
  return (
    links.find((link) => within(link, top + padTop, bottom - padBottom)) ??
    links.find((link) => within(link, top, bottom)) ??
    links[0] ??
    null
  );
}

function isElementInScrollViewport(
  el: HTMLElement,
  sc: HTMLElement,
  list: HTMLElement,
): boolean {
  const [top, bottom] = getViewportBounds(sc, list);
  const r = el.getBoundingClientRect();
  return r.top >= top - 1 && r.bottom <= bottom + 1;
}

export function useLibraryController<T extends LibrarySortableItem>({
  kind,
  routePath,
  storageKey,
  validStatuses,
  ready,
  records,
  serviceOptions,
  rootRef,
  listRef,
  searchInputRef,
  getTitleByKey,
  onOpenDetails,
  onOpenQuickPicker,
}: UseLibraryControllerOptions<T>): LibraryController<T> {
  const {
    saveReturnAnchor,
    peekReturnAnchor,
    consumeReturnAnchor,
    registerCommandProvider,
  } = useNavigation();

  const initial = useMemo(
    () => readLibraryState(storageKey, validStatuses, 'grid'),
    [storageKey, validStatuses],
  );

  const [query, setQuery] = useState(initial.q);
  const [service, setService] = useState(initial.service);
  const [status, setStatus] = useState(initial.status);
  const [dateBucket, setDateBucket] = useState<ReleaseDateBucket>(initial.dateBucket);
  const [sort, setSort] = useState<LibrarySortKey>(initial.sort);
  const [view, setView] = useState<LibraryViewMode>(initial.view);
  const [selectedList, setSelectedList] = useState<string[]>(() => [...initial.selectedIds]);
  const [selecting, setSelecting] = useState(initial.selectedIds.length > 0);
  const [sortFilterOpen, setSortFilterOpen] = useState(false);
  const [batchReviewOpen, setBatchReviewOpen] = useState(false);
  const [contextMenu, setContextMenu] = useState<Omit<ContextMenuState, 'isSelected'> | null>(null);
  const [returning] = useState(() => (peekReturnAnchor(routePath)?.scrollTop ?? initial.scroll) > 0);
  const [renderLimit, setRenderLimit] = useState(() => {
    return returning ? initial.renderLimit ?? Number.MAX_SAFE_INTEGER : LIBRARY_BATCH_SIZE;
  });
  const effectiveService = serviceOptions.some((option) => option.value === service) ? service : '';
  const criteria = useMemo<LibraryFilterCriteria>(
    () => ({ q: query, service: effectiveService, status, dateBucket, sort }),
    [query, effectiveService, status, dateBucket, sort],
  );
  const visibleRecords = useMemo(() => filterAndSortLibrary(records, criteria), [records, criteria]);
  const total = visibleRecords.length;

  // A shelf returned to draws the rows in view first, with space for the others, then fills in around them.
  const shelfKey = [query, service, status, dateBucket, sort, view].join('\0');
  const [drawn, setDrawn] = useState(() =>
    returning && initial.shelf?.width === window.innerWidth ? { ...initial.shelf, shelfKey } : null,
  );
  const filling = ready && drawn?.shelfKey === shelfKey && drawn.total === total ? drawn : null;
  const heldRef = useRef(drawn ?? { start: 0, end: 0, above: 0, below: 0 });
  const [eager] = useState(() => (drawn ? { start: drawn.start, end: drawn.end } : { start: 0, end: EAGER_POSTERS }));
  const isEager = (drawnIndex: number) => {
    const index = (filling?.start ?? 0) + drawnIndex;
    return index >= eager.start && index < eager.end;
  };
  const drawnRecords = filling
    ? visibleRecords.slice(filling.start, filling.end)
    : visibleRecords.slice(0, renderLimit);
  const observeLastItem = useCallback((item: HTMLElement | null) => {
    if (!item) {
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.at(-1)?.isIntersecting) {
          observer.disconnect();
          setRenderLimit((limit) => limit + LIBRARY_BATCH_SIZE);
        }
      },
      { root: getScrollContainer(item), rootMargin: '0px 0px 100%' },
    );
    observer.observe(item);
    return () => {
      observer.disconnect();
    };
  }, []);
  const [position] = useState(createLibraryPosition);

  const selectedIds = useMemo(() => new Set(selectedList), [selectedList]);
  const menu = useMemo(
    () => contextMenu && { ...contextMenu, isSelected: selectedIds.has(contextMenu.key) },
    [contextMenu, selectedIds],
  );

  const lastKeyRef = useRef<string | null>(null);
  const wasItemFocusedRef = useRef(false);
  const lastScrollTopRef = useRef<number>(initial.scroll);
  const scrollRestoredRef = useRef(false);
  const pendingReturnAnchorRef = useRef<ReturnAnchor | null>(null);
  const pendingViewAnchorRef = useRef<ScrollAnchorSnapshot | null>(null);
  const resizeAnchorRef = useRef<{ key: string; offset: number } | null>(null);
  const resizingRef = useRef(false);
  const resizeTimerRef = useRef<number | null>(null);

  const notePosition = useCallback((sc: HTMLElement, list: HTMLElement | null) => {
    position.set(
      list ? heldRef.current.start + computeTopVisibleIndex(sc, list) : position.get().topIndex,
      sc.scrollTop >= 60,
    );
  }, [position]);

  const persistRef = useRef<(leaving?: boolean) => void>(() => {});
  useEffect(() => {
    persistRef.current = (leaving = false) => {
      const sc = getScrollContainer(rootRef.current);
      const list = listRef.current;
      const shelf = leaving && scrollRestoredRef.current && sc && list && sc.scrollTop > 0
        ? captureShelfWindow(sc, list, heldRef.current, total, wasItemFocusedRef.current ? lastKeyRef.current : null)
        : null;
      writeLibraryState(storageKey, {
        q: query,
        service,
        status,
        dateBucket,
        sort,
        view,
        selectedIds: selectedList,
        renderLimit,
        scroll: scrollRestoredRef.current ? lastScrollTopRef.current : initial.scroll,
        ...(shelf ? { shelf } : {}),
      });
    };
    persistRef.current();
  }, [storageKey, query, service, status, dateBucket, sort, view, selectedList, renderLimit, total, initial.scroll, rootRef, listRef]);

  // Defer anchor consumption to a microtask so AppShell's passive effect sees the anchor
  // and skips focusing <h1>, while we restore once library items are in the DOM.
  useEffect(() => {
    let cancelled = false;
    if (peekReturnAnchor(routePath)) {
      queueMicrotask(() => {
        if (cancelled) {
          return;
        }
        const consumed = consumeReturnAnchor(routePath);
        if (consumed && !consumed.fromGlobalSearch) {
          pendingReturnAnchorRef.current = consumed;
        }
      });
    }
    return () => {
      cancelled = true;
    };
  }, [routePath, peekReturnAnchor, consumeReturnAnchor]);

  const rememberResizeAnchor = useCallback(() => {
    if (resizingRef.current) {
      return;
    }
    const sc = getScrollContainer(rootRef.current);
    const list = listRef.current;
    if (!sc || !list || !sc.clientHeight) {
      return;
    }
    const [top, bottom] = getViewportBounds(sc, list);
    const isValid = (el: HTMLElement) => {
      const r = el.getBoundingClientRect();
      return r.top >= top - 1 && r.top < bottom - 30;
    };
    const active =
      document.activeElement instanceof HTMLElement
        ? document.activeElement.closest<HTMLElement>('[data-item-key]')
        : null;
    let item = active && list.contains(active) && isValid(active) ? active : null;
    if (!item) {
      for (const el of itemsFromTop(sc, list)) {
        if (isValid(el)) {
          item = el;
          break;
        }
      }
    }
    const key = item?.dataset['itemKey'];
    if (item && key) {
      resizeAnchorRef.current = {
        key,
        offset: item.getBoundingClientRect().top - top,
      };
    }
  }, [listRef, rootRef]);

  const updateScrollPosition = useCallback(() => {
    const sc = getScrollContainer(rootRef.current);
    const list = listRef.current;
    if (!sc) {
      return;
    }
    if (scrollRestoredRef.current) {
      lastScrollTopRef.current = sc.scrollTop;
    }
    notePosition(sc, sc.clientHeight > 0 ? list : null);
    if (list && sc.clientHeight > 0) {
      rememberResizeAnchor();
    }
  }, [listRef, notePosition, rememberResizeAnchor, rootRef]);

  useEffect(() => {
    if (!ready || scrollRestoredRef.current) {
      return;
    }
    let cancelled = false;
    const raf = requestAnimationFrame(() => {
      if (cancelled || scrollRestoredRef.current) {
        return;
      }
      scrollRestoredRef.current = true;
      const sc = getScrollContainer(rootRef.current);
      const list = listRef.current;
      const anchor = pendingReturnAnchorRef.current ?? consumeReturnAnchor(routePath);
      pendingReturnAnchorRef.current = null;
      if (anchor && !anchor.fromGlobalSearch) {
        if (sc) {
          sc.scrollTop = anchor.scrollTop;
          lastScrollTopRef.current = sc.scrollTop;
        }
        if (anchor.focusSelector) {
          const target = rootRef.current?.querySelector<HTMLElement>(anchor.focusSelector);
          if (target) {
            target.focus({ preventScroll: true });
            wasItemFocusedRef.current = true;
            if (sc && list && !isElementInScrollViewport(target, sc, list)) {
              target.scrollIntoView({ block: 'nearest' });
              lastScrollTopRef.current = sc.scrollTop;
            }
          } else if (sc && list) {
            const fallbackLink = findFirstInViewportLink(sc, list);
            if (fallbackLink) {
              fallbackLink.focus({ preventScroll: true });
              wasItemFocusedRef.current = true;
            } else {
              searchInputRef.current?.focus({ preventScroll: true });
              wasItemFocusedRef.current = false;
            }
          }
        }
      } else if (sc && initial.scroll > 0) {
        sc.scrollTop = initial.scroll;
        lastScrollTopRef.current = sc.scrollTop;
        if (list) {
          const visibleLink = findFirstInViewportLink(sc, list);
          if (visibleLink) {
            visibleLink.focus({ preventScroll: true });
            wasItemFocusedRef.current = true;
          }
        }
      }
      if (sc && list) {
        notePosition(sc, list);
        rememberResizeAnchor();
      }
    });
    return () => {
      cancelled = true;
      cancelAnimationFrame(raf);
    };
  }, [ready, routePath, initial.scroll, consumeReturnAnchor, notePosition, rememberResizeAnchor, listRef, rootRef, searchInputRef]);

  // Trades the space kept for titles not drawn yet for the titles themselves, leaving those in view where they are.
  useLayoutEffect(() => {
    const list = listRef.current;
    const held = heldRef.current;
    if (!ready || !list || (!filling && !held.above && !held.below)) {
      return;
    }
    const start = filling?.start ?? 0;
    const end = filling?.end ?? 0;
    let above = filling ? held.above : 0;
    let below = filling ? held.below : 0;
    let drift = 0;
    const grew = drawn === null || (filling !== null && (start !== held.start || end !== held.end));
    if (grew) {
      const items = shelfItems(list);
      const edge = (index: number, side: 'top' | 'bottom') => items.at(index)?.getBoundingClientRect()[side] ?? 0;
      const addedAbove = edge(held.start - start, 'top') - edge(0, 'top');
      const addedBelow = edge(items.length - 1, 'bottom') - edge(held.end - start - 1, 'bottom');
      above = start > 0 ? Math.max(0, held.above - addedAbove) : 0;
      below = filling ? Math.max(0, held.below - addedBelow) : 0;
      drift = held.above - addedAbove - above;
    }
    heldRef.current = { start, end, above, below };
    // The space already accounts for what was added, so the browser's own scroll anchoring would count it twice.
    list.style.setProperty('overflow-anchor', 'none');
    list.style.paddingTop = `${String(above)}px`;
    list.style.paddingBottom = `${String(below)}px`;
    const sc = getScrollContainer(rootRef.current);
    if (drift && sc) {
      sc.scrollTop -= drift;
    }
    if (filling) {
      return;
    }
    const settled = window.setTimeout(() => {
      list.style.removeProperty('overflow-anchor');
    }, FILL_PAUSE_MS);
    return () => {
      window.clearTimeout(settled);
      list.style.removeProperty('overflow-anchor');
    };
  }, [drawn, filling, ready, listRef, rootRef]);

  useEffect(() => {
    if (!filling) {
      if (!ready || !drawn) {
        return;
      }
      // Filtered, sorted or changed while filling in: it is drawn in full now, so going back must not resume it.
      const dropped = window.setTimeout(() => { setDrawn(null); }, 0);
      return () => {
        window.clearTimeout(dropped);
      };
    }
    const timer = window.setTimeout(() => {
      const step = Math.ceil(FILL_BATCH_SIZE / filling.columns) * filling.columns;
      const start = Math.max(0, filling.start - step);
      const end = Math.min(renderLimit, filling.total, filling.end + step);
      startTransition(() => {
        setDrawn(start === 0 && end >= Math.min(renderLimit, filling.total) ? null : { ...filling, start, end });
      });
    }, FILL_PAUSE_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [drawn, filling, ready, renderLimit]);

  useEffect(() => {
    if (!ready) {
      return;
    }
    const raf = requestAnimationFrame(() => {
      updateScrollPosition();
    });
    return () => {
      cancelAnimationFrame(raf);
    };
  }, [ready, records.length, view, updateScrollPosition]);

  useLayoutEffect(() => {
    const snapshot = pendingViewAnchorRef.current;
    if (!snapshot) {
      return;
    }
    pendingViewAnchorRef.current = null;
    const sc = getScrollContainer(rootRef.current);
    const list = listRef.current;
    if (!sc || !list) {
      return;
    }
    restoreScrollAnchor(sc, list, snapshot);
    lastScrollTopRef.current = sc.scrollTop;
    notePosition(sc, list);
    rememberResizeAnchor();
  }, [view, notePosition, rememberResizeAnchor, listRef, rootRef]);

  useLayoutEffect(() => {
    const sc = getScrollContainer(rootRef.current);
    const onScroll = () => {
      updateScrollPosition();
    };
    const onFocusIn = (event: FocusEvent) => {
      const target = event.target instanceof HTMLElement ? event.target : null;
      const item = target?.closest<HTMLElement>('[data-item-key]');
      const key = item?.dataset['itemKey'];
      if (key && listRef.current?.contains(item)) {
        lastKeyRef.current = key;
        wasItemFocusedRef.current = true;
        rememberResizeAnchor();
      } else {
        wasItemFocusedRef.current = false;
      }
    };
    const onResize = () => {
      resizingRef.current = true;
      const anchor = resizeAnchorRef.current;
      const list = listRef.current;
      if (anchor && sc && list && sc.clientHeight > 0 && sc.scrollTop > 0) {
        const el = Array.from(list.querySelectorAll<HTMLElement>('[data-item-key]')).find(
          (node) => node.dataset['itemKey'] === anchor.key,
        );
        if (el) {
          const [top, bottom] = getViewportBounds(sc, list);
          const clampedOffset = Math.min(anchor.offset, (bottom - top) * 0.45);
          sc.scrollTop += el.getBoundingClientRect().top - top - clampedOffset;
          lastScrollTopRef.current = sc.scrollTop;
        }
      }
      if (resizeTimerRef.current !== null) {
        window.clearTimeout(resizeTimerRef.current);
      }
      resizeTimerRef.current = window.setTimeout(() => {
        resizingRef.current = false;
        updateScrollPosition();
      }, 150);
    };
    const onPageHide = () => {
      persistRef.current(true);
    };
    const root = rootRef.current;
    const onTouchTile = (event: PointerEvent) => {
      if (event.pointerType !== 'touch' || !event.isPrimary) {
        return;
      }
      const target = event.target instanceof Element ? event.target : null;
      if (event.type === 'pointerdown') {
        target?.closest('.lib-open')?.classList.add('pressed');
      } else {
        target?.closest('.lib-open')?.classList.remove('pressed');
        root?.querySelectorAll('.lib-open.pressed').forEach((el) => {
          el.classList.remove('pressed');
        });
      }
    };

    sc?.addEventListener('scroll', onScroll, { passive: true });
    document.addEventListener('focusin', onFocusIn);
    window.addEventListener('resize', onResize);
    window.addEventListener('pagehide', onPageHide);
    root?.addEventListener('pointerdown', onTouchTile);
    root?.addEventListener('pointerup', onTouchTile);
    root?.addEventListener('pointercancel', onTouchTile);
    return () => {
      if (sc && scrollRestoredRef.current) {
        lastScrollTopRef.current = sc.scrollTop;
      }
      sc?.removeEventListener('scroll', onScroll);
      document.removeEventListener('focusin', onFocusIn);
      window.removeEventListener('resize', onResize);
      window.removeEventListener('pagehide', onPageHide);
      root?.removeEventListener('pointerdown', onTouchTile);
      root?.removeEventListener('pointerup', onTouchTile);
      root?.removeEventListener('pointercancel', onTouchTile);
      if (resizeTimerRef.current !== null) {
        window.clearTimeout(resizeTimerRef.current);
      }
      persistRef.current(true);
    };
  }, [updateScrollPosition, rememberResizeAnchor, listRef, rootRef]);

  // Recover focus when a live refresh removes the currently focused library item.
  useLayoutEffect(() => {
    if (!ready || !scrollRestoredRef.current || !wasItemFocusedRef.current) {
      return;
    }
    const list = listRef.current;
    const sc = getScrollContainer(rootRef.current);
    if (!list || !sc) {
      return;
    }
    const active = document.activeElement;
    if (active && active !== document.body && list.contains(active)) {
      return;
    }
    const prevTop = sc.scrollTop;
    const fallbackLink = findFirstInViewportLink(sc, list);
    if (fallbackLink) {
      fallbackLink.focus({ preventScroll: true });
      sc.scrollTop = prevTop;
      wasItemFocusedRef.current = true;
    } else {
      searchInputRef.current?.focus({ preventScroll: true });
      wasItemFocusedRef.current = false;
    }
  });

  const switchView = useCallback(
    (next: LibraryViewMode) => {
      if (next === view) {
        return;
      }
      const sc = getScrollContainer(rootRef.current);
      const list = listRef.current;
      if (sc && list) {
        pendingViewAnchorRef.current = captureScrollAnchor(sc, list, lastKeyRef.current);
      }
      setView(next);
    },
    [view, listRef, rootRef],
  );

  const toggleSelected = useCallback((key: string) => {
    lastKeyRef.current = key;
    setSelectedList((prev) => {
      if (prev.includes(key)) {
        return prev.filter((id) => id !== key);
      }
      return [...prev, key];
    });
  }, []);

  const removeSelected = useCallback((key: string) => {
    setSelectedList((prev) => prev.filter((id) => id !== key));
  }, []);

  const clearSelection = useCallback(() => {
    setSelectedList([]);
    setSelecting(false);
  }, []);

  const toggleSelecting = useCallback(() => {
    setSelecting((prev) => {
      if (prev) {
        setSelectedList([]);
      }
      return !prev;
    });
  }, []);

  const handleOpenTitleAnchor = useCallback(
    (key: string) => {
      lastKeyRef.current = key;
      const sc = getScrollContainer(rootRef.current);
      const scrollTop = sc?.scrollTop ?? lastScrollTopRef.current;
      lastScrollTopRef.current = scrollTop;
      saveReturnAnchor(routePath, {
        scrollTop,
        focusSelector: `[data-item-key="${key}"] .lib-open`,
      });
    },
    [routePath, saveReturnAnchor, rootRef],
  );

  const handleItemContextMenu = useCallback(
    (event: MouseEvent<HTMLElement>, key: string, title: string) => {
      event.preventDefault();
      lastKeyRef.current = key;
      setContextMenu({ key, title, x: event.clientX, y: event.clientY });
    },
    [],
  );

  const closeContextMenu = useCallback(() => {
    setContextMenu(null);
  }, []);

  const scrollToTop = useCallback(() => {
    const sc = getScrollContainer(rootRef.current);
    if (!sc) {
      return;
    }
    sc.scrollTop = 0;
    lastScrollTopRef.current = 0;
    updateScrollPosition();
  }, [updateScrollPosition, rootRef]);

  const resetFilters = useCallback(() => {
    setService('');
    setStatus('');
    setDateBucket('');
    setSort(DEFAULT_LIBRARY_SORT);
  }, []);

  const clearAllFiltersAndQuery = useCallback(() => {
    setQuery('');
    resetFilters();
    searchInputRef.current?.focus();
  }, [resetFilters, searchInputRef]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        event.isComposing ||
        event.metaKey ||
        event.ctrlKey ||
        event.altKey ||
        document.querySelector('dialog[open]')
      ) {
        return;
      }
      if (isEditableElement(event.target)) {
        return;
      }
      if (event.key === 'Escape' && (selectedList.length > 0 || selecting)) {
        event.preventDefault();
        clearSelection();
        return;
      }
      const targetEl = event.target instanceof HTMLElement ? event.target : null;
      const itemEl = targetEl?.closest<HTMLElement>('[data-item-key]');
      const key = itemEl?.dataset['itemKey'];
      if (!itemEl || !key || !listRef.current?.contains(itemEl) || event.repeat) {
        return;
      }
      const lower = event.key.toLowerCase();
      if (lower === 'x') {
        event.preventDefault();
        toggleSelected(key);
        return;
      }
      if (lower === 'd') {
        event.preventDefault();
        onOpenQuickPicker(key);
        return;
      }
      if (event.shiftKey && event.key === 'F10') {
        event.preventDefault();
        const rect = itemEl.getBoundingClientRect();
        const title = getTitleByKey(key) ?? 'Title';
        setContextMenu({
          key,
          title,
          x: rect.left + 16,
          y: rect.bottom + 4,
        });
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [
    selectedList.length,
    selecting,
    clearSelection,
    toggleSelected,
    onOpenQuickPicker,
    getTitleByKey,
    listRef,
  ]);

  useEffect(() => {
    const providerId = `library:${kind}`;
    return registerCommandProvider(providerId, (): CommandAction[] => {
      const actions: CommandAction[] = [];
      const activeEl =
        document.activeElement instanceof HTMLElement
          ? document.activeElement.closest<HTMLElement>('[data-item-key]')
          : null;
      const focusedKey =
        activeEl && listRef.current?.contains(activeEl) ? activeEl.dataset['itemKey'] : undefined;
      const focusedTitle = focusedKey ? getTitleByKey(focusedKey) : undefined;

      if (focusedKey && focusedTitle) {
        actions.push(
          {
            id: `${providerId}:open:${focusedKey}`,
            label: `Open ${focusedTitle}`,
            group: focusedTitle,
            hint: 'Enter',
            icon: kind === 'movies' ? 'play' : 'series',
            run: () => {
              handleOpenTitleAnchor(focusedKey);
              onOpenDetails(focusedKey);
            },
          },
          {
            id: `${providerId}:dl:${focusedKey}`,
            label: `Download options for ${focusedTitle}`,
            group: focusedTitle,
            hint: 'D',
            icon: 'down',
            run: () => {
              onOpenQuickPicker(focusedKey);
            },
          },
          {
            id: `${providerId}:sel:${focusedKey}`,
            label: selectedIds.has(focusedKey)
              ? `Deselect ${focusedTitle}`
              : `Select ${focusedTitle}`,
            group: focusedTitle,
            hint: 'X',
            icon: 'check',
            run: () => {
              toggleSelected(focusedKey);
            },
          },
        );
      }

      if (selectedList.length > 0) {
        actions.push({
          id: `${providerId}:review`,
          label: `Review downloads (${String(selectedList.length)})`,
          group: 'Library',
          icon: 'down',
          run: () => {
            setBatchReviewOpen(true);
          },
        });
      }

      actions.push(
        {
          id: `${providerId}:select-mode`,
          label: selecting ? 'Cancel selection' : 'Select titles',
          group: 'Library',
          icon: 'check',
          run: toggleSelecting,
        },
        {
          id: `${providerId}:sort-filter`,
          label: 'Sort and filter',
          group: 'Library',
          icon: 'sliders',
          run: () => {
            setSortFilterOpen(true);
          },
        },
        {
          id: `${providerId}:toggle-view`,
          label: view === 'grid' ? 'Switch to List view' : 'Switch to Grid view',
          group: 'Library',
          icon: view === 'grid' ? 'list' : 'grid',
          run: () => {
            switchView(view === 'grid' ? 'list' : 'grid');
          },
        },
      );
      return actions;
    });
  }, [
    kind,
    registerCommandProvider,
    getTitleByKey,
    handleOpenTitleAnchor,
    onOpenDetails,
    onOpenQuickPicker,
    selectedIds,
    selectedList.length,
    selecting,
    toggleSelected,
    toggleSelecting,
    view,
    switchView,
    listRef,
  ]);

  return {
    criteria,
    visibleRecords,
    drawnRecords,
    isEager,
    query,
    setQuery,
    setService,
    status,
    setStatus,
    dateBucket,
    setDateBucket,
    sort,
    setSort,
    view,
    switchView,
    selecting,
    toggleSelecting,
    selectedIds,
    toggleSelected,
    removeSelected,
    clearSelection,
    sortFilterOpen,
    setSortFilterOpen,
    batchReviewOpen,
    setBatchReviewOpen,
    contextMenu: menu,
    closeContextMenu,
    handleItemContextMenu,
    handleOpenTitleAnchor,
    observeLastItem: !filling && renderLimit < total ? observeLastItem : undefined,
    position,
    scrollToTop,
    resetFilters,
    clearAllFiltersAndQuery,
  };
}
