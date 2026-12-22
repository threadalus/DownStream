"""Tests for explicit per-track-ID selection in downloader TrackSelection, CLI, and REST API (#293)."""

from __future__ import annotations

from dataclasses import fields
from types import SimpleNamespace
from typing import Any

import click
import pytest

from downstream.downloader.commands.dl import dl
from downstream.downloader.core.dl_options import DEFAULT_DOWNLOAD_PARAMS, cast_dl_params
from downstream.downloader.core.run_plan import PlanError, api_plan, check_options
from downstream.downloader.core.titles import Episode
from downstream.downloader.core.tracks import Audio, Subtitle, Tracks, Video
from downstream.downloader.core.tracks.selection import Kept, Skip, TrackSelection
from tests.downloader.admission import refusal


class EXAMPLE:
    """Test service marker class."""


def selection(**flags: Any) -> TrackSelection:
    """Build a TrackSelection with every filter off except the supplied flags."""
    off: dict[str, Any] = {}
    for flag in fields(TrackSelection):
        off[flag.name] = None if "None" in str(flag.type) else [] if str(flag.type).startswith("list") else False
    return TrackSelection(**{**off, **flags})


def video(id_: str = "v1", language: str = "en", **kwargs: Any) -> Video:
    kwargs.setdefault("codec", Video.Codec.AVC)
    kwargs.setdefault("range_", Video.Range.SDR)
    kwargs.setdefault("height", 1080)
    kwargs.setdefault("width", 1920)
    return Video(id_=id_, url=f"https://cdn.example/{id_}", language=language, **kwargs)


def audio(id_: str = "a1", language: str = "en", **kwargs: Any) -> Audio:
    kwargs.setdefault("codec", Audio.Codec.AAC)
    kwargs.setdefault("channels", "2.0")
    return Audio(id_=id_, url=f"https://cdn.example/{id_}", language=language, **kwargs)


def subtitle(id_: str = "s1", language: str = "en", **kwargs: Any) -> Subtitle:
    kwargs.setdefault("codec", Subtitle.Codec.WebVTT)
    return Subtitle(id_=id_, url=f"https://cdn.example/{id_}", language=language, **kwargs)


def episode(*tracks: Any, language: str = "en") -> Episode:
    title = Episode(id_="show-s01-e001", service=EXAMPLE, title="Show", season=1, number=1, language=language)
    title.tracks = Tracks(list(tracks))
    return title


def kept(outcome: Kept | Skip) -> dict[str, list[str]]:
    assert isinstance(outcome, Kept), outcome
    return {
        "video": [t.id for t in outcome.tracks.videos],
        "audio": [t.id for t in outcome.tracks.audio],
        "subs": [t.id for t in outcome.tracks.subtitles],
    }


def test_same_language_subtitles_choosing_one_downloads_only_that_one() -> None:
    """AC 1: Two same-language subtitle tracks: choosing one downloads that one only."""
    title = episode(
        video("v-1080"),
        audio("a-en"),
        subtitle("s-en-main", "en", name="English"),
        subtitle("s-en-comm", "en", name="English Commentary"),
    )
    sel = selection(video_ids=["v-1080"], audio_ids=["a-en"], subtitle_ids=["s-en-comm"], s_lang=["all"])
    assert kept(sel.select(title, False)) == {
        "video": ["v-1080"],
        "audio": ["a-en"],
        "subs": ["s-en-comm"],
    }
    assert sel.rejects_caption(subtitle("s-cc", "en", cc=True), title) is True


def test_mixed_channel_layouts_across_languages_downloads_exact_audio_tracks() -> None:
    """AC 2: English stereo + French 5.1 downloads exactly those two audio tracks."""
    title = episode(
        video("v-1080"),
        audio("a-en-20", "en", codec=Audio.Codec.EC3, channels="2.0", bitrate=192_000),
        audio("a-en-51", "en", codec=Audio.Codec.EC3, channels="5.1", bitrate=640_000),
        audio("a-fr-20", "fr", codec=Audio.Codec.EC3, channels="2.0", bitrate=192_000),
        audio("a-fr-51", "fr", codec=Audio.Codec.EC3, channels="5.1", bitrate=640_000),
        subtitle("s-en", "en"),
    )
    sel = selection(video_ids=["v-1080"], audio_ids=["a-en-20", "a-fr-51"], subtitle_ids=["s-en"])
    assert kept(sel.select(title, False)) == {
        "video": ["v-1080"],
        "audio": ["a-en-20", "a-fr-51"],
        "subs": ["s-en"],
    }


