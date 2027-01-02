import { useRouter, useRouterState } from '@tanstack/react-router';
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
  type RefObject,
} from 'react';
import { RETURN_TITLE_STORAGE_KEY } from '../api/session';
import { say, type IconName } from '../ui/index';
import { useAppRuntime, useAppState } from './AppRuntimeContext';

export const LIBRARY_TAB_STORAGE_KEY = 'ds:library:tab';
export { RETURN_TITLE_STORAGE_KEY };

const DEFAULT_STALE_UPDATE_MESSAGE =
  'Save changes before reloading.';

export type LibraryTab = 'series' | 'movies';
export type BellTab = 'requests' | 'updates' | 'activity';
export type BellSubview = 'main' | 'log';


export interface CommandAction {
  readonly id: string;
  readonly label: string;
  readonly group?: string;
  readonly hint?: string;
  readonly icon?: IconName;
  readonly keywords?: readonly string[];
  readonly run: () => void;
}

export interface GlobalSearchReturnState {
  readonly query: string;
  readonly scrollTop: number;
  readonly itemSelector?: string;
  readonly originPath?: string;
}

export interface ReturnAnchor {
  readonly scrollTop: number;
  readonly focusSelector?: string;
  readonly season?: number;
  readonly fromGlobalSearch?: GlobalSearchReturnState | undefined;
}

export type ActiveOverlay =
  | { readonly kind: 'none' }
  | {
      readonly kind: 'bell';
      readonly tab: BellTab;
      readonly subview: BellSubview;
      readonly returnFocus: HTMLElement | null;
      readonly savedScrollTop: number;
    }
  | {
      readonly kind: 'global-search';
      readonly returnFocus: HTMLElement | null;
      readonly query: string;
      readonly scrollTop: number;
    }
  | {
      readonly kind: 'command-palette';
      readonly returnFocus: HTMLElement | null;
    };

export interface OpenBellOptions {
  tab?: BellTab;
  subview?: BellSubview;
  returnFocus?: HTMLElement | null;
}

export interface CloseOverlayOptions {
  restoreFocus?: boolean;
  restoreScroll?: boolean;
}

export interface OpenGlobalSearchOptions {
  query?: string;
  scrollTop?: number;
  returnFocus?: HTMLElement | null;
  focusItemSelector?: string;
}

export interface OpenCommandPaletteOptions {
  returnFocus?: HTMLElement | null;
}

/** What the shell draws from. Screens read useNavigation, so opening a panel never draws them again. */
export interface NavigationState {
  readonly overlay: ActiveOverlay;
  readonly lastLibraryTab: LibraryTab;
  readonly nextSyncLabel: string | null;
  readonly staleUpdateMessage: string | null;
  readonly updateBannerCollapsed: boolean;
  readonly pendingSearchItemSelector: string | null;
}

/** Every function here keeps its identity for the life of the provider. */
export interface NavigationContextValue {
  readonly setActiveTitleLabel: (label: string | null) => void;
  readonly setNextSyncLabel: (label: string | null) => void;
  readonly dismissUpdateForLater: () => void;
  readonly reviewUpdate: () => void;
  readonly reloadApp: () => void;
  readonly openBell: (options?: OpenBellOptions) => void;
  readonly closeBell: (options?: CloseOverlayOptions) => void;
  readonly setBellTab: (tab: BellTab) => void;
  readonly setBellSubview: (subview: BellSubview) => void;
  readonly openGlobalSearch: (options?: OpenGlobalSearchOptions) => void;
  readonly closeGlobalSearch: (options?: CloseOverlayOptions) => void;
  readonly clearPendingSearchItemSelector: () => void;
  readonly openCommandPalette: (options?: OpenCommandPaletteOptions) => void;
  readonly closeCommandPalette: (options?: CloseOverlayOptions) => void;
  readonly saveReturnAnchor: (routeKey: string, anchor: ReturnAnchor) => void;
  readonly peekReturnAnchor: (routeKey: string) => ReturnAnchor | undefined;
  readonly consumeReturnAnchor: (routeKey: string) => ReturnAnchor | undefined;
  readonly goBackTo: (fallbackPath: string) => void;
  readonly registerCommandProvider: (id: string, getItems: () => CommandAction[]) => () => void;
  readonly getCommandItems: () => CommandAction[];
  readonly subscribeCommandProviders: (listener: () => void) => () => void;
  readonly getCommandProviderVersion: () => number;
}

