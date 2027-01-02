"""A streaming profile approves only audio that the download keeps.

Each choice goes through apply_ladder_tracks, as a queued download does, and then through the real dl.result() selection.
"""

from __future__ import annotations

import logging
import random
import shlex
from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from click.core import ParameterSource

from downstream.downloader.commands.dl import apply_priority_lists, apply_run_config, dl
from downstream.downloader.core.api.download_manager import plan_keys
from downstream.downloader.core.api.job_admission import job_spec
from downstream.downloader.core.config import config as worker_config
from downstream.downloader.core.run_plan import api_plan, cast_plan
from downstream.downloader.core.titles import Episode
from downstream.downloader.core.tracks import Tracks
from downstream.downloader.core.wire import apply_service_track_data, build_tracks
from downstream.web import availability, movies, options, profiles, sync
from tests.downloader.lang_selection import test_kind_only_selection as harness

Download = Callable[[dict, dict], list[dict]]

NO_DUBS = {"id": "no-dubs", "name": "No dubs", "field": "original", "value": False, "reject": True}
BOTH = [["en", "fr"], ["all"]]
REPLACED = (
    "This service lists another audio track that the download would take instead of the one this profile chose. "
    "Choose fewer audio languages or another service."
)


def audio(language: str, bitrate: int | None, original: bool = True, **extra: Any) -> dict:
    row = {"codec": "EC3", "channels": 5.1, "atmos": False, "descriptive": False}
    return {**row, "language": language, "bitrate": bitrate, "is_original": original, **extra}


def part(*tracks: dict) -> dict:
    return {
        "video": [{"height": 1080, "width": 1920, "codec": "HEVC", "range": "HDR10", "bitrate": 5000}],
        "audio": [{**track, "id": f"a{i}"} for i, track in enumerate(tracks)],
        "subtitles": [{"language": "en"}],
    }


ENGLISH, DUB, FRENCH = audio("en", 384), audio("en", 768, original=False), audio("fr", 768)
COMMENTARY = audio("en", 768, name="Commentary", data={"audio_variant": True})


def config_for() -> dict:
    config = {**deepcopy(profiles.templates()), "settings": {"quality_ladder": "1080p Quality HDR"}}
    config["scoring_rules"].append(NO_DUBS)
    for ladder in config["quality_ladders"]:
        ladder["profile"]["rules"].append(NO_DUBS["id"])
    return config


def ladder_for() -> dict:
    ladder = movies.movie_ladder({}, config_for())
    assert ladder
    return ladder


class ListedService(harness.FakeService):
    """One title with the tracks of one listed part."""

    def __init__(self, listed: dict) -> None:
        super().__init__({1: {}})
        self.listed = {
            "video": [{**track, "id": f"v{i}", "language": "en"} for i, track in enumerate(listed["video"])],
            "audio": listed["audio"],
            "subtitles": [{**track, "id": f"s{i}", "codec": "WebVTT"} for i, track in enumerate(listed["subtitles"])],
        }

    def get_tracks(self, title: Episode) -> Tracks:
        tracks = build_tracks(self.listed)
        apply_service_track_data(tracks, self.listed)
        return tracks


