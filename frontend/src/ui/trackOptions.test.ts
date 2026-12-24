import { describe, expect, it } from 'vitest';
import {
  buildTrackOptions as downloadsIndexBuildTrackOptions,
  formatEpisodeSpans as downloadsIndexFormatEpisodeSpans,
  parseRangeExpr as downloadsIndexParseRangeExpr,
} from '../features/downloads/index';
import {
  buildTrackOptions as downloadsSheetBuildTrackOptions,
  formatEpisodeSpans as downloadsSheetFormatEpisodeSpans,
  parseRangeExpr as downloadsSheetParseRangeExpr,
  type SeasonTrackData as DlSeasonTrackData,
  type SelectableEpisode,
  type TrackAudioItem as DlAudio,
  type TrackSelection as DlTrackSelection,
  type TrackSubtitleItem as DlSub,
  type TrackVideoItem as DlVideo,
} from '../features/downloads/TrackPickerSheet';
import {
  buildTrackOptions as seriesBuildTrackOptions,
  cmpPos as seriesCmpPos,
  formatEpisodeSpans as seriesFormatEpisodeSpans,
  parseRangeExpr as seriesParseRangeExpr,
  type TrackSelection as SeriesTrackSelection,
} from '../features/series/seriesHelpers';
import type { SeasonTrackData as SeriesSeasonTrackData, SeriesEpisode, TrackAudioItem as SeriesAudio, TrackSubtitleItem as SeriesSub, TrackVideoItem as SeriesVideo } from '../features/series/types';
import { applyAudioTrackOptions, applyVideoTrackOptions, audioGroupKey, audioHaystack, buildTrackOptions, cmpPos, defaultSelection, fmtBitrate, fmtBytes, formatEpisodeSpans, hasMedia, hasUsableTrackId, isSafeTrackId, parseRangeExpr, rangeCls, seasonLabel, subtitleHaystack, videoHaystack, type TrackSelection } from './trackOptions';

describe('trackOptions formatting helpers', () => {
  it('formats season labels including Specials for season 0', () => {
    expect(seasonLabel(0)).toBe('Specials');
    expect(seasonLabel(1)).toBe('Season 1');
    expect(seasonLabel(12)).toBe('Season 12');
  });

  it('formats byte sizes across empty, KB, MB, and GB ranges', () => {
    expect(fmtBytes(undefined)).toBe('');
    expect(fmtBytes(null)).toBe('');
    expect(fmtBytes(0)).toBe('');
    expect(fmtBytes(-10)).toBe('');
    expect(fmtBytes(500)).toBe('1 KB');
    expect(fmtBytes(1500)).toBe('2 KB');
    expect(fmtBytes(1_000_000)).toBe('1 MB');
    expect(fmtBytes(2_400_000)).toBe('2 MB');
    expect(fmtBytes(1_000_000_000)).toBe('1.0 GB');
    expect(fmtBytes(1_550_000_000)).toBe('1.6 GB');
  });

  it('formats bitrates in kbps and Mbps', () => {
    expect(fmtBitrate(undefined)).toBe('');
    expect(fmtBitrate(null)).toBe('');
    expect(fmtBitrate(0)).toBe('');
    expect(fmtBitrate(-5)).toBe('');
    expect(fmtBitrate(640)).toBe('640 kbps');
    expect(fmtBitrate(256.6)).toBe('257 kbps');
    expect(fmtBitrate(640, true)).toBe('0.6 Mbps');
    expect(fmtBitrate(1000)).toBe('1.0 Mbps');
    expect(fmtBitrate(4500)).toBe('4.5 Mbps');
  });

  it('maps dynamic range badges to CSS classes', () => {
    expect(rangeCls('DV')).toBe('trk-b-dv');
    expect(rangeCls('Hybrid')).toBe('trk-b-dv');
    expect(rangeCls('HDR10')).toBe('trk-b-hdr');
    expect(rangeCls('HDR10+')).toBe('trk-b-hdr');
    expect(rangeCls('HLG')).toBe('trk-b-hdr');
    expect(rangeCls('hdr')).toBe('trk-b-hdr');
    expect(rangeCls('SDR')).toBe('');
    expect(rangeCls('')).toBe('');
  });
});

