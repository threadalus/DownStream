import { useMutation, useQuery } from '@tanstack/react-query';
import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type SyntheticEvent,
} from 'react';
import { HttpError, type SessionPayload } from '../../api/index';
import {
  getThemePreference,
  resolveRouteMeta,
  setThemePreference,
  useAppRuntime,
  useSession,
  type ThemePreference,
} from '../../app/index';
import { serviceStatusQueryOptions, sessionQueryOptions, uiConfigQueryOptions, useSensitiveMutation } from '../../query/index';
import {
  FailedScreen,
  Field,
  Glyph,
  GoRow,
  Icon,
  PasswordSheet,
  Skeleton,
  connectedSummary,
  day,
  language,
  say,
  useConfirm,
  when,
} from '../../ui/index';
import {
  ChangePasswordSheet,
  DownloadBackupSheet,
  InstantUpdatesSheet,
  NewApiKeySheet,
  RestoreBackupSheet,
  WhatsNewSheet,
  WorkerSheet,
  type ChangelogData,
} from './SettingsDialogs';
import { advanceDraft, combineDrafts, onlyOurChanges, sameVersion } from './saveBase';
import {
  getSettingsStore,
  isDraftHeld,
  mergeDraftOver,
  type SettingsStore,
} from './settingsStore';
import { UpgradeScheduleDisplay, type UpgradeScheduleView } from './upgradeScheduleDisplay';
import {
  BOOL_FIELDS,
  KEY_FIELDS,
  LIBRARIES,
  LIST_FIELDS,
  MASK,
  MODE_FIELDS,
  NUM_FIELDS,
  PART_FIELDS,
  TESTED_FIELDS,
  TEST_URLS,
  asSettingsUiConfig,
  normField,
  prioOf,
  toSettingsHealth,
  toStr,
  type LibrarySpec,
  type PendingSettingsSave,
  type RecheckLibraryState,
  type RechecksMap,
  type SettingsConfig,
  type SettingsDraft,
  type SettingsPart,
  type SettingsSaveResult,
  type SettingsScreenProps,
  type SettingsUiConfigResponse,
  type SettingsValues,
  type SettingsWarmCache,
} from './types';

const RECHECKS_URL = '/api/availability/rechecks';
const RECHECKS_KEY = ['availability', 'rechecks'] as const;

type FormFieldMap = Record<string, string | boolean | string[]>;
type TestedService = 'sonarr' | 'radarr' | 'downloader';

interface ConnectionTestState {
  status: 'idle' | 'testing' | 'ok' | 'bad';
  info?: { version?: string | null; services?: number };
  error?: string;
}

function qualitySummary(settings: SettingsValues): string {
  const ladder = settings.quality_ladder;
  return ladder && ladder !== 'off' ? ladder : 'Off';
}

function audioSummary(settings: SettingsValues): string {
  const raw = typeof settings.audio_accept === 'string' ? settings.audio_accept : '';
  return raw
    .split(/[,\s]+/)
    .filter(Boolean)
    .map(language)
    .join(', ');
}

function intervalSummary(value: number | undefined, unit = 'Day'): string {
  return value ? `Every ${String(value)} ${unit}${value === 1 ? '' : 's'}` : 'Off';
}

interface UpgradeSchedule extends UpgradeScheduleView {
  running: boolean;
  stopping: boolean;
  timezone: string;
}

function UpgradeStatus({
  version,
  fallbackTimezone,
}: {
  version: string | undefined;
  fallbackTimezone: string | undefined;
}) {
  const { http } = useAppRuntime();
  const { data, error } = useQuery({
    queryKey: ['upgrades', 'schedule', version],
    queryFn: ({ signal }) => http.request<UpgradeSchedule>('/api/upgrades?schedule=1', { signal }),
    refetchInterval: (q) => q.state.data?.running ? 3000 : 15000,
  });
  const schedule: UpgradeScheduleView | undefined = data && {
    checked: data.checked,
    next: data.next,
    due: data.due,
    timezone: data.timezone,
  };
  const timezoneLabel = schedule?.timezone ?? fallbackTimezone;
  return (
    <>
      <div className="cell">Time Zone<span className="trail">{timezoneLabel ?? '—'}</span></div>
      {error ? <div className="cell bad" role="alert">{error.message}</div> : schedule && (
        <>
          <div className="cell">Last Full Check<span className="trail">{UpgradeScheduleDisplay.lastCheck(schedule)}</span></div>
          <div className="cell">Next Full Check<span className="trail">{UpgradeScheduleDisplay.nextCheck(schedule)}</span></div>
        </>
      )}
      <GoRow to="/downloads/upgrades" label="Upgrades"
        trail={error ? null : !data ? 'Loading…' : data.stopping ? 'Stopping' : data.running ? 'Running' : 'Idle'} />
    </>
  );
}

function readPartFieldsFromSettings(
  part: SettingsPart,
  settings: SettingsValues,
  overlay?: Record<string, unknown>,
): FormFieldMap {
  const combined: Record<string, unknown> = { ...settings, ...(overlay ?? {}) };
  const result: FormFieldMap = {};
  for (const name of PART_FIELDS[part]) {
    if (BOOL_FIELDS.has(name)) {
      result[name] = Boolean(combined[name]);
    } else if (LIST_FIELDS.has(name)) {
      result[name] = prioOf(combined[name]);
    } else if (KEY_FIELDS.has(name)) {
      result[name] = overlay && name in overlay ? toStr(overlay[name]) : '';
    } else {
      result[name] = toStr(combined[name]);
    }
  }
  return result;
}

function readRoutesFromConfig(
  cfg: SettingsConfig,
  services: readonly string[],
  overlay?: Record<string, string>,
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const tag of services) {
    out[tag] = overlay?.[tag] ?? cfg.service_defaults?.[tag]?.worker ?? '';
  }
  return out;
}

function computePartEdits(
  part: SettingsPart,
  formFields: FormFieldMap,
  baseSettings: SettingsValues,
): Record<string, unknown> {
  const mode = String(formFields['downloader_mode'] ?? baseSettings.downloader_mode ?? 'remote');
  const hiddenMode = part === 'connections' ? MODE_FIELDS[mode === 'local' ? 'remote' : 'local'] : [];
  const out: Record<string, unknown> = {};

  for (const name of PART_FIELDS[part]) {
    if (hiddenMode.includes(name)) {
      continue;
    }
    const raw = formFields[name];
    if (BOOL_FIELDS.has(name)) {
      const checked = Boolean(raw);
      if (checked !== Boolean(baseSettings[name])) {
        out[name] = checked;
      }
    } else if (LIST_FIELDS.has(name)) {
      const next = prioOf(raw);
      if (next.join(',') !== prioOf(baseSettings[name]).join(',')) {
        out[name] = next;
      }
    } else if (KEY_FIELDS.has(name)) {
      const str = String(raw ?? '');
      if (str && str !== baseSettings[name]) {
        out[name] = str;
      }
    } else if (NUM_FIELDS.has(name)) {
      const str = String(raw ?? '');
      const num = Number(str);
      if (str !== '' && num !== Number(baseSettings[name] ?? 0)) {
        out[name] = num;
      }
    } else {
      const str = String(raw ?? '');
      if (str !== toStr(baseSettings[name])) {
        out[name] = str;
      }
    }
  }

  return out;
}

function formDraft(
  part: SettingsPart,
  fields: FormFieldMap,
  routes: Record<string, string>,
  baseConfig: SettingsConfig,
  sent: SettingsDraft | null,
  kept?: SettingsDraft | null,
): SettingsDraft {
  const compared = { ...baseConfig.settings };
  for (const [name, value] of Object.entries(sent?.fields ?? {})) {
    const carried = kept && name in kept.fields && sent && sameVersion(baseConfig, sent.baseConfig, 'settings');
    if (kept === undefined || carried) {
      compared[name] = value;
    }
  }
  const changedRoutes: Record<string, string> = {};
  for (const [tag, worker] of Object.entries(routes)) {
    const saved = baseConfig.service_defaults?.[tag]?.worker ?? '';
    const pending = kept === undefined ||
      (kept && tag in kept.routes && sent && sameVersion(baseConfig, sent.baseConfig, 'service_defaults'));
    if (worker !== (pending ? sent?.routes[tag] ?? saved : saved)) {
      changedRoutes[tag] = worker;
    }
  }
  const editedFields = computePartEdits(part, fields, compared);
  const observed: Record<string, SettingsConfig> = {};
  if (kept) {
    for (const name of Object.keys(editedFields)) {
      observed[name] = name in kept.fields ? kept.observed?.[name] ?? kept.baseConfig : baseConfig;
    }
    for (const tag of Object.keys(changedRoutes)) {
      const key = `worker:${tag}`;
      observed[key] = tag in kept.routes ? kept.observed?.[key] ?? kept.baseConfig : baseConfig;
    }
  }
  return {
    fields: editedFields,
    routes: changedRoutes,
    fieldErrors: [],
    baseConfig: kept?.baseConfig ?? baseConfig,
    observed: kept ? observed : undefined,
  };
}

function splitDraftForPart(
  draft: SettingsDraft | null,
  part: SettingsPart,
  at: boolean,
): SettingsDraft | null {
  if (!draft) {
    return null;
  }
  const allowed = new Set<string>(PART_FIELDS[part]);
  const fields: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(draft.fields)) {
    if (allowed.has(key) === at) {
      fields[key] = value;
    }
  }
  const routes = (part === 'connections') === at ? { ...draft.routes } : {};
  const fieldErrors = draft.fieldErrors.filter(([fieldName]) => {
    const belongsHere =
      !fieldName || allowed.has(fieldName) || (part === 'connections' && fieldName.startsWith('worker:'));
    return belongsHere === at;
  });
  return {
    fields,
    routes,
    fieldErrors,
    baseConfig: draft.baseConfig,
    observed: draft.observed,
  };
}

function computeMovedErrors(
  draft: SettingsDraft | null,
  current: SettingsConfig,
  sent?: SettingsDraft | null,
  completed?: SettingsSaveResult | null,
): Array<readonly [string, string]> {
  if (!draft) {
    return [];
  }
  const errors: Array<readonly [string, string]> = [];
  const ownSettings = completed && onlyOurChanges(completed, 'settings');
  for (const [name, typed] of Object.entries(draft.fields)) {
    if (KEY_FIELDS.has(name)) {
      continue;
    }
    const nowVal = normField(name, current.settings[name]);
    const seen = ownSettings && name in completed.sent.fields
      ? completed.saved
      : draft.observed?.[name] ?? draft.baseConfig;
    const baseVal = normField(name, seen.settings[name]);
    const typedVal = normField(name, typed);
    const own = sent && name in sent.fields && nowVal === normField(name, sent.fields[name]);
    if (!own && nowVal !== baseVal && nowVal !== typedVal) {
      errors.push([name, 'Changed elsewhere since you typed this. Save puts yours in its place.']);
    }
  }
  const ownRoutes = completed && onlyOurChanges(completed, 'service_defaults');
  for (const [tag, typed] of Object.entries(draft.routes)) {
    const key = `worker:${tag}`;
    const seen = ownRoutes && tag in completed.sent.routes
      ? completed.saved
      : draft.observed?.[key] ?? draft.baseConfig;
    const now = current.service_defaults?.[tag]?.worker ?? '';
    const before = seen.service_defaults?.[tag]?.worker ?? '';
    if (now !== before && now !== typed && now !== sent?.routes[tag]) {
      errors.push([key, 'Changed elsewhere since you typed this. Save puts yours in its place.']);
    }
  }
  return errors;
}

