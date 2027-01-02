"""Run queued choices through admission and the downloader, stopping before transfer."""

import logging

import pytest

from downstream.downloader.commands.dl import apply_run_config, dl
from downstream.downloader.core.api.download_manager import plan_keys
from downstream.downloader.core.api.job_admission import job_spec
from downstream.downloader.core.config import config
from downstream.downloader.core.run_plan import api_plan
from tests.downloader.lang_selection import test_kind_only_selection as harness
from tests.web.test_profile_audio_filters import ENGLISH, ListedService, part

REQUEST = {"service": "NF", "title_id": "show", "a_lang": ["en"], "range": ["HDR10"]}


def worker(monkeypatch, caplog, request, listed):
    job = job_spec(request, None, None)
    ctx = api_plan(job.params, plan_keys(job.params)).context(dl.cli, job.service)
    apply_run_config(ctx, job.service, logging.getLogger("download"))
    service = ListedService(listed)
    service.listed = listed
    ids = harness.run(monkeypatch, caplog, {}, service=service, **ctx.params)
    return {kind: sorted(tracks) for kind, tracks in ids.items()} if isinstance(ids, dict) else ids


@pytest.mark.parametrize("source", ["serve", "service"])
@pytest.mark.parametrize(
    "defaults,video,subtitles",
    [
        ({"no_video": True}, [], ["s0"]),
        ({"no_subs": True}, ["v0"], []),
        ({"forced_subs": True}, ["v0"], ["s0", "s1"]),
        ({"forced_subs_only": True}, ["v0"], ["s1"]),
        ({"forced_s_lang": ["en"]}, ["v0"], ["s0", "s1"]),
    ],
)
def test_profile_keeps_video_and_subtitles(monkeypatch, caplog, source, defaults, video, subtitles):
    monkeypatch.setattr(config, "serve", defaults if source == "serve" else {})
    monkeypatch.setattr(config, "services", {"NF": {"dl": defaults}} if source == "service" else {})
    listed = ListedService(part(ENGLISH)).listed
    listed["subtitles"].append({"id": "s1", "language": "en", "codec": "WebVTT", "forced": True})
    plain = worker(monkeypatch, caplog, REQUEST, listed)
    assert plain == {"video": video, "audio": ["a0"], "subs": subtitles}
    for flags, subs in [({}, ["s0"]), ({"forced_subs": True}, ["s0", "s1"]), ({"forced_subs_only": True}, ["s1"])]:
        request = profile_job([listed], **flags)
        if not flags:
            key = next(iter(defaults))
            assert not job_spec(request, None, None).params[key]
        assert worker(monkeypatch, caplog, request, listed) == {"video": ["v0"], "audio": ["a0"], "subs": subs}


def profile_job(listed, *, automatic=False, **flags):
    from downstream.web import profiles, sync
    from tests.web.test_off_range_selection import preview_part
    from tests.web.test_profile_audio_filters import ladder_for

    request = {**REQUEST, **flags}
    ladder = ladder_for()
    stamp = profiles.select(ladder, "NF", listed, request).public("show")["stamp"]

    sync.apply_ladder_tracks(
        {"service": "NF"} if automatic else {"service": "NF", "_profile_stamp": stamp},
        request,
        ladder,
        listed,
        preview=lambda params: [preview_part(p, "NF", "show", params) for p in listed],
    )
    return request


@pytest.mark.parametrize("kind", ["video", "audio", "subtitles"])
def test_worker_refuses_replacements_on_retry(monkeypatch, caplog, kind):
    from downstream.downloader.core.api.job_admission import resubmission

    listed = ListedService(part(ENGLISH)).listed
    request = profile_job([listed])
    assert worker(monkeypatch, caplog, request, listed) == {"video": ["v0"], "audio": ["a0"], "subs": ["s0"]}
    job = job_spec(request, None, None)
    retry = resubmission(job.service, job.title_id, job.params)
    listed[kind][0]["id"] = "replacement"
    assert worker(monkeypatch, caplog, retry, listed) == 1
    assert "Review this download again" in caplog.text


