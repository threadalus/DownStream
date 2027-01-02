from __future__ import annotations

import copy
import logging
from pathlib import Path
from typing import Any

import pytest
import requests

from downstream.downloader.commands.dl import apply_run_config, dl
from downstream.downloader.core.api import service_options
from downstream.downloader.core.api.download_manager import plan_keys
from downstream.downloader.core.api.job_admission import job_spec
from downstream.downloader.core.api.job_preview import job_preview
from downstream.downloader.core.config import config as worker_config
from downstream.downloader.core.engine import EmbeddedEngine
from downstream.downloader.core.engine.sync_adapter import SyncEngine
from downstream.downloader.core.run_plan import api_plan
from downstream.downloader.core.titles import Episode, Series
from downstream.downloader.core.tracks import Tracks
from downstream.downloader.core.wire import apply_service_track_data, build_tracks
from downstream.web import profiles, sync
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
    service = (
        ListedService(listed, number)
        if listed is not None
        else service_options.instantiate_service(ctx, StandIn, job.title_id)
    )
    return harness.run(monkeypatch, caplog, {}, service=service, **ctx.params)


def preview_part(listed, service, title_id, options):
    part = copy.deepcopy(listed)
    for kind in ("video", "audio", "subtitles"):
        for index, track in enumerate(part.get(kind, [])):
            track.setdefault("id", f"{kind}-{index}")
            track.setdefault("language", "en")
    source = ListedService(part, 1)
    title = source.get_titles()[0]
    preview = job_preview(options, service, title_id, None)
    assert preview is not None
    return {**part, **preview.selected(title, source.get_tracks(title), source)}


def off_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, listed: dict[str, list[dict[str, Any]]] | None, **options: Any
) -> tuple[list[dict], list]:
    show = {"ladder": "off", "sources": [{"service": options.get("service", "NF"), "title": "show"}]}
    episode = {"seasonNumber": 1, "episodeNumber": 1}
    request = {"service": "NF", "title_id": "show", "wanted": ["S01E01"], **options}
    engine = SyncEngine(EmbeddedEngine()) if listed is None else None
    monkeypatch.setattr(sync, "resolve_worker", lambda *args, **kwargs: ("", engine))
    monkeypatch.setattr(sync, "wrong_number", lambda *args, **kwargs: None)
    monkeypatch.setattr(sync, "download_request", lambda page, config, wanted, *args: {**request, "wanted": [wanted]})
    if listed is not None:
        part = listed if "video_options" in listed else preview_part(listed, "NF", "show", options)
        monkeypatch.setattr(sync, "list_tracks", lambda *args, **kwargs: copy.deepcopy([part]))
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


@pytest.fixture
def catalogue(adapter, monkeypatch):
    listings = {"show": [HDR10, SDR]}

    def service(parent, module, title, *args):
        instance = adapter(parent)
        instance.listing = title
        return instance

    def get_titles(self):
        return Series([Episode(id_="ep-1", service=StandIn, title="Show", season=1, number=1, language="en")])

    def get_tracks(self, title):
        tracks = build_tracks(manifest(*listings[self.listing]))
        tracks.select_video(lambda video: video.range in self.track_request.ranges)
        return tracks

    monkeypatch.setattr(service_options, "instantiate_service", service)
    monkeypatch.setattr(StandIn, "get_titles", get_titles)
    monkeypatch.setattr(StandIn, "get_tracks", get_tracks)
    for section in ("video", "audio", "serve", "services"):
        monkeypatch.setattr(worker_config, section, {})
    return listings


@pytest.mark.parametrize("adapter", ["NF"], indirect=True)
@pytest.mark.parametrize("setting", ["default", "priority", "serve", "service", "series"])
def test_off_review_when_the_service_only_lists_requested_ranges(monkeypatch, tmp_path, caplog, catalogue, setting):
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


