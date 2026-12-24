import { parseConfigSnapshot, type ConfigSnapshot } from './config';
import { PayloadValidationError, checkFields, expectRecord, expectStringArray, expectStringRecord, parseRecords } from './primitives';

export type ConfigSavedBackup = { name: string; at: string; size: number };
export interface ConfigOffsiteStatus { at?: string; ok?: boolean; name?: string; error?: string; [key: string]: unknown }
export interface ConfigBackupsError { error: string; [key: string]: unknown }
export interface ConfigBackupsInfo {
  count?: number; folder?: string; latest?: string | null;
  saved: ConfigSavedBackup[]; offsite?: ConfigOffsiteStatus; error?: undefined; [key: string]: unknown;
}
export type ConfigBackupsPayload = ConfigBackupsError | ConfigBackupsInfo;
export interface ConfigDlOptionSpec {
  flag: string; short: string; help: string; is_flag: boolean;
  choices: string[]; kind: string; explicit_empty?: boolean; [key: string]: unknown;
}
export interface UiConfigPayload {
  config: ConfigSnapshot; backups: ConfigBackupsPayload; dl_options: ConfigDlOptionSpec[];
  services: string[]; service_names: Record<string, string>; [key: string]: unknown;
}

function parseBackups(raw: unknown): ConfigBackupsPayload {
  const rec = expectRecord(raw, 'ui_config.backups');
  if (rec['error'] !== undefined) {
    if (typeof rec['error'] !== 'string' || !rec['error'].trim()) throw new PayloadValidationError('ui_config.backups.error must be non-empty');
    return { ...rec, error: rec['error'] };
  }
  const saved = parseRecords(rec['saved'], 'ui_config.backups.saved', (e, p) => {
    checkFields(e, p, { name: 'string', at: 'string', size: 'number' }, true);
    return { ...e } as ConfigSavedBackup;
  });
  checkFields(rec, 'ui_config.backups', { count: 'number', folder: 'string' });
  if (rec['latest'] !== undefined && rec['latest'] !== null && typeof rec['latest'] !== 'string') {
    throw new PayloadValidationError('ui_config.backups.latest must be a string or null');
  }
  const info: ConfigBackupsInfo = { ...rec, saved };
  if (rec['offsite'] !== undefined) {
    const offsite = expectRecord(rec['offsite'], 'ui_config.backups.offsite');
    checkFields(offsite, 'ui_config.backups.offsite', { at: 'string', ok: 'boolean', name: 'string', error: 'string' });
    info.offsite = { ...offsite };
  }
  return info;
}

export function parseUiConfigPayload(raw: unknown): UiConfigPayload {
  const rec = expectRecord(raw, 'ui_config');
  const dl_options = parseRecords(rec['dl_options'], 'ui_config.dl_options', (o, p) => {
    checkFields(o, p, { flag: 'string', short: 'string', help: 'string', is_flag: 'boolean', choices: 'string[]', kind: 'string' }, true);
    checkFields(o, p, { explicit_empty: 'boolean' });
    return { ...o } as ConfigDlOptionSpec;
  });
  return {
    ...rec, config: parseConfigSnapshot(rec['config']), backups: parseBackups(rec['backups']),
    dl_options, services: expectStringArray(rec['services'], 'ui_config.services'),
    service_names: expectStringRecord(rec['service_names'], 'ui_config.service_names'),
  };
}
