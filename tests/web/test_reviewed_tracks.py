"""Run queued choices through admission and the downloader, stopping before transfer."""

import logging

import pytest

from downstream.downloader.commands.dl import apply_run_config, dl
from downstream.downloader.core.api.download_manager import plan_keys
from downstream.downloader.core.api.job_admission import job_spec
from downstream.downloader.core.config import config
from downstream.downloader.core.run_plan import api_plan
from tests.downloader.lang_selection import test_kind_only_selection as harness
from tests.web.test_profile_audio_filters import ENGLISH, ListedService, part, queued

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
        request = queued([listed], {**REQUEST, **flags})
        assert worker(monkeypatch, caplog, request, listed) == {"video": ["v0"], "audio": ["a0"], "subs": subs}


def reviewed(listed, **flags):
    from downstream.web import profiles, sync
    from tests.web.test_profile_audio_filters import ladder_for

    request = {**REQUEST, **flags}
    ladder = ladder_for()
    stamp = profiles.select(ladder, "NF", listed, request).public("show")["stamp"]
    sync.apply_ladder_tracks({"service": "NF", "_profile_stamp": stamp}, request, ladder, listed)
    return request


@pytest.mark.parametrize("kind", ["video", "audio", "subtitles"])
def test_worker_refuses_replacements_on_retry(monkeypatch, caplog, kind):
    from downstream.downloader.core.api.job_admission import resubmission

    listed = ListedService(part(ENGLISH)).listed
    request = reviewed([listed])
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
        ("subs_only", {"video": [], "audio": [], "subs": ["s0"]}),
    ],
)
def test_profile_honours_kind_only(monkeypatch, caplog, flag, expected):
    listed = ListedService(part(ENGLISH)).listed
    assert worker(monkeypatch, caplog, reviewed([listed], **{flag: True}), listed) == expected


def test_review_detects_replacement_before_submission():
    from downstream.web import profiles, sync
    from tests.web.test_profile_audio_filters import ladder_for

    listed = ListedService(part(ENGLISH)).listed
    stamp = profiles.select(ladder_for(), "NF", [listed], REQUEST).public("show")["stamp"]
    listed["audio"][0]["id"] = "replacement"
    with pytest.raises(ValueError, match="Review this download again"):
        sync.apply_ladder_tracks({"service": "NF", "_profile_stamp": stamp}, dict(REQUEST), ladder_for(), [listed])