function sameFormValue(a: string | boolean | string[] | undefined, b: string | boolean | string[] | undefined): boolean {
  if (Array.isArray(a) || Array.isArray(b)) {
    return prioOf(a).join(',') === prioOf(b).join(',');
  }
  return a === b;
}

function deriveServices(
  saved: SettingsUiConfigResponse,
  serviceNames: Record<string, string>,
): string[] {
  const cfg = saved.config;
  const fromSeries = Object.values(cfg.series ?? {}).flatMap((series) => {
    if (!series) {
      return [];
    }
    const tags: string[] = [];
    if (typeof series['service'] === 'string' && series['service']) {
      tags.push(series['service']);
    }
    if (Array.isArray(series['sources'])) {
      for (const src of series['sources']) {
        if (
          typeof src === 'object' &&
          src !== null &&
          typeof (src as Record<string, unknown>)['service'] === 'string'
        ) {
          tags.push((src as Record<string, unknown>)['service'] as string);
        }
      }
    }
    return tags;
  });
  const known = [
    ...saved.services,
    ...Object.keys(cfg.service_defaults ?? {}),
    ...fromSeries,
    ...(cfg.settings.service_priority ?? []),
  ];
  const labelOf = (tag: string) => serviceNames[tag] ?? tag;
  return [...new Set(known)].sort((a, b) => labelOf(a).localeCompare(labelOf(b)));
}

function isWarmCacheUsable(
  warm: SettingsWarmCache | null,
  kept: SettingsDraft | null,
  needsSession: boolean,
  needsHealth: boolean,
  part: SettingsPart | undefined,
): warm is SettingsWarmCache {
  if (!warm) {
    return false;
  }
  if (isDraftHeld(kept) || (kept?.fieldErrors.length ?? 0) > 0) {
    return false;
  }
  if (needsSession && !warm.me) {
    return false;
  }
  if (needsHealth && !warm.health) {
    return false;
  }
  if (part === 'availability' && !warm.runs) {
    return false;
  }
  return true;
}

