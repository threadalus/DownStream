"""Dolby Vision tracks must be labelled DV, not SDR.

Netflix returns the DV ladder as hevc-dv5-main10-*. The track builder used to hardcode
Video.Range.SDR, which meant a DV download was filed as SDR and every downstream
range-aware choice (hybrid building, range filtering, naming) treated it as plain SDR.
"""

from __future__ import annotations

import pytest

from downstream.services.NF import _video_range
from downstream.downloader.core.tracks import Video


@pytest.mark.parametrize(
    "profile, expected",
    [
        ("hevc-dv5-main10-L40-dash-cenc-prk-do", Video.Range.DV),
        ("hevc-dv5-main10-L51-dash-cenc", Video.Range.DV),
        ("hevc-hdr-main10-L40-dash-cenc", Video.Range.HDR10),
        ("hevc-main10-L40-dash-cenc-prk-do", Video.Range.SDR),
        ("playready-h264hpl40-dash", Video.Range.SDR),
        ("playready-h264bpl30-dash", Video.Range.SDR),
    ],
)
def test_video_range_maps_the_profile_families(profile: str, expected: Video.Range) -> None:
    assert _video_range(profile) == expected


def test_dv_profile_is_case_insensitive() -> None:
    assert _video_range("HEVC-DV5-MAIN10-L40-DASH-CENC") == Video.Range.DV


def test_a_dv_stream_becomes_a_dv_track() -> None:
    """End to end through NF._tracks_from_manifest's range selection."""
    from types import SimpleNamespace
    from uuid import UUID

    from langcodes import Language
    from pywidevine.pssh import PSSH

    from downstream.services.NF import NF

    profile = "hevc-dv5-main10-L40-dash-cenc-prk-do"
    kid = UUID("11111111-1111-1111-1111-111111111111")
    pssh = PSSH.new(system_id=UUID("edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"), key_ids=[kid]).dumps()
    manifest = {
        "links": {"license": {"href": "https://netflix.test/license"}},
        "video_tracks": [
            {
                "drmHeader": {"bytes": pssh},
                "streams": [
                    {
                        "downloadable_id": "v-dv",
                        "content_profile": profile,
                        "urls": [{"url": "https://cdn.test/dv.mp4"}],
                        "bitrate": 3672,
                        "res_w": 1920,
                        "res_h": 1080,
                        "drmHeaderId": kid.hex,
                    }
                ],
            }
        ],
        "audio_tracks": [],
        "timedtexttracks": [],
    }

    service = object.__new__(NF)
    service.ctx = SimpleNamespace(obj=SimpleNamespace(cdm=SimpleNamespace(security_level=1)))
    service.session = None

    tracks = service._tracks_from_manifest(manifest, Language.get("en"))
    assert len(tracks.videos) == 1
    track = tracks.videos[0]
    assert track.range == Video.Range.DV
    assert track.codec == Video.Codec.HEVC
    assert track.height == 1080