@pytest.mark.parametrize("adapter", ["NF"], indirect=True)
@pytest.mark.parametrize("setting", ["quality", "vcodec", "worst"])
def test_off_review_uses_worker_defaults_without_priorities(monkeypatch, tmp_path, caplog, catalogue, setting):
    low = {**LOW, "codec": "HEVC"} if setting == "vcodec" else LOW
    catalogue["show"] = [SDR, low]
    if setting == "vcodec":
        worker_config.services["NF"] = {"dl": {"vcodec": ["HEVC"]}}
    else:
        worker_config.serve[setting] = [720] if setting == "quality" else True

    downloaded = downloaded_result(monkeypatch, caplog, None, {})
    ranked, errors = off_review(monkeypatch, tmp_path, None)

    assert downloaded["video"] == ["low"]
    assert not errors
    shown = ranked[0]["review"]["video"]
    assert (shown["height"], shown["codec"]) == (720, low["codec"])


@pytest.mark.parametrize("adapter", ["NF"], indirect=True)
def test_off_stamp_changes_when_the_worker_changes_quality(monkeypatch, tmp_path, caplog, catalogue):
    catalogue["show"] = [SDR, LOW]
    worker_config.serve["quality"] = [720]
    assert downloaded_result(monkeypatch, caplog, None, {})["video"] == ["low"]
    first, first_errors = off_review(monkeypatch, tmp_path, None)
    worker_config.serve["quality"] = [1080]
    assert downloaded_result(monkeypatch, caplog, None, {})["video"] == ["sdr"]
    second, second_errors = off_review(monkeypatch, tmp_path, None)

    assert not first_errors and not second_errors
    assert first[0]["review"]["stamp"] != second[0]["review"]["stamp"]


@pytest.mark.parametrize("adapter", ["NF"], indirect=True)
def test_automatic_ranks_off_sources_by_the_video_that_downloads(monkeypatch, tmp_path, caplog, catalogue):
    catalogue["show"] = [{**HDR10, "height": 2160, "width": 3840}, LOW]
    catalogue["other"] = [SDR]
    catalogue["profiled"] = [LOW]
    show = {
        "sources": [
            {"service": "ATVP", "title": "profiled"},
            {"service": "NF", "title": "show"},
            {"service": "AMZN", "title": "other"},
        ]
    }
    config = {
        **profiles.templates(),
        "service_defaults": {
            "ATVP": {"ladder": "1080p Quality HDR"},
            "NF": {"ladder": "off"},
            "AMZN": {"ladder": "off"},
        },
    }
    episode = {"seasonNumber": 1, "episodeNumber": 1}
    engine = SyncEngine(EmbeddedEngine())

    def request(page, config, wanted, *args):
        return {"service": page["service"], "title_id": page["title"], "wanted": [wanted]}

    monkeypatch.setattr(sync, "resolve_worker", lambda *a, **kw: ("", engine))
    monkeypatch.setattr(sync, "wrong_number", lambda *args: None)
    monkeypatch.setattr(sync, "download_request", request)
    assert downloaded_result(monkeypatch, caplog, None, {})["video"] == ["low"]
    second = downloaded_result(monkeypatch, caplog, None, {"service": "AMZN", "title_id": "other"})
    assert second["video"] == ["sdr"]
    assert sync.episode_profiles(show, config, 1)
    ranked, errors, *_ = sync._probe_and_rank_episode_sources(show, episode, config, tmp_path, manual=True)

    assert [page["service"] for page, _, _ in errors] == ["ATVP"]
    assert [(c["service"], c["review"]["video"]["height"]) for c in ranked] == [("AMZN", 1080), ("NF", 720)]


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
        "DownStream found no acceptable video for one or more parts. Check your download settings or choose another source."
    )


def test_off_review_with_no_video_accepts_a_part_with_only_audio(monkeypatch, tmp_path):
    ranked, errors = off_review(monkeypatch, tmp_path, manifest(), no_video=True)

    assert not errors
    (candidate,) = ranked
    assert candidate["review"]["service"] == "NF"
    assert candidate["review"]["video"] is None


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
    listed["download_video_ids"] = ["sdr"]
    first, first_errors = off_review(monkeypatch, tmp_path, listed)
    listed["download_video_ids"] = ["hdr10"]
    second, second_errors = off_review(monkeypatch, tmp_path, listed)

    assert not first_errors and not second_errors
    assert first[0]["review"]["video"]["range"] == "SDR"
    assert second[0]["review"]["video"]["range"] == "HDR10"
    assert first[0]["review"]["stamp"] != second[0]["review"]["stamp"]


