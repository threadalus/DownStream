import {
  RiAppsLine, RiBarChartLine, RiCalendarCheckLine, RiCloseLine, RiCloudLine, RiTimeLine,
  RiDeviceLine, RiDownloadLine, RiHeadphoneLine, RiNotificationLine, RiPaletteLine,
  RiPlugLine, RiStackLine, RiTimerLine, RiToolsLine, RiTranslate, RiUserLine,
} from '@remixicon/react';
import { Link, useRouterState } from '@tanstack/react-router';
import { useCallback, useLayoutEffect, useRef, useSyncExternalStore, type ReactNode, type RefObject } from 'react';
import { useAppRuntime, useAppState, useCounts } from '../../app/AppRuntimeContext';
import { isLastInputKeyboard } from '../../router/router';
import { seat, unseatFrom } from '../../ui/announcer';
import { SettingsLeaveSheet } from './SettingsLeaveSheet';
import { getSettingsStore } from './settingsStore';
import { LIBRARIES, PART_FIELDS, type SettingsPart, type SettingsWarmCache } from './types';
import '../../ui/journeys/board.css';
import './settings-modal.css';

interface Destination {
  label: string;
  icon: typeof RiUserLine;
  to: `/settings/${SettingsPart | 'audio' | 'backups' | 'notifications' | 'profiles' | 'downloader'}`
    | '/services' | '/services/devices' | '/downloads/languages' | '/downloads/stats';
  part?: SettingsPart;
  nested?: readonly string[];
}

const groups: readonly { label: string; items: readonly Destination[] }[] = [
  { label: 'Personal', items: [
    { label: 'Account', icon: RiUserLine, to: '/settings/account', part: 'account' },
    { label: 'Display', icon: RiPaletteLine, to: '/settings/display', part: 'display', nested: ['/settings'] },
    { label: 'Notification delivery', icon: RiNotificationLine, to: '/settings/notifications' },
  ] },
  { label: 'Library', items: [
    { label: 'Audio preferences', icon: RiHeadphoneLine, to: '/settings/audio' },
    { label: 'Availability', icon: RiCalendarCheckLine, to: '/settings/availability', part: 'availability' },
    { label: 'Languages', icon: RiTranslate, to: '/downloads/languages' },
    { label: 'Services', icon: RiAppsLine, to: '/services' },
  ] },
  { label: 'Downloads', items: [
    { label: 'Automation', icon: RiTimerLine, to: '/settings/automation', part: 'automation' },
    { label: 'Scheduler', icon: RiTimeLine, to: '/settings/scheduler', part: 'scheduler' },
    { label: 'Download Profiles', icon: RiStackLine, to: '/settings/profiles', nested: ['/settings/quality'] },
    { label: 'Downloader', icon: RiDownloadLine, to: '/settings/downloader', part: 'downloads', nested: ['/settings/downloads', '/settings/options'] },
    { label: 'Statistics', icon: RiBarChartLine, to: '/downloads/stats' },
  ] },
  { label: 'System', items: [
    { label: 'Backups', icon: RiCloudLine, to: '/settings/backups' },
    { label: 'Connections', icon: RiPlugLine, to: '/settings/connections', part: 'connections' },
    { label: 'Devices', icon: RiDeviceLine, to: '/services/devices' },
    { label: 'Maintenance', icon: RiToolsLine, to: '/settings/maintenance', part: 'maintenance' },
  ] },
];

const destinations = groups.flatMap((group) => group.items);

function selectedDestination(path: string) {
  return destinations.find(({ to }) => to === path)
    ?? destinations.find(({ nested }) => nested?.includes(path))
    ?? destinations.find(({ to, nested }) =>
      path.startsWith(to + '/') || nested?.some((p) => p !== '/settings' && path.startsWith(p + '/')),
    );
}

function railSummary(item: Destination, warm: SettingsWarmCache | null): string | undefined {
  if (!warm) return;
  const settings = warm.saved.config.settings;
  const health = warm.health;
  const connected = (ok?: boolean) => ok ? 'Connected' : ok === false ? 'Not Connected' : 'Not Checked';
  switch (item.to) {
    case '/settings/connections':
      return `Sonarr ${connected(health?.sonarr?.ok)} · Downloader ${connected(health?.downloader?.ok)}`;
    case '/settings/downloader':
      return connected(health?.downloader?.ok);
    case '/settings/automation': {
      const hours = settings.sync_every_hours;
      return hours ? `Sync Every ${String(hours)} ${hours === 1 ? 'Hour' : 'Hours'}` : undefined;
    }
    case '/settings/maintenance':
    case '/settings/backups': {
      const days = settings.backup_every_days;
      return 'Automatic Backups ' + (days ? `Every ${String(days)} ${days === 1 ? 'Day' : 'Days'}` : 'Off');
    }
    case '/settings/availability':
      return LIBRARIES.map(({ label, days }) =>
        `${label} ${settings[days] ? 'every ' + String(settings[days]) + 'd' : 'Off'}`,
      ).join(' · ');
  }
  return undefined;
}

