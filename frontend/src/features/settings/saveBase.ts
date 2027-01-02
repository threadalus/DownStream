import { replaceEqualDeep } from '@tanstack/react-query';
import {
  computeWorkerRoutes,
  KEY_FIELDS,
  trimCacheDir,
  type SettingsConfig,
  type SettingsDraft,
  type SettingsSaveResult,
  type SettingsWrite,
} from './types';

function edits(draft: SettingsDraft): Map<string, unknown> {
  const fields = new Map(Object.entries(draft.fields));
  for (const [tag, worker] of Object.entries(draft.routes)) {
    fields.set(`worker:${tag}`, worker);
  }
  return fields;
}

function value(config: SettingsConfig, key: string): unknown {
  return key.startsWith('worker:')
    ? config.service_defaults?.[key.slice(7)]?.worker ?? ''
    : config.settings[key];
}

type Unit = 'settings' | 'service_defaults';

function unitOf(key: string): Unit {
  return key.startsWith('worker:') ? 'service_defaults' : 'settings';
}

export function sameVersion(a: SettingsConfig, b: SettingsConfig, unit: Unit): boolean {
  return a.versions[unit] !== undefined && a.versions[unit] === b.versions[unit];
}

function sameValue(a: unknown, b: unknown): boolean {
  return replaceEqualDeep(a, b) === a;
}

export function onlyOurChanges({ sent, saved }: SettingsSaveResult, unit: Unit): boolean {
  const base = sent.baseConfig;
  if (unit === 'settings') {
    const expected = { ...base.settings, ...sent.fields };
    if (expected.cache_dir) {
      expected.cache_dir = trimCacheDir(expected.cache_dir);
    }
    if (expected.workers) {
      expected.workers = expected.workers.map((worker) => ({
        downloads: '', enabled: true, max_concurrent: 0, ...worker,
      }));
    }
    return sameValue(expected, saved.settings);
  }
  const routes = computeWorkerRoutes(sent.routes, base);
  const expected = new Map(Object.entries(base.service_defaults ?? {}));
  for (const [tag, route] of Object.entries(routes)) {
    if (
      !route.worker && !route.ladder &&
      !Object.keys(route.options ?? {}).length && !Object.keys(route.service_options ?? {}).length
    ) {
      expected.delete(tag);
    } else {
      expected.set(tag, { options: {}, service_options: {}, ...route });
    }
  }
  return Object.keys(routes).length > 0 && sameValue(Object.fromEntries(expected), saved.service_defaults);
}

function fieldBase(draft: SettingsDraft, key: string): SettingsConfig {
  return draft.observed?.[key] ?? draft.baseConfig;
}

function mayUseOwnSaveBase(
  save: SettingsSaveResult,
  unit: Unit,
  key: string,
  current?: SettingsConfig,
): boolean {
  if (!onlyOurChanges(save, unit)) {
    const sent = edits(save.sent);
    return Boolean(current && sent.has(key) && ![...sent.keys()].some((name) => KEY_FIELDS.has(name)) &&
      sameValue(value(save.saved, key), sent.get(key)) && sameValue(value(current, key), sent.get(key)));
  }
  if (!current || sameVersion(current, save.saved, unit)) return true;
  const revision = current.versions[unit] ?? '';
  const saved = save.saved.versions[unit] ?? '';
  return (revision.includes(':') && revision.split(':')[0] !== saved.split(':')[0]) ||
    hasOtherChangedValue(current, save.saved, save.sent, unit, key);
}

function hasOtherChangedValue(
  current: SettingsConfig,
  saved: SettingsConfig,
  sent: SettingsDraft,
  unit: Unit,
  key: string,
): boolean {
  const sentKeys = edits(sent);
  const keys = unit === 'settings'
    ? new Set([...Object.keys(current.settings), ...Object.keys(saved.settings)])
    : new Set([
        ...Object.keys(current.service_defaults ?? {}).map((tag) => `worker:${tag}`),
        ...Object.keys(saved.service_defaults ?? {}).map((tag) => `worker:${tag}`),
      ]);
  for (const other of keys) {
    if (other !== key && (sentKeys.has(key) || !sentKeys.has(other)) && !sameValue(value(current, other), value(saved, other))) {
      return true;
    }
  }
  return false;
}

