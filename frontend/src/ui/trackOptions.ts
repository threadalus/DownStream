import { codecName } from './codecs';

export interface TrackVideoFields {
  label?: string | null | undefined;
  resolution?: string | null | undefined;
  codec?: string | null | undefined;
  codec_display?: string | null | undefined;
  range?: string | null | undefined;
  range_display?: string | null | undefined;
  range_badges?: readonly string[] | null | undefined;
  drm?: string | null | undefined;
}

export interface TrackAudioFields {
  language?: string | null | undefined;
  language_name?: string | null | undefined;
  codec?: string | null | undefined;
  codec_display?: string | null | undefined;
  channels?: string | number | null | undefined;
  atmos?: boolean | null | undefined;
  descriptive?: boolean | null | undefined;
  is_original?: boolean | null | undefined;
  track_name?: string | null | undefined;
}

export interface TrackSubtitleFields {
  language?: string | null | undefined;
  language_name?: string | null | undefined;
  kind?: string | null | undefined;
  codec?: string | null | undefined;
  forced?: boolean | null | undefined;
  sdh?: boolean | null | undefined;
  cc?: boolean | null | undefined;
  track_name?: string | null | undefined;
}

export interface TrackDefaultsSource {
  defaults?: {
    video?: string | null | undefined;
    audio?: readonly string[] | null | undefined;
    subtitles?: readonly string[] | null | undefined;
    chapters?: boolean | null | undefined;
  } | null | undefined;
}

export interface TrackSelection {
  video: string | null;
  audio: Set<string>;
  subtitles: Set<string>;
  chapters: boolean;
}

export interface TrackMediaState {
  sel: {
    video: string | null;
    audio: ReadonlySet<string>;
    subtitles: ReadonlySet<string>;
  };
}

export function seasonLabel(n: number): string {
  return n ? `Season ${String(n)}` : 'Specials';
}

export function fmtBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return '';
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  if (bytes >= 1e6) return `${String(Math.round(bytes / 1e6))} MB`;
  return `${String(Math.ceil(bytes / 1e3))} KB`;
}

export function fmtBitrate(kbps: number | null | undefined, mbps = false): string {
  if (!kbps || kbps <= 0) return '';
  return mbps || kbps >= 1000
    ? `${(kbps / 1000).toFixed(1)} Mbps`
    : `${String(Math.round(kbps))} kbps`;
}

export function rangeCls(b: string): string {
  if (b === 'DV' || b === 'Hybrid') return 'trk-b-dv';
  return /HDR|HLG/i.test(b) ? 'trk-b-hdr' : '';
}