@pytest.mark.parametrize(
    "flag,expected",
    [
        ("audio_only", {"video": [], "audio": ["a0"], "subs": []}),
        ("video_only", {"video": ["v0"], "audio": [], "subs": []}),
        ("chapters_only", {"video": [], "audio": [], "subs": []}),
        ("subs_only", {"video": [], "audio": [], "subs": ["s0"]}),
    ],
)
def test_profile_honours_kind_only(monkeypatch, caplog, flag, expected):
    from downstream.downloader.core.tracks import Chapter, Chapters

    monkeypatch.setattr(harness.FakeService, "get_chapters", lambda self, title: Chapters([Chapter(0)]))
    listed = ListedService(part(ENGLISH)).listed
    request = profile_job([listed], **{flag: True})
    assert request["reviewed_tracks"]["0"] == {
        "video": expected["video"],
        "audio": expected["audio"],
        "subtitles": expected["subs"],
    }
    assert worker(monkeypatch, caplog, request, listed) == expected


def test_review_detects_replacement_before_submission():
    from downstream.web import profiles, sync
    from tests.web.test_profile_audio_filters import ladder_for

    listed = ListedService(part(ENGLISH)).listed
    stamp = profiles.select(ladder_for(), "NF", [listed], REQUEST).public("show")["stamp"]
    request = dict(REQUEST)
    sync.apply_ladder_tracks({"service": "NF", "_profile_stamp": stamp}, request, ladder_for(), [listed])
    assert "reviewed_tracks" not in request
    listed["audio"][0]["id"] = "replacement"
    with pytest.raises(ValueError, match="Selected tracks changed"):
        sync.apply_ladder_tracks({"service": "NF", "_profile_stamp": stamp}, dict(REQUEST), ladder_for(), [listed])


def test_enriched_profile_keeps_its_filters_without_a_worker_preview(monkeypatch, caplog):
    from tests.web import test_off_range_selection as off

    def without_preview(listed, service, title_id, options):
        assert off.job_preview(options, service, title_id, None) is None
        return listed

    monkeypatch.setattr(off, "preview_part", without_preview)
    listed = ListedService(part(ENGLISH)).listed
    request = profile_job([listed], enrich=True, anilist_id="21")
    assert request["enrich"] and "reviewed_tracks" not in request
    assert worker(monkeypatch, caplog, request, listed) == {"video": ["v0"], "audio": ["a0"], "subs": ["s0"]}


def test_reviewed_parts_cannot_be_swapped_or_omitted(monkeypatch, caplog):
    from copy import deepcopy

    first = ListedService(part(ENGLISH)).listed
    second = deepcopy(first)
    first["title"] = {"part": 1}
    second["title"] = {"part": 2}
    for kind in ("video", "audio", "subtitles"):
        second[kind][0]["id"] += "b"
    request = profile_job([first, second])
    assert request["reviewed_tracks"] == {
        "1": {"video": ["v0"], "audio": ["a0"], "subtitles": ["s0"]},
        "2": {"video": ["v0b"], "audio": ["a0b"], "subtitles": ["s0b"]},
    }
    assert worker(monkeypatch, caplog, request, first) == 1


def test_renewed_hls_tracks_must_still_be_unique(monkeypatch, caplog):
    from downstream.downloader.core.wire import build_tracks, serialize_tracks

    monkeypatch.setattr("downstream.downloader.commands.dl.fairplay_only", lambda *args: False)
    listed = ListedService(part(ENGLISH)).listed
    for rows in listed.values():
        rows[0]["descriptor"] = "HLS"
    listed = serialize_tracks(build_tracks(listed), ListedService(listed).get_titles()[0])
    request = profile_job([listed])
    for rows in listed.values():
        rows[0]["id"] += "-renewed"
    assert worker(monkeypatch, caplog, request, listed) == {
        "video": ["v0-renewed"],
        "audio": ["a0-renewed"],
        "subs": ["s0-renewed"],
    }
    listed["audio"].append({**listed["audio"][0], "id": "duplicate"})
    assert worker(monkeypatch, caplog, request, listed) == 1
    assert "Review this download again" in caplog.text


