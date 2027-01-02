"""Choose Tracks opens with the tracks that a one-click download of the same request keeps (#294).

Both sides of each comparison are real. One service hands the same ``Tracks`` to a listing through the engine, whose
answer ``build_season_tracks`` turns into the picker default, and to the download job of the same request.
"""

from __future__ import annotations

import copy
import secrets
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

from downstream.downloader.core import binaries
from downstream.downloader.core.api import job_preview
from downstream.downloader.core.api.download_manager import perform_download
from downstream.downloader.core.api.errors import EngineError
from downstream.downloader.core.api.job_admission import job_spec
from downstream.downloader.core.config import config
from downstream.downloader.core.engine import EmbeddedEngine, RemoteWorkerEngine
from downstream.downloader.core.engine.sync_adapter import SyncEngine, get_default_loop_bridge
from downstream.downloader.core.service import Service
from downstream.downloader.core.titles import Episode, Series
from downstream.downloader.core.tracks import Audio, Subtitle, Tracks, Video
from downstream.downloader.core.tracks.selection import TrackSelection
from downstream.downloader.core.update_checker import UpdateChecker
from downstream.web import quality, sync, tracks
from tests.downloader.lang_selection.test_kind_only_selection import Selected
from tests.services.ATVP.test_atvp import alternate_mix_tracks
from tests.web.test_refused_filters import KEY, StandIn, adapter, amazon_refusal, server  # noqa: F401 (fixtures)
from tests.web.test_stream_profiles import config_for
from tests.web.web_helpers import _reload_web

pytestmark = pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)

SHOW = {"service": "AMZN", "title": "show", "ladder": "off"}
LISTS = ("range_priority", "vcodec_priority", "acodec_priority", "audio_quality_priority")


def video(
    id_: str,
    codec: Video.Codec = Video.Codec.HEVC,
    range_: Video.Range = Video.Range.SDR,
    height: int = 2160,
    kbps: int | None = 9000,
    language: str = "en",
    **extra: Any,
) -> Video:
    return Video(
        id_=id_,
        url=f"https://cdn.example/{id_}",
        language=language,
        codec=codec,
        range_=range_,
        width=height * 16 // 9,
        height=height,
        bitrate=kbps and kbps * 1000,
        **extra,
    )


def audio(
    id_: str,
    codec: Audio.Codec = Audio.Codec.EC3,
    channels: str | None = "5.1",
    kbps: int | None = 640,
    language: str = "en",
    **extra: Any,
) -> Audio:
    return Audio(
        id_=id_,
        url=f"https://cdn.example/{id_}",
        language=language,
        codec=codec,
        channels=channels,
        bitrate=kbps and kbps * 1000,
        **extra,
    )


VIDEOS = [
    video("hevc-dv", range_=Video.Range.DV, kbps=18000),
    video("hevc-hdr10", range_=Video.Range.HDR10, kbps=16000),
    video("hevc-sdr", kbps=14000),
    video("avc-sdr", Video.Codec.AVC, kbps=12000),
    video("avc-sdr-1080", Video.Codec.AVC, height=1080, kbps=6000),
]
AUDIO = [
    audio("atmos-51", kbps=768, joc=16),
    audio("ec3-51"),
    audio("ec3-20", channels="2.0", kbps=224),
    audio("aac-51", Audio.Codec.AAC, kbps=192),
    audio("aac-20", Audio.Codec.AAC, "2.0", 128),
    audio("fr-aac-20", Audio.Codec.AAC, "2.0", 128, "fr"),
]
HYBRID_VIDEOS = [
    video("hevc-hdr10-1080", range_=Video.Range.HDR10, height=1080, kbps=8000),
    video("av1-hdr10-1080", Video.Codec.AV1, Video.Range.HDR10, 1080, 9000),
    video("hevc-dv-1080", range_=Video.Range.DV, height=1080, kbps=7000),
]


