import { describe, expect, it } from 'vitest';
import { buildSaveConfigBody } from '../../api/http';
import { advanceDraft, carriedSaveKeys, chooseSaveBase, combineDrafts } from './saveBase';
import { mergeDraftOver } from './settingsStore';
import {
  buildSettingsUnits,
  computeWorkerRoutes,
  type SettingsConfig,
  type SettingsDraft,
  type SettingsSaveResult,
} from './types';

function snapshot(late: number, sync = 4, history = 30, worker = ''): SettingsConfig {
  return {
    settings: { late_warning_hours: late, sync_every_hours: sync, history_days: history },
    service_defaults: worker ? { ATVP: { worker, options: {}, service_options: {} } } : {},
    versions: { settings: [late, sync, history].join('-'), service_defaults: worker },
  };
}

function edit(
  baseConfig: SettingsConfig,
  fields: SettingsDraft['fields'],
  routes: SettingsDraft['routes'] = {},
): SettingsDraft {
  return { baseConfig, fields, routes, fieldErrors: [] };
}

const original = snapshot(24);
const first = snapshot(37);
const changed = snapshot(50, 9, 40);
const sent = edit(original, { late_warning_hours: 37 });
const own = { sent, saved: first };
const typed = { late_warning_hours: 38 };
const sync = { sync_every_hours: 7 };
const history = { history_days: 45 };
const trial = edit(original, typed);
const route = snapshot(24, 4, 30, 'eu');
const routed = { sent: edit(original, {}, { ATVP: 'eu' }), saved: route };
const clear = edit(original, {}, { ATVP: '' });
const worker = edit(original, { workers: [{ name: 'us' }] });
const confirmed = snapshot(37, 7);
const restored = snapshot(24, 4, 10);
const concurrent = { sent, saved: snapshot(37, 9) };
const seen = snapshot(50);
const returned = snapshot(24);
const maintenance = edit(original, { ...typed, ...history });
const newer = snapshot(24, 4, 41);
const reread = snapshot(24, 4, 30, 'eu');
reread.service_defaults = { ATVP: { worker: 'eu' }, DSNP: { worker: 'uk' } };
reread.versions['service_defaults'] = 'eu-uk';
const otherRoute = snapshot(24, 4, 30, 'us');
const routing = { sent: edit(route, {}, { ATVP: 'us' }), saved: otherRoute };
const retry = edit(first, { late_warning_hours: 40 });
const later = snapshot(37, 4, 45);
later.settings.debug = true;

