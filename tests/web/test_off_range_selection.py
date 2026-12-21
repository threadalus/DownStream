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
from downstream.downloader.core.engine import EmbeddedEngine
from downstream.downloader.core.engine.sync_adapter import SyncEngine
from downstream.downloader.core.run_plan import api_plan
from downstream.downloader.core.titles import Episode, Series
from downstream.downloader.core.tracks import Tracks
from downstream.downloader.core.wire import apply_service_track_data, build_tracks
from downstream.web import sync
from tests.downloader.lang_selection import test_kind_only_selection as harness
from tests.web.test_refused_filters import StandIn, adapter as adapter


class ListedService(harness.FakeService):
    def __init__(self, listed: dict[str, list[dict[str, Any]]], number: int) -> None:
        super().__init__({1: {}})
        self.listed = listed
        self.number = number

    def get_titles(self) -> Series:
        return Series(
            [Episode(id_="ep-1", service=type(self), title="Show", season=1, number=self.number, language="en")]
        )

    def get_tracks(self, title: Episode) -> Tracks:
        tracks = build_tracks(copy.deepcopy(self.listed))
        apply_service_track_data(tracks, self.listed)
        return tracks


def manifest(*videos: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    return {
        "video": [{"language": "en", **video} for video in videos],
        "audio": [{"id": "a", "language": "en", "codec": "EC3", "channels": "5.1", "bitrate": 640}],
        "subtitles": [],
    }


HDR10 = {"id": "hdr10", "height": 1080, "width": 1920, "codec": "HEVC", "range": "HDR10", "bitrate": 8000}
SDR = {"id": "sdr", "height": 1080, "width": 1920, "codec": "AVC", "range": "SDR", "bitrate": 5000}
DV = {**HDR10, "id": "dv", "range": "DV"}
COMPATIBLE = {**HDR10, "id": "compatible", "dv_compatible_bitstream": True, "hdr10plus": True}
LOW = {**SDR, "id": "low", "height": 720, "width": 1280, "bitrate": 2000}


def downloaded_result(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    listed: dict[str, list[dict[str, Any]]] | None,
    request: dict[str, Any],
) -> dict[str, list[str]] | int:
    job = job_spec({"service": "NF", "title_id": "show", "wanted": ["S01E01"], **request}, None, None)
    plan = api_plan(job.params, plan_keys(job.params))
    ctx = plan.context(dl.cli, job.service)
    apply_run_config(ctx, job.service, logging.getLogger("download"))
    number = int(request.get("wanted", ["S01E01"])[0].split("E")[1])
    service = ListedService(listed, number) if listed is not None else StandIn(ctx)
    return harness.run(monkeypatch, caplog, {}, service=service, **ctx.params)


def off_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, listed: dict[str, list[dict[str, Any]]] | None, **options: Any
) -> tuple[list[dict], list]:
    show = {"ladder": "off", "sources": [{"service": "NF", "title": "show"}]}
    episode = {"seasonNumber": 1, "episodeNumber": 1}
    request = {"service": "NF", "title_id": "show", "wanted": ["S01E01"], **options}
    engine = SyncEngine(EmbeddedEngine()) if listed is None else None
    monkeypatch.setattr(sync, "resolve_worker", lambda *args, **kwargs: ("", engine))
    monkeypatch.setattr(sync, "wrong_number", lambda *args, **kwargs: None)
    monkeypatch.setattr(sync, "download_request", lambda *args, **kwargs: dict(request))
    if listed is not None:
        monkeypatch.setattr(sync, "list_tracks", lambda *args, **kwargs: copy.deepcopy([listed]))
    ranked, errors, *_ = sync._probe_and_rank_episode_sources(show, episode, {}, tmp_path, manual=True)
    return ranked, errors


@pytest.mark.parametrize(
    ("video_config", "videos", "options", "expected"),
    [
        ({}, [HDR10, SDR], {}, SDR),
        ({"range_priority": ["SDR", "HDR10"]}, [HDR10, SDR], {}, SDR),
        ({"range_priority": ["SDR", "HDR10"]}, [DV], {}, DV),
        ({"range_priority": ["DV+HDR10+", "SDR"]}, [{**DV, "hdr10plus": True}, SDR], {}, DV),
        ({"range_priority": ["HDR10", "SDR"]}, [HDR10, SDR], {"range": None}, HDR10),
        ({"codec_priority": ["AVC"]}, [{**SDR, "codec": "HEVC", "bitrate": 8000, "id": "hevc"}, SDR], {}, SDR),
        ({"range_priority": ["DV+HDR10+", "SDR"]}, [{**SDR, "bitrate": 9000}, COMPATIBLE], {}, COMPATIBLE),
        ({}, [SDR, LOW], {"worst": True}, LOW),
    ],
    ids=[
        "default",
        "sdr-first",
        "unlisted-fallback",
        "dv-base",
        "null-range",
        "codec-priority",
        "compatible-fallback",
        "worst",
    ],
)
def test_off_review_uses_the_same_video_as_the_queued_download(
    monkeypatch, caplog, tmp_path, video_config, videos, options, expected
) -> None:
    monkeypatch.setattr(worker_config, "video", video_config)
    listed = manifest(*videos)

    downloaded = downloaded_result(monkeypatch, caplog, listed, options)
    ranked, errors = off_review(monkeypatch, tmp_path, listed, **options)

    assert downloaded["video"] == [expected["id"]]
    assert not errors
    shown = ranked[0]["review"]["video"]
    assert (shown["range"], shown["codec"], shown["bitrate"]) == (
        expected["range"],
        expected["codec"],
        expected["bitrate"],
    )