@pytest.fixture
def download(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Download:
    """The listed audio that dl keeps in a part for the options of a request."""

    def run(request: dict, listed: dict) -> list[dict]:
        plan = cast_plan(request, request.keys())
        sent = {k: v for k, v in plan.params.items() if plan.sources[k] is ParameterSource.COMMANDLINE}
        params = dict(plan.params)
        apply_priority_lists(params, False)
        priorities = {name: params[name] for name in ("acodec_priority", "audio_quality_priority")}
        ids = harness.run(monkeypatch, caplog, {}, service=ListedService(listed), **{**sent, **priorities})
        assert isinstance(ids, dict), caplog.text
        return [track for track in listed["audio"] if track["id"] in ids["audio"]]

    return run


def queued(parts: list[dict], request: dict, ladder: dict | None = None) -> dict:
    request = dict(request)
    sync.apply_ladder_tracks({"service": "NF"}, request, ladder or ladder_for(), parts)
    return request


def approved(decision: profiles.Decision) -> list[list[dict]]:
    return [[p["audio"], *p["other_audio"]] for p in decision.parts]


def same(rows: list[dict], chosen: list[dict]) -> bool:
    found = [profiles.compact(row) for row in rows]
    return len(found) == len(chosen) and all(track in found for track in chosen)


@pytest.mark.parametrize("languages", BOTH)
def test_a_dub_the_download_would_take_rejects_the_source(languages: list[str]) -> None:
    parts = [part(ENGLISH, DUB, FRENCH)]
    decision = profiles.select(ladder_for(), "NF", parts, {"a_lang": languages})
    assert decision.reasons == [REPLACED]
    assert (decision.score, decision.tier, decision.parts, decision.options) == (None, None, [], {})
    with pytest.raises(ValueError, match="another audio track"):
        queued(parts, {"a_lang": languages})


@pytest.mark.parametrize("languages", BOTH)
def test_a_pair_with_different_bitrates_is_downloaded(languages: list[str], download: Download) -> None:
    listed = part(ENGLISH, FRENCH)
    request = queued([listed], {"a_lang": languages})
    assert request["abitrate_range"] == "384-768"
    assert download(request, listed) == listed["audio"]


@pytest.mark.parametrize("languages", BOTH)
def test_a_lower_bitrate_partner_keeps_the_dub_out(languages: list[str], download: Download) -> None:
    listed = part(ENGLISH, DUB, FRENCH, audio("fr", 384))
    request = queued([listed], {"a_lang": languages})
    assert download(request, listed) == [listed["audio"][0], listed["audio"][3]]
    assert request["abitrate"] == 384 and request["abitrate_range"] is None


def test_a_choice_that_already_downloads_is_left_alone(download: Download) -> None:
    ladder = ladder_for()
    ladder["_rules"] = [
        {"id": "original", "name": "Original", "field": "original", "value": True, "points": -200},
        {"id": "no-french", "name": "No French", "field": "language", "value": "fr", "reject": True},
    ]
    ladder["profile"].pop("min_score", None)
    # English at 256 as the main track scores higher, but only once the search for other audio starts
    tracks = [audio("fr", 768), audio("en", 640, original=False), audio("pt", 448), audio("en", 256, original=False)]
    listed = part(*tracks)
    request = queued([listed], {"a_lang": ["orig", "en"]}, ladder)
    assert download(request, listed) == listed["audio"][1:3]


def test_one_language_keeps_its_exact_bitrate(download: Download) -> None:
    listed = part(ENGLISH, DUB, FRENCH)
    request = queued([listed], {"a_lang": ["en"]})
    assert request["abitrate"] == 384 and request["abitrate_range"] is None
    assert download(request, listed) == [listed["audio"][0]]


@pytest.mark.parametrize("source", ["request", "serve", "service"])
@pytest.mark.parametrize(("language", "required_tag"), [("fr-CA", "fr"), ("en-GB", "orig")])
def test_regional_audio_satisfies_a_profile_download(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, source: str, language: str, required_tag: str
) -> None:
    required = {"require_audio": [required_tag]}
    monkeypatch.setattr(worker_config, "serve", required if source == "serve" else {})
    monkeypatch.setattr(worker_config, "services", {"NF": {"dl": required}} if source == "service" else {})
    listed = part(audio(language, 768))
    request = queued([listed], {"service": "NF", "title_id": "show", **(required if source == "request" else {})})
    assert request["a_lang"] == [language]
    assert request["exact_lang"] is True
    job = job_spec(request, None, None)
    ctx = api_plan(job.params, plan_keys(job.params)).context(dl.cli, job.service)
    apply_run_config(ctx, job.service, logging.getLogger("download"))
    result = harness.run(monkeypatch, caplog, {}, service=ListedService(listed), **ctx.params)
    assert isinstance(result, dict), caplog.text
    assert result["audio"] == ["a0"]


@pytest.mark.parametrize("source", ["serve", "service"])
def test_a_profile_keeps_unmatched_worker_requirements(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, source: str
) -> None:
    required = {"require_audio": ["fr", "de"]}
    monkeypatch.setattr(worker_config, "serve", required if source == "serve" else {})
    monkeypatch.setattr(worker_config, "services", {"NF": {"dl": required}} if source == "service" else {})
    listed = part(audio("fr-CA", 768))
    request = queued([listed], {"service": "NF", "title_id": "show"})
    job = job_spec(request, None, None)
    ctx = api_plan(job.params, plan_keys(job.params)).context(dl.cli, job.service)
    apply_run_config(ctx, job.service, logging.getLogger("download"))
    assert harness.run(monkeypatch, caplog, {}, service=ListedService(listed), **ctx.params) == 1
    assert "Required audio language(s) not found: de" in caplog.text


def test_a_profile_still_rejects_missing_required_audio() -> None:
    decision = profiles.select(ladder_for(), "NF", [part(ENGLISH)], {"require_audio": ["fr"]})
    assert decision.reasons == ["Required audio unavailable or unknown"]


def test_the_profile_command_requires_the_chosen_regional_tags(download: Download) -> None:
    listed = part(audio("zh-TW", 768), audio("fr-CA", 768))
    request = queued([listed], {"service": "NF", "title_id": "show", "require_audio": ["zh", "fra"]})
    with dl.cli.make_context("dl", shlex.split(options.command_line(request))[2:]) as ctx:
        assert ctx.params["require_audio"] == ["zh-TW", "fr-CA"]
    assert download(request, listed) == listed["audio"]


@pytest.mark.parametrize("exact", [False, True])
def test_cli_required_audio_respects_exact_lang(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, exact: bool
) -> None:
    flags = ["--audio-only", "--require-audio", "fr", "--a-lang", "fr-CA"]
    if exact:
        flags.append("--exact-lang")
    with dl.cli.make_context("dl", [*flags, "NF", "show"]) as ctx:
        result = harness.run(monkeypatch, caplog, {}, service=ListedService(part(audio("fr-CA", 768))), **ctx.params)
    if exact:
        assert result == 1
        assert "Required audio language(s) not found: fr" in caplog.text
    else:
        assert result["audio"] == ["a0"]


@pytest.mark.parametrize(
    "listed",
    [part(audio("en", 768, atmos=True, channels="5.1.4")), part(ENGLISH, FRENCH)],
    ids=["single-bitrate", "bitrate-range"],
)
def test_profile_command_line_preserves_the_audio_filters(listed: dict) -> None:
    request = queued([listed], {"service": "NF", "title_id": "show", "a_lang": ["all"]})
    command = shlex.split(options.command_line(request))
    with dl.cli.make_context("dl", command[2:]) as ctx:
        for name in ("channels", "abitrate", "abitrate_range", "acodec_priority", "audio_quality_priority"):
            assert ctx.params[name] == request[name]


@pytest.mark.parametrize("languages", BOTH)
def test_the_filters_must_hold_in_every_part(languages: list[str], download: Download) -> None:
    parts = [part(ENGLISH, FRENCH), part(audio("en", 448), audio("fr", 640))]
    request = queued(parts, {"a_lang": languages})
    assert request["abitrate_range"] == "384-768"
    assert [download(request, listed) for listed in parts] == [listed["audio"] for listed in parts]
    for dubbed in ([parts[0], part(ENGLISH, DUB, FRENCH)], [part(ENGLISH, DUB, FRENCH), parts[0]]):
        assert profiles.select(ladder_for(), "NF", dubbed, {"a_lang": languages}).reasons == [REPLACED]


def test_a_source_the_profile_refuses_anyway_keeps_its_own_reason() -> None:
    ladder = ladder_for()
    ladder["profile"]["min_score"] = 5000
    decision = profiles.select(ladder, "NF", [part(ENGLISH, DUB, FRENCH)], {"a_lang": ["all"]})
    assert "Minimum score 5000 not met" in decision.reasons
    assert REPLACED not in decision.reasons


def test_the_workers_audio_priorities_do_not_replace_the_choice(
    monkeypatch: pytest.MonkeyPatch, download: Download
) -> None:
    monkeypatch.setattr(worker_config, "audio", {"codec_priority": ["EC3", "ATMOS"]})
    listed = part(audio("en", 768, atmos=True), audio("fr", 640, atmos=True), audio("en", 640))
    request = queued([listed], {"a_lang": ["en", "fr"], "acodec_priority": ["EC3", "ATMOS"]})
    assert download(request, listed) == listed["audio"][:2]


def test_the_workers_channel_priority_does_not_replace_the_choice(
    monkeypatch: pytest.MonkeyPatch, download: Download
) -> None:
    monkeypatch.setattr(worker_config, "audio", {"channel_priority": ["5.1"]})
    # a choice of 5.1.4 sends no channel filter, so a priority left in place would take the plain 5.1
    listed = part(*(audio("en", 768, channels="5.1.4"), audio("en", 640), audio("fr", 640, channels="5.1.4")))
    request = queued([listed], {"a_lang": ["en", "fr"]})
    assert download(request, listed) == [listed["audio"][0], listed["audio"][2]]


@pytest.mark.parametrize("source", ["serve", "service"])
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("audio_description", True),
        ("audio_description_only", True),
        ("no_atmos", True),
        ("channels", 2.0),
        ("abitrate_range", "128-384"),
        ("no_audio", True),
        ("video_only", True),
        ("subs_only", True),
        ("chapters_only", True),
    ],
)
def test_only_a_profile_overrides_worker_audio_defaults(
    monkeypatch: pytest.MonkeyPatch, download: Download, source: str, name: str, value: object
) -> None:
    defaults = {name: value}
    monkeypatch.setattr(worker_config, "serve", defaults if source == "serve" else {})
    monkeypatch.setattr(worker_config, "services", {"NF": {"dl": defaults}} if source == "service" else {})
    track = audio("en", 768, atmos=True, channels="5.1.4")
    listed = part(track, {**track, "descriptive": True})
    request = {"service": "NF", "title_id": "show", "a_lang": ["en"]}

    plain = queued([listed], request, {"name": "HD", "steps": [{"min": 1080}]})
    assert job_spec(plain, None, None).params[name] == value

    job = job_spec(queued([listed], request), None, None)
    assert download(job.params, listed) == [listed["audio"][0]]


