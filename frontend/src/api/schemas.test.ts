import { describe, expect, it } from 'vitest';
import {
  PayloadValidationError,
  isSeriesSummary,
  isSeriesWithId,
  parseBusyPayload,
  parseConfigSnapshot,
  parseCountsPayload,
  parseLiveRunsFrame,
  parseSessionPayload,
  parseSyncLogPayload,
  parseUiConfigPayload,
  parseInboxPayload, parseLeftoversPayload, parseMoviesPayload, parseRunsListPayload, parseRunsLivePayload,
  parseServiceChecksPayload, parseServiceCookiesPayload, parseServiceStatusPayload, parseStatePayload,
} from './schemas';

describe('API boundary schemas', () => {
  describe('parseSessionPayload', () => {
    it('accepts unconfigured setup payload with zone_countries', () => {
      const parsed = parseSessionPayload({
        configured: false,
        logged_in: false,
        setup: {
          country: 'AU',
          timezone: 'Australia/Melbourne',
          downloader_mode: 'local',
          zone_countries: { 'Australia/Melbourne': 'AU' },
        },
      });
      expect(parsed).toEqual({
        configured: false,
        logged_in: false,
        setup: {
          country: 'AU',
          timezone: 'Australia/Melbourne',
          downloader_mode: 'local',
          zone_countries: { 'Australia/Melbourne': 'AU' },
        },
      });
    });

    it('accepts config_error: true payload from _session_payload', () => {
      const parsed = parseSessionPayload({
        configured: true,
        logged_in: false,
        config_error: true,
      });
      expect(parsed).toEqual({
        configured: true,
        logged_in: false,
        config_error: true,
      });
    });

    it('accepts proxy-authenticated session payload', () => {
      const parsed = parseSessionPayload({
        configured: true,
        logged_in: true,
        proxy_user: 'alice',
        expires: null,
        password_changed: '2026-12-01T00:00:00Z',
        api_key: { set: true, created: '2026-12-01T00:00:00Z' },
      });
      expect(parsed.proxy_user).toBe('alice');
      expect(parsed.expires).toBeNull();
      expect(parsed.api_key).toEqual({ set: true, created: '2026-12-01T00:00:00Z' });
    });

    it('rejects malformed session payloads', () => {
      expect(() => parseSessionPayload(null)).toThrow(PayloadValidationError);
      expect(() => parseSessionPayload({ configured: 'yes', logged_in: false })).toThrow(
        PayloadValidationError,
      );
      expect(() =>
        parseSessionPayload({ configured: true, logged_in: false, config_error: 'yes' }),
      ).toThrow(PayloadValidationError);
      expect(() =>
        parseSessionPayload({ configured: true, logged_in: true, api_key: { set: 'nope' } }),
      ).toThrow(PayloadValidationError);
      expect(() =>
        parseSessionPayload({
          configured: false,
          logged_in: false,
          setup: { country: 'AU', timezone: 'UTC', downloader_mode: 'local', zone_countries: [] },
        }),
      ).toThrow(PayloadValidationError);
    });
  });

  describe('parseCountsPayload', () => {
    it('requires the question count unless DownStream reports an inbox failure', () => {
      const counts = { running: 2, queued: 3, approvals: [] };
      const partial = { ...counts, inbox_error: 'Inbox unavailable' };
      expect(parseCountsPayload(partial)).toEqual(partial);
      expect(() => parseCountsPayload(counts)).toThrow(PayloadValidationError);
      expect(() => parseCountsPayload({ ...counts, inbox_error: true })).toThrow(PayloadValidationError);
    });

    it('accepts valid counts with or without unread', () => {
      expect(
        parseCountsPayload({
          running: 2,
          queued: 3,
          approvals: [{ run: 'r1', service: 'ATVP', message: 'Approve' }],
          audio_questions: 1,
          unread: 4,
        }),
      ).toEqual({
        running: 2,
        queued: 3,
        approvals: [{ run: 'r1', service: 'ATVP', message: 'Approve' }],
        audio_questions: 1,
        unread: 4,
      });

      const withoutUnread = parseCountsPayload({
        running: 0,
        queued: 0,
        approvals: [],
        audio_questions: 0,
      });
      expect('unread' in withoutUnread).toBe(false);
    });

    it('rejects invalid counts payloads', () => {
      expect(() => parseCountsPayload([])).toThrow(PayloadValidationError);
      expect(() =>
        parseCountsPayload({
          running: Number.NaN,
          queued: 0,
          approvals: [],
          audio_questions: 0,
        }),
      ).toThrow(PayloadValidationError);
      expect(() =>
        parseCountsPayload({
          running: 0,
          queued: 0,
          approvals: [{ service: 123, message: 'bad' }],
          audio_questions: 0,
        }),
      ).toThrow(PayloadValidationError);
    });
  });

  describe('parseLiveRunsFrame', () => {
    it('returns parsed array for valid run cards and null on bad JSON or non-arrays without throwing', () => {
      const cards = parseLiveRunsFrame(
        JSON.stringify([
          { id: 'r1', prompt: { id: 'p1', service: 'ATVP', text: 'Enter code' } },
          { id: 'r2', live: { progress: 42 } },
        ]),
      );
      expect(cards).toHaveLength(2);
      expect(cards?.[0]?.id).toBe('r1');

      expect(parseLiveRunsFrame('{not-json')).toBeNull();
      expect(parseLiveRunsFrame('{"id":"r1"}')).toBeNull();
      expect(parseLiveRunsFrame('null')).toBeNull();
      expect(parseLiveRunsFrame('[123]')).toBeNull();
      expect(parseLiveRunsFrame('[{"missing_id":true}]')).toBeNull();
      expect(parseLiveRunsFrame('[{"id":"r1","prompt":{"id":1}}]')).toBeNull();
    });
  });

  describe('parseSyncLogPayload', () => {
    it('accepts valid sync logs and rejects invalid ones', () => {
      expect(parseSyncLogPayload({ running: true, updated: null })).toEqual({
        running: true,
        updated: null,
      });
      expect(
        parseSyncLogPayload({ running: false, updated: '2026-12-17T06:00:00Z' }),
      ).toEqual({
        running: false,
        updated: '2026-12-17T06:00:00Z',
      });
      expect(() => parseSyncLogPayload({ running: 'true' })).toThrow(PayloadValidationError);
      expect(() => parseSyncLogPayload({ running: false, updated: 123 })).toThrow(
        PayloadValidationError,
      );
    });
  });

  describe('parseBusyPayload', () => {
    it('accepts independent inbox and remote failures only as messages', () => {
      const busy = { running: 2, queued: 3, approvals: [] };
      const partial = { ...busy, inbox_error: 'Inbox unavailable', remote_sign_in_error: 'Server unavailable' };
      expect(parseBusyPayload(partial)).toEqual(partial);
      for (const key of ['inbox_error', 'remote_sign_in_error']) {
        expect(() => parseBusyPayload({ ...busy, [key]: [] })).toThrow(PayloadValidationError);
      }
    });

    it('accepts valid busy payloads and rejects invalid ones', () => {
      const parsed = parseBusyPayload({
        running: 1,
        queued: 2,
        approvals: [{ service: 'ATVP', message: 'Approve' }],
        audio_questions: 0,
        authentication: [],
        authentication_setups: [],
      });
      expect(parsed.running).toBe(1);
      expect(parsed.queued).toBe(2);
      expect(parsed.approvals).toHaveLength(1);

      expect(() => parseBusyPayload({ running: 1, queued: 0, approvals: 'bad' })).toThrow(
        PayloadValidationError,
      );
      expect(() =>
        parseBusyPayload({ running: 1, queued: 0, approvals: [], authentication: {} }),
      ).toThrow(PayloadValidationError);
      expect(() =>
        parseBusyPayload({ ...parsed, authentication: [{ service: 'ATVP', observation: { state: 123 } }] }),
      ).toThrow(PayloadValidationError);
    });
  });

  describe('parseConfigSnapshot & parseUiConfigPayload', () => {
    const validConfig = {
      versions: { settings: 'a1b2c3', defaults: 'd4e5f6', 'series:900001': '112233' },
      settings: {
        sonarr_api_key_set: true, radarr_api_key_set: false, tmdb_api_key_set: true,
        backup_remote_secret_set: false, backup_passphrase_set: false, downloader_api_key_set: false,
        audio_accept: 'en', audio_prefer: false, subs_accept: true, upgrade_days: 30,
        workers: [{ name: 'nas', url: 'http://nas:8788', api_key_set: true, custom_worker_flag: 7 }],
        custom_yaml_key: 'keep-me',
      },
      defaults: { '--lang': 'en', custom_default: true },
      service_defaults: { ATVP: { ladder: '1080p', options: { '--v': '1' }, extra_svc: 'ok' } },
      series: {
        '900001': {
          managed: true,
          service: 'ATVP',
          title: 'Show',
          sources: [{ service: 'ATVP' }],
          custom_series: 'keep',
        },
      },
      movies: { '603': { ladder: '4K', skip_upgrades: false, custom_movie: 42 } },
      notifications: { targets: [{ url: 'https://hooks.example/***#abc', levels: ['error'] }], quiet: { from: 1380, to: '08:00' }, events: { down: true }, custom_notify: 'stay' },
      tmdb_countries: ['AU', 'US'], hidden_series: [900002],
      quality_ladders: [{ name: '1080p', steps: [{ codec: 'AVC', min: 1080 }], custom_ladder: 1 }],
      scoring_rules: [{ id: 'r1', name: 'Atmos', field: 'atmos', value: true, points: 10 }],
      custom_top_section: { preserved: true },
    };

    it('parses ConfigSnapshot and /api/ui/config envelopes while preserving unknown YAML keys', () => {
      expect(parseConfigSnapshot(validConfig)).toMatchObject({
        versions: validConfig.versions, custom_top_section: { preserved: true },
        settings: { custom_yaml_key: 'keep-me', workers: [{ api_key_set: true, custom_worker_flag: 7 }] },
        defaults: { custom_default: true }, service_defaults: { ATVP: { extra_svc: 'ok' } },
        series: { '900001': { sources: [{ service: 'ATVP' }], custom_series: 'keep' } },
        movies: { '603': { custom_movie: 42 } },
        notifications: { quiet: { from: 1380, to: '08:00' }, custom_notify: 'stay' },
      });
      const env = {
        config: validConfig, services: ['ATVP'], service_names: { ATVP: 'Apple TV+' },
        backups: { count: 1, folder: '/data/backups', latest: '2026-12-01T00:00:00Z', saved: [{ name: 'b1.bak', at: '2026-12-01T00:00:00Z', size: 128 }], offsite: { ok: true } },
        dl_options: [{ flag: '--lang', short: '', help: 'Language', is_flag: false, choices: ['en'], kind: 'text', explicit_empty: false }],
      };
      expect(parseUiConfigPayload(env).service_names['ATVP']).toBe('Apple TV+');
      expect(parseUiConfigPayload({ ...env, backups: { error: 'Cannot read backups' } }).backups).toEqual({ error: 'Cannot read backups' });
      expect(parseConfigSnapshot({ versions: {}, settings: { upgrade_days: '14' } }).settings?.upgrade_days).toBe('14');
    });

    it('passes through non-object movies entries verbatim while validating object movie entries', () => {
      const raw: unknown = JSON.parse(
        '{"versions":{"movies":"v1"},"movies":{"603":null,"604":{"ladder":"4K","skip_upgrades":true,"custom_movie":42},"custom_note":"keep-me","extra_list":[1,2],"__proto__":"kept"}}',
      );
      const parsed = parseConfigSnapshot(raw);
      expect(parsed.movies).toMatchObject({
        '603': null,
        '604': { ladder: '4K', skip_upgrades: true, custom_movie: 42 },
        custom_note: 'keep-me',
        extra_list: [1, 2],
      });
      expect(Object.hasOwn(parsed.movies ?? {}, '__proto__')).toBe(true);
      expect(Object.getOwnPropertyDescriptor(parsed.movies, '__proto__')?.value).toBe('kept');
      expect(Object.getPrototypeOf(parsed.movies)).toBe(Object.prototype);
      expect(() =>
        parseConfigSnapshot({ versions: {}, movies: { '603': { skip_upgrades: 'yes' } } }),
      ).toThrow(PayloadValidationError);
      expect(() =>
        parseConfigSnapshot({ versions: {}, movies: { '603': { ladder: 42 } } }),
      ).toThrow(PayloadValidationError);
      expect(() =>
        parseConfigSnapshot({ versions: {}, movies: { '603': { options: 'fast' } } }),
      ).toThrow(PayloadValidationError);
      expect(() =>
        parseConfigSnapshot({ versions: {}, movies: { '603': { service_options: 'fast' } } }),
      ).toThrow(PayloadValidationError);
      expect(() => parseConfigSnapshot({ versions: {}, movies: [] })).toThrow(PayloadValidationError);
    });

    it('preserves own __proto__ keys without mutating prototypes across dynamic-key maps', () => {
      const raw: unknown = JSON.parse(
        '{"config":{"versions":{"__proto__":"v1"},"series":{"__proto__":{"managed":true}},"notifications":{"events":{"__proto__":true}}},"backups":{"saved":[]},"dl_options":[],"services":[],"service_names":{"__proto__":"Custom"}}',
      );
      const parsed = parseUiConfigPayload(raw);
      expect(Object.hasOwn(parsed.config.versions, '__proto__')).toBe(true);
      expect(Object.getOwnPropertyDescriptor(parsed.config.versions, '__proto__')?.value).toBe('v1');
      expect(Object.hasOwn(parsed.config.series ?? {}, '__proto__')).toBe(true);
      expect(Object.getPrototypeOf(parsed.config.series)).toBe(Object.prototype);
      expect('managed' in (parsed.config.series ?? {})).toBe(false);
      expect(Object.hasOwn(parsed.config.notifications?.events ?? {}, '__proto__')).toBe(true);
      expect(Object.getPrototypeOf(parsed.config.notifications?.events)).toBe(Object.prototype);
      expect(Object.hasOwn(parsed.service_names, '__proto__')).toBe(true);
      expect(Object.getPrototypeOf(parsed.service_names)).toBe(Object.prototype);
      expect(JSON.stringify(parsed.config.series)).toBe('{"__proto__":{"managed":true}}');
    });

    it('rejects malformed ConfigSnapshot and UiConfigPayload shapes', () => {
      for (const bad of [
        null, { versions: { settings: 123 } }, { ...validConfig, settings: { sonarr_api_key_set: 'yes' } },
        { ...validConfig, settings: { workers: [{ url: 'http://nas:8788' }] } },
        { ...validConfig, settings: { workers: [{ name: 'nas', url: 'http://x', api_key_set: 'yes' }] } },
        { ...validConfig, settings: { audio_accept: 123 } },
        { ...validConfig, settings: { audio_prefer: {} } },
        { ...validConfig, settings: { subs_accept: [] } },
        { ...validConfig, settings: { upgrade_days: true } },
        { ...validConfig, settings: { upgrade_days: Number.NaN } },
        { ...validConfig, settings: { upgrade_days: Number.POSITIVE_INFINITY } },
        { ...validConfig, service_defaults: { ATVP: null } },
        { ...validConfig, series: { '900001': null } },
        { ...validConfig, series: { '900001': { sources: 'ATVP' } } },
        { ...validConfig, notifications: { targets: [], quiet: { from: true } } },
        { ...validConfig, tmdb_countries: [123] }, { ...validConfig, hidden_series: ['900002'] },
        { ...validConfig, quality_ladders: [{ name: 42 }] },
        { ...validConfig, scoring_rules: [{ id: 'r1', name: 'Bad', field: 'atmos', value: {} }] },
      ]) expect(() => parseConfigSnapshot(bad)).toThrow(PayloadValidationError);
      for (const badEnv of [
        null, { config: { versions: {} }, backups: {}, dl_options: [], services: [], service_names: {} },
        { config: validConfig, backups: { error: '' }, dl_options: [], services: [], service_names: {} },
        { config: validConfig, backups: { saved: [] }, dl_options: [{ flag: 1 }], services: [], service_names: {} },
        { config: validConfig, backups: { saved: [] }, dl_options: [], services: [1], service_names: {} },
        { config: validConfig, backups: { saved: [] }, dl_options: [], services: [], service_names: { ATVP: 1 } },
      ]) expect(() => parseUiConfigPayload(badEnv)).toThrow(PayloadValidationError);
    });
  });

  describe('shared query payload parsers', () => {
    it('requires a valid series summary and a local ID only where needed', () => {
      const summary = { tvdbId: 1, title: 'Severance' };
      expect(isSeriesSummary({ ...summary, fanart: 42 })).toBe(false);
      expect(isSeriesSummary({ tvdbId: 1 })).toBe(false);
      expect(isSeriesSummary(summary)).toBe(true);
      expect(isSeriesWithId(summary)).toBe(false);
      expect(isSeriesWithId({ ...summary, id: 12 })).toBe(true);
    });

    it('validates valid shared payloads and rejects malformed responses', () => {
      const state = parseStatePayload(JSON.parse('{"config":{"versions":{"settings":"v1"}},"series":[{"tvdbId":1}],"authentication":{"__proto__":{"signed_in":true}},"service_names":{"ATVP":"Apple TV+"},"health":{"sonarr":{"ok":true}},"services":["ATVP"],"downloader_error":null}'));
      expect(state.service_names?.['ATVP']).toBe('Apple TV+');
      expect(Object.hasOwn(state.authentication ?? {}, '__proto__')).toBe(true);
      expect(Object.getPrototypeOf(state.authentication)).toBe(Object.prototype);
      expect(parseMoviesPayload({ radarr: true, ended: 2, movies: [{ tmdbId: 603 }] }).movies).toHaveLength(1);
      expect(parseInboxPayload({ lastSync: null, nextSync: '2026-12-25T00:00:00Z', read_at: '', unread: 0, items: [{ id: 'i1' }] }).items).toHaveLength(1);
      expect(parseInboxPayload({ lastSync: null, read_at: null, items: [] }).items).toEqual([]);
      expect(parseRunsListPayload([{ id: 'r1' }])[0]?.id).toBe('r1');
      expect(parseRunsLivePayload([{ id: 'r1', prompt: { id: 'p1', service: 'ATVP', text: 'Code' } }])[0]?.id).toBe('r1');
      expect(parseLeftoversPayload({ items: [{ folder: 'a' }], days: 7 }).items).toHaveLength(1);
      expect(parseServiceStatusPayload({ downloader: { ok: true, proxy_refused: 0 }, authentication: { ATVP: { ok: true } }, authentication_methods: { ATVP: ['qr'] } }).downloader?.ok).toBe(true);
      expect(parseServiceStatusPayload({ downloader: { ok: null }, sonarr: { ok: null }, radarr: { ok: null } }).downloader?.ok).toBeNull();
      expect(parseServiceStatusPayload({ downloader: { ok: true, proxy_refused: 'Proxy refused', error: null } }).downloader?.proxy_refused).toBe('Proxy refused');
      expect(parseServiceStatusPayload({ downloader: { ok: false, proxy_refused: null } }).downloader?.proxy_refused).toBeNull();
      expect(parseServiceCookiesPayload({ used: ['ATVP'], files: { ATVP: [{ name: 'c.txt' }] }, folder: null, wants: ['ATVP'] }).used).toEqual(['ATVP']);
      expect(parseServiceChecksPayload({ running: false, services: { ATVP: { ok: true } }, last_run: null }).running).toBe(false);
      const skipped = { running: false, services: { DEMO: { ok: null, failed: [], stages: {} } } };
      expect(parseServiceChecksPayload(skipped)).toEqual(skipped);
      expect(() => parseServiceChecksPayload({ running: false, services: { DEMO: { stages: { login: { message: 42 } } } } })).toThrow(PayloadValidationError);
      expect(() => parseServiceChecksPayload({ running: false, services: { DEMO: { failed: 'no' } } })).toThrow(PayloadValidationError);
      for (const run of [
        () => parseStatePayload(null), () => parseStatePayload({ config: { versions: { settings: 1 } } }), () => parseStatePayload({ series: 'bad' }), () => parseStatePayload({ authentication: { ATVP: 'bad' } }),
        () => parseStatePayload({ service_names: { ATVP: 1 } }), () => parseStatePayload({ health: [] }), () => parseMoviesPayload({ radarr: 'yes', movies: [] }), () => parseMoviesPayload({ radarr: true, movies: [null] }),
        () => parseMoviesPayload({ radarr: true, movies: [], ended: '1' }), () => parseInboxPayload({ items: 'bad' }), () => parseInboxPayload({ items: [123] }), () => parseInboxPayload({ items: [], lastSync: 42 }), () => parseInboxPayload({ items: [], read_at: 42 }),
        () => parseRunsListPayload({}), () => parseRunsListPayload([{ id: 1 }]), () => parseRunsLivePayload([{ id: 'r1', prompt: { id: 1 } }]), () => parseLeftoversPayload({ items: {} }),
        () => parseLeftoversPayload({ items: [], days: '7' }), () => parseServiceStatusPayload([]), () => parseServiceStatusPayload({ downloader: {} }), () => parseServiceStatusPayload({ downloader: { ok: 'yes' } }), () => parseServiceStatusPayload({ downloader: { ok: 1 } }),
        () => parseServiceStatusPayload({ downloader: { ok: true, proxy_refused: true } }), () => parseServiceStatusPayload({ downloader: { ok: true, proxy_refused: {} } }), () => parseServiceStatusPayload({ downloader: { ok: true, proxy_refused: [] } }),
        () => parseServiceStatusPayload({ downloader: { ok: true, proxy_refused: Number.NaN } }), () => parseServiceStatusPayload({ downloader: { ok: true, proxy_refused: Number.POSITIVE_INFINITY } }), () => parseServiceStatusPayload({ authentication_methods: { ATVP: [1] } }),
        () => parseServiceCookiesPayload({ used: 'ATVP', files: {} }), () => parseServiceCookiesPayload({ used: [], files: { ATVP: 'bad' } }), () => parseServiceChecksPayload({ running: 'no', services: {} }), () => parseServiceChecksPayload({ running: false, services: [] }),
      ]) expect(run).toThrow(PayloadValidationError);
    });
  });
});

describe('paused downloads', () => {
  const counts = { running: 0, queued: 1, approvals: [], audio_questions: 0 };

  it.each([parseCountsPayload, parseBusyPayload])('accepts only a whole number within the queue: %o', (parse) => {
    expect(parse({ ...counts, paused: 1 }).paused).toBe(1);
    for (const paused of [-1, 0.5, 2, '1']) {
      expect(() => parse({ ...counts, paused })).toThrow('paused must be a count within the queue');
    }
  });
});