describe('the snapshot for a Settings write', () => {
  it.each([
    ['another client’s write in the reply', { late_warning_hours: 37 }, { late_warning_hours: 50 }, typed],
    ['cache path', { cache_dir: '/srv/cache/' }, { cache_dir: '/srv/cache' }, { cache_dir: '/srv/next' }],
    ['cache undo', { cache_dir: '/srv/cache/' }, { cache_dir: '/srv/cache' }, { cache_dir: '' }],
    ['country', { country: 'ca' }, { country: 'CA' }, { country: 'gb' }],
    ['languages', { movie_audio: 'en,fr' }, { movie_audio: 'en, fr' }, { movie_audio: 'en, de' }],
    ['browser URL', { sonarr_public_url: 'https://one.test/' }, { sonarr_public_url: 'https://one.test' },
      { sonarr_public_url: 'https://two.test' }],
    ['TMDB key', { tmdb_api_key: 'test', min_free_gb: 10 }, { tmdb_api_key_set: true, min_free_gb: 10 },
      { min_free_gb: 20 }],
    ['Radarr key', { radarr_api_key: 'test', radarr_downloads: '/one' },
      { radarr_api_key_set: true, radarr_downloads: '/one' }, { radarr_downloads: '/two' }],
  ] as const)('does not adopt the returned version for %s', (_, fields, stored, next) => {
    const base = snapshot(24);
    base.settings.cache_dir = '';
    const saved = snapshot(24);
    saved.versions['settings'] = 'after-save';
    saved.settings = { ...base.settings, ...stored };
    const previous = { sent: edit(base, fields), saved };
    const draft = edit(base, next);
    const undo = 'cache_dir' in next && next.cache_dir === '';
    expect(chooseSaveBase(draft, previous)).toBe(undo ? null : base);
  });

  it('accepts worker defaults added on save but refuses a change to the worker limit', () => {
    const eu = { name: 'eu', url: 'http://eu.test:8788' };
    const base = snapshot(24);
    base.settings.workers = [eu];
    const saved = snapshot(24, 4, 30, 'eu');
    const workerWithDefaults = { ...eu, downloads: '', enabled: true, max_concurrent: 0 };
    saved.settings.workers = [workerWithDefaults];
    saved.versions['settings'] = 'with-worker-defaults';
    const previous = { sent: edit(base, {}, { ATVP: 'eu' }), saved };
    const draft = edit(base, history, clear.routes);
    expect(chooseSaveBase(draft, previous)).toBe(saved);

    const changedLimit = {
      ...saved,
      settings: { ...saved.settings, workers: [{ ...workerWithDefaults, max_concurrent: 2 }] },
      versions: { ...saved.versions, settings: 'with-worker-limit' },
    };
    expect(chooseSaveBase(draft, { ...previous, saved: changedLimit })).toBeNull();
  });

  it('does not treat a later read as part of the previous save', () => {
    const current = snapshot(24, 4, 40);
    current.versions.settings = 'current';
    expect(chooseSaveBase(edit(original, history), own, current)).toBe(original);
  });

  it('keeps the confirmed base when a later read changed another field', () => {
    const current = snapshot(37, 4, 40);
    current.versions.settings = 'current';
    expect(chooseSaveBase(edit(original, { late_warning_hours: 38 }), own, current)).toBe(first);
  });

  it('does not reuse an own value after another revision restored it', () => {
    const current = snapshot(37);
    current.versions.settings = 'restored-and-repeated';
    expect(chooseSaveBase(edit(original, { late_warning_hours: 38 }), own, current)).toBe(original);
  });

  it('keeps the observed origin after advancing a retained edit', () => {
    const current = snapshot(37);
    current.versions.settings = 'restored-and-repeated';
    const advanced = advanceDraft(edit(original, { late_warning_hours: 38 }), own);
    expect(advanced.baseConfig).toBe(first);
    expect(advanced.observed?.late_warning_hours).toBe(original);
    expect(advanced.advancedFromSave).toBe(true);
    expect(chooseSaveBase(advanced, null)).toBe(first);
    expect(chooseSaveBase(advanced, own, current)).toBe(original);
  });

  const cases: Array<[string, SettingsDraft, typeof own | null, SettingsConfig | null]> = [
    ['hub after the first answer', trial, own, first],
    ['hub waiting for the answer', trial, own, first],
    ['a queued Sonarr key', edit(original, { ...typed, sonarr_api_key: 'test' }), own, original],
    ['a queued Radarr key', edit(original, { ...typed, radarr_api_key: 'test' }), own, original],
    ['a queued TMDB key', edit(original, { ...typed, tmdb_api_key: 'test' }), own, original],
    ['a queued Downloader key', edit(original, { ...typed, downloader_api_key: 'test' }), own, original],
    ['retry after failure before leaving', trial, null, original],
    ['retry after failure while leaving', trial, null, original],
    ['retry on the open form', trial, null, original],
    ['conflict after saving 37', trial, own, first],
    ['clear the saved route on the hub', clear, routed, route],
    ['clear the saved route in Connections', clear, routed, route],
    ['clear the route from Maintenance', edit(original, history, clear.routes), routed, route],
    ['choose a worker after clearing its route', edit(route, history, { ATVP: 'us' }),
      { sent: edit(route, {}, clear.routes), saved: original }, original],
    ['another tab changed Sync Every', edit(original, sync), concurrent, original],
    ['another tab changed Sync Every with a second Late Warning edit', edit(original, { ...typed, ...sync }), concurrent, original],
    ['another worker was chosen elsewhere', edit(original, {}, { ATVP: 'eu' }),
      { sent, saved: snapshot(37, 4, 30, 'us') }, original],
    ['earlier Maintenance draft changed elsewhere', maintenance, { sent, saved: snapshot(37, 4, 77) }, original],
    ['leave from Maintenance', maintenance, own, first],
    ['visit Maintenance then the hub', maintenance, own, first],
    ['separate Maintenance save then leave', edit(first, typed), null, first],
    ['separate Maintenance save then the hub', edit(first, typed), null, first],
    ['restore retires a save', edit(restored, { history_days: 50 }), null, restored],
    ['failure when the hub loads', trial, null, original],
    ['reopen and save', trial, own, first],
    ['reopen and save with a different draft kept', trial, own, first],
    ['reopen and leave', trial, own, first],
    ['reopen and leave with a different draft', maintenance, own, first],
    ['reopen then return to the hub', trial, own, first],
    ['reopen then return to both drafts', maintenance, own, first],
    ['reopen after refusal with another draft', maintenance, null, original],
    ['save separately after refusal', edit(original, history), null, original],
    ['failure while another section loads', maintenance, null, original],
    ['Maintenance after a conflict', edit(seen, history), null, seen],
    ['Maintenance after a refusal', edit(original, history), null, original],
    ['Maintenance after another client changed two fields', edit(changed, history), own, changed],
    ['add worker during another save', worker, null, original],
    ['keep the worker list on its original version after a Settings save', worker, own, original],
    ['add worker after a refusal', worker, null, original],
    ['add worker after another client saved', edit(seen, worker.fields), own, seen],
    ['retype the rejected value', sent, null, original],
    ['save after seeing the moved-value warning', edit(changed, { ...typed, ...sync }), own, changed],
    ['a fresh load after another tab put back the original value', edit(returned, typed), null, returned],
    ['edit the value just seen', edit(seen, { ...typed, ...sync }), own, seen],
    ['another client returned to 37 after the page showed 50', edit(seen, typed), own, seen],
    ['another client briefly chose the same value', edit(original, sync), { sent, saved: confirmed }, original],
    ['a pre-save snapshot would lose an undo', edit(original, { late_warning_hours: 24, ...sync }),
      { sent, saved: confirmed }, null],
    ['undo a separate save', edit(confirmed, { sync_every_hours: 4 }), null, confirmed],
    ['undo a separate save on leaving', edit(confirmed, { sync_every_hours: 4 }), null, confirmed],
    ['undo a worker change', edit(route, {}, clear.routes), null, route],
    ['no interim draft before reopening the section', edit(returned, typed), null, returned],
    ['reopen without misattributing a pending save to another tab', maintenance, null, original],
    ['undo both Maintenance changes', edit(later, { history_days: 30, debug: false }), null, later],
    ['a rejected save predates a restore', edit(restored, history), null, restored],
    ['the response has an unseen change in a second section',
      { ...maintenance, observed: { history_days: changed } },
      { sent, saved: snapshot(37, 4, 55) }, null],
    ['neither snapshot matches both sections',
      { ...maintenance, observed: { history_days: changed } }, own, null],
    ['other fields changed in the response unit', trial, concurrent, original],
    ['the response alone cannot confirm a newer observed history',
      { ...maintenance, observed: { history_days: changed } },
      { sent, saved: snapshot(37, 4, 40) }, null],
    ['late reply after reloading Automation', edit(newer, typed), own, newer],
    ['late reply after reloading and an external 37', edit(newer, typed), own, newer],
    ['late reply with Sync Every carried', edit(newer, { ...typed, ...sync }), own, newer],
    ['late reply with Sync Every and an external 37', edit(newer, { ...typed, ...sync }), own, newer],
    ['late route reply after reloading', edit(reread, {}, { ATVP: 'uk' }), routing, reread],
    ['late route reply after another client chose us', edit(reread, {}, { ATVP: 'uk' }), routing, reread],
    ['worker write retired the pending response', edit(newer, typed), null, newer],
    ['worker write then another external 37', edit(newer, typed), null, newer],
    ['Maintenance is independent of a failed save', edit(original, history), null, original],
    ['Automation failure received during Maintenance', sent, null, original],
    ['retry 40 after 39 failed', retry, null, first],
    ['retry 40 after another client restored 24', retry, null, first],
    ['retry 40 and History', edit(first, { ...retry.fields, ...history }), null, first],
    ['retry 40 and History after an external 24', edit(first, { ...retry.fields, ...history }), null, first],
    ['route after the moved-value warning', edit(otherRoute, {}, { ATVP: 'uk' }), null, otherRoute],
  ];

  it.each(cases)('%s', (_, draft, earlier, expected) => {
    const base = chooseSaveBase(draft, earlier);
    expect(base).toBe(expected);
    if (!base || !expected) {
      return;
    }
    const routes = computeWorkerRoutes(draft.routes, base);
    const body = buildSaveConfigBody(base, buildSettingsUnits(draft.fields, routes));
    expect(body.base).toBe(expected.versions);
    if (Object.keys(draft.fields).length) {
      expect(body.settings).toEqual({ ...expected.settings, ...draft.fields });
    }
    if (Object.keys(draft.routes).length) {
      expect(body.service_defaults).toEqual({ ...expected.service_defaults, ...routes });
    }
  });
});