export function carriedSaveKeys(
  draft: SettingsDraft | null,
  { sent, carried }: SettingsWrite,
  loaded?: SettingsConfig,
): ReadonlySet<string> {
  if (!draft) {
    return new Set();
  }
  const earlier = carried ?? edits(sent);
  return new Set([...edits(draft).keys()].filter((key) =>
    earlier.has(key) && sameVersion(loaded ?? fieldBase(draft, key), sent.baseConfig, unitOf(key)),
  ));
}

export function combineDrafts(
  older: SettingsDraft | null,
  local: SettingsDraft,
  retryOf?: SettingsDraft,
): SettingsDraft {
  if (!older) {
    return local;
  }
  const origins = { ...older.observed };
  const retried = retryOf && edits(retryOf);
  for (const key of edits(local).keys()) {
    const seen = fieldBase(local, key);
    if (retryOf && retried?.has(key) && seen === fieldBase(retryOf, key)) {
      continue;
    }
    origins[key] = seen;
  }
  return {
    fields: { ...older.fields, ...local.fields },
    routes: { ...older.routes, ...local.routes },
    fieldErrors: [...older.fieldErrors, ...local.fieldErrors],
    baseConfig: older.baseConfig,
    observed: origins,
  };
}

export function chooseSaveBase(
  draft: SettingsDraft,
  previous: SettingsSaveResult | SettingsSaveResult[] | null,
  current?: SettingsConfig,
): SettingsConfig | null {
  const saves = Array.isArray(previous) ? previous : previous ? [previous] : [];
  const editsApiKey = !current && Object.keys(draft.fields).some((name) => KEY_FIELDS.has(name));
  const origins = [...edits(draft)].map(([key, typed]) => {
    const unit = unitOf(key);
    const seen = fieldBase(draft, key);
    const prior = saves.findLast((save) => edits(save.sent).has(key)) ?? saves.at(-1);
    const fresh = prior?.carried && edits(prior.sent).has(key) && !prior.carried.has(key);
    const follows = prior && !fresh && sameVersion(seen, prior.sent.baseConfig, unit);
    const from = follows && !('workers' in draft.fields) && !editsApiKey &&
      mayUseOwnSaveBase(prior, unit, key, current) ? prior.saved : seen;
    return { key, unit, typed, seen, from, follows, prior };
  });
  if (!origins.length) {
    return draft.baseConfig;
  }
  const skippedUndo = origins.some(({ key, typed, from, follows, prior }) => {
    if (!follows || !prior || from === prior.saved) {
      return false;
    }
    const before = value(from, key);
    return !sameValue(before, value(prior.saved, key)) &&
      (sameValue(before, typed) || (current && sameValue(before, value(current, key))));
  });
  if (skippedUndo) {
    return null;
  }
  // After a reread, a field the earlier save left alone can share that save's base if its value is the same there.
  for (const candidate of new Set(origins.map(({ from }) => from))) {
    const matches = origins.every(({ key, unit, from, follows, prior }) =>
      sameVersion(candidate, from, unit) || KEY_FIELDS.has(key) ||
      ((current || !(follows && from !== prior?.saved)) && key !== 'workers' && sameValue(value(candidate, key), value(from, key))),
    );
    if (matches) return candidate;
  }
  const original = draft.baseConfig;
  const preservesEdits = origins.every(({ key, seen, from, typed }) =>
    sameValue(value(original, key), value(seen, key)) &&
    !sameValue(value(original, key), typed) &&
    !(from !== seen && current && sameValue(value(original, key), value(current, key))),
  );
  return preservesEdits ? original : null;
}

export function advanceDraft(
  draft: SettingsDraft,
  ...saves: (SettingsSaveResult | null)[]
): SettingsDraft {
  let current = draft;
  for (const save of saves) {
    if (!save) continue;
    const savedKeys = edits(save.sent);
    const keys = [...edits(current).keys()];
    if (keys.some((key) => KEY_FIELDS.has(key) || key === 'workers')) continue;
    const touches = keys.some((key) => savedKeys.has(key));
    if (keys.every((key) => sameValue(value(save.saved, key), value(fieldBase(current, key), key)) ||
      (savedKeys.has(key) && onlyOurChanges(save, unitOf(key))),
    ) && (!touches || chooseSaveBase(current, save) === save.saved)) {
      current = { ...current, baseConfig: save.saved, observed: undefined };
    }
  }
  return current;
}
