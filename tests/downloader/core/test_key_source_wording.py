"""The log lines that name where the content keys of a run with no local CDM come from."""

from __future__ import annotations

import pytest

from uuid import UUID

from downstream.downloader.core import plugins
from downstream.downloader.core.drm import ClearKeyCTR, CustomDRM
from downstream.downloader.core.drm.cenc import drm_stub
from downstream.downloader.core.drm.key_resolution import needs_no_cdm_system
from downstream.downloader.core.tracks import Audio, Track, Video
from tests.downloader.drm_plugins import EXAMPLE

KID = UUID(hex="0123456789abcdef0123456789abcdef")
KEY = "a5" * 16


def tracks(*drms: list) -> list:
    """A video track with the first DRM list and audio tracks with the rest; an empty list is a clear track."""
    return [
        (Video if i == 0 else Audio)(
            id_=f"t{i}",
            url="https://example.com/x.m3u8",
            language="en",
            descriptor=Track.Descriptor.HLS,
            drm=drm or None,
        )
        for i, drm in enumerate(drms)
    ]


@pytest.mark.parametrize(
    ("drms", "no_cdm"),
    [
        pytest.param(lambda: [[CustomDRM(EXAMPLE.id, kids=[KID])], []], True, id="plugin-video-clear-audio"),
        pytest.param(lambda: [[CustomDRM(EXAMPLE.id, kids=[KID])]] * 2, True, id="plugin-only"),
        pytest.param(lambda: [[ClearKeyCTR(None, bytes(16), b"OggS")], []], True, id="whole-file-video-clear-audio"),
        pytest.param(
            lambda: [[CustomDRM(EXAMPLE.id, kids=[KID])], [drm_stub("playready", [KID.hex])]], False, id="cdm-audio"
        ),
        pytest.param(lambda: [[], []], False, id="all-clear"),
    ],
)
def test_the_server_keys_line_skips_clear_tracks_and_keeps_the_cdm_line_for_a_cdm_drm(
    monkeypatch: pytest.MonkeyPatch, drms, no_cdm: bool
) -> None:
    monkeypatch.setattr(plugins, "PLUGINS", {EXAMPLE.id: EXAMPLE})

    assert needs_no_cdm_system(tracks(*drms())) is no_cdm