def test_reordered_tracks_cannot_replace_the_reviewed_mix(monkeypatch, caplog):
    listed = ListedService(part(ENGLISH)).listed
    request = profile_job([listed])
    for rows in listed.values():
        rows.insert(0, {**rows[0], "id": "other-" + rows[0]["id"]})
    assert worker(monkeypatch, caplog, request, listed) == {"video": ["v0"], "audio": ["a0"], "subs": ["s0"]}


def test_old_queued_job_keeps_its_video_id_and_audio_filters(monkeypatch, caplog):
    listed = ListedService(part(ENGLISH)).listed
    old = {**REQUEST, "reviewed_video_ids": {"0": ["v0"]}}
    assert worker(monkeypatch, caplog, old, listed) == {"video": ["v0"], "audio": ["a0"], "subs": ["s0"]}
    listed["video"][0]["id"] = "other"
    assert worker(monkeypatch, caplog, old, listed) == 1


def test_reviewed_parts_cannot_skip_a_missing_track(monkeypatch, caplog):
    service = harness.FakeService({1: {}, 2: {}})
    episodes = service.get_titles()
    for episode in episodes:
        episode.part = episode.number
    monkeypatch.setattr(service, "get_titles", lambda: episodes)
    pins = {"video": ["v"], "audio": ["a"], "subtitles": ["s"]}
    review = {"1": {**pins, "audio": ["gone"]}, "2": pins}
    assert harness.run(monkeypatch, caplog, {}, service=service, reviewed_tracks=review, skip_missing=True) == 1
    assert "Review this download again" in caplog.text


@pytest.mark.parametrize("mode", ["profile", "ladder", "off"])
def test_reviewed_subtitles_allow_filtered_captions(tmp_path, monkeypatch, caplog, mode):
    from tests.downloader.lang_selection.test_cea708_extraction import captions, extract

    service = ListedService(part(ENGLISH))
    listed = service.listed
    request = reviewed_episode(tmp_path, monkeypatch, mode, listed)
    tracks = service.get_tracks(service.get_titles()[0])
    tracks.videos[0].closed_captions = [{"language": "en", "instream_id": "SERVICE1"}]
    monkeypatch.setattr(service, "get_tracks", lambda title: tracks)
    flags = {k: request[k] for k in ("reviewed_tracks", "reviewed_video_ids") if k in request}
    assert extract(
        monkeypatch, caplog, "in_addition", captions, service, s_lang=["en"], range_=[tracks.videos[0].range], **flags
    ) == ({"s0", "cea708-1"}, [])


def test_retry_cannot_drop_reviewed_subtitles():
    from downstream.web.sync import subs_dropped

    pins = {"0": {"video": ["v"], "audio": ["a"], "subtitles": ["en"]}}
    assert subs_dropped({"s_lang": ["en"], "reviewed_tracks": pins}, {"en"}) is None


def test_incomplete_review_cannot_fall_back_to_filters():
    from downstream.web import profiles, sync
    from tests.web.test_profile_audio_filters import ladder_for

    for parts in ([part(ENGLISH)], [ListedService(part(ENGLISH)).listed] * 2):
        with pytest.raises(ValueError, match="Review this download again"):
            profile_job(parts)
    original = ListedService(part(ENGLISH)).listed
    stamp = profiles.select(ladder_for(), "NF", [original], REQUEST).public("show")["stamp"]
    with pytest.raises(ValueError, match="Review this download again"):
        sync.apply_ladder_tracks({"service": "NF", "_profile_stamp": stamp}, dict(REQUEST), ladder_for(), [])


def test_worker_cannot_drop_an_entire_reviewed_kind(monkeypatch, caplog):
    listed = ListedService(part(ENGLISH)).listed
    assert worker(monkeypatch, caplog, {**profile_job([listed]), "no_audio": True}, listed) == 1
    assert "Review this download again" in caplog.text


