import { parseUiConfigPayload } from '../../api/index';
import type { AppRuntime } from '../../app/index';
import { queryKeys, type StatePayload } from '../../query/index';
import { carriedSaveKeys, chooseSaveBase, combineDrafts } from './saveBase';
import {
  asSettingsConfig,
  buildSettingsUnits,
  computeWorkerRoutes,
  KEY_FIELDS,
  toStr,
  type PendingSettingsSave,
  type SettingsConfig,
  type SettingsDraft,
  type SettingsPart,
  type SettingsSaveResult,
  type SettingsWarmCache,
} from './types';

export interface ActiveDraftReader {
  saving: () => PendingSettingsSave | null;
  read: () => (SettingsDraft & {
    save?: (extra?: Record<string, unknown>) => Promise<void>;
  }) | null;
  discard: () => void;
  refuse: (message: string, targetField: string) => void;
  take: (failed: SettingsDraft, requestBase?: SettingsConfig) => void;
  drop: () => Promise<void> | void;
}

export function isDraftHeld(draft: SettingsDraft | null | undefined): boolean {
  if (!draft) {
    return false;
  }
  return Object.keys(draft.fields).length > 0 || Object.keys(draft.routes).length > 0;
}

export function mergeDraftOver(
  failed: SettingsDraft,
  incoming: SettingsDraft | null,
  requestBase?: SettingsConfig,
): SettingsDraft {
  const base = requestBase ? { ...failed, baseConfig: requestBase, observed: undefined } : failed;
  if (!incoming) {
    return base;
  }
  return {
    ...combineDrafts(base, incoming, requestBase ? failed : undefined),
    fieldErrors: incoming.fieldErrors.length > 0 ? incoming.fieldErrors : base.fieldErrors,
  };
}

export class SettingsStore {
  private readonly runtime: AppRuntime;
  private readonly listeners = new Set<() => void>();
  private draft: SettingsDraft | null = null;
  private sectionSaves: Array<PendingSettingsSave & { saved?: SettingsConfig }> = [];
  private warmCache: SettingsWarmCache | null = null;
  private reader: ActiveDraftReader | null = null;
  private leavingPromise: Promise<void> | null = null;
  private era = 0;
  private saveOrder = 0;
  private lastRadarrSave = 0;
  private latestRadarrUrl: string | undefined = undefined;
  private readonly unsubCache: () => void;
  private readonly onBeforeUnload: (event: BeforeUnloadEvent) => void;