def test_mixed_audio_codecs_across_languages_downloads_exact_audio_tracks() -> None:
    """AC 3: English AAC + French EC3 downloads exactly those two audio tracks (no Cartesian product)."""
    title = episode(
        video("v-1080"),
        audio("a-en-aac", "en", codec=Audio.Codec.AAC, channels="2.0", bitrate=192_000),
        audio("a-en-ec3", "en", codec=Audio.Codec.EC3, channels="5.1", bitrate=640_000),
        audio("a-fr-aac", "fr", codec=Audio.Codec.AAC, channels="2.0", bitrate=192_000),
        audio("a-fr-ec3", "fr", codec=Audio.Codec.EC3, channels="5.1", bitrate=640_000),
    )
    sel = selection(video_ids=["v-1080"], audio_ids=["a-en-aac", "a-fr-ec3"], no_subs=True)
    assert kept(sel.select(title, False)) == {
        "video": ["v-1080"],
        "audio": ["a-en-aac", "a-fr-ec3"],
        "subs": [],
    }


def test_choosing_no_subtitles_downloads_none() -> None:
    """AC 4: Choosing no subtitles downloads none."""
    title = episode(
        video("v-1080"),
        audio("a-en"),
        subtitle("s-en", "en"),
        subtitle("s-en-forced", "en", forced=True),
    )
    sel = selection(video_ids=["v-1080"], audio_ids=["a-en"], no_subs=True)
    assert kept(sel.select(title, False)) == {"video": ["v-1080"], "audio": ["a-en"], "subs": []}


@pytest.mark.parametrize(
    ("flags", "missing_id", "kind"),
    [
        ({"video_ids": ["v-gone"], "best_available": True}, "v-gone", "video"),
        ({"video_ids": ["v-1080"], "audio_ids": ["a-en", "a-gone"], "best_available": True}, "a-gone", "audio"),
        (
            {"video_ids": ["v-1080"], "audio_ids": ["a-en"], "subtitle_ids": ["s-gone"], "best_available": True},
            "s-gone",
            "subtitle",
        ),
    ],
)
def test_missing_track_id_fails_naming_missing_track_and_never_swaps(
    flags: dict[str, Any], missing_id: str, kind: str
) -> None:
    """AC 5: If a chosen ID is gone at download time, fail naming the missing track; never swap in another."""
    title = episode(video("v-1080"), audio("a-en"), subtitle("s-en"))
    outcome = selection(**flags).select(title, False)
    assert isinstance(outcome, Skip)
    assert missing_id in outcome.reason
    assert kind in outcome.reason.lower()


def test_changing_ids_between_listings_fails_cleanly_never_downloads_wrong_track() -> None:
    """AC 7: A service whose IDs change on every listing fails naming the missing track and never downloads another."""
    second_listing = episode(
        video("v-listing-2"),
        audio("a-listing-2"),
        subtitle("s-listing-2"),
    )
    sel = selection(
        video_ids=["v-listing-1"],
        audio_ids=["a-listing-1"],
        subtitle_ids=["s-listing-1"],
        best_available=True,
    )
    outcome = sel.select(second_listing, False)
    assert isinstance(outcome, Skip)
    assert "v-listing-1" in outcome.reason


def test_explicit_video_id_replaces_video_filters_and_updates_kept_range() -> None:
    """Explicit video_ids replaces range/codec/quality filters and keeps the selected video's range."""
    title = episode(
        video("v-sdr-1080", codec=Video.Codec.AVC, range_=Video.Range.SDR, height=1080),
        video("v-dv-2160", codec=Video.Codec.HEVC, range_=Video.Range.DV, height=2160),
        audio("a-en"),
    )
    sel = selection(
        video_ids=["v-dv-2160"],
        range_=[Video.Range.SDR],
        vcodec=[Video.Codec.AVC],
        quality=[1080],
    )
    outcome = sel.select(title, False)
    assert isinstance(outcome, Kept)
    assert kept(outcome)["video"] == ["v-dv-2160"]
    assert outcome.ranges == [Video.Range.DV]


def test_explicit_subtitle_id_fails_when_service_reports_subtitles_unsupported() -> None:
    """Explicit subtitle_ids must not silently drop when subtitles_unsupported is True."""
    title = episode(video("v-1080"), audio("a-en"), subtitle("s-en"))
    outcome = selection(subtitle_ids=["s-en"]).select(title, True)
    assert isinstance(outcome, Skip)
    assert "s-en" in outcome.reason