@pytest.mark.parametrize("preview", [[], [{}]])
def test_pin_preview_rejects_empty_parts(preview):
    from downstream.web import sync

    request = {}
    with pytest.raises(sync.ReviewError, match="Selected parts changed"):
        sync.pin_preview(request, [], preview)
    assert "reviewed_tracks" not in request


def test_unscored_preview_must_match_the_reviewed_parts_and_tracks():
    from downstream.web import sync

    listed = ListedService(part(ENGLISH)).listed
    pins = {"video": ["v0"], "audio": ["a0"], "subtitles": ["s0"]}
    preview = {"download_tracks": pins}
    parts = [{**listed, "title": {"part": n}} for n in (1, 2)]
    with pytest.raises(sync.ReviewError) as partial:
        sync.pin_preview({}, parts, [{**parts[0], **preview}, parts[1]])
    assert str(partial.value) == "DownStream could not verify the tracks of every part. Review this download again."
    for skipped in ([{"download_video_ids": []}], [{**parts[0], **preview}, {**parts[1], "download_video_ids": []}]):
        with pytest.raises(sync.ReviewError, match="^No available tracks match your download settings"):
            sync.pin_preview({}, parts, skipped)
    audio_only = {"download_video_ids": [], "download_tracks": {**pins, "video": []}}
    request = {}
    sync.pin_preview(request, [listed], [audio_only])
    assert request["reviewed_tracks"] == {"0": audio_only["download_tracks"]}
    for bad in ([], [preview, preview], [{"title": {"part": 2}, **preview}]):
        with pytest.raises(sync.ReviewError, match="Selected parts changed"):
            sync.pin_preview({}, [listed], bad)
    for bad_tracks in (None, {}, {**pins, "video": ""}, {**pins, "audio": ["replacement"]}):
        with pytest.raises(sync.ReviewError, match="[Rr]eview this download again"):
            sync.pin_preview({}, [listed], [{"download_tracks": bad_tracks}])


@pytest.mark.parametrize(
    "filename",
    [
        "shaka-tears-of-steel-hls-hevc-fairplay-singlekey-104d8c96.m3u8",
        "hlsjs-groupids-606bf83c.m3u8",
        "hlsjs-altaudioandtracks-1087ec6f.m3u8",
    ],
)
def test_preview_keeps_filters_for_lookalike_hls_renditions(monkeypatch, caplog, filename):
    from pathlib import Path

    from downstream.downloader.core.api.job_preview import job_preview
    from downstream.downloader.core.manifests import HLS
    from downstream.downloader.core.wire import serialize_tracks
    from downstream.web import sync

    monkeypatch.setattr(HLS, "probe_ts_info", staticmethod(lambda *args, **kwargs: None))
    monkeypatch.setattr("downstream.downloader.commands.dl.fairplay_only", lambda *args: False)
    manifest = Path(__file__).parents[1] / "downloader/fixtures/manifests/hls" / filename
    service = harness.FakeService({1: {}})

    def tracks(title):
        return HLS.from_text(manifest.read_text(), "https://cdn.example/m.m3u8").to_tracks(language="en")

    monkeypatch.setattr(service, "get_tracks", tracks)
    title = service.get_titles()[0]
    listing = tracks(title)
    preview = job_preview({}, "NF", "show", None).selected(title, listing, service)
    assert preview["download_tracks"]["audio"]
    request = {}
    sync.pin_preview(request, [serialize_tracks(listing, title)], [preview])
    assert "reviewed_tracks" not in request
    kept = harness.run(monkeypatch, caplog, {}, service=service, **request)
    assert kept["video"] and kept["audio"] and kept["subs"]


