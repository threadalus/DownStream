import {
  PayloadValidationError, checkFields, defineOwn, expectArray, expectRecord, expectStringArray,
  expectStringRecord, isFiniteNumber, isRecord, parseRecords, type FieldKind,
} from './primitives';

export type ConfigOptionsMap = Record<string, unknown>;
export type ConfigWorkerEntry = { name: string; url: string; api_key?: string; api_key_set?: boolean; downloads?: string; max_concurrent?: number; enabled?: boolean };
export interface ConfigSettings {
  sonarr_url?: string; sonarr_public_url?: string; timezone?: string;
  sonarr_api_key_set?: boolean; radarr_api_key_set?: boolean; tmdb_api_key_set?: boolean;
  backup_remote_secret_set?: boolean; backup_passphrase_set?: boolean; downloader_api_key_set?: boolean;
  workers?: ConfigWorkerEntry[]; service_priority?: string[];
  audio_accept?: string | boolean; audio_prefer?: string | boolean; subs_accept?: string | boolean; upgrade_days?: number | string;
  upgrade_mode?: string; add_track_other_source?: string; library_sonarr_root?: string; library_local_root?: string;
  backup_every_days?: number; backup_keep?: number;
  backup_remote?: string; backup_remote_url?: string; backup_remote_user?: string; backup_remote_bucket?: string; backup_remote_region?: string;
  quality_ladder?: string; movie_quality_ladder?: string; radarr_url?: string;
  upgrade_check_days?: number; upgrade_check_time?: string;
  upgrade_recheck_days?: number; upgrade_recheck_spread?: number; upgrade_max_age_years?: number;
  upgrade_check_new?: boolean; upgrade_other_groups?: boolean; upgrade_by_service_priority?: boolean;
  [key: string]: unknown;
}
export interface ConfigServiceDefaultEntry { worker?: string; ladder?: string; options?: ConfigOptionsMap; service_options?: ConfigOptionsMap; [key: string]: unknown }
export interface ConfigSeriesEntry { managed?: boolean; service?: string; title?: string; ladder?: string; skip_upgrades?: boolean; season_ladders?: Record<string, string>; episode_map?: Record<string, unknown>; options?: ConfigOptionsMap; service_options?: ConfigOptionsMap; sources?: unknown[]; [key: string]: unknown }
export interface ConfigMovieEntry { ladder?: string; skip_upgrades?: boolean; options?: ConfigOptionsMap; service_options?: ConfigOptionsMap; [key: string]: unknown }
export type ConfigMovieValue = ConfigMovieEntry | null | string | number | boolean | unknown[];
export type ConfigNotificationTarget = { url: string; levels?: string[] };
export type ConfigQuietHours = { from?: string | number | null; to?: string | number | null };
export interface ConfigNotifications {
  targets?: ConfigNotificationTarget[]; success?: boolean; warning?: boolean; error?: boolean;
  quiet?: ConfigQuietHours | null; events?: Partial<Record<string, boolean>>; [key: string]: unknown;
}
export interface ConfigDownloadProfile { order?: string; rules?: string[]; require_audio?: string[]; require_subs?: string[]; dv_fallback?: boolean; upgrades?: boolean; audio_upgrades?: boolean; service_upgrades?: boolean; min_score?: number; min_gain?: number; target_tier?: number; target_score?: number; [key: string]: unknown }
export type ConfigQualityStep = { codec?: string; range?: string; min?: number; max?: number; min_kbps?: number; max_kbps?: number; tier?: number };
export type ConfigQualityLadder = { name: string; steps?: ConfigQualityStep[]; profile?: unknown; blind?: unknown };
export type ConfigScoringRule = { id: string; name: string; field: string; value: string | number | boolean; points?: number; reject?: boolean; height?: number; codec?: string };
export interface ConfigSnapshot {
  versions: Record<string, string>;
  settings?: ConfigSettings; defaults?: ConfigOptionsMap;
  service_defaults?: Record<string, ConfigServiceDefaultEntry | undefined>;
  series?: Record<string, ConfigSeriesEntry | undefined>;
  movies?: Record<string, ConfigMovieValue | undefined>;
  notifications?: ConfigNotifications; tmdb_countries?: string[]; hidden_series?: number[];
  quality_ladders?: ConfigQualityLadder[]; scoring_rules?: ConfigScoringRule[];
}