export function videoHaystack(t: TrackVideoFields): string {
  return [
    t.label, t.resolution, t.codec, t.codec_display, codecName(t.codec_display || t.codec),
    t.range, t.range_display, ...(t.range_badges ?? []), t.drm,
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
}

export function audioHaystack(t: TrackAudioFields): string {
  return [
    t.language, t.language_name, t.codec, t.codec_display, codecName(t.codec_display || t.codec),
    t.channels != null ? String(t.channels) : '',
    t.atmos ? 'atmos' : '',
    t.descriptive ? 'ad descriptive' : '',
    t.is_original ? 'original' : '',
    t.track_name,
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
}

export function subtitleHaystack(t: TrackSubtitleFields): string {
  return [
    t.language, t.language_name, t.kind, t.codec,
    t.forced ? 'forced' : '',
    t.sdh ? 'sdh' : '',
    t.cc ? 'cc' : '',
    t.track_name,
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
}

export function defaultSelection(data: TrackDefaultsSource | null | undefined): TrackSelection {
  return {
    video: data?.defaults?.video ?? null,
    audio: new Set(data?.defaults?.audio ?? []),
    subtitles: new Set(data?.defaults?.subtitles ?? []),
    chapters: Boolean(data?.defaults?.chapters),
  };
}

export function audioGroupKey(t: TrackAudioFields): string {
  return `${t.language ?? ''}|${t.codec ?? ''}|${t.descriptive ? '1' : '0'}`;
}

export function hasMedia(st: TrackMediaState): boolean {
  return Boolean(st.sel.video) || st.sel.audio.size > 0 || st.sel.subtitles.size > 0;
}

export interface EpisodePosition {
  seasonNumber: number;
  episodeNumber: number;
}

export interface EpisodeRangeItem extends EpisodePosition {
  id: number;
}

export function cmpPos(aS: number, aE: number, bS: number, bE: number): number {
  return aS - bS || aE - bE;
}

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

const RANGE_RULES: ReadonlyArray<readonly [RegExp, (n: number[]) => (e: EpisodePosition) => boolean]> = [
  [/^(?:all|\*)$/i, () => () => true],
  [/^S(\d+)E(\d+)\s*[-–]\s*S(\d+)E(\d+)$/i, ([s1 = 0, e1 = 0, s2 = 0, e2 = 0]) => {
    const [aS, aE, bS, bE] = cmpPos(s1, e1, s2, e2) > 0 ? [s2, e2, s1, e1] : [s1, e1, s2, e2];
    return (e) => cmpPos(e.seasonNumber, e.episodeNumber, aS, aE) >= 0 && cmpPos(e.seasonNumber, e.episodeNumber, bS, bE) <= 0;
  }],
  [/^S(\d+)E(\d+)\s*[-–]\s*E?(\d+)$/i, ([s1 = 0, e1 = 0, e2 = 0]) => {
    const [lo, hi] = [Math.min(e1, e2), Math.max(e1, e2)];
    return (e) => e.seasonNumber === s1 && e.episodeNumber >= lo && e.episodeNumber <= hi;
  }],
  [/^S(\d+)E(\d+)\s*[-–]$/i, ([s1 = 0, e1 = 0]) => (e) => cmpPos(e.seasonNumber, e.episodeNumber, s1, e1) >= 0],
  [/^S(\d+)E(\d+)$/i, ([s1 = 0, e1 = 0]) => (e) => e.seasonNumber === s1 && e.episodeNumber === e1],
  [/^S(\d+)\s*[-–]\s*S?(\d+)$/i, ([s1 = 0, s2 = 0]) => {
    const [lo, hi] = [Math.min(s1, s2), Math.max(s1, s2)];
    return (e) => e.seasonNumber >= lo && e.seasonNumber <= hi;
  }],
  [/^S(\d+)\s*[-–]$/i, ([s1 = 0]) => (e) => e.seasonNumber >= s1],
  [/^S(\d+)$/i, ([s1 = 0]) => (e) => e.seasonNumber === s1],
  [/^E(\d+)\s*[-–]\s*E?(\d+)$/i, ([e1 = 0, e2 = 0]) => {
    const [lo, hi] = [Math.min(e1, e2), Math.max(e1, e2)];
    return (e) => e.episodeNumber >= lo && e.episodeNumber <= hi;
  }],
  [/^E(\d+)\s*[-–]$/i, ([e1 = 0]) => (e) => e.episodeNumber >= e1],
  [/^E(\d+)$/i, ([e1 = 0]) => (e) => e.episodeNumber === e1],
];

function matchRangeToken(body: string): ((e: EpisodePosition) => boolean) | null {
  for (const [re, build] of RANGE_RULES) {
    const m = re.exec(body);
    if (m) return build(m.slice(1).map(Number));
  }
  return null;
}

export function parseRangeExpr(
  text: string | null | undefined,
  selectableEps: readonly EpisodeRangeItem[] | null | undefined,
): Set<number> | null {
  const raw = (text ?? '').trim();
  if (!raw) return null;
  const parts = raw.split(',').map((p) => p.trim());
  if (parts.some((p) => !p)) return null;
  const tokens: Array<{ exclude: boolean; match: (e: EpisodePosition) => boolean }> = [];
  for (const part of parts) {
    const exclude = /^[-!]/.test(part);
    const body = (exclude ? part.slice(1) : part).trim();
    const match = body ? matchRangeToken(body) : null;
    if (!match) return null;
    tokens.push({ exclude, match });
  }
  const eps = selectableEps ?? [];
  const inc = tokens.filter((t) => !t.exclude);
  const exc = tokens.filter((t) => t.exclude);
  const res = inc.length ? new Set<number>() : new Set<number>(eps.map((e) => e.id));
  for (const { match } of inc) {
    for (const e of eps) {
      if (match(e)) res.add(e.id);
    }
  }
  for (const { match } of exc) {
    for (const e of eps) {
      if (match(e)) res.delete(e.id);
    }
  }
  return res;
}

export function formatEpisodeSpans(
  selectedEps: readonly EpisodePosition[] | null | undefined,
): string {
  if (!selectedEps?.length) return '';
  const sorted = [...selectedEps].sort((a, b) =>
    cmpPos(a.seasonNumber, a.episodeNumber, b.seasonNumber, b.episodeNumber),
  );
  const runs: Array<{ s: number; start: number; end: number }> = [];
  for (const e of sorted) {
    const cur = runs[runs.length - 1];
    if (cur && cur.s === e.seasonNumber && e.episodeNumber === cur.end) continue;
    if (cur && cur.s === e.seasonNumber && e.episodeNumber === cur.end + 1) {
      cur.end = e.episodeNumber;
    } else {
      runs.push({ s: e.seasonNumber, start: e.episodeNumber, end: e.episodeNumber });
    }
  }
  const spans = runs.map((r) =>
    r.start === r.end
      ? `S${pad2(r.s)}E${pad2(r.start)}`
      : `S${pad2(r.s)}E${pad2(r.start)}–E${pad2(r.end)}`,
  );
  return spans.length <= 4
    ? spans.join(', ')
    : `${spans.slice(0, 4).join(', ')} … +${String(spans.length - 4)} more`;
}
