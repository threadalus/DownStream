import type { ConfigDownloadProfile, ConfigQualityLadder, ConfigQualityStep, ConfigScoringRule, ConfigSeriesEntry, ConfigSnapshot, HttpClient } from '../../api/index';
import { codecName } from '../../ui/codecs';
import { plural, type ProfileReport } from '../../ui/index';

export interface QualityScreenProps {
  ladder?: string;
}

export interface ProfilesScreenProps {
  ladder?: string;
  preset?: string;
}

export type QualityStep = ConfigQualityStep;
export type DownloadProfileConfig = ConfigDownloadProfile;
export type QualityLadder = ConfigQualityLadder;
export type ScoringRule = ConfigScoringRule;
export type SeriesConfigEntry = ConfigSeriesEntry;
export interface EpisodeOption { id: number; seasonNumber: number; episodeNumber: number }
export interface MovieOption { tmdbId: number; title: string }
export interface ProfilePreviewInput { readonly episodeIds?: readonly number[]; readonly tmdb?: number; readonly ladder: QualityLadder; readonly scoring_rules: ScoringRule[] }

export const fetchUpgradeGroups = (http: HttpClient, signal?: AbortSignal) =>
  http.request<UpgradeGroupsPayload>('/api/upgrades/groups', signal ? { signal } : undefined);
export const fetchProfileTemplates = (http: HttpClient) =>
  http.request<TemplatesPayload>('/api/profiles/preview', { method: 'POST', body: { templates: true } });
export const previewProfile = (http: HttpClient, payload: ProfilePreviewInput) =>
  http.request<ProfileReport[]>('/api/profiles/preview', { method: 'POST', body: payload });
export const fetchEpisodeOptions = (http: HttpClient, path: string, signal?: AbortSignal) =>
  http.request<EpisodeOption[]>(path, signal ? { signal } : undefined);

export interface SeriesItem {
  tvdbId: number;
  id: number;
  title: string;
  poster?: string;
  [key: string]: unknown;
}

export interface UpgradeGroup {
  group: string;
  where?: string;
  series: number[];
}

export interface UpgradeGroupsPayload {
  groups: UpgradeGroup[];
  none: number[];
}

export interface TemplatesPayload {
  quality_ladders: QualityLadder[];
  scoring_rules: ScoringRule[];
}

export const CODECS: ReadonlyArray<readonly [string, string]> = [
  ['', 'Any Codec'],
  ...['AVC', 'HEVC', 'AV1', 'VP9', 'VP8', 'VC1'].map((id) => [id, codecName(id)] as const),
];

export const RANGES: ReadonlyArray<readonly [string, string]> = [
  ['', 'Any Range'],
  ['SDR', 'SDR'],
  ['HDR10', 'HDR10'],
  ['HDR10P', 'HDR10+'],
  ['DV', 'Dolby Vision'],
  ['HLG', 'HLG'],
  ['HYBRID', 'Dolby Vision + HDR10'],
];

export const UPGRADE_NUMBERS: ReadonlyArray<
  readonly [string, string, string, number, string]
> = [
  ['upgrade_check_days', 'Check Every', 'days', 365, 'Never'],
  ['upgrade_recheck_days', 'Ask Again After', 'days', 3650, 'Always'],
  ['upgrade_recheck_spread', 'Spread Rechecks', '%', 90, ''],
  ['upgrade_max_age_years', 'Aired Within', 'years', 100, 'Any'],
];

export const UPGRADE_TOGGLES: ReadonlyArray<readonly [string, string, boolean]> = [
  ['upgrade_check_new', 'Check New Series at Once', false],
  ['upgrade_other_groups', 'Replace Other Groups’ Files', false],
  ['upgrade_by_service_priority', 'Upgrade for Higher-Priority Service', true],
];

export const STEP_NUMBERS: ReadonlyArray<
  readonly ['min' | 'max' | 'max_kbps', string, string, number]
> = [
  ['min', 'Lowest Height', 'p', 10000],
  ['max', 'Highest Height', 'p', 10000],
  ['max_kbps', 'Highest Bitrate', 'kbps', 1_000_000],
];

export function toggleOn(config: ConfigSnapshot, key: string, defaultOn = false): boolean {
  return defaultOn ? config.settings?.[key] !== false : Boolean(config.settings?.[key]);
}

export function choiceLabel(
  choices: ReadonlyArray<readonly [string, string]>,
  value: string | undefined,
): string {
  return choices.find(([k]) => k === (value ?? ''))?.[1] ?? value ?? '';
}

export function stepHeightLabel(step: ConfigQualityStep): string {
  const min = step.min ?? 0;
  const max = step.max ?? 0;
  if (!min && !max) {
    return 'Any Height';
  }
  if (!max) {
    return `${String(min)}p and Up`;
  }
  if (min === max) {
    return `${String(min)}p`;
  }
  if (!min) {
    return `Up to ${String(max)}p`;
  }
  return `${String(min)}p–${String(max)}p`;
}