it('keeps the older field’s snapshot and replaces the one for a field edited again', () => {
  const older = {
    ...edit(original, { ...history, ...typed }),
    observed: { history_days: seen, late_warning_hours: original },
  };
  const combined = combineDrafts(older, edit(first, { late_warning_hours: 39 }));
  expect(combined.observed?.['history_days']).toBe(seen);
  expect(combined.observed?.['late_warning_hours']).toBe(first);
});

it('uses a changed worker route elsewhere to adopt a saved route base', () => {
  const sentBase = snapshot(24);
  sentBase.versions = { settings: 'base', service_defaults: 'base-sd' };
  const saved = snapshot(24, 4, 30, 'eu');
  saved.versions = { settings: 'saved', service_defaults: 'saved-sd' };
  const previous = { sent: edit(sentBase, {}, { ATVP: 'eu' }), saved };
  const draft = edit(sentBase, { history_days: 45 }, { ATVP: 'us' });
  const otherRouteChanged = snapshot(24, 4, 30, 'eu');
  otherRouteChanged.service_defaults = {
    ...otherRouteChanged.service_defaults,
    DSNP: { worker: 'uk' },
  };
  otherRouteChanged.versions = { settings: 'saved', service_defaults: 'current-sd' };
  const noOtherRouteChange = {
    ...otherRouteChanged,
    service_defaults: { ...saved.service_defaults },
  };

  expect(chooseSaveBase(draft, previous, otherRouteChanged)).toBe(saved);
  expect(chooseSaveBase(draft, previous, noOtherRouteChange)).toBe(sentBase);
});