const NavigationStateContext = createContext<NavigationState | null>(null);
const NavigationContext = createContext<NavigationContextValue | null>(null);

/** The path of the title a page belongs to: /series/1 for each of that series' pages. */
function titlePath(pathname: string): string | undefined {
  return /^\/(?:series|movies)\/\d+(?=\/|$)/.exec(pathname)?.[0];
}

/** Where the search a title was opened from is saved: under the title, or the episode opened. */
function savedSearchKey(
  anchors: ReadonlyMap<string, ReturnAnchor>,
  title: string | undefined,
): string | undefined {
  return [...anchors.keys()].find(
    (routeKey) => anchors.get(routeKey)?.fromGlobalSearch && titlePath(routeKey) === title,
  );
}

/** Set once the person presses, types or scrolls: a late restore must then leave focus and scroll alone. */
export function useMovedOn(): RefObject<boolean> {
  const movedOn = useRef(false);
  useEffect(() => {
    const note = () => {
      movedOn.current = true;
    };
    // A screen reader can send a click with no press before it.
    const signs = ['mousedown', 'touchstart', 'wheel', 'keydown', 'input', 'click'];
    for (const sign of signs) {
      window.addEventListener(sign, note, { capture: true, passive: true });
    }
    return () => {
      for (const sign of signs) {
        window.removeEventListener(sign, note, { capture: true });
      }
    };
  }, []);
  return movedOn;
}

function readStoredLibraryTab(): LibraryTab {
  try {
    if (typeof sessionStorage === 'undefined') {
      return 'series';
    }
    const stored = sessionStorage.getItem(LIBRARY_TAB_STORAGE_KEY);
    return stored === 'movies' ? 'movies' : 'series';
  } catch {
    return 'series';
  }
}

function writeStoredLibraryTab(tab: LibraryTab): void {
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.setItem(LIBRARY_TAB_STORAGE_KEY, tab);
    }
  } catch {
    // Ignore storage access errors.
  }
}

function writeReturnTitle(label: string | null): void {
  try {
    if (typeof sessionStorage === 'undefined') {
      return;
    }
    if (label && label.trim().length > 0) {
      sessionStorage.setItem(RETURN_TITLE_STORAGE_KEY, label.trim());
    } else {
      sessionStorage.removeItem(RETURN_TITLE_STORAGE_KEY);
    }
  } catch {
    // Ignore storage access errors.
  }
}

function readStateUpdateMessage(rawUpdate: unknown): string | null {
  if (!rawUpdate) {
    return null;
  }
  if (typeof rawUpdate === 'string') {
    return rawUpdate.trim() || null;
  }
  if (typeof rawUpdate === 'object' && !Array.isArray(rawUpdate)) {
    const rec = rawUpdate as Record<string, unknown>;
    if (rec['available'] === false) {
      return null;
    }
    const message = typeof rec['message'] === 'string' ? rec['message'].trim() : '';
    if (message) {
      return message;
    }
    const version =
      typeof rec['latest'] === 'string'
        ? rec['latest'].trim()
        : typeof rec['version'] === 'string'
          ? rec['version'].trim()
          : '';
    if (version) {
      return `Version ${version} is ready. Save changes before reloading.`;
    }
    if (rec['available'] === true) {
      return DEFAULT_STALE_UPDATE_MESSAGE;
    }
  }
  return null;
}

function readActiveElement(): HTMLElement | null {
  if (typeof document === 'undefined') {
    return null;
  }
  return document.activeElement instanceof HTMLElement ? document.activeElement : null;
}

function restoreElementFocus(el: HTMLElement | null): void {
  if (!el || !el.isConnected) {
    return;
  }
  queueMicrotask(() => {
    if (el.isConnected) {
      el.focus({ preventScroll: true });
    }
  });
}

