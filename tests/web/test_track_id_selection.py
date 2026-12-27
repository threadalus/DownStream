"""Tests for web-layer track-ID selection: placeholder flags, ladders/profiles, persistence, remote workers, validation (#293)."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web as aiohttp_web

from downstream.downloader.core.api.errors import EngineError
from downstream.downloader.core.engine.fake import FakeEngine
from downstream.downloader.core.engine.types import CAPABILITY_TRACK_IDS, HealthInfo
from downstream.downloader.core.remote_protocol import APIErrorCode
from downstream.web import jobs, options, sync, tracks, web as web_mod


def _episode_parts() -> list[dict[str, Any]]:
    return [
        {
            "video": [
                {
                    "id": "v-1080-avc",
                    "height": 1080,
                    "width": 1920,
                    "codec": "AVC",
                    "range": "SDR",
                    "bitrate": 8000,
                    "language": "en",
                },
                {
                    "id": "v-2160-hevc",
                    "height": 2160,
                    "width": 3840,
                    "codec": "HEVC",
                    "range": "HDR10",
                    "bitrate": 16000,
                    "language": "en",
                },
            ],
            "audio": [
                {
                    "id": "a-en-20",
                    "language": "en",
                    "codec": "AAC",
                    "channels": "2.0",
                    "bitrate": 192,
                    "is_original": True,
                },
                {
                    "id": "a-fr-51",
                    "language": "fr",
                    "codec": "EC3",
                    "channels": "5.1",
                    "bitrate": 640,
                    "is_original": False,
                },
            ],
            "subtitles": [
                {"id": "s-en-main", "language": "en", "codec": "VTT", "forced": False, "sdh": False, "cc": False},
                {"id": "s-en-comm", "language": "en", "codec": "VTT", "forced": False, "sdh": False, "cc": False},
            ],
            "chapters": [],
        }
    ]


def test_build_season_tracks_flags_placeholder_collided_and_unsafe_ids() -> None:
    """AC 6 & 12: Missing, collided, unsafe, or partial-part IDs are marked id_placeholder=True."""
    parts = [
        {
            "video": [
                {"id": "v-real", "height": 1080, "width": 1920, "codec": "AVC", "range": "SDR", "bitrate": 8000},
                {"height": 720, "width": 1280, "codec": "AVC", "range": "SDR", "bitrate": 4000},
                {"id": "--injected", "height": 540, "width": 960, "codec": "AVC", "range": "SDR", "bitrate": 2000},
            ],
            "audio": [
                {"id": "a-dup", "language": "en", "codec": "AAC", "channels": "2.0", "bitrate": 192},
                {"id": "a-dup", "language": "fr", "codec": "EC3", "channels": "5.1", "bitrate": 640},
                {"id": "a-real", "language": "de", "codec": "AAC", "channels": "2.0", "bitrate": 192},
            ],
            "subtitles": [
                {"id": "s-real", "language": "en", "codec": "VTT"},
                {"id": "bad,comma", "language": "fr", "codec": "VTT"},
                {"language": "es", "codec": "VTT"},
            ],
            "chapters": [],
        }
    ]
    out = tracks.build_season_tracks(parts)

    v_by_h = {v["height"]: v for v in out["video"]}
    assert v_by_h[1080]["id"] == "v-real"
    assert v_by_h[1080]["id_placeholder"] is False
    assert v_by_h[720]["id_placeholder"] is True
    assert v_by_h[540]["id_placeholder"] is True

    a_by_lang = {a["language"]: a for a in out["audio"]}
    assert a_by_lang["de"]["id_placeholder"] is False
    assert a_by_lang["en"]["id_placeholder"] is True
    assert a_by_lang["fr"]["id_placeholder"] is True

    s_by_lang = {s["language"]: s for s in out["subtitles"]}
    assert s_by_lang["en"]["id_placeholder"] is False
    assert s_by_lang["fr"]["id_placeholder"] is True
    assert s_by_lang["es"]["id_placeholder"] is True


def test_build_season_tracks_marks_multipart_only_in_one_part_as_placeholder() -> None:
    """Multi-part episodes mark IDs that do not appear in every part as id_placeholder=True."""
    parts = [
        {
            "video": [
                {"id": "v-shared", "height": 1080, "width": 1920, "codec": "AVC", "range": "SDR", "bitrate": 8000},
                {"id": "v-part1-only", "height": 720, "width": 1280, "codec": "AVC", "range": "SDR", "bitrate": 4000},
            ],
            "audio": [{"id": "a-shared", "language": "en", "codec": "AAC", "channels": "2.0", "bitrate": 192}],
            "subtitles": [],
        },
        {
            "video": [
                {"id": "v-shared", "height": 1080, "width": 1920, "codec": "AVC", "range": "SDR", "bitrate": 8000},
            ],
            "audio": [{"id": "a-shared", "language": "en", "codec": "AAC", "channels": "2.0", "bitrate": 192}],
            "subtitles": [],
        },
    ]
    out = tracks.build_season_tracks(parts)
    v_by_id = {v["id"]: v for v in out["video"]}
    assert v_by_id["v-shared"]["id_placeholder"] is False
    assert v_by_id["v-part1-only"]["id_placeholder"] is True
    assert out["audio"][0]["id_placeholder"] is False


def test_apply_ladder_tracks_preserves_explicit_track_ids_under_quality_ladder() -> None:
    """AC 8: Explicit track IDs survive a regular quality ladder."""
    ladder = {
        "name": "4K-Only",
        "steps": [{"codec": "HEVC", "range": "HDR10", "min": 2160, "max": 2160}],
        "audio": ["en"],
        "subtitles": ["en"],
    }
    request: dict[str, Any] = {
        "video_ids": ["v-1080-avc"],
        "quality": [1080],
        "vcodec": ["AVC"],
        "range": ["SDR"],
        "audio_ids": ["a-en-20", "a-fr-51"],
        "subtitle_ids": ["s-en-comm"],
    }
    sync.apply_ladder_tracks({"service": "TEST"}, request, ladder, _episode_parts())
    assert request["video_ids"] == ["v-1080-avc"]
    assert request["quality"] == [1080]
    assert request["vcodec"] == ["AVC"]
    assert request["range"] == ["SDR"]
    assert request["audio_ids"] == ["a-en-20", "a-fr-51"]
    assert request["subtitle_ids"] == ["s-en-comm"]
    assert "a_lang" not in request
    assert "s_lang" not in request


def test_apply_ladder_tracks_preserves_explicit_track_ids_under_streaming_profile() -> None:
    """AC 8: Explicit track IDs survive a streaming profile."""
    from copy import deepcopy

    from downstream.web import movies
    from downstream.web.profiles import templates

    cfg = {**deepcopy(templates()), "settings": {"quality_ladder": "1080p Quality HDR"}}
    ladder = movies.movie_ladder({}, cfg)
    assert ladder is not None and "profile" in ladder
    request: dict[str, Any] = {
        "video_ids": ["v-1080-avc"],
        "quality": [1080],
        "vcodec": ["AVC"],
        "range": ["SDR"],
        "audio_ids": ["a-en-20", "a-fr-51"],
        "subtitle_ids": ["s-en-comm"],
    }
    sync.apply_ladder_tracks({"service": "TEST"}, request, ladder, _episode_parts())
    assert request["video_ids"] == ["v-1080-avc"]
    assert request["quality"] == [1080]
    assert request["vcodec"] == ["AVC"]
    assert request["range"] == ["SDR"]
    assert request["audio_ids"] == ["a-en-20", "a-fr-51"]
    assert request["subtitle_ids"] == ["s-en-comm"]
    matching_parts = _episode_parts()
    matching_parts[0]["video"].append(
        {
            "id": "v-1080-hdr",
            "height": 1080,
            "width": 1920,
            "codec": "HEVC",
            "range": "HDR10",
            "bitrate": 7000,
            "language": "en",
        }
    )
    request2: dict[str, Any] = {
        "video_ids": ["v-1080-avc"],
        "quality": [1080],
        "vcodec": ["AVC"],
        "range": ["SDR"],
        "audio_ids": ["a-en-20", "a-fr-51"],
        "no_subs": True,
    }
    sync.apply_ladder_tracks({"service": "TEST"}, request2, ladder, matching_parts)
    assert request2["video_ids"] == ["v-1080-avc"]
    assert request2["audio_ids"] == ["a-en-20", "a-fr-51"]
    assert request2["no_subs"] is True
    assert "s_lang" not in request2


def test_with_options_bypass_ladder_keeps_track_ids_and_strips_lower_layers() -> None:
    """AC 8: Choose Tracks submission strips lower-layer track flags and keeps explicit IDs."""
    show = {
        "service": "TEST",
        "ladder": "4K-Only",
        "options": {"--a-lang": "ja", "--s-lang": "ja", "--audio-ids": "old-a"},
    }
    extra = {
        "options": {
            "--video-ids": "v-1080-avc",
            "--quality": "1080",
            "--vcodec": "AVC",
            "--range": "SDR",
            "--audio-ids": "a-en-20,a-fr-51",
            "--subtitle-ids": "s-en-comm",
        },
        "service_options": {},
        "bypass_ladder": True,
    }
    merged = sync.with_options(show, extra)
    assert merged["ladder"] == "off"
    assert merged["options"]["--video-ids"] == "v-1080-avc"
    assert merged["options"]["--audio-ids"] == "a-en-20,a-fr-51"
    assert merged["options"]["--subtitle-ids"] == "s-en-comm"
    assert "--a-lang" not in merged["options"]
    assert "--s-lang" not in merged["options"]


def test_subs_dropped_never_drops_explicit_subtitle_ids() -> None:
    """AC 5: Missing explicit subtitle IDs must fail, never be dropped by subs_dropped."""
    assert sync.subs_dropped({"subtitle_ids": ["s-en-comm"], "s_lang": ["en"]}, {"en"}) is None
    assert sync.subs_dropped({"subtitle_ids": ["s-en-comm"]}, None) is None


def test_track_ids_survive_job_store_restart_and_retry(tmp_path: Path) -> None:
    """AC 9: Explicit track IDs survive JobStore persistence across restart and retry grouping."""
    store_path = tmp_path / "jobs.json"
    store = jobs.JobStore(store_path)
    extra = {
        "options": {
            "--video-ids": "v-1080-avc",
            "--quality": "1080",
            "--vcodec": "AVC",
            "--range": "SDR",
            "--audio-ids": "a-en-20,a-fr-51",
            "--subtitle-ids": "s-en-comm",
        },
        "service_options": {},
        "bypass_ladder": True,
    }
    req = web_mod.download_request([1003], "download", False, None, extra=extra, service="TEST")
    added = store.admit(req)
    assert isinstance(added, jobs.Added)

    restarted = jobs.JobStore(store_path)
    restarted.reconcile_startup(lambda _child: jobs.AttemptObservation("missing"))
    loaded = restarted.get_job(added.job_id)
    assert loaded is not None
    runtime = loaded.request.runtime_options()
    assert runtime["extra"]["options"]["--video-ids"] == "v-1080-avc"
    assert runtime["extra"]["options"]["--audio-ids"] == "a-en-20,a-fr-51"
    assert runtime["extra"]["options"]["--subtitle-ids"] == "s-en-comm"
    assert runtime["extra"]["bypass_ladder"] is True

    prev_extra, prev_service = web_mod._previous_item_extra_and_service(loaded, 1003)
    assert prev_extra == extra
    assert prev_service == "TEST"


def test_remote_worker_honours_track_ids_and_rejects_old_worker(tmp_path: Path) -> None:
    """AC 10: Remote worker with track_ids capability receives them; older worker fails cleanly."""
    from downstream.web.coordinator import JobCoordinator

    supported = FakeEngine(health=HealthInfo(status="ok", version="6.1.0", capabilities=(CAPABILITY_TRACK_IDS,)))
    legacy = FakeEngine(health=HealthInfo(status="ok", version="6.0.0", capabilities=()))

    coord = JobCoordinator(data_dir=tmp_path)
    payload = {
        "service": "TEST",
        "title_id": "show-1",
        "wanted": ["S01E01"],
        "output_dir": str(tmp_path),
        "video_ids": ["v-1080-avc"],
        "audio_ids": ["a-en-20", "a-fr-51"],
        "subtitle_ids": ["s-en-comm"],
    }

    with sync.on_coordinator(coord):
        job_id = sync.submit_job(supported.sync(), payload, None, backend="nas-worker")
        assert job_id
        calls = supported.recorded("jobs.start")
        assert len(calls) == 1
        assert calls[-1][1]["options"]["video_ids"] == ["v-1080-avc"]
        assert calls[-1][1]["options"]["audio_ids"] == ["a-en-20", "a-fr-51"]
        assert calls[-1][1]["options"]["subtitle_ids"] == ["s-en-comm"]

        with pytest.raises(EngineError) as exc_info:
            sync.submit_job(legacy.sync(), payload, None, backend="old-worker")
        assert exc_info.value.code is APIErrorCode.INVALID_PARAMETERS
        assert "old-worker" in str(exc_info.value)
        assert "track" in str(exc_info.value).lower()
        assert not legacy.recorded("jobs.start")
        review = {"0": {"video": ["v"], "audio": [], "subtitles": []}}
        reviewed = {"service": "TEST", "title_id": "show-1", "reviewed_tracks": review}
        with pytest.raises(EngineError, match="Update the worker"):
            sync.submit_job(supported.sync(), reviewed, None, backend="nas-worker")
        assert len(supported.recorded("jobs.start")) == 1
        upgraded = FakeEngine(health=HealthInfo(status="ok", version="6.2.0", capabilities=("reviewed_tracks",)))
        sync.submit_job(upgraded.sync(), reviewed, None, backend="nas-worker")
        assert upgraded.recorded("jobs.start")[0][1]["options"]["reviewed_tracks"] == review


@pytest.mark.asyncio
async def test_remote_worker_engine_http_checks_track_ids_capability() -> None:
    """AC 10: RemoteWorkerEngine probes /api/health capabilities before sending explicit track IDs."""
    from aiohttp.test_utils import TestServer

    from downstream.downloader.core.engine.remote_worker import RemoteWorkerEngine

    received_bodies: list[dict[str, Any]] = []
    capabilities: list[str] = []

    async def handle_health(_req: aiohttp_web.Request) -> aiohttp_web.Response:
        body: dict[str, Any] = {"status": "ok", "version": "6.0.0", "draining": False}
        if capabilities:
            body["capabilities"] = list(capabilities)
        return aiohttp_web.json_response(body)

    async def handle_download(req: aiohttp_web.Request) -> aiohttp_web.Response:
        payload = await req.json()
        received_bodies.append(payload)
        return aiohttp_web.json_response(
            {"job_id": "job-1", "status": "queued", "created_time": "2026-01-01T00:00:00Z"}
        )

    app = aiohttp_web.Application()
    app.router.add_get("/api/health", handle_health)
    app.router.add_post("/api/download", handle_download)

    async with TestServer(app) as server:
        url = str(server.make_url("")).rstrip("/")
        client = RemoteWorkerEngine(url, name="remote-box")
        try:
            with pytest.raises(EngineError) as exc_info:
                await client.jobs.start(
                    "TEST",
                    "show-1",
                    options={"audio_ids": ["a-en-20"], "subtitle_ids": ["s-en-comm"]},
                )
            assert exc_info.value.code is APIErrorCode.INVALID_PARAMETERS
            assert "remote-box" in str(exc_info.value)
            assert not received_bodies

            started = await client.jobs.start("TEST", "show-1", options={"a_lang": ["en"]})
            assert started.job_id == "job-1"
            assert received_bodies[-1]["a_lang"] == ["en"]

            capabilities.append(CAPABILITY_TRACK_IDS)
            started_ids = await client.jobs.start(
                "TEST",
                "show-1",
                options={
                    "video_ids": ["v-1080-avc"],
                    "audio_ids": ["a-en-20", "a-fr-51"],
                    "subtitle_ids": ["s-en-comm"],
                },
            )
            assert started_ids.job_id == "job-1"
            assert received_bodies[-1]["video_ids"] == ["v-1080-avc"]
            assert received_bodies[-1]["audio_ids"] == ["a-en-20", "a-fr-51"]
            assert received_bodies[-1]["subtitle_ids"] == ["s-en-comm"]

            pins = {"reviewed_tracks": {"0": {"video": ["v"], "audio": ["a"], "subtitles": []}}}
            with pytest.raises(EngineError, match="Update the worker"):
                await client.jobs.start("TEST", "show-1", options=pins)
            assert "reviewed_tracks" not in received_bodies[-1]
            capabilities.append("reviewed_tracks")
            await client.jobs.start("TEST", "show-1", options=pins)
            assert received_bodies[-1]["reviewed_tracks"] == pins["reviewed_tracks"]

            capabilities.clear()
            health = await client.system.health()
            assert CAPABILITY_TRACK_IDS not in health.capabilities
            before_count = len(received_bodies)
            with pytest.raises(EngineError) as downgraded_exc:
                await client.jobs.start(
                    "TEST",
                    "show-1",
                    options={"audio_ids": ["a-en-20"]},
                )
            assert downgraded_exc.value.code is APIErrorCode.INVALID_PARAMETERS
            assert len(received_bodies) == before_count
        finally:
            await client.close()


def test_build_season_tracks_marks_whitespace_padded_ids_as_placeholder() -> None:
    """Leading or trailing whitespace in a raw track ID marks id_placeholder=True so picker falls back."""
    parts = [
        {
            "video": [
                {"id": " v-1080 ", "height": 1080, "width": 1920, "codec": "AVC", "range": "SDR", "bitrate": 8000},
            ],
            "audio": [
                {"id": "a-en-20\n", "language": "en", "codec": "AAC", "channels": "2.0", "bitrate": 192},
                {"id": "a-clean", "language": "fr", "codec": "AAC", "channels": "2.0", "bitrate": 192},
            ],
            "subtitles": [],
            "chapters": [],
        }
    ]
    built = tracks.build_season_tracks(parts, runtime_minutes=45)
    assert built["video"][0]["id"] == "v-1080"
    assert built["video"][0]["id_placeholder"] is True
    audio_by_id = {t["id"]: t for t in built["audio"]}
    assert audio_by_id["a-en-20"]["id_placeholder"] is True
    assert audio_by_id["a-clean"]["id_placeholder"] is False


def test_paused_remote_video_review_waits_for_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    coord = sync.JobCoordinator(data_dir=tmp_path)
    remote = FakeEngine(health=HealthInfo(status="ok", version="1", capabilities=()))
    run = sync.EpisodeRun(
        {"series": {"title": "Show", "tvdbId": 1}, "seasonNumber": 1, "episodeNumber": 1},
        {"service": "TEST"},
        "manual",
        batch="batch",
        coordinator=coord,
    )
    payload = {"service": "TEST", "title_id": "show", "reviewed_video_ids": {"0": ["v"]}}
    paused = threading.Event()
    wait = coord.slots.wait

    def waiting(*args, **kwargs):
        paused.set()
        return wait(*args, **kwargs)

    monkeypatch.setattr(coord.slots, "wait", waiting)
    coord.pause_job("batch", True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        started = pool.submit(sync.submit_job, remote.sync(), payload, run, backend="nas")
        try:
            assert paused.wait(2)
            assert not remote.recorded("jobs.start")
        finally:
            coord.pause_job("batch", False)
        assert started.result(timeout=5)
    assert [kw["options"] for _, kw in remote.recorded("jobs.start")] == [{"reviewed_video_ids": {"0": ["v"]}}]


def test_submit_job_rechecks_pause_after_remote_health_check(tmp_path: Path) -> None:
    """A pause arriving while the remote capability health check is in flight stops job submission."""
    coord = sync.JobCoordinator(data_dir=tmp_path)
    batch = "batch-pause"
    started_calls: list[dict[str, Any]] = []

    class _PausingSystem:
        def health(self) -> HealthInfo:
            coord.paused_jobs.add(batch)
            return HealthInfo(status="ok", version="1", capabilities=(CAPABILITY_TRACK_IDS,))

    class _RecordingJobs:
        def start(self, service: str, title_id: str, *, options: dict[str, Any] | None = None) -> Any:
            started_calls.append({"service": service, "title_id": title_id, "options": options})
            raise AssertionError("jobs.start must not run after pause cancels submission")

    fake_engine = type(
        "FakeRemoteSyncEngine",
        (),
        {"system": _PausingSystem(), "jobs": _RecordingJobs()},
    )()
    run = sync.EpisodeRun(
        {"series": {"title": "Show", "tvdbId": 1}, "seasonNumber": 1, "episodeNumber": 1},
        {"service": "TEST"},
        "manual",
        batch=batch,
        coordinator=coord,
    )
    run.card["backend"] = "remote-box"
    resumed_checks: list[tuple[str, str]] = []

    def _cancel_on_pause(run_id: str, batch_id: str, _still_active: Any) -> bool:
        resumed_checks.append((run_id, batch_id))
        return False

    coord.await_job_resume = _cancel_on_pause  # type: ignore[method-assign]

    with pytest.raises(sync.JobFailed) as exc_info:
        sync.submit_job(
            fake_engine,  # type: ignore[arg-type]
            {"service": "TEST", "title_id": "show-1", "audio_ids": ["a-en-20"]},
            run,
            backend="remote-box",
        )
    assert exc_info.value.status == "cancelled"
    assert resumed_checks == [(run.id, batch)]
    assert not started_calls


@pytest.mark.parametrize("flag", ["--video-ids", "--audio-ids", "--subtitle-ids"])
@pytest.mark.parametrize("bad", ["-x", "--no-mux", "id1,--proxy", "has space", "id\n1", "id\x001", ","])
def test_web_check_options_rejects_untrusted_track_ids(flag: str, bad: str) -> None:
    """AC 12: Web API option validation rejects untrusted track IDs."""
    with pytest.raises(aiohttp_web.HTTPBadRequest):
        web_mod.check_options({flag: bad}, options.dl_specs(), "this download")


@pytest.mark.parametrize("flag", ["--video-ids", "--audio-ids", "--subtitle-ids"])
@pytest.mark.parametrize(
    "bad",
    [
        ["--proxy"],
        ["has space"],
        ["a,b"],
        ["v-1080", "--no-mux"],
        ["id\n1"],
        ["id\x001"],
    ],
)
def test_direct_options_rejects_untrusted_track_ids(flag: str, bad: list[str]) -> None:
    """AC 12: Direct POST /api/ui/download option validation rejects untrusted track IDs with HTTP 400."""
    with pytest.raises(aiohttp_web.HTTPBadRequest):
        web_mod.direct_options({flag: bad}, options.dl_specs())


def test_direct_options_accepts_valid_track_ids() -> None:
    """Direct POST /api/ui/download option validation accepts valid track-ID lists."""
    parsed = web_mod.direct_options(
        {"--video-ids": ["v-1080"], "--audio-ids": ["a-en-20", "a-fr-51"], "--subtitle-ids": ["s-en-comm"]},
        options.dl_specs(),
    )
    assert parsed == {
        "--video-ids": ["v-1080"],
        "--audio-ids": ["a-en-20", "a-fr-51"],
        "--subtitle-ids": ["s-en-comm"],
    }


def test_command_line_renders_valid_track_ids_and_never_emits_option_injection() -> None:
    """AC 12: command_line renders valid track IDs safely and drops the entire flag if any ID is unsafe."""
    cmd = options.command_line(
        {
            "service": "TEST",
            "title_id": "show-1",
            "video_ids": ["v-1080"],
            "audio_ids": ["a-en-20", "a-fr-51"],
            "subtitle_ids": ["s-en-comm"],
        }
    )
    tokens = shlex.split(cmd)
    assert "--video-ids" in tokens and tokens[tokens.index("--video-ids") + 1] == "v-1080"
    assert "--audio-ids" in tokens and tokens[tokens.index("--audio-ids") + 1] == "a-en-20,a-fr-51"
    assert "--subtitle-ids" in tokens and tokens[tokens.index("--subtitle-ids") + 1] == "s-en-comm"

    single = options.command_line(
        {
            "service": "TEST",
            "title_id": "show-1",
            "audio_ids": ["a-en-20"],
        }
    )
    single_tokens = shlex.split(single)
    assert single_tokens[single_tokens.index("--audio-ids") + 1] == "a-en-20"

    unsafe = options.command_line(
        {
            "service": "TEST",
            "title_id": "show-1",
            "audio_ids": ["--proxy", "a-en-20"],
        }
    )
    unsafe_tokens = shlex.split(unsafe)
    assert "--audio-ids" not in unsafe_tokens
    assert not any(
        tok == "--proxy" or tok.startswith("--proxy=") or tok.startswith("--proxy,") for tok in unsafe_tokens
    )
    assert "a-en-20" not in unsafe_tokens
    assert json.loads(json.dumps(unsafe)) == unsafe