@pytest.mark.parametrize(
    "settings,expected",
    [
        ({}, ["en-forced", "de", "en", "fr", "en-sdh"]),
        ({"language_priority": ["fr"]}, ["fr", "en-forced", "de", "en", "en-sdh"]),
        ({"type_priority": ["sdh", "normal", "forced"]}, ["en-sdh", "de", "en", "fr", "en-forced"]),
        ({"group_by": "language"}, ["de", "en-forced", "en", "en-sdh", "fr"]),
    ],
)
def test_review_keeps_worker_subtitle_order(monkeypatch, caplog, settings, expected):
    from downstream.web import sync
    from tests.web.test_off_range_selection import downloaded_result, preview_part

    monkeypatch.setattr(config, "subtitle", settings)
    listed = ListedService(part(ENGLISH)).listed
    sub = listed["subtitles"][0]
    listed["subtitles"] = [
        {**sub, "id": "en-sdh", "sdh": True},
        {**sub, "id": "en"},
        {**sub, "id": "de", "language": "de"},
        {**sub, "id": "fr", "language": "fr"},
        {**sub, "id": "en-forced", "forced": True},
    ]
    request = {**REQUEST, "forced_subs": True}
    preview = preview_part(listed, "NF", "show", request)
    sync.pin_preview(request, [listed], [preview])
    assert downloaded_result(monkeypatch, caplog, listed, request)["subs"] == expected


@pytest.mark.parametrize("omitted", ["video", "audio", "subtitles"])
def test_worker_keeps_an_empty_reviewed_kind_empty(monkeypatch, caplog, omitted):
    listed = ListedService(part(ENGLISH)).listed
    pins = {"video": ["v0"], "audio": ["a0"], "subtitles": ["s0"], omitted: []}
    request = {**REQUEST, "reviewed_tracks": {"0": pins}}
    assert worker(monkeypatch, caplog, request, listed) == {
        "video": pins["video"],
        "audio": pins["audio"],
        "subs": pins["subtitles"],
    }


@pytest.mark.parametrize(
    "subtitle",
    [{"language": "fr", "forced": True}, {"language": "en", "sdh": True}, {"language": "en-US", "sdh": True}],
)
def test_preview_rejects_a_clean_copy_the_worker_cannot_make(subtitle):
    from downstream.web import sync

    listed = ListedService(part(ENGLISH)).listed
    listed["subtitles"].append({"id": "extra", **subtitle})
    pins = {"video": ["v0"], "audio": ["a0"], "subtitles": ["extra_stripped"]}
    with pytest.raises(sync.ReviewError, match="Selected tracks changed"):
        sync.pin_preview({}, [listed], [{"download_tracks": pins}])


def test_manual_audio_ids_are_not_replaced_by_profile_picks(monkeypatch, caplog):
    from tests.web.test_profile_audio_filters import COMMENTARY

    listed = ListedService(part(ENGLISH, COMMENTARY)).listed
    request = profile_job([listed], audio_ids=["a1"])
    assert "reviewed_tracks" not in request
    assert worker(monkeypatch, caplog, request, listed)["audio"] == ["a1"]


@pytest.mark.parametrize("source", ["serve", "service"])
@pytest.mark.parametrize("selected", ["fr-CA", "en"])
def test_worker_checks_required_language_against_all_listed_audio(monkeypatch, caplog, source, selected):
    from tests.web.test_profile_audio_filters import audio

    defaults = {"require_audio": ["fr"]}
    monkeypatch.setattr(config, "serve", defaults if source == "serve" else {})
    monkeypatch.setattr(config, "services", {"NF": {"dl": defaults}} if source == "service" else {})
    listed = ListedService(part(ENGLISH, audio("fr-CA", 384))).listed
    request = profile_job([listed], a_lang=[selected])
    assert worker(monkeypatch, caplog, request, listed)["audio"] == ["a0" if selected == "en" else "a1"]
    if selected == "en":
        defaults["require_audio"] = ["fr-FR"]
        assert worker(monkeypatch, caplog, request, listed) == 1
        assert "Required audio language(s) not found: fr-FR" in caplog.text
        caplog.clear()
        defaults["require_audio"] = ["fr"]
        listed["audio"].pop()
        assert worker(monkeypatch, caplog, request, listed) == 1
        assert "Required audio language(s) not found: fr" in caplog.text