describe('trackOptions search haystacks', () => {
  it('builds lowercase video haystacks across Series and nullable Downloads shapes', () => {
    expect(videoHaystack({
      label: '2160p', resolution: '3840x2160', codec: 'HEVC',
      range: 'DV', range_badges: ['DV', 'HDR10'], drm: 'Widevine',
    })).toBe('2160p 3840x2160 hevc h.265 dv dv hdr10 widevine');

    expect(videoHaystack({
      label: null, resolution: '1920x1080', codec: 'AVC', codec_display: null,
      range: null, range_display: 'SDR', range_badges: null, drm: null,
    })).toBe('1920x1080 avc h.264 sdr');
  });

  it('builds audio haystacks with string/numeric channels, codec names, and flags', () => {
    expect(audioHaystack({
      language: 'en', language_name: 'English', codec: 'EC3', channels: '5.1',
      atmos: true, descriptive: true, is_original: true, track_name: 'Main',
    })).toBe('en english ec3 dolby digital+ 5.1 atmos ad descriptive original main');

    expect(audioHaystack({
      language: 'ja', language_name: null, codec: null, codec_display: 'AC3',
      channels: 2, track_name: null,
    })).toBe('ja ac3 dolby digital 2');
  });

  it('builds subtitle haystacks with forced, sdh, cc, and nullable fields', () => {
    expect(subtitleHaystack({
      language: 'en', language_name: 'English', kind: 'SDH', codec: 'SRT',
      forced: true, sdh: true, cc: true, track_name: 'Closed Captions',
    })).toBe('en english sdh srt forced sdh cc closed captions');

    expect(subtitleHaystack({
      language: 'fr', language_name: null, kind: null, codec: null, track_name: null,
    })).toBe('fr');
  });
});

describe('trackOptions selection, grouping, and media presence', () => {
  it('builds default selections from null, undefined, partial, and populated track data', () => {
    const empty = { video: null, audio: new Set(), subtitles: new Set(), chapters: false };
    expect(defaultSelection(null)).toEqual(empty);
    expect(defaultSelection(undefined)).toEqual(empty);
    expect(defaultSelection({ defaults: null })).toEqual(empty);
    expect(defaultSelection({
      defaults: { video: 'v1', audio: ['a1', 'a2'], subtitles: null, chapters: true },
    })).toEqual({ video: 'v1', audio: new Set(['a1', 'a2']), subtitles: new Set(), chapters: true });
  });

  it('builds audio group keys from language, codec, and descriptive flag', () => {
    expect(audioGroupKey({ language: 'en', codec: 'EC3', descriptive: false })).toBe('en|EC3|0');
    expect(audioGroupKey({ language: 'en', codec: 'EC3', descriptive: true })).toBe('en|EC3|1');
    expect(audioGroupKey({ language: null, codec: null })).toBe('||0');
  });

  it('detects whether any video, audio, or subtitle track is selected', () => {
    const empty = { video: null, audio: new Set<string>(), subtitles: new Set<string>(), chapters: true };
    expect(hasMedia({ sel: empty })).toBe(false);
    expect(hasMedia({ sel: { ...empty, video: 'v1' } })).toBe(true);
    expect(hasMedia({ sel: { ...empty, audio: new Set(['a1']) } })).toBe(true);
    expect(hasMedia({ sel: { ...empty, subtitles: new Set(['s1']) } })).toBe(true);
  });

  it('accepts Series and Downloads track shapes without casts', () => {
    const sV: SeriesVideo = { id: 'v1', codec: 'HEVC', range_badges: ['DV'], estimated_bytes: 1e6, bitrate: 1000 };
    const sA: SeriesAudio = { id: 'a1', language: 'en', codec: 'EC3', channels: '5.1' };
    const sS: SeriesSub = { id: 's1', language: 'en', forced: true };
    const sD: SeriesSeasonTrackData = { video: [sV], audio: [sA], subtitles: [sS], defaults: { video: 'v1', audio: ['a1'], subtitles: ['s1'], chapters: true } };
    const dV: DlVideo = { id: 'v2', codec: null, codec_display: 'AVC', range_badges: null, estimated_bytes: null, bitrate: null };
    const dA: DlAudio = { id: 'a2', language: 'fr', codec: null, channels: 6, descriptive: true };
    const dS: DlSub = { id: 's2', language: null, kind: 'SDH', sdh: true };
    const dD: DlSeasonTrackData = { video: [dV], audio: [dA], subtitles: [dS], defaults: { video: null, audio: null, subtitles: ['s2'], chapters: false } };
    expect([videoHaystack(sV), audioHaystack(sA), subtitleHaystack(sS), audioGroupKey(sA)]).toEqual(['hevc h.265 dv', 'en ec3 dolby digital+ 5.1', 'en forced', 'en|EC3|0']);
    expect([videoHaystack(dV), audioHaystack(dA), subtitleHaystack(dS), audioGroupKey(dA)]).toEqual(['avc h.264', 'fr 6 ad descriptive', 'sdh sdh', 'fr||1']);
    expect([fmtBytes(sV.estimated_bytes), fmtBitrate(sV.bitrate), fmtBytes(dV.estimated_bytes), fmtBitrate(dV.bitrate)]).toEqual(['1 MB', '1.0 Mbps', '', '']);
    expect([hasMedia({ sel: defaultSelection(sD) }), hasMedia({ sel: defaultSelection(dD) })]).toEqual([true, true]);
  });
});