const OPTION_FIELDS: Readonly<Record<string, FieldKind>> = { ladder: 'string', options: 'record', service_options: 'record' };
const SETTINGS_SPECS: Readonly<Record<string, FieldKind>> = {
  sonarr_url: 'string', sonarr_public_url: 'string', timezone: 'string',
  sonarr_api_key_set: 'boolean', radarr_api_key_set: 'boolean', tmdb_api_key_set: 'boolean',
  backup_remote_secret_set: 'boolean', backup_passphrase_set: 'boolean', downloader_api_key_set: 'boolean',
  service_priority: 'string[]',
  audio_accept: 'string|boolean', audio_prefer: 'string|boolean', subs_accept: 'string|boolean', upgrade_days: 'string|number',
};

function parseSettings(raw: unknown): ConfigSettings {
  const rec = expectRecord(raw, 'config.settings');
  checkFields(rec, 'config.settings', SETTINGS_SPECS);
  const out: ConfigSettings = { ...rec };
  if (rec['workers'] !== undefined) {
    out.workers = parseRecords(rec['workers'], 'config.settings.workers', (w, p) => {
      checkFields(w, p, { name: 'string', url: 'string' }, true);
      checkFields(w, p, { api_key: 'string', api_key_set: 'boolean', downloads: 'string', max_concurrent: 'number', enabled: 'boolean' });
      return { ...w } as ConfigWorkerEntry;
    });
  }
  return out;
}

function parseEntryMap<T extends Record<string, unknown>>(
  raw: unknown, section: string, specs: Readonly<Record<string, FieldKind>>, allowSources = false,
): Record<string, T> {
  const out: Record<string, T> = {};
  for (const [k, v] of Object.entries(expectRecord(raw, `config.${section}`))) {
    const p = `config.${section}["${k}"]`, entry = expectRecord(v, p);
    checkFields(entry, p, specs);
    if (allowSources && entry['sources'] !== undefined) expectArray(entry['sources'], `${p}.sources`);
    defineOwn(out, k, { ...entry } as T);
  }
  return out;
}

function parseMovies(raw: unknown): Record<string, ConfigMovieValue | undefined> {
  const out: Record<string, ConfigMovieValue | undefined> = {};
  const specs: Readonly<Record<string, FieldKind>> = { ...OPTION_FIELDS, skip_upgrades: 'boolean' };
  for (const [k, v] of Object.entries(expectRecord(raw, 'config.movies'))) {
    if (isRecord(v)) {
      checkFields(v, `config.movies["${k}"]`, specs);
      defineOwn<ConfigMovieValue | undefined>(out, k, { ...v });
    } else {
      defineOwn<ConfigMovieValue | undefined>(out, k, v as ConfigMovieValue | undefined);
    }
  }
  return out;
}

function parseNotifications(raw: unknown): ConfigNotifications {
  const rec = expectRecord(raw, 'config.notifications');
  checkFields(rec, 'config.notifications', { success: 'boolean', warning: 'boolean', error: 'boolean' });
  const out: ConfigNotifications = { ...rec };
  if (rec['targets'] !== undefined) {
    out.targets = parseRecords(rec['targets'], 'config.notifications.targets', (t, p) => {
      checkFields(t, p, { url: 'string' }, true);
      checkFields(t, p, { levels: 'string[]' });
      return { ...t } as ConfigNotificationTarget;
    });
  }
  if (rec['quiet'] !== undefined && rec['quiet'] !== null) {
    const q = expectRecord(rec['quiet'], 'config.notifications.quiet');
    for (const k of ['from', 'to'] as const) {
      const v = q[k];
      if (v !== undefined && v !== null && typeof v !== 'string' && !isFiniteNumber(v)) {
        throw new PayloadValidationError(`config.notifications.quiet.${k} must be a string, finite number, or null`);
      }
    }
    out.quiet = { ...q };
  }
  if (rec['events'] !== undefined) {
    const events: Partial<Record<string, boolean>> = {};
    for (const [k, v] of Object.entries(expectRecord(rec['events'], 'config.notifications.events'))) {
      if (v !== undefined) {
        if (typeof v !== 'boolean') throw new PayloadValidationError(`config.notifications.events["${k}"] must be a boolean`);
        defineOwn(events, k, v);
      }
    }
    out.events = events;
  }
  return out;
}

