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