def test_a_profile_bitrate_range_overrides_the_workers_single_bitrate(
    monkeypatch: pytest.MonkeyPatch, download: Download
) -> None:
    monkeypatch.setattr(worker_config, "serve", {"abitrate": 384})
    listed = part(ENGLISH, FRENCH)
    request = queued([listed], {"service": "NF", "title_id": "show", "a_lang": ["en", "fr"]})
    job = job_spec(request, None, None)
    assert download(job.params, listed) == listed["audio"]


def test_worker_audio_only_does_not_block_a_profile_with_forced_subtitles(
    monkeypatch: pytest.MonkeyPatch, download: Download
) -> None:
    monkeypatch.setattr(worker_config, "serve", {"audio_only": True, "require_audio": ["en"]})
    listed = part(ENGLISH, {**ENGLISH, "descriptive": True})
    listed["subtitles"][0]["forced"] = True
    request = queued(
        [listed], {"service": "NF", "title_id": "show", "forced_subs_only": True, "audio_description_only": True}
    )
    job = job_spec(request, None, None)
    assert job.params["require_audio"] == ["en"]
    assert download(job.params, listed) == [listed["audio"][1]]


def test_a_higher_bitrate_commentary_cannot_replace_main_audio(download: Download) -> None:
    listed = part(ENGLISH, COMMENTARY)
    request = {"service": "ATVP", "title_id": "show", "a_lang": ["en"]}
    sync.apply_ladder_tracks({"service": "ATVP"}, request, ladder_for(), [listed])
    job = job_spec(request, None, None)
    assert download(job.params, listed) == [listed["audio"][0]]
    assert job.params["abitrate"] == 384