interface SettingsModalProps {
  pathname: string;
  scrollRef: RefObject<HTMLDivElement | null>;
  onClose: () => void;
  children: ReactNode;
}

// BoardUI SettingsModal, with the routed screen supplying the page and its actions.
export function SettingsModal({ pathname, scrollRef, onClose, children }: SettingsModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const railRef = useRef<HTMLElement>(null);
  const store = getSettingsStore(useAppRuntime());
  const { state } = useAppState();
  const { counts } = useCounts();
  const current = useRouterState({ select: (s) => selectedDestination(s.location.pathname) });
  const services = Object.values(state?.authentication ?? {}).filter((info) => info['needs_user_action']).length;
  const badges: Record<string, number> = {
    '/services': services,
    '/downloads/languages': counts?.audio_questions ?? 0,
  };
  const subscribe = useCallback((notify: () => void) => store.subscribe(notify), [store]);
  const warm = useSyncExternalStore(subscribe, () => store.getWarmCache());
  const unsaved = useSyncExternalStore(subscribe, () => {
    const draft = store.getPending();
    if (!draft) return '';
    return Object.entries(PART_FIELDS).filter(([part, fields]) =>
      fields.some((key) => key in draft.fields) || (part === 'connections' && Object.keys(draft.routes).length),
    ).map(([part]) => part).join(' ');
  }).split(' ');

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    // Sample once. Following .kbd would restart the entrance under the first click after typing.
    dialog.classList.toggle('entering', !isLastInputKeyboard());
    dialog.showModal();
    seat();
    return () => {
      store.setReader(null);
      unseatFrom(dialog);
      dialog.close();
    };
  }, [store]);

  useLayoutEffect(() => {
    const rail = railRef.current;
    if (!rail) return;
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
    const selected = rail.querySelector<HTMLElement>('[aria-current="page"]');
    // Its first report comes with this frame's layout. Revealing any sooner would force that layout twice.
    const observer = new ResizeObserver(() => selected?.scrollIntoView({ block: 'nearest' }));
    observer.observe(rail);
    return () => { observer.disconnect(); };
  }, [pathname, scrollRef]);

  return (
    <dialog
      className="settings-modal"
      aria-label="Settings"
      ref={dialogRef}
      onKeyDownCapture={(event) => { event.currentTarget.classList.remove('entering'); }}
      onCancel={(event) => {
        if (event.target !== event.currentTarget) return;
        event.preventDefault();
        onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="settings-panel">
        <nav ref={railRef} aria-label="Settings sections" className="settings-rail">
          {groups.map((group) => (
            <div
              key={group.label}
              role="group"
              aria-label={group.label}
              aria-current={current && group.items.includes(current) ? 'true' : undefined}
            >
              <span aria-hidden="true">{group.label}</span>
              {group.items.map((item) => {
                const count = badges[item.to] ?? 0;
                const edited = item.part && unsaved.includes(item.part);
                const summary = railSummary(item, warm);
                const offline = (item.to === '/settings/connections' && warm?.health?.sonarr?.ok === false)
                  || ((item.to === '/settings/connections' || item.to === '/settings/downloader')
                    && warm?.health?.downloader?.ok === false);
                const note = edited ? 'Unsaved' : offline ? 'Not Connected' : count ? String(count) : undefined;
                const label = note ? item.label + ' ' + note : item.label;
                return (
                  <Link
                    key={item.to}
                    to={item.to}
                    aria-description={summary}
                    title={summary ? label + ' · ' + summary : label}
                    viewTransition
                    aria-current={item === current ? 'page' : undefined}
                    activeOptions={{ exact: true }}
                  >
                    <item.icon size={20} aria-hidden="true" />
                    <span>{item.label}</span>
                    {note && <span className="settings-badge" data-count={count || undefined}>{note}</span>}
                  </Link>
                );
              })}
            </div>
          ))}
        </nav>
        <div className="settings-pane">
          <button className="settings-close" type="button" aria-label="Close settings" onClick={onClose}>
            <RiCloseLine size={16} aria-hidden="true" />
          </button>
          {children}
        </div>
      </div>
      <SettingsLeaveSheet store={store} />
    </dialog>
  );
}
