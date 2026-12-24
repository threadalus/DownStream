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

export interface TrackIdItem {
  id: string;
  id_placeholder?: boolean | null | undefined;
}

export interface TrackVideoOptionItem extends TrackIdItem {
  height?: number | null | undefined;
  eq_height?: number | null | undefined;
  codec?: string | null | undefined;
  range?: string | null | undefined;
  bitrate?: number | null | undefined;
}

export interface TrackVideoDefaults {
  video?: string | null | undefined;
  video_range?: string | null | undefined;
  video_max_kbps?: number | null | undefined;
}

export interface TrackAudioOptionItem extends TrackIdItem {
  language?: string | null | undefined;
  codec?: string | null | undefined;
  channels?: string | number | null | undefined;
  atmos?: boolean | null | undefined;
  descriptive?: boolean | null | undefined;
  bitrate?: number | null | undefined;
}

export interface TrackSubtitleOptionItem extends TrackIdItem {
  language?: string | null | undefined;
  forced?: boolean | null | undefined;
  sdh?: boolean | null | undefined;
  cc?: boolean | null | undefined;
}

export interface TrackOptionsData {
  video?: readonly TrackVideoOptionItem[] | null | undefined;
  audio?: readonly TrackAudioOptionItem[] | null | undefined;
  subtitles?: readonly TrackSubtitleOptionItem[] | null | undefined;
  chapters?: readonly unknown[] | null | undefined;
  defaults?: TrackVideoDefaults | null | undefined;
}

export interface TrackOptionMode {
  bulk?: boolean;
  useIds?: boolean;
}

const TRACK_ID_MAX_LEN = 256;
const HDR_RANGES = new Set(['HDR10', 'HDR10P', 'HDR10+', 'HLG']);

export function isSafeTrackId(id: string | null | undefined): id is string {
  if (!id || id.length > TRACK_ID_MAX_LEN || id.startsWith('-')) return false;
  for (let i = 0; i < id.length; i += 1) {
    const ch = id[i] ?? '';
    const code = id.charCodeAt(i);
    if (ch === ',' || /\s/.test(ch) || code < 0x20 || code === 0x7f) return false;
  }
  return true;
}

export function hasUsableTrackId(track: TrackIdItem): boolean {
  return !track.id_placeholder && isSafeTrackId(track.id);
}

const uniqStrings = (vals: Array<string | null | undefined>): string[] => [
  ...new Set(vals.filter((v): v is string => Boolean(v))),
];
const normChannel = (ch: string | number | null | undefined): string => String(ch ?? '').trim();

export function applyVideoTrackOptions(
  opts: Record<string, unknown>,
  videoId: string | null,
  videos: readonly TrackVideoOptionItem[],
  defaults: TrackVideoDefaults | null | undefined,
  { bulk = false, useIds = !bulk }: TrackOptionMode = {},
): void {
  if (!videoId) { opts['--no-video'] = true; return; }
  const v = videos.find((t) => t.id === videoId);
  if (!v) return;
  const normH = (t: TrackVideoOptionItem): number =>
    bulk ? t.eq_height || t.height || 0 : t.height || t.eq_height || 0;
  const qH = normH(v);
  if (qH > 0) opts['--quality'] = String(qH);
  if (v.codec) opts['--vcodec'] = v.codec;
  const isHybrid = Boolean(defaults && videoId === defaults.video && defaults.video_range === 'HYBRID');
  if (isHybrid) opts['--range'] = 'HYBRID';
  else if (v.range) opts['--range'] = v.range === 'HDR10P' ? 'HDR10+' : v.range;
  if (useIds && !isHybrid && hasUsableTrackId(v)) { opts['--video-ids'] = v.id; return; }
  const sameCodec = (t: TrackVideoOptionItem) => normH(t) === qH && (t.codec || '') === (v.codec || '');
  const peers = videos.filter((t) => sameCodec(t) && (t.range || '') === (v.range || ''));
  const vBitrate = v.bitrate ?? 0;
  if (isHybrid) {
    const hybridMax = Number(defaults?.video_max_kbps) || 0;
    if (hybridMax > 0) {
      opts['--vbitrate-range'] = `0-${String(Math.round(hybridMax))}`;
    } else if (vBitrate > 0 && peers.some((p) => (p.bitrate ?? 0) > vBitrate)) {
      const isDv = (v.range ?? '').toUpperCase() === 'DV';
      const comps = videos.filter(
        (t) => sameCodec(t) && (isDv ? HDR_RANGES.has((t.range ?? '').toUpperCase()) : (t.range ?? '').toUpperCase() === 'DV'),
      );
      const compBrs = comps.map((t) => Number(t.bitrate) || 0).filter((b) => b > 0);
      let cap = Math.ceil(vBitrate * 1.05);
      if (compBrs.length && !compBrs.some((b) => b <= cap)) cap = Math.ceil(Math.min(...compBrs) * 1.05);
      if (peers.some((p) => (p.bitrate ?? 0) > cap)) opts['--vbitrate-range'] = `0-${String(cap)}`;
    }
  } else if (vBitrate > 0 && peers.some((p) => (p.bitrate ?? 0) > vBitrate)) {
    if (bulk) opts['--vbitrate-range'] = `0-${String(Math.ceil(vBitrate * 1.05))}`;
    else opts['--vbitrate'] = Math.round(vBitrate);
  }
}

