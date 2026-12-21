import type { SettingsConfig, SettingsDraft } from './types';

export interface PreviousSave {
  sent: SettingsDraft;
  saved: SettingsConfig;
}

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

function observed(draft: SettingsDraft, key: string): SettingsConfig {
  return draft.observed?.[key] ?? draft.baseConfig;
}

export function combineDrafts(older: SettingsDraft | null, local: SettingsDraft): SettingsDraft {
  if (!older) {
    return local;
  }
  const origins = { ...older.observed };
  for (const key of edits(local).keys()) {
    origins[key] = observed(local, key);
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
  previous: PreviousSave | null,
): SettingsConfig | null {
  const sent = previous && edits(previous.sent);
  const same = (key: string, a: SettingsConfig, b: SettingsConfig) =>
    JSON.stringify(value(a, key)) === JSON.stringify(value(b, key));
  const expected = [...edits(draft)].map(([key, typed]) => {
    const seen = observed(draft, key);
    const advanced = previous && sent?.has(key) && same(key, seen, observed(previous.sent, key));
    return { key, typed, seen, from: advanced ? previous.saved : seen };
  });
  if (!expected.length) {
    return draft.baseConfig;
  }
  for (const candidate of new Set(expected.map(({ from }) => from))) {
    if (expected.every(({ key, from }) => same(key, candidate, from))) {
      return candidate;
    }
  }

  const originalWouldSkipEdit = expected.some(
    ({ key, seen, typed }) => JSON.stringify(value(seen, key)) === JSON.stringify(typed),
  );
  if (originalWouldSkipEdit) {
    return null;
  }
  for (const candidate of new Set(expected.map(({ seen }) => seen))) {
    if (expected.every(({ key, seen }) => same(key, candidate, seen))) {
      return candidate;
    }
  }
  return null;
}