function parseQualityLadders(raw: unknown): ConfigQualityLadder[] {
  return parseRecords(raw, 'config.quality_ladders', (l, p) => {
    checkFields(l, p, { name: 'string' }, true);
    const ladder = { ...l } as ConfigQualityLadder;
    if (l['steps'] !== undefined) {
      ladder.steps = parseRecords(l['steps'], `${p}.steps`, (sr, sp) => {
        checkFields(sr, sp, { codec: 'string', range: 'string', min: 'number', max: 'number', min_kbps: 'number', max_kbps: 'number', tier: 'number' });
        return { ...sr };
      });
    }
    if (l['profile'] !== undefined && l['profile'] !== null && !isRecord(l['profile'])) throw new PayloadValidationError(`${p}.profile must be an object`);
    return ladder;
  });
}

function parseScoringRules(raw: unknown): ConfigScoringRule[] {
  return parseRecords(raw, 'config.scoring_rules', (r, p) => {
    checkFields(r, p, { id: 'string', name: 'string', field: 'string' }, true);
    checkFields(r, p, { points: 'number', reject: 'boolean', height: 'number', codec: 'string' });
    const val = r['value'];
    if (typeof val !== 'string' && typeof val !== 'boolean' && !isFiniteNumber(val)) throw new PayloadValidationError(`${p}.value must be a string, finite number, or boolean`);
    return { ...r, value: val } as ConfigScoringRule;
  });
}

export function parseConfigSnapshot(raw: unknown): ConfigSnapshot {
  const rec = expectRecord(raw, 'config');
  const out: ConfigSnapshot = { ...rec, versions: expectStringRecord(rec['versions'], 'config.versions') };
  if (rec['settings'] !== undefined) out.settings = parseSettings(rec['settings']);
  if (rec['defaults'] !== undefined) out.defaults = { ...expectRecord(rec['defaults'], 'config.defaults') };
  if (rec['service_defaults'] !== undefined) out.service_defaults = parseEntryMap<ConfigServiceDefaultEntry>(rec['service_defaults'], 'service_defaults', { ...OPTION_FIELDS, worker: 'string' });
  if (rec['series'] !== undefined) out.series = parseEntryMap<ConfigSeriesEntry>(rec['series'], 'series', { ...OPTION_FIELDS, managed: 'boolean', service: 'string', title: 'string' }, true);
  if (rec['movies'] !== undefined) out.movies = parseMovies(rec['movies']);
  if (rec['notifications'] !== undefined) out.notifications = parseNotifications(rec['notifications']);
  if (rec['tmdb_countries'] !== undefined) out.tmdb_countries = expectStringArray(rec['tmdb_countries'], 'config.tmdb_countries');
  if (rec['hidden_series'] !== undefined) out.hidden_series = expectArray(rec['hidden_series'], 'config.hidden_series').map((v, i) => {
    if (!isFiniteNumber(v)) throw new PayloadValidationError(`config.hidden_series[${String(i)}] must be a finite number`);
    return v;
  });
  if (rec['quality_ladders'] !== undefined) out.quality_ladders = parseQualityLadders(rec['quality_ladders']);
  if (rec['scoring_rules'] !== undefined) out.scoring_rules = parseScoringRules(rec['scoring_rules']);
  return out;
}