def test_profile_audio_matching_does_not_relax_required_subtitles(monkeypatch, caplog):
    listed = ListedService(part(ENGLISH)).listed
    listed["subtitles"][0]["language"] = "fr-CA"
    request = profile_job([listed])
    monkeypatch.setattr(config, "serve", {"require_subs": ["fr"]})
    assert worker(monkeypatch, caplog, request, listed) == 1
    assert "Required subtitle language(s) not found: fr" in caplog.text


@pytest.mark.parametrize("change", ["audio", "subtitles", "duplicate-hls"])
def test_automatic_profile_uses_the_worker_listing(monkeypatch, caplog, change):
    listed = ListedService(part(ENGLISH)).listed
    if change == "duplicate-hls":
        monkeypatch.setattr("downstream.downloader.commands.dl.fairplay_only", lambda *args: False)
        listed["audio"][0]["descriptor"] = "HLS"
    request = profile_job([listed], automatic=True)
    if change == "duplicate-hls":
        listed["audio"].append({**listed["audio"][0], "id": "duplicate"})
    else:
        listed[change][0]["id"] = "renewed"
    assert worker(monkeypatch, caplog, request, listed) == {
        "video": ["v0"],
        "audio": ["renewed" if change == "audio" else "a0"],
        "subs": ["renewed" if change == "subtitles" else "s0"],
    }


@pytest.mark.parametrize("capabilities", [(), ("reviewed_tracks",)])
def test_automatic_profile_runs_on_old_and_new_workers(tmp_path, capabilities):
    from downstream.downloader.core.engine.fake import FakeEngine
    from downstream.downloader.core.engine.types import HealthInfo
    from downstream.web import sync
    from downstream.web.coordinator import JobCoordinator

    remote = FakeEngine(health=HealthInfo(status="ok", version="6.1.0", capabilities=capabilities))
    request = profile_job([ListedService(part(ENGLISH)).listed], automatic=True)
    with sync.on_coordinator(JobCoordinator(data_dir=tmp_path)):
        sync.submit_job(remote.sync(), request, None, backend="nas")
    assert "reviewed_tracks" not in remote.recorded("jobs.start")[0][1]["options"]


