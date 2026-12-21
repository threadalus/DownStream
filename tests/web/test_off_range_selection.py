from __future__ import annotations

import copy
import logging
from pathlib import Path
from typing import Any

import pytest

from downstream.downloader.commands.dl import apply_run_config, dl
from downstream.downloader.core.api.download_manager import plan_keys
from downstream.downloader.core.api.job_admission import job_spec
from downstream.downloader.core.config import config as worker_config
from downstream.downloader.core.run_plan import api_plan
from downstream.downloader.core.titles import Episode, Series
from downstream.downloader.core.tracks import Tracks
from downstream.downloader.core.wire import apply_service_track_data, build_tracks
from downstream.web import sync
from tests.downloader.lang_selection import test_kind_only_selection as harness


class ListedService(harness.FakeService):
    def __init__(self, listed: dict[str, list[dict[str, Any]]]) -> None:
        super().__init__({1: {}})
        self.listed = listed

    def get_titles(self) -> Series:
        return Series([Episode(id_="ep-1", service=type(self), title="Show", season=1, number=1, language="en")])

    def get_tracks(self, title: Episode) -> Tracks:
        tracks = build_tracks(copy.deepcopy(self.listed))
        apply_service_track_data(tracks, self.listed)
        return tracks


def manifest(*videos: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    return {
        "video": [
            {
                "id": video["id"],
                "height": video["height"],
                "width": video["width"],
                "codec": video["codec"],
                "range": video["range"],
                "bitrate": video["bitrate"],
                "language": "en",
            }
            for video in videos
        ],
        "audio": [{"id": "a", "language": "en", "codec": "EC3", "channels": "5.1", "bitrate": 640}],
        "subtitles": [],
    }


HDR10 = {"id": "hdr10", "height": 1080, "width": 1920, "codec": "HEVC", "range": "HDR10", "bitrate": 8000}
SDR = {"id": "sdr", "height": 1080, "width": 1920, "codec": "AVC", "range": "SDR", "bitrate": 5000}


def downloaded_result(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    listed: dict[str, list[dict[str, Any]]],
    request: dict[str, Any],
) -> tuple[Any, dict[str, Any]]:
    job = job_spec({"service": "NF", "title_id": "show", "wanted": ["S01E01"], **request}, None, None)
    plan = api_plan(job.params, plan_keys(job.params))
    ctx = plan.context(dl.cli, job.service)
    apply_run_config(ctx, job.service, logging.getLogger("download"))
    result = harness.run(monkeypatch, caplog, {}, service=ListedService(listed), **ctx.params)
    return result, ctx.params


def off_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, listed: dict[str, list[dict[str, Any]]]
) -> tuple[list[dict], list]:
    show = {"ladder": "off", "sources": [{"service": "NF", "title": "show"}]}
    episode = {"seasonNumber": 1, "episodeNumber": 1}
    request = {"service": "NF", "title_id": "show", "wanted": ["S01E01"]}
    monkeypatch.setattr(sync, "resolve_worker", lambda *args, **kwargs: (None, None))
    monkeypatch.setattr(sync, "wrong_number", lambda *args, **kwargs: None)
    monkeypatch.setattr(sync, "download_request", lambda *args, **kwargs: dict(request))
    monkeypatch.setattr(sync, "list_tracks", lambda *args, **kwargs: copy.deepcopy([listed]))
    ranked, errors, *_ = sync._probe_and_rank_episode_sources(show, episode, {}, tmp_path, manual=True)
    return ranked, errors


def test_off_review_uses_the_same_auto_range_as_the_queued_download(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    monkeypatch.setattr(worker_config, "video", {"range_priority": ["SDR", "HDR10"]})
    listed = manifest(HDR10, SDR)

    downloaded, params = downloaded_result(monkeypatch, caplog, listed, {})
    ranked, errors = off_review(monkeypatch, tmp_path, listed)

    assert downloaded["video"] == ["sdr"]
    assert params["range_priority"] == ["SDR", "HDR10"]
    assert not errors
    assert ranked[0]["review"]["video"]["range"] == "SDR"


def test_off_review_rejects_a_manifest_the_default_download_cannot_select(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    monkeypatch.setattr(worker_config, "video", {})
    listed = manifest(HDR10)

    downloaded, _ = downloaded_result(monkeypatch, caplog, listed, {})
    ranked, errors = off_review(monkeypatch, tmp_path, listed)

    assert downloaded == 1
    assert "There's no SDR Video Track" in caplog.text
    assert not ranked
    assert "No acceptable video" in str(errors[0][2])


def test_off_review_stamp_changes_when_the_effective_range_priority_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    listed = manifest(HDR10, SDR)
    monkeypatch.setattr(worker_config, "video", {"range_priority": ["SDR", "HDR10"]})
    first, first_errors = off_review(monkeypatch, tmp_path, listed)
    monkeypatch.setattr(worker_config, "video", {"range_priority": ["HDR10", "SDR"]})
    second, second_errors = off_review(monkeypatch, tmp_path, listed)

    assert not first_errors and not second_errors
    assert first[0]["review"]["video"]["range"] == "SDR"
    assert second[0]["review"]["video"]["range"] == "HDR10"
    assert first[0]["review"]["stamp"] != second[0]["review"]["stamp"]