class Choice(SimpleNamespace):
    """One title, asked for by a listing and by a download job."""

    def parts(self, engine: Any = None, **request: Any) -> list[dict]:
        """The listing that Choose Tracks asks for."""
        asked = {"service": "AMZN", "title_id": "show", "wanted": ["S01E01"], **request}
        engine = engine or SyncEngine(EmbeddedEngine())
        return sync.list_tracks(SHOW, {}, asked, quality.EVERY_TRACK, engine, for_choice=True)

    def picker(self, engine: Any = None, show: dict = SHOW, web_config: dict | None = None, **request: Any) -> dict:
        """The Choose Tracks defaults of the title."""
        parts = self.parts(engine, **request)
        return tracks.build_season_tracks(parts, show=show, config=web_config or {}, request=request)["defaults"]

    def downloader(self, **request: Any) -> dict[str, list[str]]:
        """The track ids that the download job of the same request keeps."""
        spec = job_spec({"service": "AMZN", "title_id": "show", "wanted": ["S01E01"], **request}, None, None)
        saved = dict(vars(config))
        try:
            perform_download("job", spec.service, spec.title_id, spec.params)
        except Selected as kept:
            return kept.ids
        finally:
            vars(config).clear()
            vars(config).update(saved)
        raise AssertionError("the job ended before its track selection")


@pytest.fixture
def choice(adapter: type[StandIn], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Choice]:  # noqa: F811
    case = Choice(tracks=Tracks([*VIDEOS, *AUDIO]), language="en")

    def get_titles(self: StandIn) -> Series:
        return Series([Episode(id_="ep-1", service=StandIn, title="Show", season=1, number=1, language=case.language)])

    def kept(self: Tracks, *args: Any, **kwargs: Any) -> None:
        raise Selected(self)

    monkeypatch.setattr(StandIn, "get_titles", get_titles)
    monkeypatch.setattr(StandIn, "get_tracks", lambda self, title: Tracks(copy.deepcopy(list(case.tracks))))
    monkeypatch.setattr(Tracks, "tree", kept)
    monkeypatch.setattr(Service, "_input_bridge", None, raising=False)  # for alternate_mix_tracks
    monkeypatch.setattr("downstream.downloader.core.providers.search_metadata", lambda *args, **kwargs: None)
    monkeypatch.setattr("downstream.downloader.commands.dl.fairplay_only", lambda *args: False)  # it loads playlists
    monkeypatch.setattr(binaries, "DoviTool", Path("/unused/dovi_tool"), raising=False)
    for section in ("video", "audio", "services", "serve", "dl"):
        monkeypatch.setattr(config, section, {}, raising=False)
    monkeypatch.setattr(config, "hdr10plus_probe", False)
    monkeypatch.setattr(config, "key_vaults", [])
    monkeypatch.setattr(config, "output_template", {"series": "{title} {season_episode}"})
    monkeypatch.setattr(config.directories, "temp", tmp_path / "temp")
    yield case


def agree(choice: Choice, **request: Any) -> dict[str, Any]:
    """The picker default, once it is checked against what the download job of the same request keeps."""
    default, kept = choice.picker(**request), choice.downloader(**request)
    assert sorted(default["audio"]) == sorted(kept["audio"])
    assert default["video"] in kept["video"] or not kept["video"] and default["video"] is None
    return default


