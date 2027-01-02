"""Regression tests for HLS SPS parsing, EXT-X-MAP byte-range offsets, and TRACK_DECRYPTED events."""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path

import m3u8
import pytest
import requests
from Cryptodome.Cipher import AES
from Cryptodome.Util.Padding import pad

from downstream.downloader.core.config import config
from downstream.downloader.core.events import events
from downstream.downloader.core.manifests.hls import HLS
from downstream.downloader.core.tracks import Video
from downstream.downloader.core.tracks.track import DownloadContext

EMULATION_RE = re.compile(rb"\x00\x00(?=[\x00-\x03])")


class _BitWriter:
    def __init__(self) -> None:
        self._bits: list[int] = []

    def bits(self, value: int, count: int) -> None:
        for shift in range(count - 1, -1, -1):
            self._bits.append((value >> shift) & 1)

    def ue(self, value: int) -> None:
        code = value + 1
        length = code.bit_length()
        for _ in range(length - 1):
            self._bits.append(0)
        self.bits(code, length)

    def to_bytes(self) -> bytes:
        pad_len = (-len(self._bits)) % 8
        bits = self._bits + [0] * pad_len
        out = bytearray()
        for i in range(0, len(bits), 8):
            byte = 0
            for b in bits[i : i + 8]:
                byte = (byte << 1) | b
            out.append(byte)
        return bytes(out)


def _add_epb(rbsp: bytes) -> bytes:
    return EMULATION_RE.sub(b"\x00\x00\x03", rbsp)