it('keeps the advanced origin when combining it with a fresh edit', () => {
  const advanced = advanceDraft(edit(original, { late_warning_hours: 38 }), own);
  const combined = combineDrafts(advanced, edit(first, { history_days: 45 }));

  expect(combined.advancedFromSave).toBe(true);
  expect(chooseSaveBase(combined, null)).toBe(first);
});

describe('retrying a failed queued save', () => {
  it('keeps a later edit on the submitted version only if it came from the same form', () => {
    const undo = { late_warning_hours: 24 };
    const sameForm = mergeDraftOver(trial, edit(original, undo), first);
    expect(chooseSaveBase(sameForm, null)).toBe(first);

    const reopened = mergeDraftOver(trial, edit(returned, typed), first);
    expect(chooseSaveBase(reopened, null)).toBe(returned);
  });

  it('keeps an edit to a different field on its original version', () => {
    const differentField = mergeDraftOver(trial, edit(original, { sync_every_hours: 9 }), confirmed);
    expect(chooseSaveBase(differentField, null)).toBeNull();
  });

  it('retries a cleared route against the worker assigned by the first save', () => {
    const queued = edit(original, {}, { ATVP: 'us' });
    const restored = mergeDraftOver(queued, clear, route);
    expect(chooseSaveBase(restored, null)).toBe(route);
    expect(computeWorkerRoutes(restored.routes, route)).toEqual({ ATVP: { options: {}, service_options: {} } });
  });
});

describe('waiting for a save that the draft depends on', () => {
  it.each([
    ['the earlier value is still on screen', trial, sent, true],
    ['the server already shows the saved value', edit(first, typed), sent, false],
    ['a different section was opened', edit(original, history), sent, false],
    ['Automation is based on a later read', edit(newer, typed), sent, false],
    ['another service changed in the later read', edit(reread, {}, { ATVP: 'uk' }), routing.sent, false],
    ['the worker route is still saving', clear, routed.sent, true],
    ['the server already shows the route', edit(route, {}, clear.routes), routed.sent, false],
  ] as const)('%s', (_, draft, earlier, wait) => {
    expect(carriedSaveKeys(draft, { sent: earlier }).size > 0).toBe(wait);
  });
});