  constructor(runtime: AppRuntime) {
    this.runtime = runtime;
    runtime.registerResetHook(() => {
      this.reset();
    });

    // Keep sidebar Movies visibility synced with the latest saved radarr_url
    // even when an in-flight /api/state resolves after the Settings save.
    this.unsubCache = runtime.queryClient.getQueryCache().subscribe((event) => {
      const key: unknown = event.query.queryKey;
      if (
        this.latestRadarrUrl === undefined ||
        event.type !== 'updated' ||
        !Array.isArray(key) || key[0] !== queryKeys.state[0]
      ) {
        return;
      }
      const data = runtime.queryClient.getQueryData<StatePayload>(queryKeys.state);
      if (!data?.config?.settings) {
        return;
      }
      const current = toStr(data.config.settings['radarr_url']);
      if (current !== this.latestRadarrUrl) {
        const nextUrl = this.latestRadarrUrl;
        runtime.queryClient.setQueryData<StatePayload>(queryKeys.state, (prev) => {
          if (!prev?.config) {
            return prev;
          }
          return {
            ...prev,
            config: {
              ...prev.config,
              settings: {
                ...(prev.config.settings ?? {}),
                radarr_url: nextUrl,
              },
            },
          };
        });
      }
    });

    this.onBeforeUnload = (event: BeforeUnloadEvent) => {
      if (this.getPending()) {
        event.preventDefault();
      }
    };
    if (typeof window !== 'undefined') {
      window.addEventListener('beforeunload', this.onBeforeUnload);
    }
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  notify(): void {
    for (const listener of [...this.listeners]) {
      listener();
    }
  }

  getEra(): number {
    return this.era;
  }

  getWarmCache(): SettingsWarmCache | null {
    return this.warmCache;
  }

  setWarmCache(next: SettingsWarmCache | null): void {
    this.warmCache = next;
    this.notify();
  }

  getDraft(): SettingsDraft | null {
    return this.draft;
  }

  getSectionSave(part: SettingsPart): SettingsDraft | null {
    return this.sectionSaves.findLast((save) => save.part === part)?.sent ?? null;
  }

  completedSave(part?: SettingsPart): SettingsSaveResult | null {
    const save = this.sectionSaves.findLast((candidate) => candidate.saved && (!part || candidate.part === part));
    return save?.saved ? { ...save, saved: save.saved } : null;
  }

  sectionLoaded(
    part: SettingsPart,
    config: SettingsConfig,
    kept: SettingsDraft | null,
    completed?: SettingsSaveResult | null,
  ): void {
    const pending = this.sectionSaves.findLast((save) => save.part === part);
    if (!pending) {
      return;
    }
    pending.carried = carriedSaveKeys(kept, pending, config);
    if (pending.sent === completed?.sent || !pending.carried.size) {
      this.sectionSaves = this.sectionSaves.filter((save) => save !== pending);
    }
  }

  setDraft(next: SettingsDraft | null): void {
    this.draft = next;
    this.notify();
  }

  getReader(): ActiveDraftReader | null {
    return this.reader;
  }

  flushReader(): void {
    if (!this.reader) {
      return;
    }
    const snapshot = this.reader.read();
    if (snapshot && (isDraftHeld(snapshot) || snapshot.fieldErrors.length > 0)) {
      this.draft = {
        fields: snapshot.fields,
        routes: snapshot.routes,
        fieldErrors: snapshot.fieldErrors,
        baseConfig: snapshot.baseConfig,
        observed: snapshot.observed,
      };
    } else {
      this.draft = null;
    }
    const pending = this.reader.saving();
    if (pending) {
      const tracked = pending as PendingSettingsSave & { saved?: SettingsConfig };
      if (!this.sectionSaves.includes(tracked)) {
        this.sectionSaves.push(tracked);
      }
      void pending.result.then(
        (result) => {
          if (result && this.sectionSaves.includes(tracked)) {
            tracked.saved = result.saved;
            this.notify();
          }
        },
        () => {
          this.sectionSaves = this.sectionSaves.filter((save) => save !== tracked);
          this.notify();
        },
      );
    }
    this.reader = null;
  }

  peekDraft(): SettingsDraft | null {
    this.flushReader();
    return this.draft;
  }

  consumeDraft(): SettingsDraft | null {
    this.flushReader();
    const current = this.draft;
    this.draft = null;
    return current;
  }

  setReader(reader: ActiveDraftReader | null): void {
    this.reader = reader;
    if (!reader) {
      this.sectionSaves = [];
    }
  }

  getPending(): (SettingsDraft & {
    save?: (extra?: Record<string, unknown>) => Promise<void>;
  }) | null {
    const current = this.reader ? this.reader.read() : this.draft;
    return isDraftHeld(current) ? current : null;
  }

  getLeavingPromise(): Promise<void> | null {
    return this.leavingPromise;
  }

  setLeavingPromise(promise: Promise<void> | null): void {
    this.leavingPromise = promise;
  }

  takeFailedSave(failed: SettingsDraft, mineEra: number, requestBase?: SettingsConfig): void {
    if (mineEra !== this.era) {
      return;
    }
    if (this.reader) {
      this.reader.take(failed, requestBase);
    } else {
      this.draft = mergeDraftOver(failed, this.draft, requestBase);
      this.notify();
    }
  }

  async dropAllDrafts(): Promise<void> {
    this.draft = null;
    this.warmCache = null;
    this.notify();
    await this.reader?.drop();
  }

  /** Once a backup is restored: forgets the saved Radarr address and any save still on its way. */
  settingsRestored(): void {
    this.era += 1;
    this.sectionSaves = [];
    this.lastRadarrSave = ++this.saveOrder;
    this.latestRadarrUrl = undefined;
    this.runtime.configRestored();
  }

  private async saveSettings(
    before: SettingsConfig,
    changes: Record<string, unknown>,
    extra: Record<string, unknown> = {},
  ): Promise<SettingsConfig> {
    const mineEra = this.era;
    const order = ++this.saveOrder;
    const saved = asSettingsConfig(await this.runtime.saveConfig(before, changes, undefined, extra));
    const settingsPatch = changes['settings'];
    const radarrChanged =
      typeof settingsPatch === 'object' &&
      settingsPatch !== null &&
      !Array.isArray(settingsPatch) &&
      'radarr_url' in (settingsPatch as Record<string, unknown>);
    if (mineEra === this.era && radarrChanged && order > this.lastRadarrSave) {
      this.lastRadarrSave = order;
      const nextUrl = saved.settings.radarr_url ?? '';
      this.latestRadarrUrl = nextUrl;
      this.runtime.queryClient.setQueryData<StatePayload>(queryKeys.state, (prev) => {
        if (prev) {
          return {
            ...prev,
            config: saved,
          };
        }
        return {
          config: saved,
        };
      });
    }
    if (mineEra === this.era && this.warmCache) {
      this.warmCache = {
        ...this.warmCache,
        saved: {
          ...this.warmCache.saved,
          config: saved,
        },
      };
    }
    return saved;
  }

  async saveDraft(
    draft: SettingsDraft,
    extra: Record<string, unknown> = {},
    onSend?: (base: SettingsConfig) => void,
  ): Promise<SettingsSaveResult | undefined> {
    const mineEra = this.era;
    const related = this.sectionSaves.filter(
      (save) => !('workers' in draft.fields) && carriedSaveKeys(draft, save).size,
    );
    const saves: SettingsSaveResult[] = [];
    for (const save of related) {
      const result = await save.result;
      if (!result || mineEra !== this.era) return;
      saves.push({ ...save, saved: result.saved });
    }
    let current: SettingsConfig | undefined;
    if (saves.length && Object.keys(draft.fields).length) {
      const { config } = await this.runtime.http.request('/api/ui/config', { validate: parseUiConfigPayload });
      if (mineEra !== this.era) return;
      current = asSettingsConfig(config);
    }
    const base = chooseSaveBase(draft, saves, current);
    if (!base) {
      throw new Error(
        'These settings were changed elsewhere since this page was loaded. Reload the page, then make your change again.',
      );
    }
    const units = buildSettingsUnits(draft.fields, computeWorkerRoutes(draft.routes, base));
    const secretBases: Record<string, string> = {};
    for (const key of Object.keys(draft.fields)) {
      if (!KEY_FIELDS.has(key)) continue;
      const origin = (draft.observed?.[key] ?? draft.baseConfig).versions.settings;
      if (origin && origin !== base.versions.settings) secretBases[key] = origin;
    }
    onSend?.(base);
    const config = await this.saveSettings(base, units, Object.keys(secretBases).length
      ? { ...extra, secret_bases: secretBases } : extra);
    if (mineEra !== this.era) {
      return;
    }
    if (related.length) {
      this.sectionSaves = this.sectionSaves.filter((save) => !related.includes(save));
    }
    if (this.draft === draft) {
      this.draft = null;
      this.notify();
    }
    return { saved: config, sent: { ...draft, baseConfig: base, observed: undefined } };
  }

  reset(): void {
    this.era += 1;
    this.saveOrder = 0;
    this.lastRadarrSave = 0;
    this.latestRadarrUrl = undefined;
    this.warmCache = null;
    this.draft = null;
    this.sectionSaves = [];
    this.reader = null;
    this.leavingPromise = null;
    this.notify();
  }

  dispose(): void {
    this.unsubCache();
    if (typeof window !== 'undefined') {
      window.removeEventListener('beforeunload', this.onBeforeUnload);
    }
  }
}

const stores = new WeakMap<AppRuntime, SettingsStore>();

export function getSettingsStore(runtime: AppRuntime): SettingsStore {
  let store = stores.get(runtime);
  if (!store) {
    store = new SettingsStore(runtime);
    stores.set(runtime, store);
  }
  return store;
}