describe('trackOptions episode range helpers', () => {
  const eps: SelectableEpisode[] = [
    { id: 101, seasonNumber: 1, episodeNumber: 1 },
    { id: 102, seasonNumber: 1, episodeNumber: 2 },
    { id: 103, seasonNumber: 1, episodeNumber: 3 },
    { id: 201, seasonNumber: 2, episodeNumber: 1 },
    { id: 202, seasonNumber: 2, episodeNumber: 2 },
    { id: 301, seasonNumber: 3, episodeNumber: 1 },
  ];

  it('compares season/episode positions by season then episode', () => {
    expect(cmpPos(1, 2, 1, 2)).toBe(0);
    expect(cmpPos(1, 2, 1, 3)).toBeLessThan(0);
    expect(cmpPos(2, 1, 1, 9)).toBeGreaterThan(0);
  });

  it('parses range expressions across all tokens, exclusions, and nullable inputs', () => {
    for (const bad of [null, undefined, '   ', 'S1,', '-', 'bogus']) {
      expect(parseRangeExpr(bad, eps)).toBeNull();
    }
    expect([parseRangeExpr('S1', null), parseRangeExpr('all', undefined)]).toEqual([new Set(), new Set()]);
    const cases: ReadonlyArray<readonly [string, number[]]> = [
      ['*', [101, 102, 103, 201, 202, 301]],
      ['S1E2–S2E1', [102, 103, 201]],
      ['S2E1-S1E2', [102, 103, 201]],
      ['S1E3-E2', [102, 103]],
      ['S2E2-', [202, 301]],
      ['S1E2', [102]],
      ['S2-S1', [101, 102, 103, 201, 202]],
      ['S2-', [201, 202, 301]],
      ['S2', [201, 202]],
      ['E2-1', [101, 102, 201, 202, 301]],
      ['E2-', [102, 103, 202]],
      ['E3', [103]],
      ['S1, -S1E2', [101, 103]],
      ['!S1, -S3', [201, 202]],
    ];
    for (const [expr, ids] of cases) expect(parseRangeExpr(expr, eps)).toEqual(new Set(ids));
  });

  it('formats compact episode spans with sorting, deduplication, truncation, and nullable inputs', () => {
    expect(formatEpisodeSpans(null)).toBe('');
    expect(formatEpisodeSpans(undefined)).toBe('');
    expect(formatEpisodeSpans([])).toBe('');
    const [s1e1, s1e2, s1e3, , s2e2] = eps;
    expect(formatEpisodeSpans(s1e1 && s1e2 && s1e3 && s2e2 ? [s1e3, s1e1, s1e2, s1e2, s2e2] : [])).toBe('S01E01–E03, S02E02');
    const many = [1, 3, 5, 7, 9, 11].map((e) => ({ id: e, seasonNumber: 1, episodeNumber: e }));
    expect(formatEpisodeSpans(many)).toBe('S01E01, S01E03, S01E05, S01E07 … +2 more');
  });

  it('accepts SeriesEpisode and SelectableEpisode without casts and matches series and downloads re-exports', () => {
    const seriesEps: SeriesEpisode[] = [
      { id: 1, seasonNumber: 1, episodeNumber: 1, title: 'Pilot', hasFile: false, monitored: true },
      { id: 2, seasonNumber: 1, episodeNumber: 2, title: 'Next', hasFile: false, monitored: true },
    ];
    expect(parseRangeExpr('S1E1-E2', seriesEps)).toEqual(new Set([1, 2]));
    expect(formatEpisodeSpans(seriesEps)).toBe('S01E01–E02');
    expect(parseRangeExpr('S1E1', eps)).toEqual(new Set([101]));
    expect(formatEpisodeSpans(eps.slice(0, 1))).toBe('S01E01');
    expect(seriesCmpPos).toBe(cmpPos);
    expect(seriesParseRangeExpr).toBe(parseRangeExpr);
    expect(seriesFormatEpisodeSpans).toBe(formatEpisodeSpans);
    expect(downloadsSheetParseRangeExpr).toBe(parseRangeExpr);
    expect(downloadsSheetFormatEpisodeSpans).toBe(formatEpisodeSpans);
    expect(downloadsIndexParseRangeExpr).toBe(parseRangeExpr);
    expect(downloadsIndexFormatEpisodeSpans).toBe(formatEpisodeSpans);
  });
});

