import type { AppRuntime } from '../../app/index';
import { queryKeys, type StatePayload } from '../../query/index';
import { chooseSaveBase, combineDrafts, needsSaveResult, type PreviousSave } from './saveBase';
import {
  buildSettingsUnits,
  computeWorkerRoutes,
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
  take: (failed: SettingsDraft) => void;
  drop: () => Promise<void> | void;
}

export function isDraftHeld(draft: SettingsDraft | null | undefined): boolean {
  if (!draft) {
    return false;
  }
  return Object.keys(draft.fields).length > 0 || Object.keys(draft.routes).length > 0;
}

export function mergeDraftOver(
  base: SettingsDraft,
  incoming: SettingsDraft | null,
): SettingsDraft {
  if (!incoming) {
    return base;
  }
  return {
    ...combineDrafts(base, incoming),
    fieldErrors: incoming.fieldErrors.length > 0 ? incoming.fieldErrors : base.fieldErrors,
  };
}

export class SettingsStore {
  private readonly runtime: AppRuntime;
  private readonly listeners = new Set<() => void>();
  private draft: SettingsDraft | null = null;
  private sectionSave: (PendingSettingsSave & { carried: boolean; saved?: SettingsConfig }) | null = null;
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
      const firstKey: unknown = (event.query.queryKey as readonly unknown[])[0];
      if (
        this.latestRadarrUrl === undefined ||
        event.type !== 'updated' ||
        firstKey !== queryKeys.state[0]
      ) {
        return;
      }
      const data = event.query.state.data as StatePayload | undefined;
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

  getSectionSave(): SettingsDraft | null {
    return this.sectionSave?.sent ?? null;
  }

  completedSave(part?: SettingsPart): PreviousSave | null {
    const pending = this.sectionSave;
    return pending?.saved && pending.part === part
      ? { sent: pending.sent, saved: pending.saved }
      : null;
  }

  retireSave(previous: PreviousSave): void {
    if (this.sectionSave?.sent === previous.sent) {
      this.sectionSave = null;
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
    const saving = this.reader.saving();
    if (saving) {
      const pending = { ...saving, carried: isDraftHeld(this.draft) };
      this.sectionSave = pending;
      void saving.result.then(
        (result) => {
          if (result && this.sectionSave === pending) {
            this.sectionSave.saved = result.config;
          }
        },
        () => {
          if (this.sectionSave === pending) {
            this.sectionSave = null;
          }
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
      this.sectionSave = null;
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

  takeFailedSave(failed: SettingsDraft, mineEra: number): void {
    if (mineEra !== this.era) {
      return;
    }
    if (this.reader) {
      this.reader.take(failed);
    } else {
      this.draft = mergeDraftOver(failed, this.draft);
      this.notify();
    }
  }

  async dropAllDrafts(): Promise<void> {
    this.draft = null;
    this.notify();
    await this.reader?.drop();
  }

  /** Once a backup is restored: forgets the saved Radarr address and any save still on its way. */
  settingsRestored(): void {
    this.era += 1;
    this.sectionSave = null;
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
    const saved = await this.runtime.saveConfig<SettingsConfig>(
      before,
      changes,
      undefined,
      extra,
    );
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
    kept: SettingsDraft | null = null,
  ): Promise<SettingsSaveResult | undefined> {
    const mineEra = this.era;
    const pending = this.sectionSave;
    const savingWorkers = 'workers' in draft.fields;
    let previous: PreviousSave | null = null;
    if (pending?.saved) {
      previous = { sent: pending.sent, saved: pending.saved };
    } else if (
      pending &&
      !savingWorkers &&
      (pending.carried || needsSaveResult(draft, pending.sent))
    ) {
      const result = await pending.result;
      if (!result || mineEra !== this.era) {
        return;
      }
      previous = { sent: pending.sent, saved: result.config };
    }
    const base = chooseSaveBase(draft, previous);
    if (!base) {
      throw new Error(
        'These settings were changed elsewhere since this page was loaded. Reload the page, then make your change again.',
      );
    }
    const units = buildSettingsUnits(draft.fields, computeWorkerRoutes(draft.routes, base));
    const config = await this.saveSettings(base, units, extra);
    if (mineEra !== this.era) {
      return;
    }
    if (this.sectionSave === pending && (previous || !savingWorkers)) {
      this.sectionSave = null;
    }
    if (this.draft === draft) {
      this.draft = null;
      this.notify();
    }
    if (kept && previous) {
      const advanced = chooseSaveBase(kept, previous);
      if (advanced === previous.saved) {
        kept = { ...kept, baseConfig: advanced, observed: undefined };
      }
    }
    return { config, kept };
  }

  reset(): void {
    this.era += 1;
    this.saveOrder = 0;
    this.lastRadarrSave = 0;
    this.latestRadarrUrl = undefined;
    this.warmCache = null;
    this.draft = null;
    this.sectionSave = null;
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
