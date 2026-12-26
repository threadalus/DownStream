import type { LiveRunCard } from '../schemas';
import { parseConfigSnapshot, type ConfigSnapshot } from './config';
import { PayloadValidationError, checkFields, defineOwn, expectArray, expectRecord, expectStringArray, expectStringRecord, isFiniteNumber, isRecord, parseRecords } from './primitives';

const nullableStr = (v: unknown, label: string): void => {
  if (v !== undefined && v !== null && typeof v !== 'string') throw new PayloadValidationError(`${label} must be a string or null`);
};
const mapValues = <T>(raw: unknown, field: string, fn: (v: unknown, label: string) => T): Record<string, T> => {
  const out: Record<string, T> = {};
  for (const [k, v] of Object.entries(expectRecord(raw, field))) defineOwn(out, k, fn(v, `${field}["${k}"]`));
  return out;
};
const copyRec = (v: unknown, p: string) => ({ ...expectRecord(v, p) });

export interface SeriesSummary {
  tvdbId: number;
  title: string;
  fanart?: string | null;
  poster?: string | null;
  clearlogo?: string | null;
}

export function isSeriesSummary(item: unknown): item is SeriesSummary {
  return isRecord(item) && isFiniteNumber(item['tvdbId']) && typeof item['title'] === 'string'
    && ['fanart', 'poster', 'clearlogo'].every((key) => item[key] == null || typeof item[key] === 'string');
}

export function isSeriesWithId(item: unknown): item is SeriesSummary & { id: number } {
  return isSeriesSummary(item) && 'id' in item && isFiniteNumber(item.id);
}

type StateOut = { config?: ConfigSnapshot; series?: unknown[]; services?: string[]; authentication?: Record<string, Record<string, unknown>>; service_names?: Record<string, string>; health?: Record<string, unknown>; [key: string]: unknown };
type StatusOut = { downloader?: { ok: boolean | null; error?: string; proxy_refused?: string | number | null; [key: string]: unknown }; authentication?: Record<string, Record<string, unknown>>; authentication_methods?: Record<string, string[]>; [key: string]: unknown };

export function parseStatePayload(raw: unknown): StateOut {
  const rec = expectRecord(raw, 'state'), out: StateOut = { ...rec };
  if (rec['config'] !== undefined) out.config = parseConfigSnapshot(rec['config']);
  if (rec['series'] !== undefined) out.series = expectArray(rec['series'], 'state.series');
  if (rec['authentication'] !== undefined) out.authentication = mapValues(rec['authentication'], 'state.authentication', copyRec);
  if (rec['service_names'] !== undefined) out.service_names = expectStringRecord(rec['service_names'], 'state.service_names');
  if (rec['health'] !== undefined) out.health = copyRec(rec['health'], 'state.health');
  if (rec['services'] !== undefined) out['services'] = expectStringArray(rec['services'], 'state.services');
  nullableStr(rec['downloader_error'], 'state.downloader_error');
  return out;
}
export function parseMoviesPayload(raw: unknown) {
  const rec = expectRecord(raw, 'movies');
  checkFields(rec, 'movies', { radarr: 'boolean' }, true);
  checkFields(rec, 'movies', { ended: 'number' });
  return { ...rec, radarr: rec['radarr'] as boolean, movies: parseRecords(rec['movies'], 'movies.movies', (m) => ({ ...m })) };
}
export function parseInboxPayload(raw: unknown) {
  const rec = expectRecord(raw, 'inbox');
  checkFields(rec, 'inbox', { nextSync: 'string', unread: 'number' });
  nullableStr(rec['lastSync'], 'inbox.lastSync');
  nullableStr(rec['read_at'], 'inbox.read_at');
  return { ...rec, items: parseRecords(rec['items'], 'inbox.items', (item) => ({ ...item })) };
}
export const parseRunsListPayload = (raw: unknown) => parseRecords(raw, 'runs', (row, p) => { checkFields(row, p, { id: 'string' }, true); return { ...row, id: row['id'] as string }; });
export const parseRunsLivePayload = (raw: unknown): LiveRunCard[] => parseRecords(raw, 'runs_live', (row, p) => {
  checkFields(row, p, { id: 'string' }, true);
  if (row['prompt'] !== undefined && row['prompt'] !== null) checkFields(expectRecord(row['prompt'], `${p}.prompt`), `${p}.prompt`, { id: 'string', service: 'string', text: 'string' }, true);
  return { ...row } as LiveRunCard;
});
export function parseLeftoversPayload(raw: unknown) {
  const rec = expectRecord(raw, 'leftovers');
  if (rec['days'] !== undefined && rec['days'] !== null && !isFiniteNumber(rec['days'])) throw new PayloadValidationError('leftovers.days must be a finite number or null');
  return { ...rec, items: expectArray(rec['items'], 'leftovers.items') };
}
export function parseServiceStatusPayload(raw: unknown): StatusOut {
  const rec = expectRecord(raw, 'status'), out: StatusOut = { ...rec };
  if (rec['downloader'] !== undefined) {
    const dl = expectRecord(rec['downloader'], 'status.downloader');
    if (typeof dl['ok'] !== 'boolean' && dl['ok'] !== null) throw new PayloadValidationError('status.downloader.ok must be a boolean or null');
    const pr = dl['proxy_refused'];
    if (pr !== undefined && pr !== null && typeof pr !== 'string' && !isFiniteNumber(pr)) throw new PayloadValidationError('status.downloader.proxy_refused must be a string, finite number, or null');
    nullableStr(dl['error'], 'status.downloader.error');
    out.downloader = { ...dl, ok: dl['ok'] };
  }
  if (rec['authentication'] !== undefined) out.authentication = mapValues(rec['authentication'], 'status.authentication', copyRec);
  if (rec['authentication_methods'] !== undefined) out.authentication_methods = mapValues(rec['authentication_methods'], 'status.authentication_methods', expectStringArray);
  if (rec['authentication_setups'] !== undefined) expectArray(rec['authentication_setups'], 'status.authentication_setups');
  return out;
}
export function parseServiceCookiesPayload(raw: unknown) {
  const rec = expectRecord(raw, 'cookies');
  checkFields(rec, 'cookies', { error: 'string', wants: 'string[]' });
  nullableStr(rec['folder'], 'cookies.folder');
  return { ...rec, used: expectStringArray(rec['used'], 'cookies.used'), files: mapValues(rec['files'], 'cookies.files', expectArray) };
}
export interface ServiceCheckResult {
  ok?: boolean | null;
  checked?: string;
  failed?: string[];
  stages?: Record<string, { message?: string } | undefined>;
}

export function parseServiceChecksPayload(raw: unknown) {
  const rec = expectRecord(raw, 'service_checks');
  checkFields(rec, 'service_checks', { running: 'boolean' }, true);
  nullableStr(rec['last_run'], 'service_checks.last_run');
  const services = mapValues<ServiceCheckResult>(rec['services'], 'service_checks.services', (value, path) => {
    const check = expectRecord(value, path);
    checkFields(check, path, { checked: 'string', failed: 'string[]' });
    if (check['ok'] !== null) checkFields(check, path, { ok: 'boolean' });
    if (check['stages'] !== undefined) {
      const stages = expectRecord(check['stages'], path + '.stages');
      for (const [name, stage] of Object.entries(stages)) {
        const label = path + '.stages.' + name;
        checkFields(expectRecord(stage, label), label, { message: 'string' });
      }
    }
    return check;
  });
  return { ...rec, running: rec['running'] as boolean, services };
}