def test_select_licensable_never_swaps_fairplay_only_explicit_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC 5: select_licensable must fail naming the FairPlay-only chosen track rather than swapping in another."""
    import downstream.downloader.commands.dl as dl_mod

    monkeypatch.setattr(dl_mod, "fairplay_only", lambda track, _session: track.id == "v-fp")
    runner = object.__new__(dl)
    runner.service = "TEST"
    runner.log = SimpleNamespace(info=lambda *_a, **_kw: None)
    service = SimpleNamespace(
        NO_SUBTITLES=False,
        fairplay_bridge=lambda: None,
        key_arrival=dl_mod.KeyArrival.CALLBACK,
        session=None,
    )
    title = episode(video("v-fp"), video("v-wv"), audio("a-en"))
    outcome = runner.select_licensable(selection(video_ids=["v-fp"], audio_ids=["a-en"]), title, service)
    assert isinstance(outcome, Skip)
    assert "v-fp" in outcome.reason
    assert "FairPlay" in outcome.reason


def test_dl_options_and_cli_expose_track_id_params() -> None:
    """Track-ID params exist in DEFAULT_DOWNLOAD_PARAMS and cast cleanly through dl.cli."""
    for key in ("video_ids", "audio_ids", "subtitle_ids"):
        assert key in DEFAULT_DOWNLOAD_PARAMS
        assert DEFAULT_DOWNLOAD_PARAMS[key] == []
    cast = cast_dl_params(
        dl.cli,
        {
            "video_ids": ["v-1080"],
            "audio_ids": ["a-en-20", "a-fr-51"],
            "subtitle_ids": ["s-en-1"],
        },
    )
    assert cast["video_ids"] == ["v-1080"]
    assert cast["audio_ids"] == ["a-en-20", "a-fr-51"]
    assert cast["subtitle_ids"] == ["s-en-1"]


@pytest.mark.parametrize("key", ["video_ids", "audio_ids", "subtitle_ids"])
@pytest.mark.parametrize(
    "bad",
    [
        "not-a-list",
        [1],
        [""],
        ["  "],
        ["-flag"],
        ["--no-mux"],
        ["valid", "--proxy"],
        ["has space"],
        ["has\nnewline"],
        ["has\x00nul"],
        ["has,comma"],
        ["x" * 257],
    ],
)
def test_api_admission_rejects_untrusted_track_ids(key: str, bad: Any) -> None:
    """AC 12: Untrusted track IDs (flags, whitespace, control chars, commas, non-arrays) are refused."""
    error = refusal({key: bad})
    assert error is not None and key in error


@pytest.mark.parametrize(
    ("flag", "bad"),
    [
        ("--video-ids", "-x"),
        ("--audio-ids", "--no-mux"),
        ("--subtitle-ids", "s1,--proxy"),
        ("--audio-ids", "a1, "),
        ("--video-ids", "a\tb"),
    ],
)
def test_cli_rejects_untrusted_track_ids(flag: str, bad: str) -> None:
    """AC 12: CLI click parsing refuses option-like and malformed track IDs."""
    with pytest.raises(click.BadParameter):
        dl.cli.make_context("dl", [flag, bad])


@pytest.mark.parametrize(
    "params",
    [
        {"video_ids": ["v1"], "no_video": True},
        {"audio_ids": ["a1"], "no_audio": True},
        {"subtitle_ids": ["s1"], "no_subs": True},
        {"video_ids": ["v1"], "audio_only": True},
        {"video_ids": ["v1"], "chapters_only": True},
        {"audio_ids": ["a1"], "video_only": True},
        {"audio_ids": ["a1"], "chapters_only": True},
        {"subtitle_ids": ["s1"], "audio_only": True},
        {"subtitle_ids": ["s1"], "chapters_only": True},
    ],
)
def test_conflicting_track_ids_and_drop_flags_are_refused(params: dict[str, Any]) -> None:
    """Explicit track IDs cannot be combined with flags that drop that track kind."""
    with pytest.raises(PlanError):
        check_options(api_plan(params).params)


@pytest.mark.parametrize(
    "params",
    [
        {"video_ids": ["v1"], "video_only": True},
        {"audio_ids": ["a1"], "audio_only": True},
        {"subtitle_ids": ["s1"], "subs_only": True},
    ],
)
def test_explicit_track_ids_allowed_with_matching_kind_only_flag(params: dict[str, Any]) -> None:
    """Explicit track IDs remain valid when paired with their own kind-only flag."""
    check_options(api_plan(params).params)


def test_explicit_subtitle_ids_survive_post_download_sdh_instead_pass(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Explicitly selected plain + SDH subtitles survive the post-download CC/SDH pass under sdh_mode=instead."""
    from tests.downloader.lang_selection.test_kind_only_selection import Selected, run
    from tests.downloader.lang_selection.test_sdh_mode_selection import SubtitleService
    from downstream.downloader.core.config import config

    class _CaptionSubtitleService(SubtitleService):
        def get_tracks(self, title: Any) -> Any:
            tracks = super().get_tracks(title)
            tracks.videos[0].closed_captions = [{"language": "en"}]
            return tracks

    cc_calls: list[str] = []

    def ccextractor(self: Video, track_id: str, **_: Any) -> Subtitle:
        cc_calls.append(track_id)
        return Subtitle(id_="cc", url="https://x/cc", language="en", codec=Subtitle.Codec.SubRip)

    def after_captions(title: Any, *_: Any) -> None:
        raise Selected(title.tracks)

    monkeypatch.setattr(config, "subtitle", {})
    monkeypatch.setattr(Video, "ccextractor", ccextractor)
    monkeypatch.setattr("downstream.downloader.commands.dl.remux_music_tracks", after_captions)
    ids = run(
        monkeypatch,
        caplog,
        {1: {}},
        service=_CaptionSubtitleService({1: {}}),
        to_end=True,
        sdh_mode="instead",
        subtitle_ids=["en", "en-sdh"],
    )
    assert set(ids["subs"]) == {"en", "en-sdh"}
    assert not cc_calls