describe('trackOptions video and audio option builders', () => {
  const runVideo = (...args: Parameters<typeof applyVideoTrackOptions> extends [Record<string, unknown>, ...infer R] ? R : never) => {
    const opts: Record<string, unknown> = {}; applyVideoTrackOptions(opts, ...args); return opts;
  };
  const runAudio = (...args: Parameters<typeof applyAudioTrackOptions> extends [Record<string, unknown>, ...infer R] ? R : never) => {
    const opts: Record<string, unknown> = {}; applyAudioTrackOptions(opts, ...args); return opts;
  };

  it('validates safe and usable track IDs', () => {
    expect(isSafeTrackId('vid_1080-a')).toBe(true);
    expect(isSafeTrackId('x'.repeat(256))).toBe(true);
    for (const bad of [null, undefined, '', '-flag', 'a,b', 'a b', 'a\tb', 'a\nb', 'a\x00b', 'a\x1fb', 'a\x7fb', 'x'.repeat(257)]) {
      expect(isSafeTrackId(bad)).toBe(false);
    }
    expect([
      hasUsableTrackId({ id: 'v1', id_placeholder: false }),
      hasUsableTrackId({ id: 'v1', id_placeholder: null }),
      hasUsableTrackId({ id: 'v1', id_placeholder: true }),
      hasUsableTrackId({ id: '--bad' }),
    ]).toEqual([true, true, false, false]);
  });

  it('builds video flags across IDs, HDR10+, bulk/single bitrates, HYBRID, and Downloads shapes', () => {
    expect(runVideo(null, [], null, { bulk: false, useIds: true })).toEqual({ '--no-video': true });
    const videos: SeriesVideo[] = [
      { id: 'v-hi', height: 1080, eq_height: 1080, codec: 'HEVC', range: 'HDR10P', bitrate: 9000 },
      { id: 'v-lo', height: 800, eq_height: 1080, codec: 'HEVC', range: 'HDR10P', bitrate: 5000 },
      { id: 'v-dv-hi', height: 2160, eq_height: 2160, codec: 'HEVC', range: 'DV', bitrate: 18000 },
      { id: 'v-dv-lo', height: 2160, eq_height: 2160, codec: 'HEVC', range: 'DV', bitrate: 10000 },
      { id: 'v-hdr', height: 2160, eq_height: 2160, codec: 'HEVC', range: 'HDR10', bitrate: 12000 },
    ];
    const [vHi, vLo] = videos;
    expect(runVideo('v-lo', videos, undefined, { bulk: false, useIds: true })).toEqual({ '--quality': '800', '--vcodec': 'HEVC', '--range': 'HDR10+', '--video-ids': 'v-lo' });
    expect(runVideo('v-lo', videos, undefined, { bulk: true, useIds: false })).toEqual({ '--quality': '1080', '--vcodec': 'HEVC', '--range': 'HDR10+', '--vbitrate-range': '0-5250' });
    expect(runVideo('v-lo', vHi && vLo ? [vHi, { ...vLo, height: 1080 }] : [], undefined, { bulk: false, useIds: false })).toEqual({ '--quality': '1080', '--vcodec': 'HEVC', '--range': 'HDR10+', '--vbitrate': 5000 });
    expect(runVideo('v-dv-lo', videos, { video: 'v-dv-lo', video_range: 'HYBRID', video_max_kbps: 14999.6 }, { bulk: false, useIds: true })).toEqual({ '--quality': '2160', '--vcodec': 'HEVC', '--range': 'HYBRID', '--vbitrate-range': '0-15000' });
    expect(runVideo('v-dv-lo', videos, { video: 'v-dv-lo', video_range: 'HYBRID' }, { bulk: false, useIds: true })).toEqual({ '--quality': '2160', '--vcodec': 'HEVC', '--range': 'HYBRID', '--vbitrate-range': '0-12600' });
    const dlVideos: DlVideo[] = [{ id: 'dv1', height: null, eq_height: 1080, codec: null, range: 'SDR', bitrate: null }];
    expect(runVideo('dv1', dlVideos, { video: null, video_range: null, video_max_kbps: null }, { bulk: false, useIds: true })).toEqual({ '--quality': '1080', '--range': 'SDR', '--video-ids': 'dv1' });
    const guardVideos: DlVideo[] = [
      { id: '--bad', height: 1080, codec: 'HEVC', range: 'SDR', bitrate: 4000 },
      { id: 'v-ph', id_placeholder: true, height: 1080, codec: 'HEVC', range: 'SDR', bitrate: 4000 },
      { id: 'v-hi2', height: 1080, codec: 'HEVC', range: 'SDR', bitrate: 8000 },
    ];
    expect(runVideo('--bad', guardVideos, undefined, { bulk: false, useIds: true })).toEqual({ '--quality': '1080', '--vcodec': 'HEVC', '--range': 'SDR', '--vbitrate': 4000 });
    expect(runVideo('v-ph', guardVideos, undefined, { bulk: false, useIds: true })).toEqual({ '--quality': '1080', '--vcodec': 'HEVC', '--range': 'SDR', '--vbitrate': 4000 });
  });

  it('builds audio flags across IDs, descriptive, atmos, codecs, numeric/string channels, and bitrates', () => {
    expect(runAudio(new Set(), [], { bulk: false, useIds: true })).toEqual({ '--no-audio': true });
    const dlAudios: DlAudio[] = [
      { id: 'a-en-hi', language: 'en', codec: 'EC3', channels: 6, atmos: true, descriptive: false, bitrate: 768 },
      { id: 'a-en-lo', language: 'en', codec: 'AAC', channels: 2, atmos: false, descriptive: false, bitrate: 128 },
      { id: 'a-en-mid', language: 'en', codec: 'AAC', channels: 2, atmos: false, descriptive: false, bitrate: 256 },
      { id: 'a-ad', language: 'en', codec: 'AAC', channels: '2.0', atmos: false, descriptive: true, bitrate: 128 },
    ];
    expect(runAudio(new Set(['a-en-hi', 'a-en-lo']), dlAudios, { bulk: false, useIds: true })).toEqual({ '--audio-ids': 'a-en-hi,a-en-lo' });
    expect(runAudio(new Set(['a-en-lo']), dlAudios, { bulk: false, useIds: false })).toEqual({ '--a-lang': 'en', '--noatmos': true, '--acodec': 'AAC', '--channels': 2, '--abitrate': 128 });
    expect(runAudio(new Set(['a-en-lo']), dlAudios, { bulk: true, useIds: false })).toEqual({ '--a-lang': 'en', '--noatmos': true, '--acodec': 'AAC', '--channels': 2, '--abitrate-range': '0-135' });
    expect(runAudio(new Set(['a-ad']), dlAudios, { bulk: false, useIds: false })).toEqual({ '--a-lang': 'en', '--audio-description-only': true, '--noatmos': true, '--acodec': 'AAC', '--channels': 2 });
    expect(runAudio(new Set(['a-en-hi', 'a-ad']), dlAudios, { bulk: false, useIds: false })).toEqual({ '--a-lang': 'en', '--audio-description': true, '--acodec': 'EC3,AAC' });
    expect(runAudio(new Set(['a-en-hi', '--bad']), [...dlAudios, { id: '--bad', language: 'en', codec: 'AAC', channels: 2 }], { bulk: false, useIds: true })).toEqual({ '--a-lang': 'en', '--acodec': 'EC3,AAC' });
    expect(runAudio(new Set(['a-en-hi', 'a-ph']), [...dlAudios, { id: 'a-ph', id_placeholder: true, language: 'en', codec: 'AAC', channels: 2 }], { bulk: false, useIds: true })).toEqual({ '--a-lang': 'en', '--acodec': 'EC3,AAC' });
  });
});