export function applyAudioTrackOptions(
  opts: Record<string, unknown>,
  selectedIds: ReadonlySet<string>,
  audios: readonly TrackAudioOptionItem[],
  { bulk = false, useIds = !bulk }: TrackOptionMode = {},
): void {
  const pickedAudio = audios.filter((t) => selectedIds.has(t.id));
  if (!pickedAudio.length) { opts['--no-audio'] = true; return; }
  if (useIds && pickedAudio.every(hasUsableTrackId)) {
    opts['--audio-ids'] = pickedAudio.map((t) => t.id).join(',');
    return;
  }
  const langs = uniqStrings(pickedAudio.map((t) => t.language));
  if (langs.length) opts['--a-lang'] = langs.join(',');
  const descCount = pickedAudio.filter((t) => t.descriptive).length;
  if (descCount === pickedAudio.length) opts['--audio-description-only'] = true;
  else if (descCount > 0) opts['--audio-description'] = true;
  const langSet = new Set(langs);
  const langPool = langSet.size ? audios.filter((t) => (t.language ? langSet.has(t.language) : false)) : audios;
  if (langPool.some((t) => t.atmos) && !pickedAudio.some((t) => t.atmos)) opts['--noatmos'] = true;
  const pickedCodecs = uniqStrings(pickedAudio.map((t) => t.codec));
  const poolCodecs = new Set(langPool.map((t) => t.codec).filter(Boolean));
  if (pickedCodecs.length > 1) opts['--acodec'] = pickedCodecs.join(',');
  else if (pickedCodecs.length === 1 && poolCodecs.size > 1 && pickedCodecs[0]) opts['--acodec'] = pickedCodecs[0];
  const pickedCh = uniqStrings(pickedAudio.map((t) => normChannel(t.channels)));
  const poolCh = new Set(langPool.map((t) => normChannel(t.channels)).filter(Boolean));
  if (pickedCh.length === 1 && poolCh.size > 1 && pickedCh[0] && /^\d+(?:\.\d+)?$/.test(pickedCh[0])) {
    const chNum = Number(pickedCh[0]);
    if (Number.isFinite(chNum) && chNum > 0) opts['--channels'] = chNum;
  }
  const pickedBrs = [...new Set(pickedAudio.map((t) => Number(t.bitrate) || 0))];
  const singleBr = pickedBrs[0];
  if (pickedBrs.length === 1 && singleBr !== undefined && singleBr > 0) {
    const samePeer = (p: TrackAudioOptionItem, t: TrackAudioOptionItem) =>
      (p.language || '') === (t.language || '') &&
      (p.codec || '') === (t.codec || '') &&
      normChannel(p.channels) === normChannel(t.channels) &&
      Boolean(p.atmos) === Boolean(t.atmos) &&
      Boolean(p.descriptive) === Boolean(t.descriptive);
    if (pickedAudio.some((t) => audios.some((p) => samePeer(p, t) && (Number(p.bitrate) || 0) > singleBr))) {
      if (bulk) opts['--abitrate-range'] = `0-${String(Math.ceil(singleBr * 1.05))}`;
      else opts['--abitrate'] = Math.round(singleBr);
    }
  }
}

export function buildTrackOptions(
  sel: TrackSelection,
  data: TrackOptionsData | null | undefined,
  { bulk = false, singleEpisode = !bulk }: { bulk?: boolean | undefined; singleEpisode?: boolean | undefined } = {},
): Record<string, unknown> {
  const opts: Record<string, unknown> = {};
  const videos = data?.video ?? [];
  const audios = data?.audio ?? [];
  const subs = data?.subtitles ?? [];
  const useIds = singleEpisode && !bulk;

  applyVideoTrackOptions(opts, sel.video, videos, data?.defaults, { bulk, useIds });
  applyAudioTrackOptions(opts, sel.audio, audios, { bulk, useIds });

  const pickedSubs = subs.filter((t) => sel.subtitles.has(t.id));
  if (!pickedSubs.length) {
    opts['--no-subs'] = true;
  } else if (useIds && pickedSubs.every(hasUsableTrackId)) {
    opts['--subtitle-ids'] = pickedSubs.map((t) => t.id).join(',');
  } else {
    const forced = pickedSubs.filter((t) => t.forced);
    const nonForced = pickedSubs.filter((t) => !t.forced);
    const fLangs = uniqStrings(forced.map((t) => t.language));
    const nfLangs = uniqStrings(nonForced.map((t) => t.language));
    if (!nonForced.length) {
      opts['--forced-subs-only'] = true;
      if (fLangs.length) opts['--forced-s-lang'] = fLangs.join(',');
    } else {
      if (nfLangs.length) opts['--s-lang'] = nfLangs.join(',');
      if (forced.length) {
        opts['--forced-subs'] = true;
        const same = fLangs.length === nfLangs.length && fLangs.every((l) => nfLangs.includes(l));
        if (fLangs.length && !same) opts['--forced-s-lang'] = fLangs.join(',');
      }
      const nfSet = new Set(nfLangs);
      const nfPool = subs.filter((t) => !t.forced && (!nfSet.size || (t.language ? nfSet.has(t.language) : false)));
      if (nfPool.some((t) => t.sdh || t.cc) && nfPool.some((t) => !t.sdh && !t.cc)) {
        const pickedSdh = nonForced.some((t) => t.sdh || t.cc);
        const pickedPlain = nonForced.some((t) => !t.sdh && !t.cc);
        if (pickedSdh && !pickedPlain) opts['--sdh-mode'] = 'instead';
        else if (!pickedSdh && pickedPlain) opts['--sdh-mode'] = 'off';
        else if (pickedSdh && pickedPlain) opts['--sdh-mode'] = 'in_addition';
      }
    }
  }

  if ((data?.chapters?.length ?? 0) > 0 && !sel.chapters) {
    opts['--no-chapters'] = true;
  }

  return opts;
}