@pytest.mark.parametrize(
    ("id_kwarg", "req_kwarg", "expected_kind", "expected_id"),
    [
        ({"video_ids": ["v-en"]}, {"require_video": ["ja"]}, "video", "v-en"),
        ({"audio_ids": ["a-en"]}, {"require_audio": ["ja"]}, "audio", "a-en"),
        ({"subtitle_ids": ["s-en"]}, {"require_subs": ["ja"]}, "subs", "s-en"),
    ],
)
def test_explicit_track_ids_bypass_missing_required_languages(
    id_kwarg: dict[str, list[str]],
    req_kwarg: dict[str, list[str]],
    expected_kind: str,
    expected_id: str,
) -> None:
    """Explicit video_ids, audio_ids, and subtitle_ids bypass require_* checks for that kind."""
    title = episode(video("v-en", language="en"), audio("a-en", language="en"), subtitle("s-en", language="en"))
    assert isinstance(selection(**req_kwarg).select(title, False), Skip)

    outcome = selection(**id_kwarg, **req_kwarg).select(title, False)
    assert isinstance(outcome, Kept)
    assert kept(outcome)[expected_kind] == [expected_id]


def test_explicit_video_id_preserves_generated_dv_hybrid_processing() -> None:
    """--video-ids selecting an HDR10 base with -r HDR10 --generate-dv preserves HYBRID generation state."""
    from downstream.downloader.core.mux_step import hybrid_plan
    from downstream.downloader.core.tracks.selection import generated_dv_ranges

    hdr = video("v-hdr10", codec=Video.Codec.HEVC, range_=Video.Range.HDR10, height=2160)
    sdr = video("v-sdr", codec=Video.Codec.AVC, range_=Video.Range.SDR, height=1080)
    title = episode(hdr, sdr, audio("a-en"))
    ranges, gen_bases = generated_dv_ranges([Video.Range.HDR10], generate_dv=True)
    sel = selection(
        video_ids=["v-hdr10"],
        range_=ranges,
        generated_dv_bases=gen_bases,
        generate_dv=True,
    )
    outcome = sel.select(title, False)
    assert isinstance(outcome, Kept)
    assert kept(outcome)["video"] == ["v-hdr10"]
    assert outcome.ranges == [Video.Range.HYBRID]
    picked = outcome.tracks.videos[0]
    assert picked.hybrid_ingredient is True
    assert picked.hybrid_base_only is True
    bases, matching_dv = hybrid_plan([v for v in outcome.tracks.videos if v.hybrid_ingredient], generate_dv=True)
    assert [b.id for b in bases] == ["v-hdr10"]
    assert matching_dv is None
