"""Integration coverage for cross-run segment resume on the HLS path.

Same two-run shape as the DASH test, plus the HLS-specific rules: the sidecar (the
"download phase completed cleanly" proof) survives a mid-download crash and is gone once
the merge pass runs, and AES-128 content is excluded from resume entirely because its
segments are decrypted in place during the merge pass.
"""

from __future__ import annotations


import pytest
import requests

from tests.downloader.core.test_resume_integration import (
    _Handler as _Handler,
    base,
    make_ctx,
    resume_enabled as resume_enabled,
    server as server,
    sidecar,
)
from downstream.downloader.core.constants import DOWNLOAD_CANCELLED
from downstream.downloader.core.manifests import HLS

PART0 = bytes([0xA0]) * 300
PART1 = bytes([0xB1]) * 200
AES_KEY = bytes(range(16))


MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1920x1080,CODECS="avc1.640028"
media.m3u8
"""


def media_playlist(key_line: str = "") -> bytes:
    return f"""#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:4
{key_line}#EXTINF:4.0,
part0.bin
#EXTINF:4.0,
part1.bin
#EXT-X-ENDLIST
""".encode()


def make_track(srv):
    return HLS.from_text(MASTER, url=f"{base(srv)}master.m3u8").to_tracks(language="en").videos[0]


def test_hls_second_run_reuses_completed_segments(server, tmp_path):
    server.routes["/media.m3u8"] = media_playlist()
    server.routes["/part0.bin"] = PART0
    # part1.bin missing -> run 1 completes part0 then dies during the download phase

    ctx = make_ctx(tmp_path)
    with pytest.raises(requests.HTTPError):
        HLS.download_track(make_track(server), ctx)

    assert (ctx.save_dir / "segments" / "0.bin").read_bytes() == PART0
    assert sidecar(ctx).exists()
    assert server.requests.count("/part0.bin") == 1
    assert server.requests.count("/part1.bin") == 1

    DOWNLOAD_CANCELLED.clear()
    server.routes["/part1.bin"] = PART1
    HLS.download_track(make_track(server), ctx)

    assert ctx.save_path.read_bytes() == PART0 + PART1
    assert server.requests.count("/part0.bin") == 1
    assert not sidecar(ctx).exists()


def test_hls_aes128_content_never_writes_sidecar(server, tmp_path):
    key_line = f'#EXT-X-KEY:METHOD=AES-128,URI="{base(server)}key.bin"\n'
    server.routes["/media.m3u8"] = media_playlist(key_line)
    server.routes["/key.bin"] = AES_KEY
    server.routes["/part0.bin"] = PART0
    # part1.bin missing -> crash mid-download, the state resume would normally preserve

    ctx = make_ctx(tmp_path)
    with pytest.raises(requests.HTTPError):
        HLS.download_track(make_track(server), ctx)

    assert not sidecar(ctx).exists()