def _build_h264_sps_with_epb(width: int, height: int) -> bytes:
    w = _BitWriter()
    w.bits(66, 8)  # Baseline profile
    w.bits(0, 8)  # constraint flags (0x00)
    w.bits(0, 8)  # level (0x00)
    w.ue(63)  # sps_id (starts with 6 zero bits -> byte 0x02 after 0x00 0x00 triggers EPB)
    w.ue(0)  # log2_max_frame_num
    w.ue(0)  # poc_type
    w.ue(0)  # log2_max_pic_order_cnt_lsb
    w.ue(1)  # max_num_ref_frames
    w.bits(0, 1)  # gaps_in_frame_num
    w.ue(width // 16 - 1)
    w.ue(height // 16 - 1)
    w.bits(1, 1)  # frame_mbs_only
    w.bits(1, 1)  # direct_8x8_inference
    w.bits(0, 1)  # no crop
    rbsp = w.to_bytes()
    # Force an explicit 00 00 00 sequence before EPB insertion by setting level=0 with constraint=0
    ebsp = _add_epb(rbsp)
    assert b"\x00\x00\x03" in ebsp
    return b"\x00\x00\x00\x01\x67" + ebsp


def _build_h265_sps_with_epb(width: int, height: int) -> bytes:
    w = _BitWriter()
    w.bits(0, 4)  # sps_video_parameter_set_id
    w.bits(0, 3)  # max_sub_layers_minus1
    w.bits(1, 1)  # sps_temporal_id_nesting_flag
    # profile_tier_level (all-zero compatibility & constraint flags naturally produce 00 00 03 EPBs)
    w.bits(0, 2)  # general_profile_space
    w.bits(0, 1)  # general_tier_flag
    w.bits(1, 5)  # general_profile_idc (Main)
    w.bits(0, 32)  # general_profile_compatibility_flags
    w.bits(0, 48)  # general_constraint_indicator_flags
    w.bits(120, 8)  # general_level_idc
    w.ue(0)  # sps_seq_parameter_set_id
    w.ue(1)  # chroma_format_idc (4:2:0)
    w.ue(width)
    w.ue(height)
    w.bits(0, 1)  # conformance_window_flag
    ebsp = _add_epb(w.to_bytes())
    assert b"\x00\x00\x03" in ebsp
    # H.265 SPS NAL header: (33 << 1) = 0x42, second header byte 0x01
    return b"\x00\x00\x00\x01\x42\x01" + ebsp


def test_parse_ts_video_info_strips_emulation_prevention_bytes_for_h264_and_h265() -> None:
    h264_ts = _build_h264_sps_with_epb(1280, 720)
    assert HLS.parse_ts_video_info(h264_ts) == (1280, 720, Video.Codec.AVC)

    h265_ts = _build_h265_sps_with_epb(1920, 1080)
    assert HLS.parse_ts_video_info(h265_ts) == (1920, 1080, Video.Codec.HEVC)


def test_parse_ts_video_info_skips_a_malformed_sps_before_a_valid_one() -> None:
    truncated = b"\x00\x00\x01\x67\x42" + bytes(128)
    assert HLS.parse_ts_video_info(truncated) is None
    assert HLS.parse_ts_video_info(truncated + _build_h265_sps_with_epb(1920, 1080)) == (1920, 1080, Video.Codec.HEVC)


def test_fetch_init_section_returns_next_byterange_offset() -> None:
    seen_ranges: list[str | None] = []

    class FakeSession(requests.Session):
        def get(self, url: str, **kwargs: object) -> requests.Response:  # type: ignore[override]
            headers = kwargs.get("headers") or {}
            assert isinstance(headers, dict)
            seen_ranges.append(headers.get("Range"))
            resp = requests.Response()
            resp.status_code = 206
            resp._content = b"init"
            return resp

    session = FakeSession()
    first = m3u8.model.InitializationSection(base_uri="https://cdn.example/", uri="init.mp4", byterange="720@0")
    second = m3u8.model.InitializationSection(base_uri="https://cdn.example/", uri="init.mp4", byterange="500")

    data1, offset1 = HLS.fetch_init_section(session, first, range_offset=0)
    data2, offset2 = HLS.fetch_init_section(session, second, range_offset=offset1)

    assert data1 == b"init"
    assert data2 == b"init"
    assert offset1 == 720
    assert offset2 == 1220
    assert seen_ranges == ["bytes=0-719", "bytes=720-1219"]


def test_aes128_track_decrypted_event_emits_existing_merged_segment_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = bytes(range(16))
    iv = bytes(range(16, 32))
    plaintext = b"plain-hls-segment-payload"
    ciphertext = AES.new(key, AES.MODE_CBC, iv).encrypt(pad(plaintext, 16))

    playlist = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        "#EXT-X-TARGETDURATION:6\n"
        "#EXT-X-MEDIA-SEQUENCE:0\n"
        f'#EXT-X-KEY:METHOD=AES-128,URI="https://cdn.example/key.bin",IV=0x{iv.hex()}\n'
        "#EXTINF:6.0,\n"
        "https://cdn.example/seg0.ts\n"
        "#EXT-X-ENDLIST\n"
    )

    class FakeSession(requests.Session):
        def get(self, url: str, **kwargs: object) -> requests.Response:  # type: ignore[override]
            resp = requests.Response()
            resp.status_code = 200
            if url.endswith("index.m3u8"):
                resp._content = playlist.encode()
            elif url.endswith("key.bin"):
                resp._content = key
            else:
                raise AssertionError(f"Unexpected GET {url}")
            return resp

    def fake_downloader(urls: list[dict], output_dir: Path, filename: str, **_kwargs: object):
        for i, _entry in enumerate(urls):
            out = output_dir / filename.format(i=str(i), ext=".ts")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(ciphertext)
            yield {"file_downloaded": out}

    monkeypatch.setattr(config, "merge_segments", True, raising=False)
    monkeypatch.setattr("downstream.downloader.core.manifests.hls.binaries.FFMPEG", None)

    emitted_segments: list[tuple[Path, bool]] = []

    def on_decrypted(segment: Path, **_kwargs: object) -> None:
        emitted_segments.append((segment, segment.exists()))

    events.subscribe(events.Types.TRACK_DECRYPTED, on_decrypted)
    try:
        track = Video(url="https://cdn.example/index.m3u8", language="en", codec=Video.Codec.AVC, id_="v1")
        track.downloader = fake_downloader
        save_path = tmp_path / "video.ts"
        save_dir = tmp_path / "work"
        save_dir.mkdir()
        ctx = DownloadContext(
            session=FakeSession(),
            save_path=save_path,
            save_dir=save_dir,
            progress=partial(lambda **_kw: None),
        )
        HLS.download_track(track, ctx)
    finally:
        events.unsubscribe(events.Types.TRACK_DECRYPTED, on_decrypted)

    assert len(emitted_segments) == 1
    seg_path, existed_at_emit = emitted_segments[0]
    assert existed_at_emit is True
    assert not seg_path.stem.endswith("_decrypted")
    assert save_path.read_bytes() == plaintext
