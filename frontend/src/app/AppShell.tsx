import { Outlet, useMatches, useRouter, useRouterState } from '@tanstack/react-router';
import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type RefObject,
} from 'react';
import { SettingsModal } from '../features/settings/SettingsModal';
import type { StatePayload } from '../query/index';
import { Badge, ConfirmProvider, Icon, needing, type IconName } from '../ui/index';
import {
  useAppRuntime,
  useAppState,
  useCounts,
  useLiveRunsValue,
  useSync,
} from './AppRuntimeContext';
import { CommandPalette } from './CommandPalette';
import { FloatingProgress } from './FloatingProgress';
import { GlobalSearchModal } from './GlobalSearchModal';
import { NavigationProvider, useNavigation, useNavigationState } from './NavigationContext';
import { NotificationBell } from './NotificationBell';
import { resolveRouteMeta } from './routeMeta';

type TopNavId = 'home' | 'library' | 'schedule' | 'downloads' | 'settings';

interface TopNavItem {
  readonly id: TopNavId;
  readonly to: string;
  readonly label: string;
  readonly icon: IconName;
  readonly pinBottom?: boolean;
}

function isLibraryPath(pathname: string): boolean {
  return (
    pathname === '/series' ||
    pathname.startsWith('/series/') ||
    pathname === '/movies' ||
    pathname.startsWith('/movies/')
  );
}

function isDownloadsPath(pathname: string): boolean {
  return (
    pathname === '/downloads' ||
    pathname === '/downloads/waiting' ||
    pathname.startsWith('/downloads/log/') ||
    pathname === '/downloads/catchup' ||
    pathname === '/downloads/upgrades'
  );
}

function isSettingsPath(pathname: string): boolean {
  return (
    pathname === '/settings' ||
    pathname.startsWith('/settings/') ||
    pathname === '/services' ||
    pathname.startsWith('/services/') ||
    pathname === '/downloads/languages' ||
    pathname === '/downloads/stats'
  );
}

function historyPosition(): number | undefined {
  const navigation = (window as { navigation?: { currentEntry?: { index: number } } }).navigation;
  return navigation?.currentEntry?.index ?? (window.history.state as { index?: number } | null)?.index;
}

interface SettingsReturn {
  href: string;
  position: number | undefined;
  scrollTop: number;
  trigger: HTMLElement | null;
  link: string;
}

function isHomePath(pathname: string): boolean {
  return pathname === '/' || pathname === '/inbox';
}

function isSchedulePath(pathname: string): boolean {
  return pathname === '/schedule' || pathname.startsWith('/schedule/');
}

function matchesTopNav(id: TopNavId, pathname: string): boolean {
  switch (id) {
    case 'home':
      return isHomePath(pathname);
    case 'library':
      return isLibraryPath(pathname);
    case 'schedule':
      return isSchedulePath(pathname);
    case 'downloads':
      return isDownloadsPath(pathname);
    case 'settings':
      return isSettingsPath(pathname);
  }
}

function collectUsedServices(state: StatePayload | undefined): Set<string> {
  const used = new Set<string>();
  const seriesMap = state?.config?.series;
  if (!seriesMap) {
    return used;
  }
  for (const config of Object.values(seriesMap)) {
    if (!config || typeof config !== 'object') {
      continue;
    }
    const primary = config['service'];
    if (typeof primary === 'string' && primary) {
      used.add(primary);
    }
    const fallback = config['fallback'];
    if (
      fallback &&
      typeof fallback === 'object' &&
      !Array.isArray(fallback) &&
      (fallback as Record<string, unknown>)['title'] &&
      typeof (fallback as Record<string, unknown>)['service'] === 'string'
    ) {
      used.add((fallback as Record<string, unknown>)['service'] as string);
    }
    const sources = config['sources'];
    if (Array.isArray(sources)) {
      for (const source of sources) {
        if (
          source &&
          typeof source === 'object' &&
          typeof (source as Record<string, unknown>)['service'] === 'string'
        ) {
          used.add((source as Record<string, unknown>)['service'] as string);
        }
      }
    }
    const seasonPages = config['season_pages'];
    if (seasonPages && typeof seasonPages === 'object' && !Array.isArray(seasonPages)) {
      for (const page of Object.values(seasonPages as Record<string, unknown>)) {
        if (
          page &&
          typeof page === 'object' &&
          typeof (page as Record<string, unknown>)['service'] === 'string'
        ) {
          used.add((page as Record<string, unknown>)['service'] as string);
        }
      }
    }
  }
  return used;
}

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