it('advances an unrelated retained edit to its own save response', () => {
  const workerSent = edit(original, { workers: [{ name: 'us' }] });
  const workerSaved = snapshot(24);
  workerSaved.settings.workers = [{ name: 'us', url: 'http://us.test', enabled: true, downloads: '', max_concurrent: 0, api_key_set: false }];
  workerSaved.versions.settings = 'worker-save';
  const retained = edit(original, { history_days: 45 });

  const advanced = advanceDraft(retained, { sent: workerSent, saved: workerSaved });

  expect(advanced.baseConfig).toBe(workerSaved);
  expect(advanced.observed).toBeUndefined();
  expect(advanced.fields).toEqual(retained.fields);
});

it('keeps a retained edit anchored when the unrelated response changed that field', () => {
  const workerSent = edit(original, { workers: [{ name: 'us' }] });
  const workerSaved = snapshot(24, 4, 60);
  workerSaved.settings.workers = [{
    name: 'us', url: 'http://us.test', enabled: true, downloads: '', max_concurrent: 0, api_key_set: false,
  }];
  workerSaved.versions.settings = 'worker-save';
  const retained = edit(original, { history_days: 45 });

  const advanced = advanceDraft(retained, { sent: workerSent, saved: workerSaved });

  expect(advanced).toBe(retained);
});

it('advances a retained edit from the request base after an earlier save', () => {
  const workerSent = edit(first, { workers: [{ name: 'us' }] });
  const workerSaved = snapshot(37);
  workerSaved.settings.workers = [{
    name: 'us', url: 'http://us.test', enabled: true, downloads: '', max_concurrent: 0, api_key_set: false,
  }];
  workerSaved.versions.settings = 'worker-save';
  const retained = edit(original, { history_days: 45 });

  const advanced = advanceDraft(retained, { sent: workerSent, saved: workerSaved });

  expect(advanced.baseConfig).toBe(workerSaved);
  expect(advanced.observed).toBeUndefined();
});

it('does not advance a retained edit past its own older base', () => {
  const workerSent = edit(first, { workers: [{ name: 'us' }] });
  const workerSaved = snapshot(37, 4, 45);
  workerSaved.settings.workers = [{
    name: 'us', url: 'http://us.test', enabled: true, downloads: '', max_concurrent: 0, api_key_set: false,
  }];
  workerSaved.versions.settings = 'worker-save';
  const retained = edit(original, { history_days: 45 });

  expect(advanceDraft(retained, { sent: workerSent, saved: workerSaved })).toBe(retained);
});

describe('reopening a section while a save is pending', () => {
  it.each([
    ['no draft', null, returned, sent, []],
    ['an unrelated edit', edit(original, sync), returned, sent, []],
    ['the next edit to the same field', trial, returned, sent, ['late_warning_hours']],
    ['a different version', trial, newer, sent, []],
    ['another route', edit(original, {}, { DSNP: 'us' }), original, routed.sent, []],
    ['an undo of the same route', clear, original, routed.sent, ['worker:ATVP']],
  ] as const)('%s', (_, kept, config, earlier, keys) => {
    expect([...carriedSaveKeys(kept, { sent: earlier }, config)]).toEqual(keys);
  });

  it('keeps the fresh read for a newly edited field even when another sent field has a draft', () => {
    const earlier = edit(original, { ...sent.fields, sync_every_hours: 6 });
    const carried = carriedSaveKeys(edit(original, sync), { sent: earlier }, returned);
    const previous = { sent: earlier, saved: snapshot(37, 6), carried };
    expect(carriedSaveKeys(edit(returned, typed), previous).size).toBe(0);
    expect(carriedSaveKeys(edit(returned, sync), previous).size).toBe(1);
    expect(chooseSaveBase(edit(returned, sync), previous)).toBe(previous.saved);
    expect(chooseSaveBase(edit(returned, typed), previous)).toBe(returned);
    expect(chooseSaveBase(edit(returned, { ...typed, ...sync }), previous)).toBe(returned);
  });
});