export function SettingsScreen({ part }: SettingsScreenProps) {
  const runtime = useAppRuntime();
  const { signOut } = useSession();
  const confirm = useConfirm();
  const store: SettingsStore = useMemo(() => getSettingsStore(runtime), [runtime]);
  const [themePref, setThemePref] = useState<ThemePreference>(() => getThemePreference());

  const partName = resolveRouteMeta(part ? `/settings/${part}` : '/settings').label;
  const needsHealth = !part || part === 'connections';
  const needsSession = !part || part === 'account';

  // Read warm cache + kept draft once on mount via state initializer (pure render)
  const [initialBoot] = useState(() => {
    const kept = store.peekDraft();
    const warm = store.getWarmCache();
    const usableWarm = isWarmCacheUsable(warm, kept, needsSession, needsHealth, part)
      ? warm
      : null;
    const checkingDraft = part !== undefined && store.getSectionSave(part) !== null && !store.completedSave(part)
      && isDraftHeld(splitDraftForPart(kept, part, true));
    return { kept, warm: usableWarm, checkingDraft };
  });

  const initialWarmRef = useRef<SettingsWarmCache | null>(initialBoot.warm);
  const retainedDraftRef = useRef<SettingsDraft | null>(initialBoot.kept);

  const [loading, setLoading] = useState(() => initialBoot.warm === null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [pageError, setPageError] = useState<string | null>(null);

  const [config, setConfig] = useState<SettingsConfig | null>(
    () => initialBoot.warm?.saved.config ?? null,
  );
  const [sessionData, setSessionData] = useState<SessionPayload | null>(
    () => initialBoot.warm?.me ?? null,
  );
  const [serviceNames, setServiceNames] = useState<Record<string, string>>(
    () => initialBoot.warm?.saved.service_names ?? {},
  );
  const [services, setServices] = useState<string[]>(() =>
    initialBoot.warm
      ? deriveServices(
          initialBoot.warm.saved,
          initialBoot.warm.saved.service_names,
        )
      : [],
  );
  const [rechecks, setRechecks] = useState<RechecksMap>(
    () => initialBoot.warm?.runs ?? {},
  );
  const [startingRechecks, setStartingRechecks] = useState<Set<string>>(() => new Set());

  const [formFields, setFormFields] = useState<FormFieldMap>(() => {
    if (!part || !initialBoot.warm) {
      return {};
    }
    return readPartFieldsFromSettings(part, initialBoot.warm.saved.config.settings);
  });
  const [formRoutes, setFormRoutes] = useState<Record<string, string>>(() => {
    if (part !== 'connections' || !initialBoot.warm) {
      return {};
    }
    const svcs = deriveServices(
      initialBoot.warm.saved,
      initialBoot.warm.saved.service_names,
    );
    return readRoutesFromConfig(initialBoot.warm.saved.config, svcs);
  });
  const [restDraft, setRestDraft] = useState<SettingsDraft | null>(null);
  const [hubDraft, setHubDraft] = useState(initialBoot.kept);
  const [retainedDraft, setRetainedDraft] = useState(initialBoot.kept);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [savingBtn, setSavingBtn] = useState(false);

  const [testStates, setTestStates] = useState<Record<TestedService, ConnectionTestState>>({
    sonarr: { status: 'idle' },
    radarr: { status: 'idle' },
    downloader: { status: 'idle' },
  });

  // Modals / sheets
  const [workerIdx, setWorkerIdx] = useState<number | null>(null);
  const [instantUpdatesOpen, setInstantUpdatesOpen] = useState(false);
  const [changePwOpen, setChangePwOpen] = useState(false);
  const [newApiKeyOpen, setNewApiKeyOpen] = useState(false);
  const [downloadBackupOpen, setDownloadBackupOpen] = useState(false);
  const [restoreBackupOpen, setRestoreBackupOpen] = useState(false);
  const [whatsNewData, setWhatsNewData] = useState<ChangelogData | null>(null);
  const [proxyConfirmOpen, setProxyConfirmOpen] = useState(false);

  // Account action busy states
  const [deletingKey, setDeletingKey] = useState(false);
  const [signingOutOthers, setSigningOutOthers] = useState(false);
  const [signingOut, setSigningOut] = useState(false);

  // Priority add dropdown value
  const [prioPick, setPrioPick] = useState('');

  // Refs for async safety and draft synchronization
  const mountedRef = useRef(true);
  const touchedRef = useRef(false);
  const discardedRef = useRef(false);
  const formRef = useRef<HTMLFormElement | null>(null);
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  const accountGroupRef = useRef<HTMLDivElement | null>(null);
  const openerActRef = useRef<string | null>(null);
  const prioBoxRef = useRef<HTMLDivElement | null>(null);

  const configRef = useRef(config);
  const formFieldsRef = useRef(formFields);
  const formRoutesRef = useRef(formRoutes);
  const restDraftRef = useRef(restDraft);
  const hubDraftRef = useRef(hubDraft);
  const fieldErrorsRef = useRef(fieldErrors);
  const formErrorRef = useRef(formError);
  const servicesRef = useRef(services);
  const partRef = useRef(part);

  const inFlightSaveRef = useRef<PendingSettingsSave | null>(null);
  const loadSeqRef = useRef(0);
  const rechecksSeededRef = useRef(false);
  const prevPartRef = useRef<SettingsPart | undefined>(part);
  const pendingLoadRef = useRef<{ warm: SettingsWarmCache | null } | null>({ warm: initialBoot.warm });
  const testSeqRef = useRef<Record<TestedService, number>>({
    sonarr: 0,
    radarr: 0,
    downloader: 0,
  });

  const draftReadId = useId();
  const uiConfigQuery = useQuery({
    ...uiConfigQueryOptions(runtime.http),
    refetchOnMount: 'always',
    ...(initialBoot.checkingDraft && { queryKey: ['settings', 'draft', draftReadId], gcTime: 0 }),
  });
  const sessionQuery = useQuery({ ...sessionQueryOptions(runtime.http), enabled: needsSession, refetchOnMount: 'always' });
  const statusQuery = useQuery({ ...serviceStatusQueryOptions(runtime.http, 'default'), enabled: needsHealth, refetchOnMount: 'always' });
  const rechecksQuery = useQuery({
    queryKey: RECHECKS_KEY,
    queryFn: async ({ signal }): Promise<RechecksMap> => {
      const seeded = rechecksSeededRef.current;
      const latest = await runtime.http.request<RechecksMap>(seeded ? RECHECKS_URL : `${RECHECKS_URL}?services=1`, { signal });
      rechecksSeededRef.current = true;
      const prev = seeded ? runtime.queryClient.getQueryData<RechecksMap>(RECHECKS_KEY) : undefined;
      if (!prev) return latest;
      const merged: RechecksMap = { ...prev };
      for (const [id, entry] of Object.entries(latest)) merged[id] = { ...(prev[id] ?? {}), ...entry };
      return merged;
    },
    enabled: part === 'availability',
    staleTime: 0,
    refetchOnMount: 'always',
    refetchInterval: (q) => {
      if (!q.state.data) return false;
      if (q.state.status === 'error' || q.state.error !== null) return 15000;
      return Object.values(q.state.data).some((s) => Boolean(s.running)) ? 1000 : 15000;
    },
  });
  const { refetch: refetchConfig } = uiConfigQuery, { refetch: refetchSession } = sessionQuery;
  const { refetch: refetchStatus } = statusQuery, { refetch: refetchRechecks } = rechecksQuery;
  const { mutateAsync: mutateSaveDraft } = useSensitiveMutation((v: { draft: SettingsDraft; extra?: Record<string, unknown>; onSend?: (base: SettingsConfig) => void }) => store.saveDraft(v.draft, v.extra, v.onSend));
  const { mutateAsync: mutateTestConn } = useSensitiveMutation((v: { what: TestedService; payload: Record<string, string> }) => runtime.http.request<{ version?: string | null; services?: number }>(TEST_URLS[v.what], { method: 'POST', body: v.payload }));
  const deleteKeyMut = useMutation({ mutationFn: () => runtime.http.request('/api/api-key/delete', { method: 'POST', body: {} }) });
  const signOutOthersMut = useMutation({ mutationFn: () => runtime.http.request('/api/logout-others', { method: 'POST', body: {} }) });
  const newsSeenMut = useMutation({ mutationFn: (ids: string[]) => runtime.http.request('/api/news/seen', { method: 'POST', body: { ids } }) });
  const forceRecheckMut = useMutation({ mutationFn: (v: { library: 'movies' | 'tv'; mode: 'full' | 'partial' }) => runtime.http.request<RecheckLibraryState>(RECHECKS_URL, { method: 'POST', body: v }) });

  useEffect(() => {
    configRef.current = config;
  }, [config]);
  useEffect(() => {
    formFieldsRef.current = formFields;
  }, [formFields]);
  useEffect(() => {
    formRoutesRef.current = formRoutes;
  }, [formRoutes]);
  useEffect(() => {
    restDraftRef.current = restDraft;
  }, [restDraft]);
  useEffect(() => {
    hubDraftRef.current = hubDraft;
  }, [hubDraft]);
  useEffect(() => {
    fieldErrorsRef.current = fieldErrors;
  }, [fieldErrors]);
  useEffect(() => {
    formErrorRef.current = formError;
  }, [formError]);
  useEffect(() => {
    servicesRef.current = services;
  }, [services]);
  useEffect(() => {
    partRef.current = part;
  }, [part]);

  const svcLabel = useCallback(
    (tag: string) => serviceNames[tag] ?? tag,
    [serviceNames],
  );

  // Clear field errors + form error
  const clearRefusals = useCallback(() => {
    setFieldErrors({});
    setFormError(null);
  }, []);

  const applyRefusals = useCallback((errors: ReadonlyArray<readonly [string, string]>) => {
    const nextFieldErrors: Record<string, string> = {};
    let nextFormError: string | null = null;
    for (const [name, msg] of errors) {
      if (name) {
        if (!(name in nextFieldErrors)) {
          nextFieldErrors[name] = msg;
        }
      } else {
        nextFormError = msg;
      }
    }
    setFieldErrors(nextFieldErrors);
    setFormError(nextFormError);
  }, []);

  // Present fresh data into state (merging any kept draft)
  const present = useCallback(
    (data: SettingsWarmCache, keptDraft: SettingsDraft | null, completed?: SettingsSaveResult | null) => {
      const retained = keptDraft && completed ? advanceDraft(keptDraft, completed) : keptDraft;
      const cfg = data.saved.config;
      const names = data.saved.service_names;
      const svcs = deriveServices(data.saved, names);

      setConfig(cfg);
      configRef.current = cfg;
      if (data.me) {
        setSessionData(data.me);
      }
      setServiceNames(names);
      setServices(svcs);
      servicesRef.current = svcs;
      setRechecks(data.runs ?? {});
      setLoading(false);
      setLoadError(null);

      // Sync initial connection health badges
      setTestStates({
        sonarr: data.health?.sonarr?.ok
          ? {
              status: 'ok',
              info: {
                version: data.health.sonarr.version ?? null,
                ...(data.health.sonarr.services !== undefined
                  ? { services: data.health.sonarr.services }
                  : {}),
              },
            }
          : data.health?.sonarr?.ok === false
            ? { status: 'bad', error: data.health.sonarr.error ?? 'Not Connected' }
            : { status: 'idle' },
        radarr: data.health?.radarr?.ok
          ? {
              status: 'ok',
              info: {
                version: data.health.radarr.version ?? null,
                ...(data.health.radarr.services !== undefined
                  ? { services: data.health.radarr.services }
                  : {}),
              },
            }
          : data.health?.radarr?.ok === false
            ? { status: 'bad', error: data.health.radarr.error ?? 'Not Connected' }
            : { status: 'idle' },
        downloader: data.health?.downloader?.ok
          ? {
              status: 'ok',
              info: {
                version: data.health.downloader.version ?? null,
                ...(data.health.downloader.services !== undefined
                  ? { services: data.health.downloader.services }
                  : {}),
              },
            }
          : data.health?.downloader?.ok === false
            ? { status: 'bad', error: data.health.downloader.error ?? 'Not Connected' }
            : { status: 'idle' },
      });

      if (!part) {
        setHubDraft(retained);
        hubDraftRef.current = retained;
        setRestDraft(null);
        restDraftRef.current = null;
        return;
      }

      setHubDraft(null);
      hubDraftRef.current = null;
      const here = splitDraftForPart(retained, part, true);
      retainedDraftRef.current = here;
      setRetainedDraft(here);
      const movedErrors = computeMovedErrors(here, cfg, store.getSectionSave(part), completed);
      store.sectionLoaded(part, cfg, here, completed);
      const rest = splitDraftForPart(retained, part, false);
      const nextFields = readPartFieldsFromSettings(part, cfg.settings, here?.fields);
      const nextRoutes =
        part === 'connections' ? readRoutesFromConfig(cfg, svcs, here?.routes) : {};

      setFormFields(nextFields);
      formFieldsRef.current = nextFields;
      setFormRoutes(nextRoutes);
      formRoutesRef.current = nextRoutes;
      setRestDraft(isDraftHeld(rest) || (rest?.fieldErrors.length ?? 0) > 0 ? rest : null);
      restDraftRef.current =
        isDraftHeld(rest) || (rest?.fieldErrors.length ?? 0) > 0 ? rest : null;

      const allErrors = [...movedErrors, ...(here?.fieldErrors ?? [])];
      applyRefusals(allErrors);
    },
    [applyRefusals, part, store],
  );

  // Load settings data via TanStack Query refetch
  const loadData = useCallback(
    async (cancelRefetch = true, keptOverride?: SettingsDraft | null) => {
      const mine = ++loadSeqRef.current;
      if (part === 'availability') rechecksSeededRef.current = false;
      pendingLoadRef.current = null;
      const completed = part ? store.completedSave(part) : null;
      try {
        const [savedRes, meRes, statusRes, runsRes] = await Promise.all([
          refetchConfig({ cancelRefetch, throwOnError: true }),
          needsSession ? refetchSession({ cancelRefetch, throwOnError: true }) : Promise.resolve(null),
          needsHealth ? refetchStatus({ cancelRefetch, throwOnError: true }) : Promise.resolve(null),
          part === 'availability' ? refetchRechecks({ cancelRefetch, throwOnError: true }) : Promise.resolve(null),
        ]);
        if (!mountedRef.current || mine !== loadSeqRef.current || !savedRes.data) {
          return;
        }
        const prevCache = store.getWarmCache();
        const fresh: SettingsWarmCache = {
          saved: asSettingsUiConfig(savedRes.data),
          me: meRes?.data ?? prevCache?.me ?? null,
          health: statusRes?.data ? toSettingsHealth(statusRes.data) : (prevCache?.health ?? null),
          runs: runsRes?.data ?? prevCache?.runs ?? null,
        };
        store.setWarmCache(fresh);
        present(fresh, keptOverride === undefined ? hubDraftRef.current : keptOverride, completed);
      } catch (caught: unknown) {
        if (!mountedRef.current || mine !== loadSeqRef.current) {
          return;
        }
        store.setWarmCache(null);
        const message = caught instanceof Error ? caught.message : String(caught);
        setLoading(false);
        setLoadError(message);
      }
    },
    [needsHealth, needsSession, part, present, refetchConfig, refetchRechecks, refetchSession, refetchStatus, store],
  );

  const reqFetching = uiConfigQuery.isFetching || (needsSession && sessionQuery.isFetching)
    || (needsHealth && statusQuery.isFetching) || (part === 'availability' && rechecksQuery.isFetching);
  const reqError = uiConfigQuery.error ?? (needsSession ? sessionQuery.error : null)
    ?? (needsHealth ? statusQuery.error : null) ?? (part === 'availability' ? rechecksQuery.error : null);

  useEffect(() => {
    if (prevPartRef.current !== part) {
      prevPartRef.current = part;
      if (part === 'availability') rechecksSeededRef.current = false;
      const carried = store.getDraft();
      if (carried) hubDraftRef.current = carried;
      pendingLoadRef.current = { warm: null };
    }
    const pending = pendingLoadRef.current;
    if (!pending || reqFetching) return;
    if (reqError) {
      pendingLoadRef.current = null;
      store.setWarmCache(null);
      if (pending.warm) setPageError(reqError.message);
      else { setLoading(false); setLoadError(reqError.message); }
      return;
    }
    if (!uiConfigQuery.data || (needsSession && !sessionQuery.data) || (needsHealth && !statusQuery.data) || (part === 'availability' && !rechecksQuery.data)) return;
    const { warm } = pending;
    pendingLoadRef.current = null;
    if (warm && warm !== store.getWarmCache()) return;
    const prevCache = store.getWarmCache();
    const fresh: SettingsWarmCache = {
      saved: asSettingsUiConfig(uiConfigQuery.data),
      me: (needsSession ? sessionQuery.data : null) ?? prevCache?.me ?? null,
      health: (needsHealth && statusQuery.data ? toSettingsHealth(statusQuery.data) : null) ?? prevCache?.health ?? null,
      runs: (part === 'availability' ? rechecksQuery.data : null) ?? prevCache?.runs ?? null,
    };
    const completed = part ? store.completedSave(part) : null;
    if (initialBoot.checkingDraft && completed && (['settings', 'service_defaults'] as const).some(
      (unit) => sameVersion(fresh.saved.config, completed.sent.baseConfig, unit) && !sameVersion(fresh.saved.config, completed.saved, unit),
    )) {
      void loadData();
      return;
    }
    if (!initialBoot.checkingDraft || completed) store.setWarmCache(fresh);
    const isClean = !touchedRef.current && !formRef.current?.contains(document.activeElement);
    if (!warm || (isClean && inFlightSaveRef.current === null && !store.getPending() && JSON.stringify(warm) !== JSON.stringify(fresh))) {
      present(fresh, hubDraftRef.current, completed);
    }
  }, [initialBoot.checkingDraft, loadData, needsHealth, needsSession, part, present, rechecksQuery.data, reqError, reqFetching, sessionQuery.data, statusQuery.data, store, uiConfigQuery.data]);

  // Commit changes to server
  const commitSave = useCallback(
    async (
      extra: Record<string, unknown> = {},
      leaving = false,
    ): Promise<void> => {
      const currentConfig = configRef.current;
      const activePart = partRef.current;
      if (!currentConfig || !activePart) {
        return;
      }

      const askedFields = { ...formFieldsRef.current };
      const askedRoutes = formRoutesRef.current;
      const local = formDraft(
        activePart,
        askedFields,
        askedRoutes,
        currentConfig,
        store.getSectionSave(activePart),
        retainedDraftRef.current,
      );
      const previous = store.completedSave(activePart);
      const keyOrigins: Record<string, SettingsConfig> = {};
      for (const name of Object.keys(local.fields)) {
        const origin = local.observed?.[name];
        if (KEY_FIELDS.has(name) && origin) {
          keyOrigins[name] = origin;
        }
      }
      const edits = leaving
        ? combineDrafts(restDraftRef.current, local)
        : {
            ...local,
            baseConfig: currentConfig,
            observed: Object.keys(keyOrigins).length ? keyOrigins : undefined,
          };
      const draft = advanceDraft(edits, previous);
      const mineEra = store.getEra();
      let requestBase: SettingsConfig | undefined;
      const result = mutateSaveDraft({ draft, extra, onSend: (base) => { requestBase = base; } });
      const saving = { part: activePart, sent: draft, result };
      inFlightSaveRef.current = saving;
      let answer: SettingsSaveResult | undefined;
      try {
        answer = await result;
      } catch (caught: unknown) {
        if (mineEra !== store.getEra()) return;
        const err = caught instanceof Error ? caught : new Error(String(caught));
        const status = caught instanceof HttpError ? caught.status : 0;
        const names = Object.keys(draft.fields);
        const failedDraft: SettingsDraft = {
          ...draft,
          fieldErrors: [[status === 400 && names.length === 1 ? (names[0] ?? '') : '', err.message]],
        };
        if (!mountedRef.current) {
          store.takeFailedSave(failedDraft, mineEra, requestBase);
        } else if (!(status === 403 && extra['password'])) {
          applyRefusals([...failedDraft.fieldErrors, ...computeMovedErrors(retainedDraftRef.current, currentConfig)]);
        }
        throw err;
      } finally {
        if (inFlightSaveRef.current === saving) {
          inFlightSaveRef.current = null;
        }
      }

      if (!answer || !mountedRef.current || mineEra !== store.getEra()) {
        return;
      }
      const { saved } = answer;
      setConfig(saved);
      configRef.current = saved;
      const rest = restDraftRef.current;
      const kept = !leaving && rest ? advanceDraft(rest, store.completedSave(), answer) : null;
      setRestDraft(kept);
      restDraftRef.current = kept;

      const fields = formFieldsRef.current;
      const routes = formRoutesRef.current;
      const during = formDraft(activePart, fields, routes, currentConfig, draft);
      const observed: Record<string, SettingsConfig> = {};
      for (const name of Object.keys(during.fields)) {
        observed[name] = name in draft.fields ? saved : currentConfig;
      }
      for (const tag of Object.keys(during.routes)) {
        observed[`worker:${tag}`] = tag in draft.routes ? saved : currentConfig;
      }
      const retained = isDraftHeld(during) ? { ...during, observed } : null;
      retainedDraftRef.current = retained;
      setRetainedDraft(retained);
      applyRefusals(computeMovedErrors(retained, saved));

      const nextFields = readPartFieldsFromSettings(activePart, saved.settings);
      for (const name of PART_FIELDS[activePart]) {
        if (!sameFormValue(fields[name], askedFields[name])) nextFields[name] = fields[name] ?? '';
      }
      formFieldsRef.current = nextFields;
      setFormFields(nextFields);
      if (activePart === 'connections') {
        const nextRoutes = readRoutesFromConfig(saved, servicesRef.current, during.routes);
        formRoutesRef.current = nextRoutes;
        setFormRoutes(nextRoutes);
      }

      say('Saved');
    },
    [applyRefusals, mutateSaveDraft, store],
  );

  // Build current draft snapshot (matching settings.js read())
  const readCurrentDraft = useCallback(() => {
    const activePart = partRef.current;
    const currentConfig = configRef.current;
    if (!activePart || !currentConfig) {
      return hubDraftRef.current;
    }

    const saving = inFlightSaveRef.current;
    const local = formDraft(
      activePart,
      formFieldsRef.current,
      formRoutesRef.current,
      currentConfig,
      saving?.sent ?? store.getSectionSave(activePart),
      saving ? undefined : retainedDraftRef.current,
    );
    for (const [k, msg] of Object.entries(fieldErrorsRef.current)) {
      local.fieldErrors.push([k, msg]);
    }
    if (formErrorRef.current) {
      local.fieldErrors.unshift(['', formErrorRef.current]);
    }

    const draft = combineDrafts(restDraftRef.current, local);
    return {
      ...(saving ? advanceDraft(draft, store.completedSave(activePart)) : draft),
      save: async (extra?: Record<string, unknown>) => {
        await saving?.result.catch((error: unknown) => {
          if (error instanceof HttpError && error.status === 400 &&
            !Object.keys(saving.sent.fields).some((key) => key in draft.fields)) throw error;
        });
        await commitSave(extra, true);
      },
    };
  }, [commitSave, store]);

  // Register live reader on the store and persist draft on unmount when staying inside /settings
  useEffect(() => {
    mountedRef.current = true;
    discardedRef.current = false;
    touchedRef.current = false;

    const myReader = {
      read: readCurrentDraft,
      discard: () => {
        discardedRef.current = true;
        retainedDraftRef.current = null;
        setRetainedDraft(null);
        setHubDraft(null);
        hubDraftRef.current = null;
        setRestDraft(null);
        restDraftRef.current = null;
      },
      refuse: (message: string, targetField: string) => {
        if (hubDraftRef.current) {
          const updated: SettingsDraft = {
            ...hubDraftRef.current,
            fieldErrors: [[targetField, message]],
          };
          setHubDraft(updated);
          hubDraftRef.current = updated;
        }
      },
      saving: () => inFlightSaveRef.current,
      take: (failed: SettingsDraft, requestBase?: SettingsConfig) => {
        const activePart = partRef.current;
        const currentConfig = configRef.current;
        if (!activePart || !currentConfig) {
          const merged = mergeDraftOver(failed, hubDraftRef.current, requestBase);
          setHubDraft(merged);
          hubDraftRef.current = merged;
          if (!activePart && currentConfig) {
            void loadData(true, merged);
          }
          return;
        }
        const here = splitDraftForPart(failed, activePart, true);
        const rest = splitDraftForPart(failed, activePart, false);

        if (here) {
          const local = formDraft(
            activePart, formFieldsRef.current, formRoutesRef.current, currentConfig, null, retainedDraftRef.current,
          );
          const retained = mergeDraftOver(here, local, requestBase);
          if (isDraftHeld(here)) {
            retainedDraftRef.current = retained;
            setRetainedDraft(retained);
          }
          setFormFields((prev) => {
            const next = { ...prev };
            for (const [name, val] of Object.entries(here.fields)) {
              if (!(name in local.fields)) {
                if (BOOL_FIELDS.has(name)) {
                  next[name] = Boolean(val);
                } else if (LIST_FIELDS.has(name)) {
                  next[name] = prioOf(val);
                } else {
                  next[name] = toStr(val);
                }
              }
            }
            formFieldsRef.current = next;
            return next;
          });
          if (activePart === 'connections') {
            setFormRoutes((prev) => {
              const next = { ...prev };
              for (const [tag, worker] of Object.entries(here.routes)) {
                if (!(tag in local.routes)) {
                  next[tag] = worker;
                }
              }
              formRoutesRef.current = next;
              return next;
            });
          }
          const movedErrors = computeMovedErrors(retained, currentConfig);
          applyRefusals([...movedErrors, ...here.fieldErrors]);
        }

        if (rest && (isDraftHeld(rest) || rest.fieldErrors.length > 0)) {
          const mergedRest = mergeDraftOver(rest, restDraftRef.current, requestBase);
          setRestDraft(mergedRest);
          restDraftRef.current = mergedRest;
        }
      },
      drop: async () => {
        configRef.current = null;
        setConfig(null);
        setRestoreBackupOpen(false);
        retainedDraftRef.current = null;
        setRetainedDraft(null);
        inFlightSaveRef.current = null;
        setSavingBtn(false);
        setHubDraft(null);
        hubDraftRef.current = null;
        setRestDraft(null);
        restDraftRef.current = null;
        await loadData(false, null);
      },
    };
    store.setReader(myReader);
    store.setDraft(null);

    const warm = initialWarmRef.current;
    initialWarmRef.current = null;
    if (warm) {
      present(warm, hubDraftRef.current);
    }

    return () => {
      if (store.getReader() === myReader) {
        const leavingToSettings =
          typeof location !== 'undefined' && /^#\/settings(\/|$)/.test(location.hash);
        if (!discardedRef.current && leavingToSettings) {
          store.flushReader();
        } else {
          store.setReader(null);
        }
      }
      mountedRef.current = false;
    };
  }, [applyRefusals, loadData, part, present, readCurrentDraft, store]);

  // Derived edited state for current part
  const { fields: currentEdits, routes: currentRouted } = part && config
    ? formDraft(part, formFields, formRoutes, config, store.getSectionSave(part), retainedDraft)
    : { fields: {}, routes: {} };

  const isDirty =
    Object.keys(currentEdits).length > 0 || Object.keys(currentRouted).length > 0;

  useEffect(() => {
    store.notify();
  }, [store, isDirty, restDraft, hubDraft, savingBtn, fieldErrors, formError]);

  const sectionEdited = useCallback(
    (names: readonly string[], includesRoutes = false) => {
      if (names.some((name) => name in currentEdits)) {
        return true;
      }
      if (includesRoutes && Object.keys(currentRouted).length > 0) {
        return true;
      }
      return false;
    },
    [currentEdits, currentRouted],
  );

  // Field change handler
  const updateField = useCallback(
    (name: string, value: string | boolean | string[]) => {
      touchedRef.current = true;
      setFormFields((prev) => {
        const next = { ...prev, [name]: value };
        formFieldsRef.current = next;
        return next;
      });
      clearRefusals();

      // Clear test result if a tested field changed
      for (const what of ['sonarr', 'radarr', 'downloader'] as const) {
        if (TESTED_FIELDS[what].includes(name)) {
          testSeqRef.current[what] += 1;
          setTestStates((prev) => ({
            ...prev,
            [what]: { status: 'idle' },
          }));
        }
      }
    },
    [clearRefusals],
  );

  // Connection test handler
  const handleTestConnection = useCallback(
    async (what: TestedService) => {
      if (testStates[what].status === 'testing') {
        return;
      }
      const seq = ++testSeqRef.current[what];
      const payload: Record<string, string> = {};
      for (const key of TESTED_FIELDS[what]) {
        payload[key] = String(formFieldsRef.current[key] ?? '');
      }
      setTestStates((prev) => ({ ...prev, [what]: { status: 'testing' } }));
      try {
        const answer = await mutateTestConn({ what, payload });
        if (!mountedRef.current || seq !== testSeqRef.current[what]) {
          return;
        }
        // Check if edited meanwhile
        if (
          TESTED_FIELDS[what].some(
            (key) => String(formFieldsRef.current[key] ?? '') !== payload[key],
          )
        ) {
          return;
        }
        setTestStates((prev) => ({
          ...prev,
          [what]: { status: 'ok', info: answer },
        }));
        say(connectedSummary(answer));
      } catch (caught: unknown) {
        if (!mountedRef.current || seq !== testSeqRef.current[what]) {
          return;
        }
        if (
          TESTED_FIELDS[what].some(
            (key) => String(formFieldsRef.current[key] ?? '') !== payload[key],
          )
        ) {
          return;
        }
        const msg = caught instanceof Error ? caught.message : String(caught);
        setTestStates((prev) => ({
          ...prev,
          [what]: { status: 'bad', error: msg },
        }));
        say(msg);
      }
    },
    [mutateTestConn, testStates],
  );

  // Form submit handler
  const handleSubmit = async (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!config || !part || savingBtn || !isDirty) {
      return;
    }
    if ('proxy_auth_header' in currentEdits || 'proxy_auth_from' in currentEdits) {
      setProxyConfirmOpen(true);
      return;
    }
    setSavingBtn(true);
    try {
      await commitSave();
    } catch (caught: unknown) {
      if (!mountedRef.current) {
        return;
      }
      const err = caught instanceof Error ? caught : new Error(String(caught));
      say(err.message);
    } finally {
      if (mountedRef.current) {
        setSavingBtn(false);
      }
    }
  };

  // Workers save (preserves unsaved form edits and updates renamed/removed worker routes!)
  const handleSaveWorkers = useCallback(
    async (
      changes: Pick<SettingsDraft, 'fields' | 'routes'>,
      announcement: string,
      wasName = '',
      nowName = '',
    ) => {
      const currentConfig = configRef.current;
      if (!currentConfig) {
        return;
      }
      const previous = store.completedSave('connections');
      const answer = await mutateSaveDraft({ draft: { ...changes, baseConfig: currentConfig, fieldErrors: [] } });
      if (!answer || !mountedRef.current) {
        return;
      }
      const { saved } = answer;
      const draft = readCurrentDraft();
      const keep = draft && advanceDraft(draft, previous, answer);
      if (keep && wasName) {
        const updatedRoutes: Record<string, string> = {};
        for (const [tag, worker] of Object.entries(keep.routes)) {
          if (worker === wasName) {
            if (nowName) {
              updatedRoutes[tag] = nowName;
            }
          } else {
            updatedRoutes[tag] = worker;
          }
        }
        keep.routes = updatedRoutes;
      }
      setConfig(saved);
      configRef.current = saved;
      say(announcement);
      await loadData(true, keep);
    },
    [loadData, mutateSaveDraft, readCurrentDraft, store],
  );

  // Account renew session (preserving focus on active action button or heading)
  const renewSession = useCallback(async () => {
    const activeEl = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const activeAct =
      activeEl && accountGroupRef.current?.contains(activeEl)
        ? activeEl.dataset['act']
        : undefined;
    try {
      const me = (await refetchSession({ throwOnError: true })).data;
      if (!mountedRef.current || !me) {
        return;
      }
      setPageError(null);
      setSessionData(me);
      const prevCache = store.getWarmCache();
      if (prevCache) {
        store.setWarmCache({ ...prevCache, me });
      }
      const focusAct = activeAct ?? openerActRef.current;
      openerActRef.current = null;
      if (focusAct) {
        queueMicrotask(() => {
          const nextBtn = accountGroupRef.current?.querySelector<HTMLElement>(
            `[data-act="${focusAct}"]`,
          );
          (nextBtn ?? headingRef.current)?.focus();
        });
      }
    } catch (caught: unknown) {
      if (!mountedRef.current) {
        return;
      }
      setPageError(caught instanceof Error ? caught.message : String(caught));
    }
  }, [refetchSession, store]);

  const handleDeleteApiKey = async () => {
    if (deletingKey) {
      return;
    }
    const ok = await confirm({ title: 'Delete the API key?', action: 'Delete' });
    if (!ok || !mountedRef.current) {
      return;
    }
    setDeletingKey(true);
    try {
      await deleteKeyMut.mutateAsync();
      say('API key deleted');
      await renewSession();
      headingRef.current?.focus();
    } catch (caught: unknown) {
      setPageError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setDeletingKey(false);
    }
  };

  const handleSignOutOthers = async () => {
    if (signingOutOthers) {
      return;
    }
    const ok = await confirm({
      title: 'Sign Out Other Devices?',
      action: 'Sign Out',
      text: 'Every other browser signed in to DownStream has to sign in again.',
    });
    if (!ok || !mountedRef.current) {
      return;
    }
    setSigningOutOthers(true);
    try {
      await signOutOthersMut.mutateAsync();
      say('Other devices signed out');
    } catch (caught: unknown) {
      setPageError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setSigningOutOthers(false);
    }
  };

  const handleSignOut = async () => {
    if (signingOut) {
      return;
    }
    const ok = await confirm({
      title: 'Sign out of this browser?',
      text: 'Downloads will keep running.',
      action: 'Sign out',
      cancelLabel: 'Cancel',
      danger: true,
    });
    if (!ok) {
      return;
    }
    setSigningOut(true);
    discardedRef.current = true;
    store.setDraft(null);
    const result = await signOut();
    if (!mountedRef.current) {
      return;
    }
    setSigningOut(false);
    if (!result.ok && !result.stale) {
      setPageError(result.error.message);
    }
  };

  const handleOpenWhatsNew = async () => {
    try {
      const data = await runtime.queryClient.query({ queryKey: ['changelog'], queryFn: ({ signal }) => runtime.http.request<ChangelogData>('/api/changelog', { signal }), staleTime: 0 });
      if (!mountedRef.current) {
        return;
      }
      const firstVersion = data.releases?.[0]?.version;
      if (firstVersion) {
        newsSeenMut.mutate([firstVersion]);
      }
      setWhatsNewData(data);
    } catch (caught: unknown) {
      if (mountedRef.current) {
        setPageError(caught instanceof Error ? caught.message : String(caught));
      }
    }
  };

  const handleForceRecheck = async (libraryId: 'movies' | 'tv', mode: 'full' | 'partial') => {
    void runtime.queryClient.cancelQueries({ queryKey: RECHECKS_KEY, exact: true });
    setStartingRechecks((prev) => new Set([...prev, libraryId]));
    try {
      const nextState = await forceRecheckMut.mutateAsync({ library: libraryId, mode });
      if (!mountedRef.current) {
        return;
      }
      setPageError(null);
      runtime.queryClient.setQueryData<RechecksMap>(RECHECKS_KEY, (prev) => ({ ...(prev ?? {}), [libraryId]: { ...(prev?.[libraryId] ?? {}), ...nextState } }));
      setRechecks((prev) => ({
        ...prev,
        [libraryId]: { ...(prev[libraryId] ?? {}), ...nextState },
      }));
    } catch (caught: unknown) {
      if (mountedRef.current) {
        setPageError(caught instanceof Error ? caught.message : String(caught));
      }
    } finally {
      if (mountedRef.current) {
        setStartingRechecks((prev) => {
          const next = new Set(prev);
          next.delete(libraryId);
          return next;
        });
      }
    }
  };

  // Focus helper for service priority buttons
  const focusPrioSelector = (selector: string) => {
    queueMicrotask(() => {
      const box = prioBoxRef.current;
      if (!box) {
        return;
      }
      const target =
        box.querySelector<HTMLElement>(selector) ??
        box.querySelector<HTMLElement>('[data-prio-pick], button:not(:disabled)');
      target?.focus();
    });
  };

  // Priority list state & available services
  const prioList = useMemo(
    () => prioOf(formFields['service_priority']),
    [formFields],
  );
  const availPrioServices = useMemo(
    () => services.filter((tag) => !prioList.includes(tag)),
    [prioList, services],
  );
  const effectivePrioPick = availPrioServices.includes(prioPick)
    ? prioPick
    : (availPrioServices[0] ?? '');

  // Helper to render text/number/url/password field bound to formFields
  const renderField = (
    name: string,
    label: string,
    options: {
      of?: string;
      type?: string;
      placeholder?: string;
      min?: number;
      max?: number;
      maxLength?: number;
      hidden?: boolean;
      ariaLabel?: string;
    } = {},
  ) => {
    const val = String(formFields[name] ?? '');
    const isKey = KEY_FIELDS.has(name);
    const keySet = isKey && Boolean(config?.settings[`${name}_set`]);
    const ariaLabel = options.ariaLabel ?? (options.of ? `${options.of} ${label}` : undefined);
    const placeholderVal = isKey ? (keySet ? MASK : undefined) : options.placeholder;
    const node = (
      <Field
        key={name}
        name={name}
        label={label}
        type={options.type ?? (isKey ? 'password' : 'text')}
        value={val}
        error={fieldErrors[name]}
        autoComplete="off"
        spellCheck={false}
        {...(placeholderVal !== undefined ? { placeholder: placeholderVal } : {})}
        {...(options.min !== undefined ? { min: options.min } : {})}
        {...(options.max !== undefined ? { max: options.max } : {})}
        inputProps={{
          ...(ariaLabel ? { 'aria-label': ariaLabel } : {}),
          ...(options.maxLength !== undefined ? { maxLength: options.maxLength } : {}),
        }}
        onChange={(e) => {
          updateField(name, e.target.value);
        }}
      />
    );
    if (options.hidden) {
      return (
        <div key={name} hidden>
          {node}
        </div>
      );
    }
    return node;
  };

  const renderToggle = (name: string, label: string) => (
    <label className="cell" key={name}>
      <span>{label}</span>
      <input
        className="switch"
        type="checkbox"
        role="switch"
        name={name}
        checked={Boolean(formFields[name])}
        onChange={(e) => {
          updateField(name, e.target.checked);
        }}
      />
    </label>
  );

  const renderConnectionBadge = (what: TestedService) => {
    const ts = testStates[what];
    if (ts.status !== 'ok' || !ts.info) {
      return null;
    }
    return (
      <span className="status ok">
        <Glyph tone="ok" icon="check" />
        {connectedSummary(ts.info)}
      </span>
    );
  };

  const renderTestRow = (what: TestedService, displayName: string) => {
    const ts = testStates[what];
    return (
      <div className="cell">
        <div data-tested="">
          {ts.status === 'testing' ? (
            <span className="status">
              <span className="spin" aria-hidden="true" />
              Testing
            </span>
          ) : ts.status === 'bad' ? (
            <div className="s bad">{ts.error}</div>
          ) : (
            <span className="quiet">Connection</span>
          )}
        </div>
        <div className="trail">
          <button
            className="btn sm"
            type="button"
            data-test={what}
            aria-label={`Test ${displayName}`}
            aria-disabled={ts.status === 'testing' ? 'true' : undefined}
            onClick={() => {
              void handleTestConnection(what);
            }}
          >
            Test
          </button>
        </div>
      </div>
    );
  };

  const activeSession = (needsSession ? sessionQuery.data : null) ?? sessionData;
  const activeRechecks = part === 'availability' ? (rechecksQuery.data ?? rechecks) : rechecks;
  const shownPageError = pageError ?? (part === 'availability' && !loading && rechecksQuery.error ? rechecksQuery.error.message : null);

  const renderLibrarySection = (lib: LibrarySpec) => {
    const state = activeRechecks[lib.id];
    const eligible = state?.services ?? [];
    const selected = prioOf(formFields[lib.services]);
    const allTags = [...new Set([...eligible, ...selected])];
    const isLibEdited = sectionEdited([lib.days, lib.mode, lib.scope, lib.services]);
    const run = state?.running ?? null;
    const last = state?.last ?? null;
    const isStarting = startingRechecks.has(lib.id);

    const issue = !state
      ? 'Status unavailable'
      : !state.connected
        ? `Set up ${lib.id === 'movies' ? 'Radarr' : 'Sonarr'} in Connections`
        : eligible.length === 0 || (selected.length > 0 && !selected.some((t) => eligible.includes(t)))
          ? 'No selected services available'
          : '';

    const messageParts = [
      issue,
      isStarting
        ? 'Starting recheck…'
        : run
          ? `Running ${run.mode} recheck · ${String(run.checked + run.skipped + run.failed)} of ${String(run.total)}`
          : isLibEdited
            ? 'Save changes before rechecking'
            : '',
      last
        ? `Last ${last.mode} recheck · ${when(last.finished_at * 1000)} · ${String(last.checked)} checked · ${String(last.skipped)} skipped · ${String(last.failed)} failed`
        : 'No rechecks yet',
      last?.error ?? '',
    ].filter(Boolean);
    const statusText = messageParts.join(' · ');
    const statusBad = Boolean(issue || last?.failed || last?.error);
    const forceDisabled = Boolean(issue || isLibEdited || run || isStarting);

    return (
      <section key={lib.id} aria-labelledby={`set-${lib.id}`} data-library={lib.id}>
        <div className="sec">
          <h2 id={`set-${lib.id}`} data-edited={isLibEdited ? '' : undefined}>
            {lib.label}
          </h2>
        </div>
        <div className="group">
          {renderField(lib.days, 'Recheck Every (days, 0 for Off)', {
            type: 'number',
            min: 0,
            max: 365,
            ariaLabel: `${lib.label} Recheck Every (days, 0 for Off)`,
          })}
          <div className="fcell">
            <label htmlFor={lib.mode}>Scheduled Recheck</label>
            <select
              className="field"
              id={lib.mode}
              name={lib.mode}
              aria-label={`${lib.label} Scheduled Recheck`}
              value={String(formFields[lib.mode] ?? 'partial')}
              onChange={(e) => {
                updateField(lib.mode, e.target.value);
              }}
            >
              <option value="partial">Partial (changes only)</option>
              <option value="full">Full</option>
            </select>
          </div>
          <div className="fcell">
            <label htmlFor={lib.scope}>Titles</label>
            <select
              className="field"
              id={lib.scope}
              name={lib.scope}
              aria-label={`${lib.label} Titles`}
              value={String(formFields[lib.scope] ?? 'all')}
              onChange={(e) => {
                updateField(lib.scope, e.target.value);
              }}
            >
              <option value="all">All</option>
              <option value="monitored">Monitored</option>
              <option value="missing">Missing</option>
            </select>
          </div>
          <details data-tags="">
            <summary className="cell go">
              <span>Services</span>
              <span className="trail">
                <span data-selection="">
                  {selected.length > 0 ? `${String(selected.length)} selected` : 'All configured'}
                </span>
                <Icon name="chev" className="chev" />
              </span>
            </summary>
            <button
              type="button"
              className="cell go"
              data-all=""
              onClick={() => {
                updateField(lib.services, []);
              }}
            >
              All Configured Services
            </button>
            {allTags.map((tag) => (
              <label className="cell" key={tag}>
                <span>
                  {svcLabel(tag)}
                  {eligible.includes(tag) ? '' : ' (Unavailable)'}
                </span>
                <input
                  type="checkbox"
                  className="switch"
                  value={tag}
                  checked={selected.includes(tag)}
                  onChange={(e) => {
                    const next = e.target.checked
                      ? [...selected, tag]
                      : selected.filter((item) => item !== tag);
                    updateField(lib.services, next);
                  }}
                />
              </label>
            ))}
          </details>
          <div className="cell">
            <div className={statusBad ? 's bad' : 's'} role="status" aria-live="polite">
              {statusText}
            </div>
          </div>
          <button
            type="button"
            className="cell go"
            data-force="full"
            disabled={forceDisabled}
            onClick={() => {
              void handleForceRecheck(lib.id, 'full');
            }}
          >
            Force full recheck
          </button>
          <button
            type="button"
            className="cell go"
            data-force="partial"
            disabled={forceDisabled}
            onClick={() => {
              void handleForceRecheck(lib.id, 'partial');
            }}
          >
            Force partial recheck
          </button>
        </div>
      </section>
    );
  };

  const prioAddId = useId();
  if (loadError !== null) {
    return (
      <FailedScreen
        label={partName}
        title={`Can’t Load ${partName}`}
        message={loadError}
        showSignOut={!part}
        signingOut={signingOut}
        onSignOut={() => {
          void handleSignOut();
        }}
        onRetry={() => {
          setLoadError(null);
          setLoading(true);
          void loadData(true);
        }}
      />
    );
  }

  const header = (
    <div className="titlebar">
      <h1 ref={headingRef} className="large" id="view-h" tabIndex={-1}>
        {partName}
      </h1>
    </div>
  );

  if (!part || part === 'display') {
    const themeOptions: ReadonlyArray<{ readonly value: ThemePreference; readonly label: string }> = [
      { value: 'light', label: 'Light' },
      { value: 'dark', label: 'Dark' },
      { value: 'system', label: 'System' },
    ];
    return (
      <>
        {header}
        {pageError && <p role="alert" className="fnote bad">{pageError}</p>}
        <div className="settings">
          <section aria-labelledby="set-appearance">
            <div className="sec">
              <h2 id="set-appearance">Appearance</h2>
            </div>
            <div className="group">
              <div className="fcell">
                <span className="theme-label">Theme</span>
                <div className="theme-seg" role="group" aria-label="Appearance">
                  {themeOptions.map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      className="theme-opt"
                      aria-pressed={themePref === opt.value}
                      onClick={() => {
                        setThemePref(setThemePreference(opt.value));
                        say(`Appearance set to ${opt.label}`);
                      }}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </section>
        </div>
      </>
    );
  }

  if (loading || !config) {
    return (
      <>
        {header}
        <div className="two">
          <div>
            <Skeleton rows={4} />
          </div>
          <div>
            <Skeleton rows={2} />
          </div>
        </div>
        <span className="sr" role="status">
          Loading settings
        </span>
      </>
    );
  }

  // Part columns
  let leftCol: ReactNode;
  let rightCol: ReactNode;

  if (part === 'connections') {
    const dlMode = String(formFields['downloader_mode'] ?? config.settings.downloader_mode ?? 'remote');
    const workers = config.settings.workers ?? [];
    const hasWorkers =
      workers.length > 0 ||
      Object.values(config.service_defaults ?? {}).some((entry) => Boolean(entry?.worker));

    const workerOptions = (current: string): Array<readonly [string, string]> => {
      const opts: Array<readonly [string, string]> = [
        ['', 'Built-in'],
        ...workers.map(
          (w): readonly [string, string] => [
            w.name,
            w.enabled === false ? `${w.name} (Disabled)` : w.name,
          ],
        ),
      ];
      if (current && !opts.some(([val]) => val === current)) {
        opts.push([current, current]);
      }
      return opts;
    };

    leftCol = (
      <>
        <section aria-labelledby="set-sonarr">
          <div className="sec">
            <h2
              id="set-sonarr"
              data-edited={
                sectionEdited([
                  'sonarr_url',
                  'sonarr_api_key',
                  'sonarr_downloads',
                  'sonarr_public_url',
                ])
                  ? ''
                  : undefined
              }
            >
              Sonarr
            </h2>
            {renderConnectionBadge('sonarr')}
          </div>
          <div className="group">
            {renderField('sonarr_url', 'URL', { type: 'url', of: 'Sonarr' })}
            {renderField('sonarr_api_key', 'API Key', { of: 'Sonarr' })}
            {renderField('sonarr_downloads', 'Downloads Folder', { of: 'Sonarr' })}
            {renderField('sonarr_public_url', 'Browser Address', { type: 'url', of: 'Sonarr' })}
            {renderTestRow('sonarr', 'Sonarr')}
            <button
              className="cell go"
              type="button"
              data-connect-sonarr=""
              onClick={() => {
                setInstantUpdatesOpen(true);
              }}
            >
              <span>Set Up Instant Updates</span>
              <span className="trail">
                <Icon name="chev" className="chev" />
              </span>
            </button>
          </div>
        </section>

        <section aria-labelledby="set-radarr">
          <div className="sec">
            <h2
              id="set-radarr"
              data-edited={
                sectionEdited(['radarr_url', 'radarr_api_key', 'radarr_downloads'])
                  ? ''
                  : undefined
              }
            >
              Radarr
            </h2>
            {renderConnectionBadge('radarr')}
          </div>
          <div className="group">
            {renderField('radarr_url', 'URL', { type: 'url', of: 'Radarr' })}
            {renderField('radarr_api_key', 'API Key', { of: 'Radarr' })}
            {renderField('radarr_downloads', 'Downloads Folder', { of: 'Radarr' })}
            {renderTestRow('radarr', 'Radarr')}
          </div>
        </section>

        <section aria-labelledby="set-downloader">
          <div className="sec">
            <h2
              id="set-downloader"
              data-edited={
                sectionEdited([
                  'downloader_mode',
                  'downloader_url',
                  'downloader_api_key',
                  'downloader_downloads',
                  'downloader_command',
                  'cookies_dir',
                  'cache_dir',
                  'downloader_config_dir',
                ])
                  ? ''
                  : undefined
              }
            >
              Downloader
            </h2>
            {renderConnectionBadge('downloader')}
          </div>
          <div className="group">
            <fieldset className="fcell">
              <legend>Runs</legend>
              <div className="seg">
                {(['remote', 'local'] as const).map((modeVal) => (
                  <label key={modeVal}>
                    <input
                      type="radio"
                      name="downloader_mode"
                      value={modeVal}
                      checked={dlMode === modeVal}
                      onChange={() => {
                        updateField('downloader_mode', modeVal);
                      }}
                    />
                    {modeVal === 'remote' ? 'Remote' : 'Local'}
                  </label>
                ))}
              </div>
            </fieldset>
            {renderField('downloader_url', 'URL', {
              type: 'url',
              of: 'Downloader',
              hidden: dlMode !== 'remote',
            })}
            {renderField('downloader_api_key', 'API Key', {
              of: 'Downloader',
              hidden: dlMode !== 'remote',
            })}
            {renderField('downloader_downloads', 'Downloads Folder', {
              of: 'Downloader',
              placeholder: config.settings.downloads ?? '',
              hidden: dlMode !== 'remote',
            })}
            {renderField('downloader_command', 'Command', {
              placeholder: 'downloader',
              hidden: dlMode !== 'local',
            })}
            {renderField('cookies_dir', 'Cookies Folder')}
            {renderField('cache_dir', 'Cache Folder')}
            {renderField('downloader_config_dir', 'Config Folder')}
            {renderTestRow('downloader', 'Downloader')}
            <GoRow to="/settings/downloader" label="Tools and Log" />
          </div>
        </section>
      </>
    );

    rightCol = (
      <>
        <section aria-labelledby="set-workers">
          <div className="sec">
            <h2 id="set-workers">Workers</h2>
          </div>
          <div className="group">
            {workers.map((worker, idx) => (
              <button
                className="cell go"
                type="button"
                key={`${worker.name}-${String(idx)}`}
                data-worker-edit={String(idx)}
                onClick={() => {
                  setWorkerIdx(idx);
                }}
              >
                <div>
                  <div className="t">{worker.name}</div>
                  <div className="s ell">
                    {worker.url}
                    {worker.enabled === false ? ' · Disabled' : ''}
                  </div>
                </div>
                <span className="trail">
                  <Icon name="chev" className="chev" />
                </span>
              </button>
            ))}
            <button
              className="cell go"
              type="button"
              data-worker-edit="-1"
              onClick={() => {
                setWorkerIdx(-1);
              }}
            >
              <span>Add Worker</span>
              <span className="trail">
                <Icon name="plus" />
              </span>
            </button>
          </div>
        </section>

        {hasWorkers && services.length > 0 ? (
          <section aria-labelledby="set-wk-svc">
            <div className="sec">
              <h2
                id="set-wk-svc"
                data-edited={sectionEdited([], true) ? '' : undefined}
              >
                Service Routing
              </h2>
            </div>
            <div className="group">
              {services.map((tag, idx) => {
                const current = formRoutes[tag] ?? '';
                const error = fieldErrors[`worker:${tag}`];
                const noteId = `wk-svc-${String(idx)}-error`;
                return (
                  <div className="fcell" key={tag}>
                    <label htmlFor={`wk-svc-${String(idx)}`}>{svcLabel(tag)}</label>
                    <select
                      className="field"
                      id={`wk-svc-${String(idx)}`}
                      data-svc-worker={tag}
                      aria-invalid={error ? 'true' : undefined}
                      aria-describedby={error ? noteId : undefined}
                      value={current}
                      onChange={(e) => {
                        touchedRef.current = true;
                        const nextVal = e.target.value;
                        setFormRoutes((prev) => {
                          const next = { ...prev, [tag]: nextVal };
                          formRoutesRef.current = next;
                          return next;
                        });
                        clearRefusals();
                      }}
                    >
                      {workerOptions(current).map(([val, label]) => (
                        <option key={val} value={val}>
                          {label}
                        </option>
                      ))}
                    </select>
                    {error ? (
                      <p className="fnote bad" id={noteId}>
                        <Icon name="alert" />
                        {error}
                      </p>
                    ) : null}
                  </div>
                );
              })}
            </div>
          </section>
        ) : null}
      </>
    );
  } else if (part === 'downloads') {
    const defaultFlagCount = Object.keys(config.defaults ?? {}).length;
    leftCol = (
      <>
        <section aria-labelledby="set-ds">
          <div className="sec">
            <h2
              id="set-ds"
              data-edited={
                sectionEdited(['downloads', 'min_free_gb', 'tmdb_api_key', 'country', 'timezone'])
                  ? ''
                  : undefined
              }
            >
              DownStream
            </h2>
          </div>
          <div className="group">
            {renderField('downloads', 'Downloads Folder', { of: 'DownStream' })}
            {renderField('min_free_gb', 'Minimum Free Disk (GB)', {
              type: 'number',
              min: 0,
              max: 100000,
            })}
            {renderField('tmdb_api_key', 'TMDB API Key')}
            {renderField('country', 'Country', { maxLength: 2, placeholder: 'AU' })}
            {renderField('timezone', 'Time Zone', { placeholder: 'Australia/Melbourne' })}
          </div>
        </section>

        <section aria-labelledby="set-movies">
          <div className="sec">
            <h2
              id="set-movies"
              data-edited={sectionEdited(['movie_audio', 'movie_subtitles']) ? '' : undefined}
            >
              Movies
            </h2>
          </div>
          <div className="group">
            {renderField('movie_audio', 'Audio Languages', { placeholder: 'en, fr' })}
            {renderField('movie_subtitles', 'Subtitle Languages', { placeholder: 'en' })}
          </div>
        </section>
      </>
    );

    rightCol = (
      <>
        <section aria-labelledby="set-dl">
          <div className="sec">
            <h2 id="set-dl">Downloading</h2>
          </div>
          <div className="group">
            <GoRow
              to="/settings/quality"
              label="Quality"
              trail={<span className="ell">{qualitySummary(config.settings)}</span>}
            />
            <GoRow
              to="/settings/audio"
              label="Audio"
              trail={<span className="ell">{audioSummary(config.settings)}</span>}
            />
            <GoRow
              to="/settings/options"
              label="Download Options"
              trail={defaultFlagCount > 0 ? `${String(defaultFlagCount)} flags` : undefined}
            />
          </div>
        </section>

        <section aria-labelledby="set-prio">
          <div className="sec">
            <h2
              id="set-prio"
              data-edited={sectionEdited(['service_priority']) ? '' : undefined}
            >
              Service Priority
            </h2>
          </div>
          <div className="group" data-prio="" ref={prioBoxRef}>
            {prioList.length > 0 ? (
              prioList.map((tag, idx) => (
                <div className="cell lead prio-row" key={tag}>
                  <span className="prio-n num" aria-hidden="true">
                    {idx + 1}
                  </span>
                  <span className="t ell">{svcLabel(tag)}</span>
                  <div className="prio-a">
                    <button
                      type="button"
                      className="icon-btn"
                      data-prio-mv="-1"
                      data-i={String(idx)}
                      aria-label={`Move ${svcLabel(tag)} Up`}
                      disabled={idx === 0}
                      onClick={() => {
                        const target = idx - 1;
                        if (target < 0) {
                          return;
                        }
                        const next = [...prioList];
                        const curTag = next[idx];
                        const swapTag = next[target];
                        if (curTag === undefined || swapTag === undefined) {
                          return;
                        }
                        next[idx] = swapTag;
                        next[target] = curTag;
                        updateField('service_priority', next);
                        focusPrioSelector(
                          `[data-prio-mv="-1"][data-i="${String(target)}"]:not(:disabled), [data-prio-mv][data-i="${String(target)}"]:not(:disabled)`,
                        );
                        say(`${svcLabel(curTag)} moved to ${String(target + 1)}`);
                      }}
                    >
                      <Icon name="up" className="b" />
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      data-prio-mv="1"
                      data-i={String(idx)}
                      aria-label={`Move ${svcLabel(tag)} Down`}
                      disabled={idx === prioList.length - 1}
                      onClick={() => {
                        const target = idx + 1;
                        if (target >= prioList.length) {
                          return;
                        }
                        const next = [...prioList];
                        const curTag = next[idx];
                        const swapTag = next[target];
                        if (curTag === undefined || swapTag === undefined) {
                          return;
                        }
                        next[idx] = swapTag;
                        next[target] = curTag;
                        updateField('service_priority', next);
                        focusPrioSelector(
                          `[data-prio-mv="1"][data-i="${String(target)}"]:not(:disabled), [data-prio-mv][data-i="${String(target)}"]:not(:disabled)`,
                        );
                        say(`${svcLabel(curTag)} moved to ${String(target + 1)}`);
                      }}
                    >
                      <Icon name="up" className="b flip" />
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      data-prio-rm={String(idx)}
                      aria-label={`Remove ${svcLabel(tag)}`}
                      onClick={() => {
                        const next = prioList.filter((_, j) => j !== idx);
                        updateField('service_priority', next);
                        focusPrioSelector(
                          `[data-prio-rm="${String(Math.min(idx, next.length - 1))}"], [data-prio-pick]`,
                        );
                        say(`${svcLabel(tag)} removed`);
                      }}
                    >
                      <Icon name="trash" />
                    </button>
                  </div>
                </div>
              ))
            ) : (
              <div className="cell">
                <span className="quiet">No priority order set</span>
              </div>
            )}
            {availPrioServices.length > 0 ? (
              <div className="fcell">
                <label htmlFor={prioAddId}>Add Service</label>
                <div className="frow">
                  <select
                    className="field"
                    id={prioAddId}
                    data-prio-pick=""
                    value={effectivePrioPick}
                    onChange={(e) => {
                      setPrioPick(e.target.value);
                    }}
                  >
                    {availPrioServices.map((tag) => (
                      <option key={tag} value={tag}>
                        {svcLabel(tag)}
                      </option>
                    ))}
                  </select>
                  <button
                    className="btn sm"
                    type="button"
                    data-prio-add=""
                    onClick={() => {
                      if (!effectivePrioPick || prioList.includes(effectivePrioPick)) {
                        return;
                      }
                      const next = [...prioList, effectivePrioPick];
                      updateField('service_priority', next);
                      focusPrioSelector('[data-prio-pick], [data-prio-mv]');
                      say(`${svcLabel(effectivePrioPick)} added`);
                    }}
                  >
                    Add
                  </button>
                </div>
              </div>
            ) : null}
          </div>
        </section>
      </>
    );
  } else if (part === 'automation') {
    leftCol = (
      <section aria-labelledby="set-auto">
        <div className="sec">
          <h2
            id="set-auto"
            data-edited={
              sectionEdited([
                'sync_every_hours',
                'auto_days',
                'burst_every_seconds',
                'burst_minutes',
                'late_warning_hours',
                'downloads_at_once',
                'release_learn',
              ])
                ? ''
                : undefined
            }
          >
            Syncing
          </h2>
        </div>
        <div className="group">
          {renderField('sync_every_hours', 'Sync Every (hours)', {
            type: 'number',
            min: 1,
            max: 24,
          })}
          {renderField('auto_days', 'Auto-Download Window (days)', {
            type: 'number',
            min: 1,
            max: 90,
          })}
          {renderField('burst_every_seconds', 'Frequent Release Checks (seconds)', {
            type: 'number',
            min: 10,
            max: 600,
          })}
          {renderField('burst_minutes', 'Frequent Release Checks For (minutes)', {
            type: 'number',
            min: 1,
            max: 120,
          })}
          {renderField('late_warning_hours', 'Late Warning (hours)', {
            type: 'number',
            min: 0,
            max: 720,
          })}
          {renderField('downloads_at_once', 'Downloads at Once', {
            type: 'number',
            min: 0,
            max: 10,
          })}
          {renderToggle('release_learn', 'Learn Release Times')}
        </div>
      </section>
    );

    rightCol = (
      <>
        <section aria-labelledby="set-win">
          <div className="sec">
            <h2
              id="set-win"
              data-edited={
                sectionEdited(['download_from', 'download_to', 'download_window_bursts'])
                  ? ''
                  : undefined
              }
            >
              Download Window
            </h2>
          </div>
          <div className="group">
            {renderField('download_from', 'Download Window Start', { placeholder: '01:00' })}
            {renderField('download_to', 'Download Window End', { placeholder: '06:00' })}
            {renderToggle('download_window_bursts', 'Frequent Release Checks Inside Window Only')}
          </div>
        </section>

        <section aria-labelledby="set-after">
          <div className="sec">
            <h2
              id="set-after"
              data-edited={
                sectionEdited(['download_only', 'leftovers_days', 'after_download_url'])
                  ? ''
                  : undefined
              }
            >
              After Downloading
            </h2>
          </div>
          <div className="group">
            {renderToggle('download_only', 'Download Only (Skip Sonarr Import)')}
            {renderField('leftovers_days', 'Keep Unimported Downloads (days)', {
              type: 'number',
              min: 0,
              max: 365,
            })}
            {renderField('after_download_url', 'After-Download Webhook', {
              type: 'url',
              placeholder: 'https://',
            })}
            <GoRow to="/settings/notifications" label="Notifications" />
          </div>
        </section>
      </>
    );
  } else if (part === 'scheduler') {
    const settings = config.settings;
    leftCol = (
      <section aria-labelledby="set-upgrades">
        <div className="sec">
          <h2 id="set-upgrades" data-edited={isDirty ? '' : undefined}>Full Library Upgrade Checks</h2>
        </div>
        <div className="group">
          {renderField('upgrade_check_days', 'Check Every (days, 0 for off)', { type: 'number', min: 0, max: 365 })}
          {renderField('upgrade_check_time', 'Start Time (optional)', { type: 'time' })}
          <UpgradeStatus version={config.versions['settings']} fallbackTimezone={settings.timezone} />
        </div>
      </section>
    );
    rightCol = (
      <section aria-labelledby="set-schedules">
        <div className="sec"><h2 id="set-schedules">Other Schedules</h2></div>
        <div className="group">
          <GoRow to="/settings/automation" label="Sync" trail={intervalSummary(settings.sync_every_hours, 'Hour')} />
          <GoRow to="/settings/availability" label="Availability" subtitle={LIBRARIES.map(({ label, days }) =>
            `${label} ${intervalSummary(settings[days]).toLowerCase()}`,
          ).join(' · ')} />
          <GoRow to="/settings/backups" label="Backups" trail={intervalSummary(settings.backup_every_days)} />
        </div>
      </section>
    );
  } else if (part === 'availability') {
    const moviesLib = LIBRARIES[0];
    const tvLib = LIBRARIES[1];
    leftCol = moviesLib ? renderLibrarySection(moviesLib) : null;
    rightCol = tvLib ? renderLibrarySection(tvLib) : null;
  } else if (part === 'maintenance') {
    leftCol = (
      <section aria-labelledby="set-hist">
        <div className="sec">
          <h2
            id="set-hist"
            data-edited={sectionEdited(['history_days', 'history_keep', 'debug']) ? '' : undefined}
          >
            History
          </h2>
        </div>
        <div className="group">
          {renderField('history_days', 'History Days', { type: 'number', min: 1, max: 3650 })}
          {renderField('history_keep', 'History Keep', { type: 'number', min: 10, max: 5000 })}
          {renderToggle('debug', 'Debug Mode')}
        </div>
      </section>
    );

    rightCol = (
      <>
        <section aria-labelledby="set-bk">
          <div className="sec">
            <h2 id="set-bk">Backup</h2>
          </div>
          <div className="group">
            <button
              className="cell go"
              type="button"
              data-act="backup"
              onClick={() => {
                setDownloadBackupOpen(true);
              }}
            >
              <span>Download Backup</span>
              <span className="trail">
                <Icon name="chev" className="chev" />
              </span>
            </button>
            <button
              className="cell go"
              type="button"
              data-act="restore"
              onClick={() => {
                setRestoreBackupOpen(true);
              }}
            >
              <span>Restore From Backup</span>
              <span className="trail">
                <Icon name="chev" className="chev" />
              </span>
            </button>
            <GoRow
              to="/settings/backups"
              label="Automatic Backups"
              trail={intervalSummary(config.settings.backup_every_days)}
            />
          </div>
        </section>

        <section aria-labelledby="set-about">
          <div className="sec">
            <h2 id="set-about">About</h2>
          </div>
          <div className="group">
            <button
              className="cell go"
              type="button"
              data-act="news"
              onClick={() => {
                void handleOpenWhatsNew();
              }}
            >
              <span>What’s New</span>
              <span className="trail">
                <Icon name="chev" className="chev" />
              </span>
            </button>
          </div>
        </section>
      </>
    );
  } else {
    // part === 'account'
    const apiKey = activeSession?.api_key ?? { set: false, created: null };
    leftCol = (
      <section aria-labelledby="set-acct">
        <div className="sec">
          <h2 id="set-acct">Account</h2>
        </div>
        <div className="group" data-account="" ref={accountGroupRef}>
          <button
            className="cell go"
            type="button"
            data-act="password"
            onClick={(event) => {
              event.currentTarget.focus({ preventScroll: true });
              openerActRef.current = 'password';
              setChangePwOpen(true);
            }}
          >
            <span>Password</span>
            <span className="trail">
              {activeSession?.password_changed ? `Changed ${day(activeSession.password_changed)}` : ''}
              <Icon name="chev" className="chev" />
            </span>
          </button>
          <div className="cell">
            <span>API Key</span>
            <span className="trail">
              {apiKey.set && apiKey.created ? `Created ${day(apiKey.created)}` : 'None'}
            </span>
          </div>
          <button
            className="cell go"
            type="button"
            data-act="key"
            onClick={(event) => {
              event.currentTarget.focus({ preventScroll: true });
              openerActRef.current = 'key';
              setNewApiKeyOpen(true);
            }}
          >
            <span>New API Key</span>
            <span className="trail">
              <Icon name="chev" className="chev" />
            </span>
          </button>
          {apiKey.set ? (
            <button
              className="cell destructive"
              type="button"
              data-act="unkey"
              aria-busy={deletingKey ? 'true' : undefined}
              aria-label={deletingKey ? 'Deleting' : undefined}
              onClick={() => {
                void handleDeleteApiKey();
              }}
            >
              {deletingKey ? <span className="spin" /> : 'Delete API Key'}
            </button>
          ) : null}
          <button
            className="cell destructive"
            type="button"
            data-act="others"
            aria-busy={signingOutOthers ? 'true' : undefined}
            aria-label={signingOutOthers ? 'Signing Out' : undefined}
            onClick={() => {
              void handleSignOutOthers();
            }}
          >
            {signingOutOthers ? <span className="spin" /> : 'Sign Out Other Devices'}
          </button>
          <button
            className="cell destructive"
            type="button"
            data-signout=""
            aria-busy={signingOut ? 'true' : undefined}
            aria-label={signingOut ? 'Signing out' : undefined}
            onClick={() => {
              void handleSignOut();
            }}
          >
            {signingOut ? <span className="spin" /> : 'Sign Out'}
          </button>
        </div>
      </section>
    );

    rightCol = (
      <section aria-labelledby="set-proxy">
        <div className="sec">
          <h2
            id="set-proxy"
            data-edited={
              sectionEdited(['proxy_auth_header', 'proxy_auth_from']) ? '' : undefined
            }
          >
            Reverse Proxy
          </h2>
        </div>
        <div className="group">
          {renderField('proxy_auth_header', 'Reverse-Proxy Auth Header', {
            placeholder: 'Remote-User',
          })}
          {renderField('proxy_auth_from', 'Trusted Proxy CIDRs', {
            placeholder: '127.0.0.1/32',
          })}
        </div>
      </section>
    );
  }

  return (
    <>
      {header}
      <p className="fnote bad" data-err="" role="alert">
        {shownPageError ? (
          <>
            <Icon name="alert" />
            {shownPageError}
          </>
        ) : null}
      </p>
      <form
        ref={formRef}
        className="settings"
        noValidate
        onSubmit={(e) => {
          void handleSubmit(e);
        }}
      >
        <div className="two">
          <div>{leftCol}</div>
          <div>{rightCol}</div>
        </div>
        {formError ? (
          <p className="fnote bad" id="settings-err">
            <Icon name="alert" />
            {formError}
          </p>
        ) : null}
        <div className="savebar">
          <button
            className="btn primary lg"
            type="submit"
            disabled={!isDirty && !savingBtn}
            aria-busy={savingBtn ? 'true' : undefined}
            aria-label={savingBtn ? 'Saving' : undefined}
          >
            {savingBtn ? <span className="spin" /> : 'Save'}
          </button>
        </div>
      </form>

      <WorkerSheet
        open={workerIdx !== null}
        index={workerIdx ?? -1}
        config={config}
        onSaveWorkers={handleSaveWorkers}
        onClose={() => {
          setWorkerIdx(null);
        }}
      />
      <InstantUpdatesSheet
        open={instantUpdatesOpen}
        onClose={() => {
          setInstantUpdatesOpen(false);
        }}
      />
      <ChangePasswordSheet
        open={changePwOpen}
        onChanged={() => {
          void renewSession();
        }}
        onClose={() => {
          setChangePwOpen(false);
        }}
      />
      <NewApiKeySheet
        open={newApiKeyOpen}
        onCreated={() => {
          void renewSession();
        }}
        onClose={() => {
          setNewApiKeyOpen(false);
        }}
      />
      <DownloadBackupSheet
        open={downloadBackupOpen}
        onClose={() => {
          setDownloadBackupOpen(false);
        }}
      />
      <RestoreBackupSheet
        open={restoreBackupOpen}
        onRestored={async () => {
          store.settingsRestored();
          await store.dropAllDrafts();
        }}
        onClose={() => {
          setRestoreBackupOpen(false);
        }}
      />
      <WhatsNewSheet
        data={whatsNewData}
        onClose={() => {
          setWhatsNewData(null);
        }}
      />
      <PasswordSheet
        open={proxyConfirmOpen}
        title="Confirm Password"
        action="Save"
        before={
          <p className="quiet">
            Type your password to change signing in through a reverse proxy.
          </p>
        }
        onConfirm={async (pw) => {
          await commitSave({ password: pw });
        }}
        onClose={() => {
          setProxyConfirmOpen(false);
        }}
      />
    </>
  );
}