@pytest.mark.parametrize(
    "problem", ["bad priority", "bad selection", "missing selection", "duplicate part", "missing second part settings"]
)
def test_bad_worker_video_options_do_not_hide_another_listing(monkeypatch, tmp_path, problem):
    show = {"ladder": "off", "sources": [{"service": tag, "title": "show"} for tag in ("NF", "AMZN")]}
    episode = {"seasonNumber": 1, "episodeNumber": 1}

    def listed(page, *args, **kwargs):
        part = preview_part(manifest(SDR), page["service"], "show", {})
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
                part["download_video_ids"] = {"first": "sdr"}
            elif problem == "missing selection":
                part["selected"] = {"video": part.pop("download_video_ids")}
            elif problem == "duplicate part":
                part["title"] = {"part": 1}
                return [part, copy.deepcopy(part)]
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
    assert str(error) == "DownStream could not verify the remote video. Update the worker or choose another source."


def test_off_review_does_not_blame_the_worker_for_one_unverified_part():
    parts = [{**preview_part(manifest(SDR), "NF", "show", {}), "title": {"part": n}} for n in (1, 2)]
    del parts[1]["download_video_ids"]
    with pytest.raises(sync.ReviewError) as partial:
        sync._off_review_parts(parts, True)
    assert str(partial.value) == sync.REVIEW_UNVERIFIED
    del parts[0]["download_video_ids"]
    with pytest.raises(sync.ReviewError) as none:
        sync._off_review_parts(parts, True)
    assert str(none.value) == sync.REMOTE_TRACKS_UNVERIFIED


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
@pytest.mark.parametrize("priority", [[], ["HDR10", "SDR"]])
def test_off_review_retries_a_refused_listing_with_the_download_filters(
    monkeypatch, tmp_path, caplog, catalogue, priority
):
    from downstream.services.AMZN import AMZN

    original = StandIn.get_tracks

    def sdr_only(self, title):
        AMZN._streaming_technology(self)
        return original(self, title)

    monkeypatch.setattr(StandIn, "get_tracks", sdr_only)
    worker_config.video["range_priority"] = priority
    if priority:
        with pytest.raises(ValueError, match="SDR video only"):
            downloaded_result(monkeypatch, caplog, None, {"service": "AMZN"})
    else:
        assert downloaded_result(monkeypatch, caplog, None, {"service": "AMZN"})["video"] == ["sdr"]
    ranked, errors = off_review(monkeypatch, tmp_path, None, service="AMZN")
    if priority:
        assert not ranked
        assert (
            str(errors[0][2])
            == "DownStream could not verify the requested video. Check your download settings or choose another source."
        )
    else:
        assert not errors
        assert ranked[0]["review"]["video"]["range"] == "SDR"


@pytest.mark.parametrize("adapter", ["NF"], indirect=True)
def test_off_review_uses_the_worker_pick_for_the_alternate_episode(monkeypatch, tmp_path, catalogue):
    catalogue["show"] = [SDR, LOW]
    worker_config.serve["quality"] = [720]
    monkeypatch.setattr(
        StandIn,
        "get_titles",
        lambda self: Series([Episode(id_="ep-2", service=StandIn, title="Show", season=1, number=2, language="en")]),
    )
    monkeypatch.setattr(sync, "find_by_title", lambda *a: {})
    monkeypatch.setattr(sync, "by_title", lambda *a: {"service": "S01E02", "match": "title"})
    ranked, errors = off_review(monkeypatch, tmp_path, None)
    assert not errors
    assert ranked[0]["service_sxxeyy"] == "S01E02"
    assert ranked[0]["review"]["video"]["height"] == 720


def test_preview_reports_the_source_with_no_episode_after_its_offset(tmp_path, monkeypatch):
    from tests.web.test_multi_service_sync import _episode, _reload

    engine, web = _reload(tmp_path, monkeypatch)
    show = {"sources": [{"service": "NF", "title": "show", "episode_offset": -1}]}
    report = web.profile_episode(show, _episode(101, 1, 1), {}, engine.current_coordinator())
    assert not report["matches"]
    assert report["failures"] == [
        {"service": "NF", "reason": "Episode unavailable. Choose another source or check the episode numbering."}
    ]