describe('retained drafts across every short save order', () => {
  type Event = 'edit' | 'save' | 'answer-old' | 'answer-new' | 'fail' | 'external' | 'undo' | 'reopen';
  type Field = 'late_warning_hours' | 'history_days';
  const events: readonly Event[] = [
    'edit', 'save', 'answer-old', 'answer-new', 'fail', 'external', 'undo', 'reopen',
  ];

  function sequences(length: number, prefix: Event[] = []): Event[][] {
    if (length === 0) {
      return [prefix];
    }
    return events.flatMap((event) => sequences(length - 1, [...prefix, event]));
  }

  function configValue(config: SettingsConfig, field: Field): unknown {
    return config.settings[field];
  }

  function changeField(draft: SettingsDraft, field: Field, typed: number): SettingsDraft {
    const observed = { ...draft.observed };
    if (!(field in draft.fields)) {
      observed[field] = draft.observed?.[field] ?? draft.baseConfig;
    }
    return {
      ...draft,
      fields: { ...draft.fields, [field]: typed },
      observed,
    };
  }

  function undoField(draft: SettingsDraft, field: Field): SettingsDraft {
    if (!(field in draft.fields)) {
      return draft;
    }
    const seen = draft.observed?.[field] ?? draft.baseConfig;
    const fields = { ...draft.fields };
    const observed = { ...draft.observed };
    if (configValue(seen, field) === fields[field]) {
      const nextFields = Object.fromEntries(Object.entries(fields).filter(([key]) => key !== field));
      const nextObserved = Object.fromEntries(Object.entries(observed).filter(([key]) => key !== field));
      return {
        ...draft,
        fields: nextFields,
        observed: Object.keys(nextObserved).length ? nextObserved : undefined,
      };
    } else {
      fields[field] = configValue(seen, field);
    }
    return { ...draft, fields, observed: Object.keys(observed).length ? observed : undefined };
  }

  function ownSavedValue(save: SettingsSaveResult, field: Field): boolean {
    const typed = save.sent.fields[field];
    if (typed === undefined || configValue(save.saved, field) !== typed) {
      return false;
    }
    return (['late_warning_hours', 'history_days'] as const).every((other) =>
      other === field || configValue(save.saved, other) === configValue(save.sent.baseConfig, other),
    );
  }

  function expectSafeAdvance(before: SettingsDraft, save: SettingsSaveResult): void {
    const keys = Object.keys(before.fields) as Field[];
    for (const field of keys) {
      const seen = before.observed?.[field] ?? before.baseConfig;
      const stayedObserved = configValue(save.saved, field) === configValue(seen, field);
      expect(stayedObserved || ownSavedValue(save, field)).toBe(true);
    }
  }

  it('keeps edits and advances only from an observed or own saved value', () => {
    let checked = 0;
    for (const path of sequences(5)) {
      let server = snapshot(24, 4, 30);
      let draft = edit(server, {});
      let pending: SettingsSaveResult[] = [];
      let editCount = 0;
      let saveCount = 0;
      let externalCount = 0;

      for (const event of path) {
        const field: Field = (editCount + saveCount + externalCount) % 2 === 0
          ? 'late_warning_hours'
          : 'history_days';
        if (event === 'edit') {
          editCount += 1;
          draft = changeField(draft, field, 37 + editCount);
        } else if (event === 'undo') {
          draft = undoField(draft, field);
        } else if (event === 'external') {
          externalCount += 1;
          const next = externalCount % 2 === 0 ? 50 : 60;
          server = snapshot(
            field === 'late_warning_hours' ? next : Number(server.settings.late_warning_hours),
            4,
            field === 'history_days' ? next : Number(server.settings.history_days),
          );
          server.versions.settings = `external-${String(externalCount)}`;
        } else if (event === 'save') {
          saveCount += 1;
          if (draft.fields[field] === undefined) {
            continue;
          }
          const sent = edit(draft.baseConfig, { [field]: draft.fields[field] });
          const saved = snapshot(
            field === 'late_warning_hours' ? Number(draft.fields[field]) : Number(server.settings.late_warning_hours),
            4,
            field === 'history_days' ? Number(draft.fields[field]) : Number(server.settings.history_days),
          );
          saved.versions.settings = `save-${String(saveCount)}`;
          pending = [...pending, { sent, saved }];
          server = saved;
        } else if (event === 'answer-old' || event === 'answer-new') {
          const save = event === 'answer-old' ? pending.shift() : pending.pop();
          if (!save) {
            continue;
          }
          const before = draft;
          draft = advanceDraft(draft, save);
          expect(draft.fields).toEqual(before.fields);
          if (draft.baseConfig !== before.baseConfig) {
            expectSafeAdvance(before, save);
          }
          checked += 1;
        } else if (event === 'fail') {
          pending = pending.slice(1);
        } else {
          const before = draft;
          draft = combineDrafts(draft, edit(server, {}));
          expect(draft.fields).toEqual(before.fields);
          expect(draft.routes).toEqual(before.routes);
        }
      }
    }
    expect(checked).toBeGreaterThan(0);
  });
});