def as_today(choice: Choice, **request: Any) -> dict[str, Any]:
    """The default without a word from the downloader, as before #294."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(job_preview.JobPreview, "selected", lambda *args: {})
        return choice.picker(**request)


# the two cases that the first attempt got wrong


def test_the_commentary_beside_the_main_audio_track_is_kept(choice: Choice) -> None:
    choice.tracks = alternate_mix_tracks()
    names = {track.id: (str(track.language), track.codec, track.name) for track in choice.tracks.audio}
    main, commentary = choice.downloader(acodec_priority=["AAC"])["audio"]
    assert names[main] == ("en", Audio.Codec.AAC, None)
    assert names[commentary] == ("en", Audio.Codec.AAC, "English Commentary")
    assert choice.picker(acodec_priority=["AAC"])["audio"] == [main]
    assert choice.downloader(audio_ids=[commentary])["audio"] == [commentary]


def test_a_hybrid_keeps_its_hevc_base_whatever_codec_is_listed_first(choice: Choice) -> None:
    choice.tracks = Tracks([*HYBRID_VIDEOS, *AUDIO])
    request = {"range": ["HYBRID"], "quality": [2160], "best_available": True, "vcodec_priority": ["AV1"]}
    default = agree(choice, **request)
    assert choice.downloader(**request)["video"] == ["hevc-hdr10-1080", "hevc-dv-1080"]
    assert (default["video"], default["video_range"]) == ("hevc-hdr10-1080", "HYBRID")


# what each list does


@pytest.mark.parametrize(
    ("request_", "video_id", "audio_ids"),
    [
        ({"vcodec_priority": ["AVC"]}, "avc-sdr", ["atmos-51"]),
        ({"range_priority": ["SDR"]}, "hevc-sdr", ["atmos-51"]),
        ({"range_priority": ["HDR10", "SDR"]}, "hevc-hdr10", ["atmos-51"]),
        ({"acodec_priority": ["AAC"]}, "hevc-sdr", ["aac-51"]),
        ({"audio_quality_priority": ["2.0"], "no_atmos": True}, "hevc-sdr", ["ec3-20"]),
        ({"acodec_priority": ["AAC"], "audio_quality_priority": ["2.0"]}, "hevc-sdr", ["aac-20"]),
        ({"vcodec": ["HEVC"], "vcodec_priority": ["AVC"]}, "hevc-sdr", ["atmos-51"]),
        ({"range": ["HDR10"], "range_priority": ["SDR"]}, "hevc-hdr10", ["atmos-51"]),
        ({"acodec": ["EC3"], "acodec_priority": ["AAC"], "no_atmos": True}, "hevc-sdr", ["ec3-51"]),
        ({"vcodec_priority": ["VP9"], "range_priority": ["HLG"]}, "hevc-dv", ["atmos-51"]),
        ({"acodec_priority": ["FLAC"], "audio_quality_priority": ["7.1"]}, "hevc-sdr", ["atmos-51"]),
        ({"quality": [1080], "vcodec_priority": ["HEVC"]}, "avc-sdr-1080", ["atmos-51"]),
        ({"a_lang": ["fr", "en"], "acodec_priority": ["AAC"]}, "hevc-sdr", ["fr-aac-20", "aac-51"]),
        ({"a_lang": ["all", "-fr"], "acodec_priority": ["AAC"]}, "hevc-sdr", ["aac-51"]),
        ({"no_video": True, "acodec_priority": ["AAC"]}, None, ["aac-51"]),
        ({"video_only": True, "vcodec_priority": ["AVC"]}, "avc-sdr", []),
    ],
    ids=lambda value: ",".join(value) if isinstance(value, dict) else "",
)
def test_the_default_is_what_the_downloader_keeps(
    choice: Choice, request_: dict[str, Any], video_id: str | None, audio_ids: list[str]
) -> None:
    default = agree(choice, **request_)
    assert (default["video"], default["audio"]) == (video_id, audio_ids)


def test_a_hybrid_request_that_makes_no_hybrid_keeps_the_other_range(choice: Choice) -> None:
    request = {"range": ["HYBRID", "SDR"], "best_available": True, "vcodec": ["AVC"], "range_priority": ["DV"]}
    default = agree(choice, **request)
    assert default["video"] == "avc-sdr"
    assert "video_range" not in default


def test_a_hybrid_keeps_the_top_of_the_bitrate_range(choice: Choice) -> None:
    choice.tracks = Tracks([*HYBRID_VIDEOS, *AUDIO])
    default = agree(choice, range=["HYBRID"], vbitrate_range="0-8500", vcodec_priority=["AV1"])
    assert (default["video"], default["video_max_kbps"]) == ("hevc-hdr10-1080", 8500)


# where a list is set


def test_a_list_of_the_downloaders_own_config_is_honoured_and_a_series_list_replaces_it(choice: Choice) -> None:
    config.video["codec_priority"], config.audio["codec_priority"] = ["AVC"], ["AAC"]
    default = agree(choice)
    assert (default["video"], default["audio"]) == ("avc-sdr", ["aac-51"])
    default = agree(choice, vcodec_priority=["HEVC"], acodec_priority=["EC3"])
    assert (default["video"], default["audio"]) == ("hevc-sdr", ["ec3-51"])


def test_a_list_of_the_service_config_is_honoured(choice: Choice) -> None:
    config.services["AMZN"] = {"dl": {"acodec_priority": ["AAC"]}, "audio": {"language_priority": ["fr"]}}
    audio = agree(choice, a_lang=["best"])["audio"]
    assert audio == ["fr-aac-20", "aac-51"]
    assert config.audio == {}


def test_an_empty_list_clears_the_one_in_the_downloaders_config(choice: Choice) -> None:
    config.video["codec_priority"], config.audio["codec_priority"] = ["AVC"], ["AAC"]
    default = agree(choice, vcodec_priority=[])
    assert (default["video"], default["audio"]) == ("hevc-sdr", ["aac-51"])
    cleared = dict.fromkeys(LISTS, [])
    assert choice.picker(**cleared) == as_today(choice, **cleared)


@pytest.mark.parametrize("where", ["request", "config"])
def test_an_unknown_name_in_a_list_leaves_the_default_as_before(
    choice: Choice, caplog: pytest.LogCaptureFixture, where: str
) -> None:
    request = {"vcodec_priority": ["AVC", "MPEG9"]}
    if where == "config":
        config.video["codec_priority"] = request.pop("vcodec_priority")
    default = choice.picker(**request)
    assert "'MPEG9' is not a video codec" in caplog.text
    assert default["video"] == "hevc-dv"


def test_a_hybrid_that_the_job_generates_keeps_the_range_it_names(choice: Choice) -> None:
    choice.tracks = Tracks([*HYBRID_VIDEOS[:2], *AUDIO])
    default = agree(choice, range=["HDR10"], generate_dv=True, vcodec_priority=["AV1"])
    assert default["video"] == "hevc-hdr10-1080"
    assert "video_range" not in default


# what stays as before


def test_a_job_that_takes_its_language_from_metadata_gives_no_choice(choice: Choice) -> None:
    request = {"vcodec_priority": ["AVC"], "anilist_id": "21"}
    assert "selected" in choice.parts(**request)[0]
    assert "selected" not in choice.parts(**request, enrich=True)[0]


@pytest.mark.usefixtures("choice")
@pytest.mark.parametrize("flag", ["real_video_bitrate", "real_audio_bitrate"])
def test_a_job_that_probes_bitrates_has_no_preview(monkeypatch: pytest.MonkeyPatch, flag: str) -> None:
    plan = job_preview.api_plan({})
    monkeypatch.setattr(job_preview, "api_plan", lambda *args: plan)
    assert job_preview.job_preview({}, "AMZN", "show", None) is not None

    plan.params[flag] = True
    assert job_preview.job_preview({}, "AMZN", "show", None) is None


@pytest.mark.parametrize("request_", [{}, {"quality": [1080]}, {"range": ["HDR10"]}, {"a_lang": ["fr"]}])
def test_without_a_list_the_default_stays_as_before(choice: Choice, request_: dict[str, Any]) -> None:
    [part] = choice.parts(**request_)
    assert "selected" not in part
    assert part["download_video_ids"] == choice.downloader(**request_)["video"]
    assert choice.picker() | {"subtitles": []} == {
        "video": "hevc-dv",
        "audio": ["atmos-51"],
        "subtitles": [],
        "chapters": False,
    }


def test_a_quality_ladder_decides_before_any_list(choice: Choice) -> None:
    ladder = {"name": "HDR", "steps": [{"codec": "HEVC", "range": "HDR10", "min": 2160, "max": 2160}], "audio": ["en"]}
    laddered = {"show": {**SHOW, "ladder": "HDR"}, "web_config": {"quality_ladders": [ladder]}}
    default = choice.picker(**laddered, vcodec_priority=["AVC"], acodec_priority=["AAC"])
    assert default["video"] == "hevc-hdr10"
    assert default == choice.picker(**laddered)


def test_a_language_priority_alone_ranks_the_variants_of_a_language(choice: Choice) -> None:
    choice.tracks = Tracks(
        [VIDEOS[2], audio("gb", language="en-GB", kbps=640), audio("au", language="en-AU", kbps=448)]
    )
    config.audio["language_priority"] = ["en-AU"]
    request = {"lang": ["en"]}
    assert choice.picker(**request)["audio"] == choice.downloader(**request)["audio"] == ["au"]


def test_the_subtitle_mode_of_the_service_counts(choice: Choice) -> None:
    sdh = Subtitle(id_="sdh", url="https://cdn.example/sdh", language="en", codec=Subtitle.Codec.WebVTT, sdh=True)
    choice.tracks = Tracks([*VIDEOS, *AUDIO, sdh])
    request = {"require_subs": ["en"], "vcodec_priority": ["AVC"]}
    assert agree(choice, **request)["video"] == "avc-sdr"
    config.services["AMZN"] = {"subtitle": {"sdh_mode": "off"}}
    with pytest.raises(EngineError, match="Required subtitle language"):
        choice.downloader(**request)
    assert "selected" not in choice.parts(**request)[0]
    assert agree(choice, **request, sdh_mode="in_addition")["video"] == "avc-sdr"


def test_a_streaming_profile_decides_before_any_list(choice: Choice) -> None:
    profiled = {"show": {"service": "AMZN", "title": "show"}, "web_config": config_for("Maximum Quality")}
    default = choice.picker(**profiled, vcodec_priority=["AVC"], acodec_priority=["AAC"])
    assert default["video"] == "hevc-dv"
    assert default == choice.picker(**profiled)


def test_a_title_that_the_job_would_skip_keeps_the_default_of_before(choice: Choice) -> None:
    request = {"a_lang": ["ja"], "vcodec_priority": ["AVC"]}
    assert choice.picker(**request) == as_today(choice, **request)


def test_a_failure_to_select_still_lists_the_tracks(
    choice: Choice, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*args: Any) -> None:
        raise ZeroDivisionError("no pick")

    monkeypatch.setattr(TrackSelection, "select", broken)
    assert choice.picker(vcodec_priority=["AVC"])["video"] == "hevc-dv"
    assert "no pick" in caplog.text


# parts and workers


def test_a_service_that_refuses_the_listing_filters_is_asked_for_a_choice_again(
    choice: Choice, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing = StandIn.get_tracks

    def get_tracks(self: StandIn, title: Episode) -> Tracks:
        if self.track_request.range_fallback:
            raise amazon_refusal()
        return listing(self, title)

    monkeypatch.setattr(StandIn, "get_tracks", get_tracks)
    assert choice.picker(vcodec_priority=["AVC"])["video"] == "avc-sdr"


def test_every_part_of_a_split_episode_adds_its_audio(choice: Choice) -> None:
    parts = choice.parts(acodec_priority=["AAC"])
    twin = copy.deepcopy(parts[0])
    for track in [*twin["video"], *twin["audio"]]:  # the same ids, but not the same tracks
        track["bitrate"] += 1
    rows = tracks.build_season_tracks([*parts, twin], show=SHOW, config={}, request={})
    chosen = [row for row in rows["audio"] if row["id"] in rows["defaults"]["audio"]]
    assert rows["defaults"]["video"] == "hevc-sdr"
    assert sorted((row["codec"], row["channels"], row["bitrate"]) for row in chosen) == [
        ("AAC", "5.1", 192),
        ("AAC", "5.1", 193),
    ]


def test_a_part_that_the_job_skips_leaves_the_choice_to_the_others(choice: Choice) -> None:
    kept, skipped = choice.parts(vcodec_priority=["AVC"], acodec_priority=["AAC"])[0], choice.parts(a_lang=["ja"])[0]
    assert "selected" not in skipped
    for parts in ([kept, skipped], [skipped, kept]):
        default = tracks.build_season_tracks(parts, show=SHOW, config={}, request={})["defaults"]
        assert (default["video"], default["audio"]) == ("avc-sdr", ["aac-51"])


def test_a_worker_that_does_not_send_its_choice_leaves_the_default_as_before(choice: Choice) -> None:
    parts = choice.parts(vcodec_priority=["AVC"])
    assert parts[0].pop("selected")["video"] == ["avc-sdr"]
    request = {"vcodec_priority": ["AVC"]}
    old = tracks.build_season_tracks(parts, show=SHOW, config={}, request=request)["defaults"]
    assert old == as_today(choice, **request)
    assert old["video"] == "hevc-dv"


@pytest.fixture
def remote_worker(
    server: str,  # noqa: F811
) -> Iterator[SyncEngine]:
    engine = RemoteWorkerEngine(server, api_key=KEY, name="worker")
    try:
        yield SyncEngine(engine)
    finally:
        get_default_loop_bridge().run(engine.close())


@pytest.mark.parametrize(("priority", "legacy"), [([], False), (["HDR10", "SDR"], False), (["HDR10", "SDR"], True)])
def test_off_review_uses_the_listing_workers_range_settings(
    choice, remote_worker, monkeypatch, tmp_path, priority, legacy
):
    config.video["range_priority"] = priority
    if not priority:
        config.serve["range"] = ["HDR10"]
    wanted = {"service": "AMZN", "title_id": "show", "wanted": ["S01E01"]}
    expected = choice.downloader()
    if legacy:
        monkeypatch.setattr(job_preview.JobPreview, "selected", lambda *args: {})
    list_tracks = sync.list_tracks

    def listed(*args, **kwargs):
        parts = list_tracks(*args, **kwargs)
        config.serve.clear()
        config.video["range_priority"] = ["SDR", "HDR10"]
        return parts

    monkeypatch.setattr(sync, "resolve_worker", lambda *a, **k: ("worker", remote_worker))
    monkeypatch.setattr(sync, "seen_by_worker", lambda *a: str(tmp_path))
    monkeypatch.setattr(sync, "wrong_number", lambda *a: None)
    monkeypatch.setattr(sync, "download_request", lambda *a: dict(wanted))
    monkeypatch.setattr(sync, "list_tracks", listed)
    episode = {"seasonNumber": 1, "episodeNumber": 1}
    ranked, errors, *_ = sync._probe_and_rank_episode_sources({"sources": [SHOW]}, episode, {}, tmp_path, manual=True)
    assert expected["video"] == ["hevc-hdr10"]
    if legacy:
        assert not ranked, ranked[0]["review"]["video"]
        assert (
            str(errors[0][2])
            == "DownStream could not verify the remote video. Update the worker or choose another source."
        )
    else:
        assert not errors
        assert ranked[0]["review"]["video"]["range"] == "HDR10"


def test_a_remote_worker_chooses_by_its_own_lists(choice: Choice, remote_worker: SyncEngine) -> None:
    config.video["codec_priority"], config.audio["codec_priority"] = ["AVC"], ["AAC"]
    default = choice.picker(remote_worker)
    assert (default["video"], default["audio"]) == ("avc-sdr", ["aac-51"])
    with pytest.raises(EngineError, match="download_params parameter: must be an object"):
        remote_worker.catalogue.list_tracks("AMZN", "show", options={"download_params": ["AVC"]})
    with pytest.raises(EngineError, match="use_download_filters parameter: must be a boolean"):
        remote_worker.catalogue.list_tracks("AMZN", "show", options={"use_download_filters": "false"})


@pytest.mark.parametrize(
    ("defaults", "series"),
    [
        ({"--acodec-priority": "AAC"}, {}),
        ({"--vcodec-priority": "HEVC", "--acodec-priority": "EC3"}, {"--vcodec-priority": "AVC"}),
        ({}, {"--range": "HYBRID", "--vcodec-priority": "AV1", "--best-available": True}),
    ],
    ids=["web-defaults", "series-over-defaults", "hybrid"],
)
async def test_the_tracks_endpoint_selects_the_main_mix_the_download_keeps(
    choice: Choice, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, defaults: dict, series: dict
) -> None:
    choice.tracks = Tracks([*VIDEOS, *HYBRID_VIDEOS, *alternate_mix_tracks().audio])
    web_mod = _reload_web(tmp_path, monkeypatch)
    engine = EmbeddedEngine()
    web_mod.sonarr_sync.set_engine(engine)
    password = secrets.token_hex(8)
    cfg = web_mod.read_config()
    cfg["auth"] = {"password": web_mod.hash_password(password), "secret": secrets.token_hex(8)}
    cfg["defaults"] = defaults
    cfg["series"] = {7: {"service": "AMZN", "title": "show", "options": series, "service_options": {}}}
    web_mod.write_config(cfg)
    episode = {"id": 1, "seasonNumber": 1, "episodeNumber": 1, "title": "Pilot", "airDateUtc": "2026-01-01T00:00:00Z"}
    show = {"id": 70, "tvdbId": 7, "title": "Show", "runtime": 45}
    monkeypatch.setattr(web_mod.sonarr_sync, "sonarr_series", lambda wanted, keep=3600: {7: show})
    monkeypatch.setattr(web_mod.sonarr_sync, "sonarr_get", lambda path, **kw: [episode] if path == "episode" else [])
    monkeypatch.setattr(web_mod.sonarr_sync, "no_cdm", lambda *args, **kwargs: "")
    monkeypatch.setattr(web_mod, "check_update", lambda: None)
    monkeypatch.setattr(UpdateChecker, "check_for_updates_sync", lambda *args: None)
    requests_: list[dict] = []
    download_request = web_mod.sonarr_sync.download_request

    def asked(*args: Any, **kwargs: Any) -> dict:
        requests_.append(download_request(*args, **kwargs))
        return requests_[-1]

    monkeypatch.setattr(web_mod.sonarr_sync, "download_request", asked)
    app = web_mod.build_app(
        engine=engine,
        register_loops=False,
        serve_cfg={"api_secret": secrets.token_hex(8)},
        enable_docs=False,
        enable_dashboard=False,
        serve_widevine=False,
        serve_playready=False,
    )
    headers = {"X-DownStream": "1"}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/login", json={"password": password}, headers=headers)).status == 200
        answer = await client.post("/api/series/7/tracks", json={"seasons": [1]}, headers=headers)
        season = (await answer.json())["seasons"]["1"]
    assert "error" not in season
    [request] = requests_
    kept = choice.downloader(**{k: v for k, v in request.items() if k != "output_dir"})
    assert kept["video"][0] == season["defaults"]["video"]
    main, commentary = kept["audio"]
    assert season["defaults"]["audio"] == [main]
    assert [row["id"] for row in season["audio"] if row["track_name"] == "English Commentary"] == [commentary]