@pytest.mark.parametrize(("params", "show"), [({"require_audio": ["fr"]}, {}), ({}, {"audio_accept": ["fr"]})])
def test_commentary_alone_cannot_satisfy_a_language(params: dict, show: dict) -> None:
    listed = part(ENGLISH, {**COMMENTARY, "language": "fr"})
    decision = profiles.select(ladder_for(), "ATVP", [listed], params, show)
    assert decision.reasons == ["Required audio unavailable or unknown"]


@pytest.mark.parametrize("first", [True, False])
def test_commentary_labels_do_not_change_profile_identity_or_download(first: bool, download: Download) -> None:
    named = {**ENGLISH, "name": "Director commentary", "data": {"private": "provider value"}}
    listed = part(named, ENGLISH) if first else part(ENGLISH, named)
    original = profiles.select(ladder_for(), "ATVP", [part(ENGLISH, ENGLISH)]).public()
    sample = profiles.sample_parts([listed])
    assert sample[0]["audio"][int(not first)] == {**profiles.compact(ENGLISH), "commentary": True}
    for evidence in ([listed], sample):
        decision = profiles.select(ladder_for(), "ATVP", evidence)
        assert decision.public() == original
        assert profiles.estimate_audio_label(decision, evidence) == "EC3 5.1"
    assert download(queued([listed], {"a_lang": ["en"]}), listed) == listed["audio"][:1]