export interface NavigationProviderProps {
  scrollRef?: RefObject<HTMLDivElement | null>;
  children: ReactNode;
}

export function NavigationProvider({ scrollRef, children }: NavigationProviderProps) {
  const router = useRouter();
  const runtime = useAppRuntime();
  const { state } = useAppState();
  const pathname = useRouterState({
    select: (s) => (s.resolvedLocation ?? s.location).pathname,
  });

  const [overlay, setOverlay] = useState<ActiveOverlay>({ kind: 'none' });
  const overlayRef = useRef<ActiveOverlay>(overlay);
  useEffect(() => {
    overlayRef.current = overlay;
  }, [overlay]);

  const [storedLibraryTab, setStoredLibraryTab] = useState<LibraryTab>(readStoredLibraryTab);
  const [nextSyncLabel, setNextSyncLabel] = useState<string | null>(null);
  const [preloadUpdateMessage, setPreloadUpdateMessage] = useState<string | null>(null);
  const [updateBannerCollapsed, setUpdateBannerCollapsed] = useState(false);
  const [pendingSearchItemSelector, setPendingSearchItemSelector] = useState<string | null>(null);

  const anchorsRef = useRef<Map<string, ReturnAnchor>>(new Map());
  const earlierSearches = useRef<{ routeKey: string; search: GlobalSearchReturnState }[]>([]);
  const providersRef = useRef<Map<string, () => CommandAction[]>>(new Map());
  const providerVersionRef = useRef(0);
  const providerListenersRef = useRef(new Set<() => void>());

  const getScrollContainer = useCallback((): HTMLElement | null => {
    if (scrollRef?.current) {
      return scrollRef.current;
    }
    return typeof document === 'undefined'
      ? null
      : document.querySelector<HTMLElement>('.scroll');
  }, [scrollRef]);

  const getScrollTop = useCallback((): number => {
    return getScrollContainer()?.scrollTop ?? 0;
  }, [getScrollContainer]);

  const restoreScrollTop = useCallback(
    (scrollTop: number) => {
      const container = getScrollContainer();
      if (!container) {
        return;
      }
      container.scrollTop = scrollTop;
      requestAnimationFrame(() => {
        if (container.isConnected) {
          container.scrollTop = scrollTop;
        }
      });
    },
    [getScrollContainer],
  );

  const lastLibraryTab: LibraryTab =
    pathname === '/movies' || pathname.startsWith('/movies/')
      ? 'movies'
      : pathname === '/series' || pathname.startsWith('/series/')
        ? 'series'
        : storedLibraryTab;

  // Persist lastLibraryTab to sessionStorage and mirror into state via router subscription.
  useEffect(() => {
    writeStoredLibraryTab(lastLibraryTab);
  }, [lastLibraryTab]);

  useEffect(() => {
    return router.subscribe('onResolved', (event) => {
      const nextPath = event.toLocation.pathname;
      if (nextPath === '/movies' || nextPath.startsWith('/movies/')) {
        setStoredLibraryTab('movies');
        writeStoredLibraryTab('movies');
      } else if (nextPath === '/series' || nextPath.startsWith('/series/')) {
        setStoredLibraryTab('series');
        writeStoredLibraryTab('series');
      }
      // What a title saved lasts until it is left, or it would return when the title is opened another way. Only the
      // title this one was searched for from keeps its place, as going back returns there.
      const anchors = anchorsRef.current;
      const title = titlePath(nextPath);
      earlierSearches.current = earlierSearches.current.filter((entry) => titlePath(entry.routeKey) === title);
      const search = anchors.get(savedSearchKey(anchors, title) ?? '')?.fromGlobalSearch;
      const origin = titlePath(search?.originPath ?? '');
      for (const [routeKey, anchor] of anchors) {
        const owner = titlePath(routeKey);
        if (!owner || owner === title) {
          continue;
        }
        if (owner === origin && anchor.focusSelector) {
          anchors.set(routeKey, { ...anchor, fromGlobalSearch: undefined });
        } else {
          anchors.delete(routeKey);
        }
      }
    });
  }, [router]);

  // Clear persisted ds:return:title when navigating off detail routes.
  useEffect(() => {
    if (!titlePath(pathname)) {
      writeReturnTitle(null);
    }
  }, [pathname]);

  // Clear in-memory anchors & sync label on session reset.
  useEffect(() => {
    return runtime.registerResetHook(() => {
      anchorsRef.current.clear();
      earlierSearches.current = [];
      setOverlay({ kind: 'none' });
      setNextSyncLabel(null);
      setPendingSearchItemSelector(null);
    });
  }, [runtime]);

  const setActiveTitleLabel = useCallback(
    (label: string | null) => {
      // A title's page names it as it mounts, before the router reports the move as resolved.
      if (label === null || titlePath(router.state.location.pathname)) {
        writeReturnTitle(label);
      }
    },
    [router],
  );

  const stateUpdateMessage = useMemo(
    () => readStateUpdateMessage(state?.['update']),
    [state],
  );
  const staleUpdateMessage = preloadUpdateMessage ?? stateUpdateMessage;

  const openBell = useCallback(
    (options: OpenBellOptions = {}) => {
      const current = overlayRef.current;
      const returnFocus =
        options.returnFocus !== undefined
          ? options.returnFocus
          : current.kind === 'bell'
            ? current.returnFocus
            : readActiveElement();
      const savedScrollTop =
        current.kind === 'bell' ? current.savedScrollTop : getScrollTop();
      setOverlay({
        kind: 'bell',
        tab: options.tab ?? (current.kind === 'bell' ? current.tab : 'requests'),
        subview: options.subview ?? 'main',
        returnFocus,
        savedScrollTop,
      });
    },
    [getScrollTop],
  );

  const closeBell = useCallback(
    (options: CloseOverlayOptions = {}) => {
      const current = overlayRef.current;
      if (current.kind !== 'bell') {
        return;
      }
      setOverlay({ kind: 'none' });
      if (options.restoreScroll !== false) {
        restoreScrollTop(current.savedScrollTop);
      }
      if (options.restoreFocus !== false) {
        restoreElementFocus(current.returnFocus);
      }
    },
    [restoreScrollTop],
  );

  const setBellTab = useCallback((tab: BellTab) => {
    setOverlay((prev) =>
      prev.kind === 'bell'
        ? {
            ...prev,
            tab,
            subview: 'main',
          }
        : prev,
    );
  }, []);

  const setBellSubview = useCallback((subview: BellSubview) => {
    setOverlay((prev) =>
      prev.kind === 'bell'
        ? {
            ...prev,
            subview,
          }
        : prev,
    );
  }, []);

  const openGlobalSearch = useCallback((options: OpenGlobalSearchOptions = {}) => {
    const current = overlayRef.current;
    const returnFocus =
      options.returnFocus !== undefined
        ? options.returnFocus
        : current.kind === 'global-search'
          ? current.returnFocus
          : readActiveElement();
    if (options.focusItemSelector !== undefined) {
      setPendingSearchItemSelector(options.focusItemSelector);
    } else {
      setPendingSearchItemSelector(null);
    }
    const next: ActiveOverlay = {
      kind: 'global-search',
      returnFocus,
      query: options.query ?? (current.kind === 'global-search' ? current.query : ''),
      scrollTop: options.scrollTop ?? (current.kind === 'global-search' ? current.scrollTop : 0),
    };
    overlayRef.current = next; // before it is drawn, for goBackTo
    setOverlay(next);
  }, []);

  const closeGlobalSearch = useCallback((options: CloseOverlayOptions = {}) => {
    const current = overlayRef.current;
    if (current.kind !== 'global-search') {
      return;
    }
    setPendingSearchItemSelector(null);
    setOverlay({ kind: 'none' });
    if (options.restoreFocus !== false) {
      restoreElementFocus(current.returnFocus);
    }
  }, []);

  const clearPendingSearchItemSelector = useCallback(() => {
    setPendingSearchItemSelector(null);
  }, []);

  const openCommandPalette = useCallback((options: OpenCommandPaletteOptions = {}) => {
    const current = overlayRef.current;
    const returnFocus =
      options.returnFocus !== undefined
        ? options.returnFocus
        : current.kind === 'command-palette'
          ? current.returnFocus
          : readActiveElement();
    setOverlay({
      kind: 'command-palette',
      returnFocus,
    });
  }, []);

  const closeCommandPalette = useCallback((options: CloseOverlayOptions = {}) => {
    const current = overlayRef.current;
    if (current.kind !== 'command-palette') {
      return;
    }
    setOverlay({ kind: 'none' });
    if (options.restoreFocus !== false) {
      restoreElementFocus(current.returnFocus);
    }
  }, []);

  const dismissUpdateForLater = useCallback(() => {
    setUpdateBannerCollapsed(true);
  }, []);

  const reviewUpdate = useCallback(() => {
    setUpdateBannerCollapsed(false);
    openBell({ tab: 'activity', subview: 'main' });
  }, [openBell]);

  const reloadApp = useCallback(() => {
    window.location.reload();
  }, []);

  // Listen for vite:preloadError and surface inside the Bell Activity view without losing form drafts.
  // Do NOT call event.preventDefault(): Vite 8's __vitePreload swallows the rejection and resolves
  // import() to undefined when defaultPrevented is true, which bypasses lazyScreen's catch handler
  // and crashes React.lazy with error #306.
  useEffect(() => {
    const onPreloadError = () => {
      setPreloadUpdateMessage(DEFAULT_STALE_UPDATE_MESSAGE);
      setUpdateBannerCollapsed(false);
      say(`Update available. ${DEFAULT_STALE_UPDATE_MESSAGE}`);
      openBell({ tab: 'activity', subview: 'main' });
    };
    window.addEventListener('vite:preloadError', onPreloadError);
    return () => {
      window.removeEventListener('vite:preloadError', onPreloadError);
    };
  }, [openBell]);

  const saveReturnAnchor = useCallback((routeKey: string, anchor: ReturnAnchor) => {
    const anchors = anchorsRef.current;
    const title = titlePath(routeKey);
    const previousKey = title && savedSearchKey(anchors, title);
    const previous = previousKey ? anchors.get(previousKey) : undefined;
    const search = previous?.fromGlobalSearch;
    if (previousKey && search && anchor.fromGlobalSearch && search !== anchor.fromGlobalSearch) {
      earlierSearches.current.push({ routeKey: previousKey, search });
    }
    if (previousKey && previousKey !== routeKey) {
      if (previous?.focusSelector) {
        anchors.set(previousKey, { ...previous, fromGlobalSearch: undefined });
      } else {
        anchors.delete(previousKey);
      }
      if (!anchor.fromGlobalSearch) {
        anchor = { ...anchor, fromGlobalSearch: search };
      }
    }
    anchors.set(routeKey, anchor);
  }, []);

  const peekReturnAnchor = useCallback((routeKey: string): ReturnAnchor | undefined => {
    return anchorsRef.current.get(routeKey);
  }, []);

  const consumeReturnAnchor = useCallback((routeKey: string): ReturnAnchor | undefined => {
    const found = anchorsRef.current.get(routeKey);
    if (found !== undefined) {
      anchorsRef.current.delete(routeKey);
    }
    return found;
  }, []);

  const goBackTo = useCallback(
    (fallbackPath: string) => {
      if (overlayRef.current.kind === 'global-search') {
        return; // a double-click: the first click has gone back
      }
      const { resolvedLocation, location } = router.state;
      const { pathname } = resolvedLocation ?? location;
      const title = titlePath(pathname);
      const leavesTitle = titlePath(fallbackPath) !== title;
      const routeKey = (leavesTitle && savedSearchKey(anchorsRef.current, title)) || pathname;
      const searchState = anchorsRef.current.get(routeKey)?.fromGlobalSearch;
      if (searchState) {
        anchorsRef.current.delete(routeKey);
        const earlier = earlierSearches.current.pop();
        if (earlier) {
          anchorsRef.current.set(earlier.routeKey, {
            scrollTop: 0,
            ...anchorsRef.current.get(earlier.routeKey),
            fromGlobalSearch: earlier.search,
          });
        }
        const target = searchState.originPath || fallbackPath;
        if (target && target !== pathname) {
          void router.navigate({ to: target, viewTransition: true });
        }
        queueMicrotask(() => {
          openGlobalSearch({
            query: searchState.query,
            scrollTop: searchState.scrollTop,
            ...(searchState.itemSelector !== undefined
              ? { focusItemSelector: searchState.itemSelector }
              : {}),
          });
        });
        return;
      }
      void router.navigate({ to: fallbackPath, viewTransition: true });
    },
    [openGlobalSearch, router],
  );

  const registerCommandProvider = useCallback(
    (id: string, getItems: () => CommandAction[]): (() => void) => {
      const changed = () => {
        providerVersionRef.current += 1;
        for (const listener of [...providerListenersRef.current]) listener();
      };
      providersRef.current.set(id, getItems);
      changed();
      return () => {
        if (providersRef.current.get(id) === getItems) {
          providersRef.current.delete(id);
          changed();
        }
      };
    },
    [],
  );

  const subscribeCommandProviders = useCallback((listener: () => void) => {
    const listeners = providerListenersRef.current;
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  }, []);

  const getCommandProviderVersion = useCallback(() => providerVersionRef.current, []);

  const getCommandItems = useCallback((): CommandAction[] => {
    const items: CommandAction[] = [];
    for (const provider of providersRef.current.values()) {
      try {
        items.push(...provider());
      } catch {
        // Ignore failing command provider.
      }
    }
    return items;
  }, []);

  const navigationState = useMemo<NavigationState>(
    () => ({
      overlay,
      lastLibraryTab,
      nextSyncLabel,
      staleUpdateMessage,
      updateBannerCollapsed,
      pendingSearchItemSelector,
    }),
    [
      overlay,
      lastLibraryTab,
      nextSyncLabel,
      staleUpdateMessage,
      updateBannerCollapsed,
      pendingSearchItemSelector,
    ],
  );

  const actions = useMemo<NavigationContextValue>(
    () => ({
      setActiveTitleLabel,
      setNextSyncLabel,
      dismissUpdateForLater,
      reviewUpdate,
      reloadApp,
      openBell,
      closeBell,
      setBellTab,
      setBellSubview,
      openGlobalSearch,
      closeGlobalSearch,
      clearPendingSearchItemSelector,
      openCommandPalette,
      closeCommandPalette,
      saveReturnAnchor,
      peekReturnAnchor,
      consumeReturnAnchor,
      goBackTo,
      registerCommandProvider,
      getCommandItems,
      subscribeCommandProviders,
      getCommandProviderVersion,
    }),
    [
      setActiveTitleLabel,
      dismissUpdateForLater,
      reviewUpdate,
      reloadApp,
      openBell,
      closeBell,
      setBellTab,
      setBellSubview,
      openGlobalSearch,
      closeGlobalSearch,
      clearPendingSearchItemSelector,
      openCommandPalette,
      closeCommandPalette,
      saveReturnAnchor,
      peekReturnAnchor,
      consumeReturnAnchor,
      goBackTo,
      registerCommandProvider,
      getCommandItems,
      subscribeCommandProviders,
      getCommandProviderVersion,
    ],
  );

  return (
    <NavigationContext.Provider value={actions}>
      <NavigationStateContext.Provider value={navigationState}>{children}</NavigationStateContext.Provider>
    </NavigationContext.Provider>
  );
}

export function useNavigation(): NavigationContextValue {
  const ctx = useContext(NavigationContext);
  if (!ctx) {
    throw new Error('useNavigation must be used within NavigationProvider');
  }
  return ctx;
}

export function useNavigationState(): NavigationState {
  const ctx = useContext(NavigationStateContext);
  if (!ctx) {
    throw new Error('useNavigationState must be used within NavigationProvider');
  }
  return ctx;
}

/** Changes each time a screen offers or withdraws commands. */
export function useCommandProviderVersion(): number {
  const { subscribeCommandProviders, getCommandProviderVersion } = useNavigation();
  return useSyncExternalStore(subscribeCommandProviders, getCommandProviderVersion);
}