@pytest.mark.usefixtures("adapter")
@pytest.mark.parametrize("adapter", ["NF"], indirect=True)
@pytest.mark.parametrize("setting", ["default", "priority", "serve", "service", "series"])
def test_off_review_when_the_service_only_lists_requested_ranges(monkeypatch, tmp_path, caplog, setting):
    def get_titles(self):
        return Series([Episode(id_="ep-1", service=StandIn, title="Show", season=1, number=1, language="en")])

    def get_tracks(self, title):
        tracks = build_tracks(manifest(HDR10, SDR))
        tracks.select_video(lambda video: video.range in self.track_request.ranges)
        return tracks

    monkeypatch.setattr(StandIn, "get_titles", get_titles)
    monkeypatch.setattr(StandIn, "get_tracks", get_tracks)
    monkeypatch.setattr(worker_config, "video", {"range_priority": ["HDR10", "SDR"]} if setting == "priority" else {})
    monkeypatch.setattr(worker_config, "serve", {"range": ["HDR10"]} if setting == "serve" else {})
    monkeypatch.setattr(worker_config, "services", {"NF": {"dl": {"range": ["HDR10"]}}} if setting == "service" else {})
    options = {"range": ["HDR10"]} if setting == "series" else {}
    expected = SDR if setting == "default" else HDR10

    downloaded = downloaded_result(monkeypatch, caplog, None, options)
    ranked, errors = off_review(monkeypatch, tmp_path, None, **options)

    assert downloaded["video"] == [expected["id"]]
    assert not errors
    assert ranked[0]["review"]["video"]["range"] == expected["range"]


def test_off_review_honours_explicit_range_over_service_and_server_defaults(monkeypatch, caplog, tmp_path):
    monkeypatch.setattr(worker_config, "serve", {"range": ["HDR10"]})
    monkeypatch.setattr(worker_config, "services", {"NF": {"dl": {"range": ["SDR"]}}})
    listed = manifest(HDR10, SDR, DV)
    downloaded = downloaded_result(monkeypatch, caplog, listed, {"range": ["DV"]})
    ranked, errors = off_review(monkeypatch, tmp_path, listed, range=["DV"])

    assert downloaded["video"] == ["dv"]
    assert not errors
    assert ranked[0]["review"]["video"]["range"] == "DV"


def test_off_review_rejects_a_manifest_the_default_download_cannot_select(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    monkeypatch.setattr(worker_config, "video", {})
    listed = manifest(HDR10)

    downloaded = downloaded_result(monkeypatch, caplog, listed, {})
    ranked, errors = off_review(monkeypatch, tmp_path, listed)

    assert downloaded == 1
    assert "There's no SDR Video Track" in caplog.text
    assert not ranked
    assert str(errors[0][2]) == (
        "No acceptable video matched your download settings for one or more parts. Choose another source."
    )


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


def test_off_review_rejects_a_changed_worker_pick_on_the_same_listing(monkeypatch, tmp_path):
    listed = manifest(HDR10, SDR)
    listed["video_options"] = {
        "range": ["SDR", "HDR10"],
        "range_priority": [],
        "range_fallback": False,
        "vcodec_priority": [],
    }
    listed["selected"] = {"video": ["sdr"]}
    first, first_errors = off_review(monkeypatch, tmp_path, listed)
    listed["selected"] = {"video": ["hdr10"]}
    second, second_errors = off_review(monkeypatch, tmp_path, listed)

    assert not first_errors and not second_errors
    assert first[0]["review"]["video"]["range"] == "SDR"
    assert second[0]["review"]["video"]["range"] == "HDR10"
    assert first[0]["review"]["stamp"] != second[0]["review"]["stamp"]


@pytest.mark.parametrize("problem", ["bad priority", "bad selection", "missing second part settings"])
def test_bad_worker_video_options_do_not_hide_another_listing(monkeypatch, tmp_path, problem):
    show = {"ladder": "off", "sources": [{"service": tag, "title": "show"} for tag in ("NF", "AMZN")]}
    episode = {"seasonNumber": 1, "episodeNumber": 1}

    def listed(page, *args, **kwargs):
        part = manifest(SDR)
        if page["service"] == "NF":
            part["video_options"] = {
                "range": ["SDR"],
                "range_priority": ["SDR"],
                "range_fallback": True,
                "vcodec_priority": [],
            }
            if problem == "bad priority":
                part["video_options"]["range_priority"] = 1
            elif problem == "bad selection":
                part["selected"] = {"video": {"first": "sdr"}}
            else:
                return [part, manifest(SDR)]
        return [part]

    def request(page, config, wanted, *args):
        return {"service": page["service"], "title_id": "show", "wanted": [wanted]}

    monkeypatch.setattr(sync, "resolve_worker", lambda tag, *a, **kw: ("worker" if tag == "NF" else "", None))
    monkeypatch.setattr(sync, "seen_by_worker", lambda *args: str(tmp_path))
    monkeypatch.setattr(sync, "wrong_number", lambda *args: None)
    monkeypatch.setattr(sync, "download_request", request)
    monkeypatch.setattr(sync, "list_tracks", listed)
    ranked, errors, *_ = sync._probe_and_rank_episode_sources(show, episode, {}, tmp_path, manual=True)
    assert [item["service"] for item in ranked] == ["AMZN"]
    ((source, _, error),) = errors
    assert source["service"] == "NF"
    assert str(error) == "Cannot verify remote tracks. Choose another source or turn off remote downloading."