@pytest.mark.parametrize("sampled", [False, True], ids=["raw", "sampled"])
def test_season_label_skips_an_identical_commentary_variant_listed_first(sampled: bool) -> None:
    variant = {**ENGLISH, "name": "Director commentary", "data": {"audio_variant": True}}
    parts = [part(variant, ENGLISH)]
    evidence = profiles.sample_parts(parts) if sampled else parts
    decision = profiles.select(ladder_for(), "ATVP", evidence)
    assert not decision.reasons
    assert profiles.estimate_audio_label(decision, evidence) == "EC3 5.1"


def test_a_season_estimate_chooses_main_audio_over_commentary() -> None:
    parts = [part(ENGLISH, COMMENTARY)]
    quality = {"sample_parts": profiles.sample_parts(parts)}
    assert "Commentary" not in str(quality)
    row = {"service": "ATVP", "status": "found", "seasons": {"1": {"quality": quality}}}
    winners = availability.recompute_availability_view([row], ladder=ladder_for(), show={}, config=config_for())[
        "winners"
    ]
    estimate = winners["1"]["estimate"]
    assert estimate["options"]["abitrate"] == 384
    assert estimate == profiles.select(ladder_for(), "ATVP", parts).public()


@pytest.mark.parametrize(("bitrate", "original"), [(768, False), (768, True), (384, False)])
def test_an_alternate_mix_kept_beside_the_choice_replaces_nothing(
    download: Download, bitrate: int, original: bool
) -> None:
    mix = {**COMMENTARY, "bitrate": bitrate, "is_original": original}
    listed = part(ENGLISH, mix, FRENCH)
    request = {"a_lang": ["en", "fr"]}
    assert download(queued([listed], request), listed) == listed["audio"]
    # a season winner is picked from the stored sample
    full, stored = (
        profiles.select(ladder_for(), "ATVP", p, request) for p in ([listed], profiles.sample_parts([listed]))
    )
    assert not full.reasons and stored.public() == full.public()


def service_listings() -> dict[str, list[dict]]:
    """NF scores higher, but its download would take the dub."""
    return {
        "NF": [part(ENGLISH, DUB, FRENCH)],
        "AMZN": [part(audio("en", 384, codec="AC3"), audio("fr", 384, codec="AC3"))],
    }


def test_an_episode_takes_the_next_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    listings = service_listings()
    show = {"sources": [{"service": tag, "title": tag} for tag in listings]}
    monkeypatch.setattr(sync, "resolve_worker", lambda *a, **kw: (None, None))
    monkeypatch.setattr(sync, "wrong_number", lambda *a: None)
    monkeypatch.setattr(sync, "download_request", lambda *a: {"a_lang": ["en", "fr"]})
    monkeypatch.setattr(sync, "list_tracks", lambda page, *a: listings[page["service"]])
    episode = {"seasonNumber": 1, "episodeNumber": 1}
    ranked, errors, *_ = sync._probe_and_rank_episode_sources(show, episode, config_for(), tmp_path)
    assert [c["service"] for c in ranked] == ["AMZN"]
    assert [(page["service"], str(error)) for page, _, error in errors] == [("NF", REPLACED)]


def test_a_season_is_not_won_by_a_replaced_source() -> None:
    config = {**config_for(), "defaults": {"--a-lang": "en,fr"}}
    rows = [
        {"service": tag, "status": "found", "seasons": {"1": {"quality": {"sample_parts": profiles.sample_parts(p)}}}}
        for tag, p in service_listings().items()
    ]
    winners = availability.recompute_availability_view(rows, ladder=None, show={}, config=config)["winners"]
    assert winners["1"]["service"] == "AMZN"


