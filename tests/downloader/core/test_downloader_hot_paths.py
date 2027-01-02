"""Regression tests for downloader hot-path optimizations: probing, hedging, tail boost, buffering, and pipeline."""

from __future__ import annotations

import http.server
import importlib
import io
import socketserver
import statistics
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests as rq
from lxml import etree

from downstream.downloader.core import binaries
from downstream.downloader.core.config import config
from downstream.downloader.core.constants import DOWNLOAD_CANCELLED
from downstream.downloader.core.manifests import DASH, segment_pipeline
from downstream.downloader.core.manifests.segment_pipeline import RollingMerge
from downstream.downloader.core.tracks import Video
from downstream.downloader.core.tracks.hybrid import Hybrid
from downstream.downloader.core.tracks.segment_store import DownloadMode, SegmentStore
from downstream.downloader.core.utils import bitrate

dl = importlib.import_module("downstream.downloader.core.downloaders.requests")

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def clean_cancel():
    DOWNLOAD_CANCELLED.clear()
    yield
    DOWNLOAD_CANCELLED.clear()


def test_vui_bsf_passes_seekable_zero_to_ffprobe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    media = tmp_path / "hdr.mp4"
    media.write_bytes(b"mp4")

    def fake_run(cmd: list[Any], **kwargs: Any) -> SimpleNamespace:
        seen.append([str(a) for a in cmd])
        return SimpleNamespace(
            returncode=0,
            stdout="color_primaries=bt2020\ncolor_transfer=smpte2084\ncolor_space=bt2020nc\n",
            stderr="",
        )

    monkeypatch.setattr(binaries, "FFProbe", Path("ffprobe"))
    monkeypatch.setattr("downstream.downloader.core.tracks.video.subprocess.run", fake_run)

    track = Video(url="https://example.test/v", language="en", codec=Video.Codec.HEVC, range_=Video.Range.HDR10)
    track.path = media

    assert track.vui_bsf() is None
    assert len(seen) == 1
    assert "-seekable" in seen[0] and seen[0][seen[0].index("-seekable") + 1] == "0"


def test_detect_active_area_passes_seekable_zero_to_ffprobe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(cmd: list[Any], **kwargs: Any) -> SimpleNamespace:
        args = [str(a) for a in cmd]
        seen.append(args)
        if "format=duration" in args:
            return SimpleNamespace(returncode=0, stdout='{"format": {"duration": "100"}}', stderr="")
        if "stream=width,height" in args:
            return SimpleNamespace(returncode=0, stdout='{"streams": [{"width": 1920, "height": 1080}]}', stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="crop=1920:800:0:140")

    monkeypatch.setattr("downstream.downloader.core.tracks.hybrid.subprocess.run", fake_run)
    monkeypatch.setattr("downstream.downloader.core.tracks.hybrid.log_event", lambda *a, **k: None)

    hybrid = Hybrid.__new__(Hybrid)
    hybrid.log = importlib.import_module("logging").getLogger("test-hybrid")
    hybrid.rpu_file = "RPU.bin"

    result = hybrid.detect_active_area(tmp_path / "hdr.mp4")
    assert result is not None
    ffprobe_calls = [cmd for cmd in seen if "format=duration" in cmd or "stream=width,height" in cmd]
    assert len(ffprobe_calls) == 2
    for cmd in ffprobe_calls:
        assert "-seekable" in cmd and cmd[cmd.index("-seekable") + 1] == "0"