def test_off_review_keeps_unexpected_details_in_the_log(monkeypatch, tmp_path, caplog):
    def broken(*args, **kwargs):
        raise TypeError("'int' object is not iterable")

    monkeypatch.setattr(sync, "_unscored_review", broken)
    ranked, errors = off_review(monkeypatch, tmp_path, manifest(SDR))
    assert not ranked
    assert (
        str(errors[0][2])
        == "DownStream could not verify the requested video. Check your download settings or choose another source."
    )
    assert "'int' object is not iterable" in caplog.text


@pytest.mark.parametrize(
    "failure", [KeyError, TypeError, OSError, requests.RequestException, "cancelled", "replacement"]
)
def test_off_recheck_failure_stops_only_the_affected_episode(tmp_path, monkeypatch, failure):
    from tests.web.test_multi_service_sync import _episode, _reload, _stub_sync_runtime

    engine, web = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(engine, tmp_path, monkeypatch)
    show = {"service": "NF", "title": "show", "ladder": "off", "file_name": "FBI"}
    config = {"series": {349464: show}}
    episodes = [_episode(n, 1, n) for n in (1, 2)]
    starts = []
    part = {
        **manifest(SDR),
        "download_video_ids": ["sdr"],
        "download_tracks": {"video": ["sdr"], "audio": ["a"], "subtitles": []},
        "video_options": {"range": ["SDR"], "range_priority": [], "range_fallback": False, "vcodec_priority": []},
    }
    monkeypatch.setattr(engine, "list_tracks", lambda *a, **kw: [part])
    monkeypatch.setattr(engine, "wrong_number", lambda *a: None)
    stamps = {
        str(ep["id"]): web.profile_episode(show, ep, config, engine.current_coordinator())["matches"][0]["stamp"]
        for ep in episodes
    }
    review = engine._unscored_review

    def recheck(page, request, *args, **kwargs):
        if request["wanted"] == ["S01E01"]:
            if failure == "replacement":
                changed = {**part, "download_tracks": {**part["download_tracks"], "audio": ["new"]}}
                return review(page, request, None, [changed], **kwargs)
            if failure == "cancelled":
                raise engine.JobFailed("Stopped", "cancelled")
            raise failure("unusable video data")
        return review(page, request, *args, **kwargs)

    def start(request, run, **kwargs):
        assert request["reviewed_tracks"] == {"0": part["download_tracks"]}
        starts.append(request["wanted"])
        folder = Path(request["output_dir"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "FBI.S01E02.mkv").write_bytes(b"video")

    monkeypatch.setattr(engine, "_unscored_review", recheck)
    monkeypatch.setattr(engine, "run_job_retrying", start)
    engine.run_episodes(
        config, {}, episodes, manual=True, replace=False, kind="manual", extra={"profile_stamps": stamps}
    )
    failed = next(card for card in engine.list_run_cards() if card["episodeId"] == 1)
    assert starts == [["S01E02"]]
    if failure == "cancelled":
        assert failed["outcome"] == "stopped"
        return
    assert failed["outcome"] == "failed"
    if failure == "replacement":
        assert "Review this download again" in str(failed)
        return
    assert (
        "DownStream could not verify the requested video. Check your download settings or choose another source."
        in str(failed)
    )
    assert "unusable video data" not in str(failed)


def test_queued_review_rejects_a_missing_pin_instead_of_picking_another_video(monkeypatch, caplog):
    request = {"reviewed_video_ids": {"0": ["sdr"]}}
    assert downloaded_result(monkeypatch, caplog, manifest(LOW), request) == 1


def test_queued_review_accepts_only_the_same_hls_rendition_after_renewal(monkeypatch, caplog):
    from downstream.downloader.core.wire import reviewed_video_id, serialize_video_track

    first = {**SDR, "descriptor": "HLS"}
    reviewed = serialize_video_track(build_tracks(manifest(first)).videos[0])
    request = {"reviewed_video_ids": {"0": [reviewed_video_id(reviewed)]}}
    renewed = {**first, "id": "renewed"}
    assert downloaded_result(monkeypatch, caplog, manifest(renewed), request)["video"] == ["renewed"]
    changed = {**renewed, "bitrate": 4800}
    assert downloaded_result(monkeypatch, caplog, manifest(changed), request) == 1
    assert downloaded_result(monkeypatch, caplog, manifest(first, renewed), request) == 1


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize("mode", ["profile", "profile-ids", "ladder", "off", "hls"])
def test_review_queued_before_upgrade(tmp_path, monkeypatch, mode, multi, changed):
    from downstream.downloader.core.wire import reviewed_video_id, serialize_video_track
    from tests.web.test_multi_service_sync import _episode, _reload, _stub_sync_runtime
    from tests.web.test_profile_audio_filters import ENGLISH, ListedService, config_for, part

    sync, _ = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    page = {"service": "NF", "title": "show"}
    show = {"sources": [page, {"service": "AA", "title": "other"}]} if multi else page
    ladder = "1080p Quality HDR" if mode.startswith("profile") else ("off" if mode == "hls" else mode)
    show = {**show, "file_name": "FBI", "ladder": ladder}
    config = {**config_for(), "series": {349464: show}}
    config["quality_ladders"].append({"name": "ladder", "steps": [{"codec": "HEVC", "range": "HDR10", "min": 1080}]})
    listed = preview_part(ListedService(part(ENGLISH)).listed, "NF", "show", {"range": ["HDR10"]})
    if mode == "profile-ids":
        listed["video"].append({**listed["video"][0], "height": 480, "width": 854, "id": "low"})
    if mode == "hls":
        listed["video"][0]["descriptor"] = "HLS"
        listed["video"][0] = serialize_video_track(build_tracks(listed).videos[0])
        listed["video"][0]["id"] = "renewed"
        listed["download_video_ids"] = ["renewed"]
    monkeypatch.setattr(sync, "list_tracks", lambda page, *a, **kw: [listed] if page["service"] == "NF" else [])
    monkeypatch.setattr(sync, "wrong_number", lambda *a: None)
    ep = _episode(1, 1, 1)
    starts = []

    def start(request, run, **kwargs):
        starts.append(request)
        folder = Path(request["output_dir"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "FBI.S01E01.mkv").write_bytes(b"video")

    monkeypatch.setattr(sync, "run_job_retrying", start)
    # Saved by main (09559af96) and the first per-part review (64cd8ccc5).
    stamp = {
        "profile": "6d068136b257a6cfc49837ea82272fb2bff8cbf3b621300e7ebdc917b5a86c55",
        "profile-ids": "cd7b1c1424d13295f8bfb164cbb70e3a6a9d4eff16c1e78d7933577ee9805b96",
        "ladder": "c9a0e79626df877b210cce3cdf1134d1c408ef2951f8a41a719a4206ae6c5aa4",
        "off": "fdc0fbd9fdcac493b6f993acc3605c1c73ed0ef28885cc17bf362cfe5d9249c1",
        "hls": "4eb8963c622193605a0bb32aa5b4d7d0dec54dc921200b9533286f3393424ac9",
    }[mode]
    if changed:
        listed["video"][0]["bitrate"] += 100
    extra = {"profile_stamps": {"1": [stamp] if multi else stamp}}
    sync.run_episodes(config, {}, [ep], manual=True, replace=False, kind="manual", extra=extra)
    if changed:
        assert not starts
        assert "Review this download again" in str(sync.list_run_cards())
        return
    assert [request["wanted"] for request in starts] == [["S01E01"]], sync.list_run_cards()
    if mode == "profile-ids":
        assert starts[0]["reviewed_tracks"] == {"0": listed["download_tracks"]}
    else:
        assert "reviewed_tracks" not in starts[0]
    if ladder == "off":
        assert starts[0]["reviewed_video_ids"] == {"0": [reviewed_video_id(listed["video"][0])]}


def test_unscored_stamp_distinguishes_part_numbers():
    def stamp(number):
        listed = {**manifest(SDR), "title": {"part": number}}
        return sync.unscored_stamp({"service": "NF", "title": "show"}, {"wanted": ["S01E01"]}, None, [listed], {})

    assert stamp(1) != stamp(2)


def test_unscored_stamp_survives_reordering_parts_tracks_and_picks():
    def stamp(parts):
        return sync.unscored_stamp({"service": "NF", "title": "show"}, {"wanted": ["S01E01"]}, None, parts, {})

    parts = [{**manifest(SDR, LOW), "title": {"part": n}, "download_tracks": {"video": ["sdr", "low"]}} for n in (1, 2)]
    original = stamp(parts)
    parts.reverse()
    parts[0]["video"].reverse()
    parts[0]["download_tracks"]["video"].reverse()
    assert stamp(parts) == original
