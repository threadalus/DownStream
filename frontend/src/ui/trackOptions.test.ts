import { describe, expect, it } from 'vitest';
import type { SeasonTrackData as DlSeasonTrackData, TrackAudioItem as DlAudio, TrackSubtitleItem as DlSub, TrackVideoItem as DlVideo } from '../features/downloads/TrackPickerSheet';
import type { SeasonTrackData as SeriesSeasonTrackData, TrackAudioItem as SeriesAudio, TrackSubtitleItem as SeriesSub, TrackVideoItem as SeriesVideo } from '../features/series/types';
import { audioGroupKey, audioHaystack, defaultSelection, fmtBitrate, fmtBytes, hasMedia, rangeCls, seasonLabel, subtitleHaystack, videoHaystack } from './trackOptions';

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