interface AppShellInnerProps {
  scrollRef: RefObject<HTMLDivElement | null>;
}

function AppShellInner({ scrollRef }: AppShellInnerProps) {
  const router = useRouter();
  const resolvedLocation = useRouterState({
    select: (s) => s.resolvedLocation ?? s.location,
  });
  const matches = useMatches();
  const pathname = resolvedLocation.pathname || '/';
  const match = matches.at(-1);
  const mainKey = match?.id ?? pathname;
  const screenPath = match?.pathname ?? pathname;
  const inSettings = isSettingsPath(screenPath);
  const routeMeta = useMemo(() => resolveRouteMeta(screenPath), [screenPath]);
  const [mainRev, setMainRev] = useState(0);
  const transitionSkippedRef = useRef(false);

  const runtime = useAppRuntime();
  const { state, hasRadarr } = useAppState();
  const { counts, askCounts } = useCounts();
  const approvals = counts?.approvals;
  const waits = useLiveRunsValue(({ runs }) => runs?.filter(
    (card) => Boolean(card.prompt) || Boolean(approvals?.some((approval) => approval.run === card.id)),
  ).length ?? 0);
  const { checkSync, clearError: clearSyncError } = useSync();
  const { overlay, lastLibraryTab, staleUpdateMessage } = useNavigationState();
  const { openBell, openGlobalSearch, peekReturnAnchor, consumeReturnAnchor } = useNavigation();

  const mainRef = useRef<HTMLElement | null>(null);
  const didMountRef = useRef(false);

  const settingsReturn = useRef<SettingsReturn | null>(null);
  const settingsNavigationFocus = useRef<Element | null>(null);
  useLayoutEffect(() => {
    // Back and Forward move the browser index before the router announces the next page.
    const position = historyPosition();
    return router.subscribe('onBeforeNavigate', ({ fromLocation, toLocation }) => {
      settingsNavigationFocus.current = inSettings ? document.activeElement : null;
      if (!inSettings && fromLocation && isSettingsPath(toLocation.pathname)) {
        settingsReturn.current = {
          href: fromLocation.href,
          position,
          scrollTop: scrollRef.current?.scrollTop ?? 0,
          trigger: document.activeElement instanceof HTMLElement ? document.activeElement : null,
          link: '#' + toLocation.href,
        };
      }
    });
  }, [router, resolvedLocation, inSettings, scrollRef]);

  const closeSettings = () => {
    const origin = settingsReturn.current;
    const position = historyPosition();
    if (origin?.position !== undefined && position !== undefined && origin.position < position) {
      window.history.go(origin.position - position);
    } else {
      void router.navigate({ to: origin?.href ?? '/', replace: true, viewTransition: true });
    }
  };

  const navItems = useMemo<readonly TopNavItem[]>(
    () => [
      { id: 'home', to: '/', label: 'Home', icon: 'home' },
      {
        id: 'library',
        to: lastLibraryTab === 'movies' && hasRadarr ? '/movies' : '/series',
        label: 'Library',
        icon: 'library',
      },
      { id: 'schedule', to: '/schedule', label: 'Schedule', icon: 'cal' },
      { id: 'downloads', to: '/downloads', label: 'Downloads', icon: 'down' },
      { id: 'settings', to: '/settings', label: 'Settings', icon: 'gear', pinBottom: true },
    ],
    [lastLibraryTab, hasRadarr],
  );

  // The screen's styles switch in the commit that swaps the screen, before anything measures it. Any later and the
  // browser works out every style and the whole layout twice.
  useInsertionEffect(() => {
    const appEl = document.getElementById('app');
    if (!appEl) return;
    appEl.dataset['screen'] = routeMeta.screen;
    return () => {
      delete appEl.dataset['screen'];
    };
  }, [routeMeta]);

  // Set before child screen effects run, which can name the page themselves.
  useLayoutEffect(() => {
    document.title = `${routeMeta.label} – DownStream`;
  }, [routeMeta]);

  useEffect(() => {
    const onSkipped = () => {
      transitionSkippedRef.current = true;
    };
    const unsubResolved = router.subscribe('onResolved', () => {
      if (transitionSkippedRef.current) {
        transitionSkippedRef.current = false;
        setMainRev((n) => n + 1);
      }
    });
    window.addEventListener('downstream:transition-skipped', onSkipped);
    return () => {
      unsubResolved();
      window.removeEventListener('downstream:transition-skipped', onSkipped);
    };
  }, [router]);

  // Reset scroll position ONLY when no pending Back return anchor exists for this route.
  // Also run motion17 B opacity-only fade (125ms, 0.45 -> 1) and cancel overlapping animations on rapid nav.
  useLayoutEffect(() => {
    if (inSettings) return;
    const hasAnchor = Boolean(peekReturnAnchor(screenPath));
    if (!hasAnchor && scrollRef.current) {
      scrollRef.current.scrollTop = 0;
    }

    const mainEl = mainRef.current;
    if (!mainEl || typeof mainEl.animate !== 'function') {
      return;
    }
    if (typeof mainEl.getAnimations === 'function') {
      for (const anim of mainEl.getAnimations()) {
        anim.cancel();
      }
    }
    if (!didMountRef.current || prefersReducedMotion()) {
      return;
    }
    mainEl.animate(
      [{ opacity: 0.45 }, { opacity: 1 }],
      {
        duration: 125,
        easing: 'cubic-bezier(0.2, 0.75, 0.25, 1)',
        fill: 'none',
      },
    );
  }, [mainKey, screenPath, peekReturnAnchor, scrollRef, inSettings]);

  // Badge and sync refresh, once a move: mainKey changes first and the pathname after it.
  useEffect(() => {
    clearSyncError();
    void askCounts();
    void checkSync();
  }, [pathname, askCounts, checkSync, clearSyncError]);

  // Restore Back anchor or focus h1.
  useEffect(() => {
    if (!didMountRef.current) {
      didMountRef.current = true;
      if (!inSettings) return;
    }

    const main = mainRef.current;
    if (!main) {
      return;
    }

    if (screenPath !== pathname) return;
    const origin = inSettings ? null : settingsReturn.current;
    if (origin) settingsReturn.current = null;
    if (origin && router.state.location.href === origin.href) {
      const restore = () => {
        const trigger = origin.trigger?.isConnected && origin.trigger !== document.body
          ? origin.trigger
          : Array.from(document.querySelectorAll<HTMLAnchorElement>('#app a[href]')).find(
              (a) => a.getAttribute('href') === origin.link && a.getClientRects().length > 0,
            );
        if (scrollRef.current) scrollRef.current.scrollTop = origin.scrollTop;
        trigger?.focus({ preventScroll: true });
      };
      const frame = requestAnimationFrame(restore);
      return () => { cancelAnimationFrame(frame); };
    }

    const initialFocus = inSettings ? settingsNavigationFocus.current ?? document.activeElement : null;
    const dialog = main.closest('dialog[open]');
    let focusedHeading: HTMLElement | null = null;
    const focusHeading = () => {
      const heading = main.querySelector<HTMLElement>('h1:not([data-lazy-fallback])');
      if (!heading) {
        return;
      }
      if (focusedHeading && focusedHeading.isConnected) {
        return;
      }
      const active = document.activeElement;
      if (
        active &&
        active !== document.body &&
        active !== heading &&
        !active.hasAttribute('data-lazy-fallback') &&
        (focusedHeading ||
          (inSettings && active !== initialFocus) ||
          main.contains(active) ||
          active.closest('dialog[open]') !== dialog)
      ) {
        focusedHeading = heading;
        return;
      }
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
      focusedHeading = heading;
    };

    const observer = new MutationObserver(() => {
      focusHeading();
    });
    const watchHeading = () => {
      focusHeading();
      observer.observe(main, { childList: true, subtree: true });
    };

    let raf = 0;
    if (!inSettings && peekReturnAnchor(pathname)) {
      raf = requestAnimationFrame(() => {
        const anchor = peekReturnAnchor(pathname);
        if (!anchor) {
          return;
        }
        const target = anchor.focusSelector
          ? main.querySelector<HTMLElement>(anchor.focusSelector)
          : null;
        if (anchor.focusSelector && !target) {
          // Left for the screen to restore once it has drawn the target.
          watchHeading();
          return;
        }
        if (anchor.fromGlobalSearch) {
          return;
        }
        consumeReturnAnchor(pathname);
        if (scrollRef.current) {
          scrollRef.current.scrollTop = anchor.scrollTop;
        }
        target?.focus({ preventScroll: true });
      });
    } else {
      watchHeading();
    }
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
    };
  }, [
    mainKey,
    pathname,
    inSettings,
    screenPath,
    router,
    peekReturnAnchor,
    consumeReturnAnchor,
    scrollRef,
  ]);

  const { navNeedCounts, bellUnreadCount, bellPendingCount } = useMemo(() => {
    const usedServices = collectUsedServices(state);
    const servicesNeeding = Object.entries(state?.authentication ?? {}).filter(
      ([tag, authInfo]) => Boolean(authInfo['needs_user_action']) && usedServices.has(tag),
    ).length;

    const audioQuestions = counts?.audio_questions ?? 0;
    const unread = counts?.unread ?? 0;
    const pending = waits + audioQuestions;

    const need: Record<TopNavId, number> = {
      home: 0,
      library: 0,
      schedule: 0,
      downloads: waits,
      settings: servicesNeeding + audioQuestions,
    };

    return {
      navNeedCounts: need,
      bellUnreadCount: unread,
      bellPendingCount: pending,
    };
  }, [waits, counts, state]);

  const bellBadgeCount = Math.max(bellUnreadCount, bellPendingCount);
  const bellHasUpdateDot = bellBadgeCount === 0 && Boolean(staleUpdateMessage);
  const bellAriaLabel =
    bellBadgeCount > 0
      ? `Notifications, ${String(bellBadgeCount)} unread`
      : staleUpdateMessage
        ? 'Notifications, update available'
        : 'Notifications';

  const navigateNav = useCallback(
    (event: MouseEvent<HTMLAnchorElement>, to: string) => {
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
      void router.navigate({ to, viewTransition: true });
    },
    [router],
  );

  const renderNavLink = (item: TopNavItem) => {
    const isCurrent = matchesTopNav(item.id, pathname);
    const need = navNeedCounts[item.id];
    const ariaLabel = need > 0 ? needing(item.label, need) : undefined;
    return (
      <a
        key={item.id}
        href={`#${item.to}`}
        className={item.pinBottom ? 'nav-settings' : undefined}
        aria-current={isCurrent ? 'page' : undefined}
        aria-label={ariaLabel}
        onClick={(event) => {
          navigateNav(event, item.to);
        }}
      >
        <Icon name={item.icon} />
        <span>{item.label}</span>
        {need > 0 ? <Badge count={need} /> : null}
      </a>
    );
  };

  const screen = (
    <div ref={scrollRef} className="scroll">
      {counts?.inbox_error ? <p className="fnote bad inbox-warning" role="status">{counts.inbox_error}</p> : null}
      <main
        key={`${mainKey}:${String(mainRev)}`}
        ref={mainRef}
        className="main"
        id="main"
        data-session-gen={runtime.session.getGeneration()}
      >
        <Outlet />
      </main>
    </div>
  );

  return (
    <ConfirmProvider routeKey={pathname}>
      <nav className="side" aria-label="DownStream">
        {navItems.map(renderNavLink)}
      </nav>

      <div className="top-utils">
        <button
          type="button"
          className="util-btn"
          data-global-search-trigger=""
          aria-label="Search everything"
          aria-expanded={overlay.kind === 'global-search'}
          onClick={(event) => {
            openGlobalSearch({ returnFocus: event.currentTarget });
          }}
        >
          <Icon name="search" />
        </button>
        <button
          type="button"
          className="util-btn"
          data-bell-trigger=""
          aria-label={bellAriaLabel}
          aria-expanded={overlay.kind === 'bell'}
          onClick={(event) => {
            openBell({ returnFocus: event.currentTarget });
          }}
        >
          <Icon name="bell" />
          {bellBadgeCount > 0 ? (
            <span className="util-badge num" aria-hidden="true">
              {bellBadgeCount > 99 ? '99+' : bellBadgeCount}
            </span>
          ) : bellHasUpdateDot ? (
            <span className="util-dot" aria-hidden="true" />
          ) : null}
        </button>
      </div>

      {inSettings ? (
        <SettingsModal pathname={screenPath} scrollRef={scrollRef} onClose={closeSettings}>
          {screen}
        </SettingsModal>
      ) : screen}

      <nav className="tabbar" aria-label="DownStream">
        {navItems.map(renderNavLink)}
      </nav>

      <NotificationBell />
      <GlobalSearchModal />
      <CommandPalette />
      <FloatingProgress />
    </ConfirmProvider>
  );
}

export function AppShell() {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  return (
    <NavigationProvider scrollRef={scrollRef}>
      <AppShellInner scrollRef={scrollRef} />
    </NavigationProvider>
  );
}