describe('trackOptions buildTrackOptions', () => {
  const emptySel: TrackSelection = { video: null, audio: new Set(), subtitles: new Set(), chapters: false };

  it('handles null and undefined track data and re-exports identically from series and downloads', () => {
    const sel: SeriesTrackSelection = emptySel;
    const dlSel: DlTrackSelection = emptySel;
    expect(buildTrackOptions(sel, null)).toEqual({ '--no-video': true, '--no-audio': true, '--no-subs': true });
    expect(buildTrackOptions(dlSel, undefined)).toEqual({ '--no-video': true, '--no-audio': true, '--no-subs': true });
    expect(seriesBuildTrackOptions).toBe(buildTrackOptions);
    expect(downloadsSheetBuildTrackOptions).toBe(buildTrackOptions);
    expect(downloadsIndexBuildTrackOptions).toBe(buildTrackOptions);
  });

  it('builds subtitle IDs, forced-only, mixed forced, SDH/CC modes, and chapter flags', () => {
    const data: SeriesSeasonTrackData = {
      video: [{ id: 'v1', height: 1080, codec: 'HEVC', range: 'SDR' }],
      audio: [{ id: 'a1', language: 'en', codec: 'EC3', channels: '5.1' }],
      subtitles: [
        { id: 's-en-plain', language: 'en', forced: false, sdh: false, cc: false },
        { id: 's-en-sdh', language: 'en', forced: false, sdh: true, cc: false },
        { id: 's-en-cc', language: 'en', forced: false, sdh: false, cc: true },
        { id: 's-en-forced', language: 'en', forced: true, sdh: false, cc: false },
        { id: 's-fr-forced', language: 'fr', forced: true, sdh: false, cc: false },
        { id: 's-ja-plain', language: 'ja', forced: false, sdh: false, cc: false },
        { id: 's-nolang-forced', forced: true },
      ],
      chapters: [{ timestamp: '00:00:00.000', name: 'Intro' }],
    };

    const pick = (subtitles: string[], chapters = true, flags = { bulk: true }): Record<string, unknown> =>
      buildTrackOptions({ video: 'v1', audio: new Set(['a1']), subtitles: new Set(subtitles), chapters }, data, flags);

    expect(pick(['s-en-plain', 's-en-forced'], true, { bulk: false })).toEqual({
      '--quality': '1080', '--vcodec': 'HEVC', '--range': 'SDR', '--video-ids': 'v1',
      '--audio-ids': 'a1', '--subtitle-ids': 's-en-plain,s-en-forced',
    });
    expect(pick([], false)).toMatchObject({ '--no-subs': true, '--no-chapters': true });
    expect(pick(['s-en-forced', 's-fr-forced'])).toMatchObject({ '--forced-subs-only': true, '--forced-s-lang': 'en,fr' });
    expect(pick(['s-nolang-forced'])['--forced-subs-only']).toBe(true);
    expect(pick(['s-nolang-forced'])['--forced-s-lang']).toBeUndefined();

    const sameForced = pick(['s-en-plain', 's-en-forced']);
    expect(sameForced).toMatchObject({ '--s-lang': 'en', '--forced-subs': true, '--sdh-mode': 'off' });
    expect(sameForced['--forced-s-lang']).toBeUndefined();

    expect(pick(['s-en-sdh', 's-fr-forced'])).toMatchObject({
      '--s-lang': 'en', '--forced-subs': true, '--forced-s-lang': 'fr', '--sdh-mode': 'instead',
    });
    expect(pick(['s-en-cc'])).toMatchObject({ '--s-lang': 'en', '--sdh-mode': 'instead' });
    expect(pick(['s-en-plain', 's-en-sdh'])).toMatchObject({ '--s-lang': 'en', '--sdh-mode': 'in_addition' });
    expect(pick(['s-ja-plain'])['--sdh-mode']).toBeUndefined();
    expect(pick(['s-ja-plain'], false)['--no-chapters']).toBe(true);
    expect(pick(['s-ja-plain'], true)['--no-chapters']).toBeUndefined();
  });

  it('falls back from subtitle IDs on placeholder or unsafe IDs and accepts Downloads SeasonTrackData', () => {
    const dlData: DlSeasonTrackData = {
      video: [{ id: 'v1', height: null, eq_height: 1080, codec: null, range: 'SDR', bitrate: null }],
      audio: [{ id: 'a1', language: 'en', codec: null, channels: 2 }],
      subtitles: [
        { id: 's-ok', id_placeholder: false, language: 'en', forced: false, sdh: false, cc: false },
        { id: 's-ph', id_placeholder: true, language: 'en', forced: false, sdh: false, cc: false },
        { id: '--bad', language: 'fr', forced: true, sdh: false, cc: false },
      ],
      chapters: [],
      defaults: null,
    };
    const pickDl = (subtitles: string[], flags?: { bulk?: boolean; singleEpisode?: boolean }) =>
      buildTrackOptions({ video: 'v1', audio: new Set(['a1']), subtitles: new Set(subtitles), chapters: false }, dlData, flags);

    expect(pickDl(['s-ok'])).toEqual({
      '--quality': '1080', '--range': 'SDR', '--video-ids': 'v1', '--audio-ids': 'a1', '--subtitle-ids': 's-ok',
    });
    expect(pickDl(['s-ok'], { bulk: true, singleEpisode: true })).toEqual({
      '--quality': '1080', '--range': 'SDR', '--a-lang': 'en', '--s-lang': 'en',
    });
    expect(pickDl(['s-ok', 's-ph'], { bulk: false })).toEqual({
      '--quality': '1080', '--range': 'SDR', '--video-ids': 'v1', '--audio-ids': 'a1', '--s-lang': 'en',
    });
    expect(pickDl(['s-ok', '--bad'], { bulk: false })).toEqual({
      '--quality': '1080', '--range': 'SDR', '--video-ids': 'v1', '--audio-ids': 'a1',
      '--s-lang': 'en', '--forced-subs': true, '--forced-s-lang': 'fr',
    });
    expect(buildTrackOptions(emptySel, { video: null, audio: null, subtitles: null, chapters: null, defaults: null })).toEqual({
      '--no-video': true, '--no-audio': true, '--no-subs': true,
    });
  });

  it('keeps --sdh-mode fallback when selected non-forced subtitles have no language', () => {
    const noLangData: DlSeasonTrackData = {
      subtitles: [
        { id: 's-plain', language: null, forced: false, sdh: false, cc: false },
        { id: 's-sdh', language: null, forced: false, sdh: true, cc: false },
      ],
    };
    const pick = (subtitles: string[]) =>
      buildTrackOptions({ video: null, audio: new Set(), subtitles: new Set(subtitles), chapters: false }, noLangData, { bulk: true });

    expect(pick(['s-sdh'])).toEqual({ '--no-video': true, '--no-audio': true, '--sdh-mode': 'instead' });
    expect(pick(['s-plain'])).toEqual({ '--no-video': true, '--no-audio': true, '--sdh-mode': 'off' });
    expect(pick(['s-plain', 's-sdh'])).toEqual({ '--no-video': true, '--no-audio': true, '--sdh-mode': 'in_addition' });
  });
});