export function stepLabel(step: ConfigQualityStep): string {
  const base = [
    stepHeightLabel(step),
    choiceLabel(RANGES, step.range),
    choiceLabel(CODECS, step.codec),
  ].join(' · ');
  return step.max_kbps
    ? `${base} · Up to ${step.max_kbps.toLocaleString('en-AU')} kbps`
    : base;
}

export function normStep(step: ConfigQualityStep): ConfigQualityStep {
  const maxKbps = Number(step.max_kbps) || 0;
  return {
    codec: step.codec ?? '',
    range: step.range ?? '',
    min: Number(step.min) || 0,
    max: Number(step.max) || 0,
    ...(maxKbps > 0 ? { max_kbps: maxKbps } : {}),
  };
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
export const asDownloadProfile = (raw: unknown): ConfigDownloadProfile | null => (isRecord(raw) ? raw : null);

export function ladderOf(config: ConfigSnapshot, entry: ConfigSeriesEntry = {}): string {
  const fromSources = (entry.sources?.length ? entry.sources : [entry])
    .map((src) => (!isRecord(src) ? undefined : typeof src['ladder'] === 'string' && src['ladder'] ? src['ladder'] : typeof src['service'] === 'string' && src['service'] ? config.service_defaults?.[src['service']]?.ladder : undefined))
    .find(Boolean);
  const name = entry.ladder || fromSources || config.settings?.quality_ladder || '';
  return name !== 'off' && (config.quality_ladders ?? []).some((l) => l.name === name) ? name : '';
}

export function usedBy(
  config: ConfigSnapshot,
  name: string,
  svc: (tag: string) => string,
): string[] {
  const series = config.series ?? {};
  const seriesCount = Object.values(series).filter((u) => u?.ladder === name).length;
  const movieCount = Object.values(config.movies ?? {}).filter((m) => isRecord(m) && m['ladder'] === name).length;
  const seasonCount = Object.values(series)
    .flatMap((u) => Object.values(u?.season_ladders ?? {}))
    .filter((v) => v === name).length;

  const list: string[] = [];
  if (config.settings?.quality_ladder === name) {
    list.push('Default');
  }
  if (config.settings?.movie_quality_ladder === name) {
    list.push('Movies');
  }
  if (movieCount > 0) {
    list.push(plural(movieCount, 'Movie', 'Movies'));
  }
  if (seasonCount > 0) {
    list.push(plural(seasonCount, 'Season', 'Seasons'));
  }
  for (const [tag, def] of Object.entries(config.service_defaults ?? {})) {
    if (def?.ladder === name) {
      list.push(svc(tag));
    }
  }
  if (seriesCount > 0) {
    list.push(plural(seriesCount, 'Series', 'Series'));
  }
  return list;
}

export function renamedUnits(
  config: ConfigSnapshot,
  from: string,
  to: string,
): Record<string, unknown> {
  const units: Record<string, unknown> = {};
  const settingsPatch: Record<string, unknown> = {};
  const swap = (
    obj: Record<string, unknown>,
    key: string,
  ): Record<string, unknown> => {
    const rest = Object.fromEntries(Object.entries(obj).filter(([k]) => k !== key));
    return to ? { ...rest, [key]: to } : rest;
  };

  if (config.settings?.movie_quality_ladder === from) {
    settingsPatch['movie_quality_ladder'] = to;
  }
  if (config.settings?.quality_ladder === from) {
    settingsPatch['quality_ladder'] = to;
  }
  if (Object.keys(settingsPatch).length > 0) {
    units['settings'] = settingsPatch;
  }

  const matchingTags = Object.entries(config.service_defaults ?? {}).filter(
    ([, def]) => def?.ladder === from,
  );
  if (matchingTags.length > 0) {
    units['service_defaults'] = Object.fromEntries(
      matchingTags.map(([tag, def]) => [tag, swap(def ?? {}, 'ladder')]),
    );
  }

  for (const [tvdb, entry] of Object.entries(config.series ?? {})) {
    if (!entry) continue;
    const patch: Record<string, unknown> = {};
    if (entry.ladder === from) {
      patch['ladder'] = to;
    }
    if (entry.sources?.some((src) => isRecord(src) && src['ladder'] === from)) {
      patch['sources'] = entry.sources.map((src) =>
        isRecord(src) && src['ladder'] === from ? swap(src, 'ladder') : src,
      );
    }
    if (Object.values(entry.season_ladders ?? {}).includes(from)) {
      patch['season_ladders'] = Object.fromEntries(
        Object.entries(entry.season_ladders ?? {}).map(([season, ladderName]) => [
          season,
          ladderName === from ? to : ladderName,
        ]),
      );
    }
    if (Object.keys(patch).length > 0) {
      units[`series:${tvdb}`] = patch;
    }
  }

  return units;
}

const listFormatter = new Intl.ListFormat('en', { type: 'conjunction' });

export function deleteLadderText(
  config: ConfigSnapshot,
  name: string,
  svc: (tag: string) => string,
): string {
  const who = usedBy(config, name, svc);
  const first = who[0] ?? '';
  const many = who.length > 1 || /^([2-9]|\d{2,}) Series$/.test(first);
  return who.length > 0 ? `${listFormatter.format(who)} ${many ? 'stop' : 'stops'} using it.` : '';
}