def test_extract_dash_disables_kid_probing(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_probe_kid: list[bool] = []
    manifest = etree.fromstring(
        b'<MPD mediaPresentationDuration="PT10S"><Period id="0"><AdaptationSet><Representation id="v1"/></AdaptationSet></Period></MPD>'
    )
    period = manifest.find("Period")
    assert period is not None
    adaptation_set = period.find("AdaptationSet")
    assert adaptation_set is not None
    representation = adaptation_set.find("Representation")
    assert representation is not None

    def fake_get_period_segments(**kwargs: Any):
        seen_probe_kid.append(kwargs["probe_kid"])
        return None, [("https://example.test/seg0.m4s", None)], 1.0, [10], None

    monkeypatch.setattr(DASH, "get_period_segments", staticmethod(fake_get_period_segments))
    track = Video(
        url="https://example.test/manifest.mpd",
        language="en",
        descriptor=Video.Descriptor.DASH,
        data={
            "dash": {
                "manifest": manifest,
                "period": period,
                "adaptation_set": adaptation_set,
                "representation": representation,
            }
        },
    )

    segs = bitrate.extract_dash(track, rq.Session())
    assert len(segs) == 1
    assert seen_probe_kid == [False]


def test_uncapped_token_bucket_skips_condition_lock() -> None:
    bucket = dl.TokenBucket(None)
    # Holding the lock on this thread proves consume() takes the lock-free path when uncapped.
    with bucket.lock:
        bucket.consume(1_000_000)


def test_running_median_matches_statistics_median() -> None:
    rm = dl._RunningMedian()
    assert not rm
    seen: list[float] = []
    for val in (5.0, 1.0, 9.0, 3.0, 3.0, 7.5, 0.25, 12.0, 4.0):
        rm.add(val)
        seen.append(val)
        assert bool(rm)
        assert rm.median() == pytest.approx(statistics.median(seen))


def test_mid_download_hedging_fires_in_fixed_worker_mode_before_remaining_drains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In default fixed-worker mode (adaptive=False), a stalled segment must hedge mid-download
    while remaining segments are still queued, instead of waiting for remaining to empty or READ_TIMEOUT."""
    body = b"H" * 8192
    n_segs = 32
    stall_idx = 0
    release = threading.Event()
    attempts: dict[int, int] = {}
    lock = threading.Lock()

    class _Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True
        request_queue_size = 64

        def handle_error(self, *args: Any) -> None:
            pass

    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            idx = int(self.path.rsplit("/", 1)[-1])
            with lock:
                attempts[idx] = attempts.get(idx, 0) + 1
                att = attempts[idx]
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                if idx == stall_idx and att == 1:
                    self.wfile.write(body[:256])
                    self.wfile.flush()
                    release.wait(10.0)
                    self.wfile.write(body[256:])
                else:
                    time.sleep(0.05)
                    self.wfile.write(body)
            except OSError:
                self.close_connection = True

    srv = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host, port = srv.server_address
    urls = [f"http://{host}:{port}/seg/{i}" for i in range(n_segs)]

    monkeypatch.setattr(dl, "HEDGE_MIN_WAIT", 0.25)
    monkeypatch.setattr(dl, "READ_TIMEOUT", 10.0)
    monkeypatch.setattr(config, "network", {**config.network, "read_timeout": 10})
    try:
        t0 = time.monotonic()
        for _ in dl.requests(urls=urls, output_dir=tmp_path, filename="seg_{i}.bin", max_workers=4, adaptive=False):
            pass
        elapsed = time.monotonic() - t0
    finally:
        release.set()
        srv.shutdown()

    assert attempts[stall_idx] == 2
    assert elapsed < 3.0, f"mid-download stall was not hedged promptly (took {elapsed:.2f}s)"
    for i in range(n_segs):
        assert (tmp_path / f"seg_{i}.bin").read_bytes() == body


def test_tail_boost_probes_do_not_block_drain_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow probe_ranged() in maybe_tail_boost runs asynchronously so completed segments keep draining."""
    body = b"T" * 16384
    probe_started = threading.Event()
    probe_release = threading.Event()
    events_while_probing = 0

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            rng = self.headers.get("Range")
            if rng == "bytes=0-0":
                probe_started.set()
                probe_release.wait(5.0)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(body)}")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(body[:1])
                return
            if rng:
                s, _, e = rng.removeprefix("bytes=").partition("-")
                chunk = body[int(s) : int(e) + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {s}-{e}/{len(body)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            if self.path.endswith("seg5.bin"):
                # Wait until the probe is actively blocked before finishing leader 5.
                probe_started.wait(3.0)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(dl, "TAIL_BOOST_MIN_SEGMENT_SIZE", 4096)
    monkeypatch.setattr(dl, "TAIL_BOOST_PART_SIZE", 4096)
    urls = [{"url": f"http://127.0.0.1:{srv.server_address[1]}/seg{i}.bin"} for i in range(8)]
    try:
        for ev in dl.requests(urls, output_dir=tmp_path, filename="seg_{i}.bin", max_workers=6, adaptive=True):
            if "file_downloaded" in ev and probe_started.is_set() and not probe_release.is_set():
                events_while_probing += 1
                probe_release.set()
    finally:
        probe_release.set()
        srv.shutdown()

    assert probe_started.is_set()
    assert events_while_probing >= 1, "drain loop was blocked while probe_ranged ran"
    for i in range(8):
        assert (tmp_path / f"seg_{i}.bin").read_bytes() == body


def test_segment_store_open_skips_fingerprint_when_non_resumable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "continue_downloads", False)
    monkeypatch.setattr(
        "downstream.downloader.core.tracks.segment_store.fingerprint",
        lambda *a, **k: pytest.fail("fingerprint must not run when resumable is False"),
    )
    track = Video(url="https://cdn.example/m.mpd", language="en", descriptor=Video.Descriptor.DASH)
    store = SegmentStore(track, tmp_path / "Video_x.mp4_segments")
    assert store.open(track.url, [("https://cdn.example/0.m4s", None)], mode=DownloadMode()) is False


def test_threaded_rolling_merge_does_not_block_add_and_drains_on_finish(tmp_path: Path) -> None:
    gate = threading.Event()
    append_started = threading.Event()
    dst = io.BytesIO()
    p0 = tmp_path / "0.mp4"
    p1 = tmp_path / "1.mp4"
    p0.write_bytes(b"zero")
    p1.write_bytes(b"one")

    def slow_append(out: Any, path: Path) -> None:
        if path == p0:
            append_started.set()
            gate.wait(5.0)
        out.write(path.read_bytes())

    merger = RollingMerge(dst, append=slow_append, threaded=True)
    try:
        t0 = time.monotonic()
        merger.add(0, p0)
        merger.add(1, p1)
        add_elapsed = time.monotonic() - t0
        assert add_elapsed < 0.2, "threaded RollingMerge.add blocked on slow append"
        assert append_started.wait(2.0)
        gate.set()
        merger.finish()
    finally:
        gate.set()
        merger.close()

    assert merger.merged == 2
    assert dst.getvalue() == b"zeroone"
    assert not p0.exists() and not p1.exists()


def test_threaded_rolling_merge_propagates_future_error(tmp_path: Path) -> None:
    dst = io.BytesIO()
    p0 = tmp_path / "0.mp4"
    p0.write_bytes(b"bad")
    failed: Future[Path] = Future()
    failed.set_exception(RuntimeError("decrypt boom"))
    merger = RollingMerge(dst, threaded=True)
    try:
        merger.add(0, p0, failed)
        with pytest.raises(RuntimeError, match="decrypt boom"):
            merger.finish()
    finally:
        merger.close()


def test_fetch_segments_skips_inflate_gzip_for_fresh_non_gzip_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = b"\x00\x00\x00\x18moof" + b"x" * 64

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host, port = srv.server_address

    inflated: list[Path] = []
    monkeypatch.setattr(segment_pipeline, "inflate_gzip", lambda p: inflated.append(p))

    track = Video(url=f"http://{host}:{port}/m.mpd", language="en", descriptor=Video.Descriptor.DASH)
    save_dir = tmp_path / "Video.mp4_segments"
    save_dir.mkdir()
    ctx = SimpleNamespace(
        save_path=tmp_path / "Video.mp4",
        save_dir=save_dir,
        progress=lambda **_: None,
        proxy=None,
        max_workers=2,
        adaptive_workers=False,
        download_processes=1,
    )
    urls = [{"url": f"http://{host}:{port}/seg{i}.m4s"} for i in range(4)]
    store = SegmentStore(track, save_dir)
    try:
        segment_pipeline.fetch_segments(
            track,
            ctx,  # type: ignore[arg-type]
            rq.Session(),
            "DASH",
            urls,
            save_dir,
            "{i}.m4s",
            store,
        )
    finally:
        srv.shutdown()

    assert inflated == [], f"inflate_gzip should not open fresh non-gzip segments: {inflated}"


def test_hls_parallel_stream_decrypt_failure_removes_merged_and_keeps_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If parallel streaming HLS decrypt fails mid-span, remove merged_path and keep all source segments."""
    from downstream.downloader.core.drm.sample_aes import SampleAES
    from downstream.downloader.core.manifests import hls as hls_mod
    from downstream.downloader.core.tracks import DownloadContext

    key = bytes(range(16))
    iv = bytes(range(16, 32))
    # 6 segments with workers=2 (window=4): seg0 completes and replenishes seg4 before seg1 raises.
    valid_ts = b"\x47\x1f\xff\x10" + b"\xff" * 184
    bad_seg = b"not-mpeg-ts-or-audio"
    seg_bodies = [bad_seg if i == 1 else valid_ts for i in range(6)]

    playlist_lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        "#EXT-X-TARGETDURATION:4",
        '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="key.bin",IV=0x' + iv.hex(),
    ]
    for i in range(len(seg_bodies)):
        playlist_lines.extend(["#EXTINF:4.0,", f"seg{i}.ts"])
    playlist_lines.append("#EXT-X-ENDLIST")
    playlist_bytes = ("\n".join(playlist_lines) + "\n").encode()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            routes = {"/media.m3u8": playlist_bytes, "/key.bin": key}
            for i, body in enumerate(seg_bodies):
                routes[f"/seg{i}.ts"] = body
            payload = routes.get(self.path)
            if payload is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host, port = srv.server_address
    base = f"http://{host}:{port}/"

    save_path = tmp_path / "Video.ts"
    save_dir = tmp_path / "Video.ts_segments"
    track = Video(url=f"{base}media.m3u8", language="en", descriptor=Video.Descriptor.HLS)
    # Pin workers=2 (window=4) so the parallel ThreadPoolExecutor + replenishment path runs deterministically.
    monkeypatch.setattr(hls_mod.config, "decryption_concurrency", 2)
    monkeypatch.setattr(hls_mod.os, "cpu_count", lambda: 4)
    assert hls_mod._can_stream_decrypt(SampleAES(key, iv))

    try:
        with pytest.raises(ValueError, match="SAMPLE-AES"):
            hls_mod.HLS.download_track(
                track=track,
                ctx=DownloadContext(
                    save_path=save_path,
                    save_dir=save_dir,
                    progress=lambda **_: None,
                    session=rq.Session(),
                    max_workers=2,
                ),
            )
    finally:
        srv.shutdown()

    segment_save_dir = save_dir / "segments"
    merged = segment_save_dir / "0-5.ts"
    assert not merged.exists(), "truncated merged_path survived decrypt failure"
    for i, expected in enumerate(seg_bodies):
        assert (segment_save_dir / f"{i}.ts").read_bytes() == expected