def reviewed_episode(tmp_path, monkeypatch, mode, listed):
    from pathlib import Path

    from tests.web.test_multi_service_sync import _episode, _reload, _stub_sync_runtime
    from tests.web.test_off_range_selection import preview_part
    from tests.web.test_profile_audio_filters import config_for

    monkeypatch.setattr(config, "serve", {"range": ["HDR10"]})
    sync, web = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    show = {
        "service": "NF",
        "title": "show",
        "file_name": "FBI",
        "ladder": "1080p Quality HDR" if mode == "profile" else mode,
    }
    cfg = {**config_for(), "series": {349464: show}}
    cfg["quality_ladders"].append({"name": "ladder", "steps": [{"codec": "HEVC", "range": "HDR10", "min": 1080}]})
    ep = _episode(1, 1, 1)
    starts = []

    def listing(page, config, request, *args, for_choice=False, **kwargs):
        params = {k: v for k, v in request.items() if k != "output_dir"}
        return [preview_part(listed, "NF", "show", params) if for_choice else listed]

    def start(request, run, **kwargs):
        starts.append(request)
        folder = Path(request["output_dir"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "FBI.S01E01.mkv").write_bytes(b"video")

    monkeypatch.setattr(sync, "list_tracks", listing)
    monkeypatch.setattr(sync, "wrong_number", lambda *a: None)
    monkeypatch.setattr(sync, "run_job_retrying", start)
    report = web.profile_episode(show, ep, cfg, sync.current_coordinator())
    assert report["matches"], report["failures"]
    extra = {"profile_stamps": {"1": report["matches"][0]["stamp"]}}
    sync.run_episodes(cfg, {}, [ep], manual=True, replace=False, kind="manual", extra=extra)
    assert len(starts) == 1, sync.list_run_cards()
    starts[0].pop("output_dir")
    return starts[0]


@pytest.mark.parametrize("previews", [False, True])
def test_reviewed_ladder_lists_again_only_on_a_worker_with_a_preview(tmp_path, monkeypatch, previews):
    from tests.web import test_off_range_selection as off

    calls = []
    preview = off.preview_part

    def answer(listed, *args):
        calls.append(args)
        return preview(listed, *args) if previews else listed

    monkeypatch.setattr(off, "preview_part", answer)
    request = reviewed_episode(tmp_path, monkeypatch, "ladder", ListedService(part(ENGLISH)).listed)
    assert ("reviewed_tracks" in request) is previews
    assert len(calls) == (3 if previews else 2)  # the review, the recheck and the job's own picks


@pytest.mark.parametrize("mode", ["profile", "ladder", "off"])
def test_review_on_a_worker_that_only_previews_video(tmp_path, monkeypatch, mode):
    from tests.web import test_off_range_selection as off

    preview = off.preview_part

    def video_only(*args):
        part = preview(*args)
        part.pop("download_tracks", None)
        return part

    monkeypatch.setattr(off, "preview_part", video_only)
    request = reviewed_episode(tmp_path, monkeypatch, mode, ListedService(part(ENGLISH)).listed)
    assert "reviewed_tracks" not in request
    if mode == "off":
        assert request["reviewed_video_ids"] == {"0": ["v0"]}


@pytest.mark.parametrize("mode", ["profile", "ladder", "off"])
@pytest.mark.parametrize("case", ["dedupe", "strip", "fairplay"])
def test_review_keeps_worker_prepared_tracks(tmp_path, monkeypatch, caplog, mode, case):
    listed = ListedService(part(ENGLISH)).listed
    expected = {"video": ["v0"], "audio": ["a0"], "subs": ["s0"]}
    if case == "dedupe":
        monkeypatch.setattr(config, "subtitle", {"dedupe_codecs": ["vtt", "srt"]})
        listed["subtitles"].append({**listed["subtitles"][0], "id": "s1", "codec": "SubRip"})
    elif case == "strip":
        listed["subtitles"][0]["sdh"] = True
        expected["subs"].append("s0_stripped")
    else:
        monkeypatch.setattr(harness.FakeService, "fairplay_bridge", lambda self: None)
        monkeypatch.setattr("downstream.downloader.commands.dl.fairplay_only", lambda track, _: track.id == "a0")
        listed["audio"].append({**listed["audio"][0], "id": "playable"})
        expected["audio"] = ["playable"]
    request = reviewed_episode(tmp_path, monkeypatch, mode, listed)
    assert worker(monkeypatch, caplog, request, listed) == expected


def test_service_subtitle_settings_override_global_preparation(monkeypatch):
    monkeypatch.setattr(config, "subtitle", {"strip_sdh": True, "dedupe_codecs": ["srt", "vtt"]})
    monkeypatch.setattr(config, "services", {"NF": {"subtitle": {"strip_sdh": False, "dedupe_codecs": ["vtt", "srt"]}}})
    listed = ListedService(part(ENGLISH)).listed
    listed["subtitles"][0]["sdh"] = True
    listed["subtitles"].append({**listed["subtitles"][0], "id": "s1", "codec": "SubRip"})
    assert profile_job([listed])["reviewed_tracks"]["0"]["subtitles"] == ["s0"]


@pytest.mark.parametrize("source", ["global", "service"])
@pytest.mark.parametrize("mode,expected", [("instead", ["sdh"]), ("off", ["s0"])])
def test_reviewed_profile_honours_worker_sdh_mode(tmp_path, monkeypatch, caplog, source, mode, expected):
    settings = {"sdh_mode": mode}
    monkeypatch.setattr(config, "subtitle", settings if source == "global" else {})
    monkeypatch.setattr(config, "services", {"NF": {"subtitle": settings}} if source == "service" else {})
    listed = ListedService(part(ENGLISH)).listed
    listed["subtitles"].append({**listed["subtitles"][0], "id": "sdh", "sdh": True})
    request = reviewed_episode(tmp_path, monkeypatch, "profile", listed)
    # The harness starts at dl.result, after the service overrides have been loaded.
    monkeypatch.setattr(config, "subtitle", settings)
    assert worker(monkeypatch, caplog, request, listed)["subs"] == expected


def test_reviewed_profile_keeps_the_matching_alternate_mix(tmp_path, monkeypatch, caplog):
    from tests.web.test_profile_audio_filters import COMMENTARY

    listed = ListedService(part(ENGLISH, {**COMMENTARY, "bitrate": 384})).listed
    request = reviewed_episode(tmp_path, monkeypatch, "profile", listed)
    assert worker(monkeypatch, caplog, request, listed)["audio"] == ["a0", "a1"]


@pytest.mark.parametrize("action,blind", [("stop", False), ("resume", False), ("run", True)])
def test_reviewed_ladder_submission(tmp_path, monkeypatch, action, blind):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from downstream.downloader.core.engine import EngineError, FakeEngine
    from downstream.downloader.core.remote_protocol import APIErrorCode
    from tests.web.test_multi_service_sync import _episode, _reload, _stub_sync_runtime
    from tests.web.test_off_range_selection import SDR, manifest, preview_part

    sync, web = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    show = {"service": "NF", "title": "show", "file_name": "FBI", "ladder": "HD"}
    steps = [{"codec": c, "range": "SDR", "min": 1080, "max": 1080} for c in ("AV1", "AVC")]
    cfg = {
        "series": {349464: show},
        "quality_ladders": [{"name": "HD", "steps": steps if blind else steps[1:], "blind": True}],
    }
    ep = _episode(1, 1, 1)
    listed = preview_part(manifest(SDR), "NF", "show", {})
    monkeypatch.setattr(sync, "list_tracks", lambda *a, **kw: [listed])
    monkeypatch.setattr(sync, "wrong_number", lambda *a: None)
    coord = sync.current_coordinator()
    stamp = web.profile_episode(show, ep, cfg, coord)["matches"][0]["stamp"]
    extra = {"profile_stamps": {"1": stamp}}
    remote = FakeEngine()
    sync.set_engine(remote.sync())
    paused = threading.Event()
    wait = coord.slots.wait

    def waiting(*args, **kwargs):
        paused.set()
        return wait(*args, **kwargs)

    def listing(page, config, params, *args, for_choice=False, **kwargs):
        if for_choice and params.get("vcodec"):
            if action == "stop":
                coord.stop_waiting_runs(list(coord.active_runs))
            elif action == "resume":
                coord.pause_job("batch", True)
        return [listed]

    def start(*args, **kwargs):
        raise EngineError(APIErrorCode.TRACK_NOT_FOUND, "Unavailable")

    remote.on_call("jobs.start", start)
    monkeypatch.setattr(coord.slots, "wait", waiting)
    monkeypatch.setattr(sync, "list_tracks", listing)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(sync.run_episodes, cfg, {}, [ep], True, False, "manual", "batch", extra=extra)
        try:
            if action == "resume":
                assert paused.wait(3)
                assert not remote.recorded("jobs.start")
        finally:
            if action == "resume":
                coord.pause_job("batch", False)
        result.result(timeout=5)
    payloads = [kw["options"] for _, kw in remote.recorded("jobs.start")]
    if action == "stop":
        assert not payloads
        assert sync.list_run_cards()[0]["outcome"] == "stopped"
    elif blind:
        assert [p["vcodec"] for p in payloads] == [["AV1"], ["AVC"]]
        assert all("reviewed_tracks" not in p for p in payloads)
    else:
        assert [p["reviewed_tracks"] for p in payloads] == [{"0": listed["download_tracks"]}]