def test_movie_lists_service_audio_without_changing_profile_languages() -> None:
    film = movies.MovieCandidate("NF", "1", "Movie", 2000, "id")
    listed = part(ENGLISH, {**FRENCH, "atmos": True})
    match = movies.judged(film, ladder_for(), [listed], False, {"a_lang": ["en"]})
    assert match.ladder_fit and match.audio == ("en",)
    assert match.to_public()["audio_formats"] == (
        {"language": "en", "format": "EC3 5.1"},
        {"language": "fr", "format": "EC3 5.1 Atmos"},
    )


def test_season_estimate_identifies_profile_selected_audio_description() -> None:
    config = {**config_for(), "defaults": {"--audio-description-only": True}}
    sample = profiles.sample_parts([part({**ENGLISH, "descriptive": True})])
    row = {"service": "NF", "status": "found", "seasons": {"1": {"quality": {"sample_parts": sample}}}}
    view = availability.recompute_availability_view([row], ladder=ladder_for(), show={}, config=config)
    assert view["services"][0]["seasons"]["1"]["quality"]["audio"] == "EC3 5.1 (audio description)"


def test_a_movie_match_shows_the_reason_and_is_no_upgrade() -> None:
    ladder = ladder_for()
    ladder["profile"]["upgrades"] = True
    film = movies.MovieCandidate("NF", "1", "Movie", 2000, "id")
    match = movies.judged(film, ladder, [part(ENGLISH, DUB, FRENCH)], False, {"a_lang": ["en", "fr"]})
    assert match.track_error == REPLACED and not match.ladder_fit
    assert match.decision and match.decision["score"] is None
    on_disk = profiles.disk(ladder, {"mediaInfo": {"resolution": "1280x720", "videoCodec": "AVC"}})
    assert not profiles.compare(ladder, on_disk, match.decision)["upgrade"]


def test_generated_listings_download_exactly_what_was_approved(download: Download) -> None:
    rng = random.Random(402)
    accepted = {False: 0, True: 0}
    replaced = 0
    for _ in range(400):
        codes = rng.sample(["en", "en-GB", "fr", "fr-CA", "de"], 3)
        described = rng.random() < 0.2
        tracks = [
            audio(
                rng.choice(codes),
                rng.choice([256, 384, 640, 768, None] if rng.random() < 0.2 else [256, 384, 640, 768]),
                rng.random() < 0.7,
                atmos=rng.random() < 0.2,
                descriptive=described and rng.random() < 0.7,
            )
            for _ in range(rng.randint(3, 8))
        ]
        parts = [part(*(t for t in tracks if rng.random() < 0.95)) for _ in range(rng.choice([1, 1, 2]))]
        wanted = {
            "a_lang": rng.choice([["all"], ["best"], ["orig", codes[0]], codes[:2], codes[:1]]),
            "audio_description_only": described,
        }
        ladder = ladder_for()
        decision = profiles.select(ladder, "NF", parts, wanted)
        if decision.reasons:
            replaced += decision.reasons == [REPLACED]
            continue
        accepted[described] += 1
        request = queued(parts, wanted, ladder)
        for listed, chosen in zip(parts, approved(decision)):
            assert same(download(request, listed), chosen), (wanted, parts, decision.options)
    assert min(*accepted.values(), replaced) >= 5, (accepted, replaced)


def test_summary_uses_main_audio_instead_of_higher_bitrate_commentary():
    from downstream.web import quality

    assert quality.summarize_tracks([part(COMMENTARY, audio("en", 384, channels=2.0))])["audio"] == "EC3 2.0"
    assert quality.best_audio_track([part({**COMMENTARY, "name": ""})]) is None
    assert quality.best_audio_track([part({**COMMENTARY, "data": {}})]) is None
    assert quality.best_audio_track([part({**ENGLISH, "data": "unknown"})])["id"] == "a0"


@pytest.mark.parametrize("configured", [True, False])
def test_choose_tracks_offers_commentary_without_selecting_it(configured):
    from downstream.web import tracks

    listed = part({**COMMENTARY, "bitrate": 384}, ENGLISH, FRENCH)
    rows = tracks.build_season_tracks(
        [listed], show={"service": "ATVP"}, config=config_for() if configured else {}, request={"a_lang": ["en", "fr"]}
    )
    assert {row["id"] for row in rows["audio"]} == {"a0", "a1", "a2"}
    assert sorted(rows["defaults"]["audio"]) == ["a1", "a2"]
