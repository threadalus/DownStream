import { replaceEqualDeep } from '@tanstack/react-query';
import {
  computeWorkerRoutes,
  KEY_FIELDS,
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

function observed(draft: SettingsDraft, key: string): SettingsConfig {
  return draft.observed?.[key] ?? draft.baseConfig;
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
    earlier.has(key) && sameVersion(loaded ?? observed(draft, key), sent.baseConfig, unitOf(key)),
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
    const seen = observed(local, key);
    if (retryOf && retried?.has(key) && seen === observed(retryOf, key)) {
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
  previous: SettingsSaveResult | null,
  current?: SettingsConfig,
): SettingsConfig | null {
  const confirmed = new Set<Unit>();
  const carried = previous?.carried;
  const sent = carried && edits(previous.sent);
  const editsApiKey = Object.keys(draft.fields).some((name) => KEY_FIELDS.has(name));
  if (previous && !('workers' in draft.fields) && !editsApiKey) {
    for (const unit of ['settings', 'service_defaults'] as const) {
      if (onlyOurChanges(previous, unit) && (!current || sameVersion(current, previous.saved, unit))) {
        confirmed.add(unit);
      }
    }
  }
  const origins = [...edits(draft)].map(([key, typed]) => {
    const unit = unitOf(key);
    const seen = observed(draft, key);
    const fresh = sent?.has(key) && !carried?.has(key);
    const follows = previous && !fresh && sameVersion(seen, previous.sent.baseConfig, unit);
    const from = follows && confirmed.has(unit) ? previous.saved : seen;
    return { key, unit, typed, seen, from, follows };
  });
  if (!origins.length) {
    return draft.baseConfig;
  }
  const skippedUndo = origins.some(({ key, typed, from, follows }) => {
    if (!follows || !previous || from === previous.saved) {
      return false;
    }
    const before = value(from, key);
    return !sameValue(before, value(previous.saved, key)) &&
      (sameValue(before, typed) || (current && sameValue(before, value(current, key))));
  });
  if (skippedUndo) {
    return null;
  }
  for (const candidate of new Set(origins.map(({ from }) => from))) {
    if (origins.every(({ unit, from }) => sameVersion(candidate, from, unit))) {
      return candidate;
    }
  }
  const original = draft.baseConfig;
  const preservesEdits = origins.every(({ key, seen, typed }) =>
    sameValue(value(original, key), value(seen, key)) && !sameValue(value(original, key), typed),
  );
  return preservesEdits ? original : null;
}

export function advanceDraft(
  draft: SettingsDraft,
  ...saves: (SettingsSaveResult | null)[]
): SettingsDraft {
  let current = draft;
  for (const save of saves) {
    const saveKeys = save && edits(save.sent);
    const currentKeys = edits(current);
    const doesNotTouchDraft = saveKeys && [...currentKeys.keys()].every((key) => !saveKeys.has(key));
    const advancesRetainedDraft = doesNotTouchDraft && [...currentKeys.keys()].every((key) =>
      sameValue(value(save.saved, key), value(current.observed?.[key] ?? save.sent.baseConfig, key)),
    );
    if (save && (advancesRetainedDraft || (!doesNotTouchDraft && chooseSaveBase(current, save) === save.saved))) {
      current = { ...current, baseConfig: save.saved, observed: undefined };
    }
  }
  return current;
}
