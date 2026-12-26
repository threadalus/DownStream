"""The codec mapper must support every UHD profile in the shipped Netflix configuration."""

from __future__ import annotations

from pathlib import Path

import yaml

from downstream.downloader.core.tracks import Video
from downstream.services.NF import _video_codec

CONFIG = Path(__file__).resolve().parents[3] / "downstream" / "services" / "NF" / "config.yaml"


def test_every_video_uhd_profile_is_parsed_by_the_codec_mapper() -> None:
    """A profile DownStream cannot map to a codec would raise while building tracks."""
    profiles = yaml.safe_load(CONFIG.read_text())["profiles"]["video_uhd"]
    for profile in profiles:
        assert _video_codec(profile) in (Video.Codec.AVC, Video.Codec.HEVC), profile
