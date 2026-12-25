"""The probe saves the tracks each season was judged on, so a profile set at any level can pick its winner (#403)."""

from __future__ import annotations

import json
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from downstream.downloader.core.engine import FakeEngine
from downstream.downloader.core.engine.types import EnginePaths
from downstream.web import availability, profiles, web
from downstream.web.coordinator import JobCoordinator
from tests.web.cache_helpers import seed_availability

SERIE = {"id": 10, "tvdbId": 403, "title": "Made Up Show", "year": 2018}
PAGES = {tag: f"https://{tag.lower()}.example/show" for tag in ("AAAA", "BBBB")}
HDR, BALANCED = "1080p Quality HDR", "1080p Balanced"
LEGACY = {"name": "Legacy", "steps": [{"codec": "", "range": "", "min": 1080, "max": 1080}]}
PER_SERVICE = {"AAAA": BALANCED, "BBBB": HDR}
SOURCES = [{"service": t, "title": PAGES[t], "ladder": p} for t, p in PER_SERVICE.items()]
BELOW_THE_SERIES = {
    "sources": {"series": {"sources": SOURCES}},
    "services": {"service_defaults": {t: {"ladder": p} for t, p in PER_SERVICE.items()}},
    "one season of an off series": {"series": {"ladder": "off", "season_ladders": {"1": HDR}}},
}
NO_PROFILE = {
    "legacy": {"settings": {"quality_ladder": "Legacy"}, **BELOW_THE_SERIES["services"]},
    "off": {"series": {"ladder": "off"}},
    "off under a default profile": {
        "settings": {"quality_ladder": HDR},
        "series": {"ladder": "off", "sources": [{"service": "AAAA", "title": PAGES["AAAA"]}]},
    },
}
DEFAULT_PROFILES = {"none": {}, "tv": {"settings": {"quality_ladder": HDR}}, "service": BELOW_THE_SERIES["services"]}
PRIVATE = ("https:", "example", "PRIVATE")


def _listing(dynamic: str, rate: int) -> dict[str, Any]:
    """One episode as an engine lists it, with the private fields a worker sends along."""
    private = {
        "id": "PRIVATE-id",
        "name": "PRIVATE-name",
        "url": "https://cdn.example/v.mpd?auth=PRIVATE-query",
        "drm": [{"system": "Widevine", "license_url": "https://drm.example/PRIVATE", "content_keys": ["PRIVATE-key"]}],
        "data": {"headers": {"Cookie": "PRIVATE-cookie"}},
    }
    return {
        "title": {"id": "PRIVATE-title", "season": 1, "number": 1, "url": "https://example/PRIVATE"},
        "license_url": "https://drm.example/PRIVATE",
        "video": [
            {"height": 1080, "width": 1920, "codec": "HEVC", "range": dynamic, "bitrate": rate, **private},
        ],
        "audio": [
            {"codec": "EC3", "channels": 5.1, "language": "fr", "is_original": True, "atmos": False, "bitrate": 768}
            | private
        ],
        "subtitles": [{"codec": "WVTT", "language": "en", "forced": False, "sdh": False, "cc": False, **private}],
    }


class Series:
    """One series, refreshed the way its page and the rechecks refresh it."""

    def __init__(self, tmp_path: Path, levels: dict[str, Any]) -> None:
        self.now = datetime(2026, 6, 1, tzinfo=timezone.utc)
        paths = {name: tmp_path / name for name in EnginePaths.__dataclass_fields__}
        paths["cookies"].mkdir()
        self.engine = FakeEngine(
            paths=EnginePaths(**paths),
            services=[{"tag": t, "url": u, "has_search": True, "needs_auth": False} for t, u in PAGES.items()],
            search_results={(t, "*"): [{"id": t, "title": SERIE["title"], "url": u}] for t, u in PAGES.items()},
            titles={(t, u): [{"type": "episode", "season": 1, "number": 1, "name": "One"}] for t, u in PAGES.items()},
            tracks={
                ("AAAA", PAGES["AAAA"]): {"episodes": [_listing("HDR10", 5000)]},
                ("BBBB", PAGES["BBBB"]): {"episodes": [_listing("HDR10P", 7000)]},
            },
        )
        self.coord = JobCoordinator(data_dir=tmp_path, engine=self.engine, clock=lambda: self.now)
        self.config = {
            **deepcopy(profiles.templates()),
            "settings": {"country": "AU", **levels.get("settings", {})},
            "service_defaults": levels.get("service_defaults", {}),
        }
        self.config["quality_ladders"].append(LEGACY)
        self.show = levels.get("series", {})

    async def view(self, **options: Any) -> dict[str, Any]:
        with web.sonarr_sync.on_coordinator(self.coord):
            context = await web._tv_services(self.coord, self.config)
            return await web._refresh_series(self.coord, SERIE, self.show, context, time.time_ns(), **options)

    def scored(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        ladder = web._series_ladder(self.show, self.config)
        return availability.recompute_availability_view(rows, ladder=ladder, show=self.show, config=self.config)

    def asked(self) -> list[str]:
        """What the services were asked since the last look."""
        names = [call[0].removeprefix("catalogue.") for call in self.engine.calls]
        self.engine.calls.clear()
        return sorted(name for name in names if name in ("search", "list_titles", "list_tracks"))

    def saved(self) -> dict[str, Any]:
        entry = web._read_availability_entry(self.coord, "403")
        assert entry is not None
        return entry

    def forget_samples(self) -> None:
        """Leave the rows as the previous release saved them."""
        entry = self.saved()
        for row in entry["services"]:
            for season in row["seasons"].values():
                season["quality"].pop("sample_parts", None)
        entry["services"] = self.scored(entry["services"])["services"]
        seed_availability(self.coord, "403", entry)


@pytest.mark.parametrize("levels", BELOW_THE_SERIES.values(), ids=BELOW_THE_SERIES)
async def test_profiles_below_the_series_pick_a_winner_fresh_and_from_the_cache(tmp_path: Path, levels: dict) -> None:
    series = Series(tmp_path, levels)

    fresh = await series.view()

    assert [(row["service"], row["status"]) for row in fresh["services"]] == [("AAAA", "found"), ("BBBB", "found")]
    winner = fresh["winners"]["1"]
    assert (winner["service"], winner["estimate"]["score"]) == ("BBBB", 1150)
    assert [alt["service"] for alt in winner["alternatives"]] == ["AAAA"]

    series.asked()
    for options in ({}, {"cached_only": True}):
        again = await series.view(**options)
        assert (again["cached"], again["winners"]) == (True, fresh["winners"])

    next(rule for rule in series.config["scoring_rules"] if rule["id"] == "hdr10plus")["points"] = -300
    changed = series.scored(series.saved()["services"])["winners"]["1"]
    assert (changed["service"], changed["estimate"]["score"]) == ("AAAA", 850)
    assert series.asked() == []
    assert (await series.view())["winners"]["1"] == changed


@pytest.mark.parametrize("levels", BELOW_THE_SERIES.values(), ids=BELOW_THE_SERIES)
async def test_rows_cached_without_samples_are_checked_again_once(tmp_path: Path, levels: dict) -> None:
    series = Series(tmp_path, levels)
    fresh = await series.view()
    series.forget_samples()
    assert (await series.view(cached_only=True))["winners"] == {}
    series.asked()

    assert (await series.view())["winners"] == fresh["winners"]
    assert series.asked() == ["list_titles"] * 2 + ["list_tracks"] * 2

    for _ in range(23):
        series.now += timedelta(hours=1)
        assert (await series.view())["winners"] == fresh["winners"]
    assert series.asked() == []


@pytest.mark.parametrize("step", ["list_titles", "list_tracks"])
async def test_a_failed_check_for_samples_waits_for_the_normal_retry(tmp_path: Path, step: str) -> None:
    series = Series(tmp_path, BELOW_THE_SERIES["sources"])
    await series.view()
    series.forget_samples()
    before = {row["service"]: row["seasons"]["1"]["quality"] for row in series.saved()["services"]}
    for _ in PAGES:
        series.engine.fail_next(f"catalogue.{step}", RuntimeError("Upstream 503"))

    await series.view()
    series.asked()
    await series.view()

    assert series.asked() == []
    assert {row["service"]: row["seasons"]["1"]["quality"] for row in series.saved()["services"]} == before


async def test_malformed_cached_seasons_do_not_stop_the_check_for_samples(tmp_path: Path) -> None:
    series = Series(tmp_path, BELOW_THE_SERIES["sources"])
    fresh = await series.view()
    series.forget_samples()
    entry = series.saved()
    for row in entry["services"]:
        row["seasons"] = {
            "\N{SUPERSCRIPT TWO}": row["seasons"]["1"],
            "2": "junk",
            "3": {"quality": 5},
            **row["seasons"],
        }
    seed_availability(series.coord, "403", entry)

    assert (await series.view())["winners"] == fresh["winners"]


def test_a_season_number_that_is_not_text_does_not_stop_the_refresh() -> None:
    rows = [{"service": "AAAA", "status": "found", "url": PAGES["AAAA"], "seasons": {1: {"quality": {"height": 1080}}}}]
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)

    plan = availability.plan_availability_refresh(
        [{"tag": "AAAA"}],
        {},
        {"checked": now.isoformat(), "services": rows},
        config=profiles.templates(),
        show={"sources": SOURCES},
        now=now,
    )

    assert [service["tag"] for service in plan.to_probe] == ["AAAA"]


@pytest.mark.parametrize("refused", [0, 1])
async def test_two_listings_on_one_service_are_each_judged_by_their_own_profile(tmp_path: Path, refused: int) -> None:
    pages = [PAGES["AAAA"], PAGES["AAAA"] + "-extended"]
    names = [HDR, HDR]
    names[refused] = "Refuses everything"
    listings = [{"service": "AAAA", "title": page, "ladder": name} for page, name in zip(pages, names)]
    series = Series(tmp_path, {"series": {"sources": listings}})
    strict = deepcopy(next(ladder for ladder in series.config["quality_ladders"] if ladder["name"] == HDR))
    strict["name"], strict["profile"]["min_score"] = "Refuses everything", 5000
    series.config["quality_ladders"].append(strict)
    for found in (series.engine.catalogue.titles, series.engine.catalogue.tracks):
        found[("AAAA", pages[1])] = found[("AAAA", pages[0])]

    fresh = await series.view()

    assert fresh["winners"]["1"]["url"] == pages[1 - refused]
    reasons = {
        row["url"]: row["seasons"]["1"]["quality"]["estimate"]["reasons"]
        for row in fresh["services"]
        if row["service"] == "AAAA"
    }
    assert reasons == {pages[refused]: ["Minimum score 5000 not met"], pages[1 - refused]: []}


async def test_a_service_that_lists_no_tracks_is_not_checked_on_every_view(tmp_path: Path) -> None:
    series = Series(tmp_path, BELOW_THE_SERIES["sources"])
    series.engine.catalogue.tracks[("AAAA", PAGES["AAAA"])] = {"episodes": []}
    series.engine.catalogue.tracks[("BBBB", PAGES["BBBB"])] = {"video": [], "audio": [], "subtitles": []}
    assert (await series.view())["winners"] == {}
    series.asked()

    assert (await series.view())["cached"] is True
    assert series.asked() == []


@pytest.mark.parametrize("levels", NO_PROFILE.values(), ids=NO_PROFILE)
async def test_a_series_without_a_profile_keeps_its_winners_and_schedule(tmp_path: Path, levels: dict) -> None:
    series = Series(tmp_path, levels)
    fresh = await series.view()
    series.forget_samples()
    series.asked()

    # As on the previous release, the rows have a winner without samples. They can wait until they expire.
    assert (await series.view())["winners"] == fresh["winners"]
    assert "estimate" not in fresh["winners"]["1"]
    assert series.asked() == []

    series.now += timedelta(days=1)
    assert (await series.view())["winners"] == fresh["winners"]
    assert series.asked() == ["list_titles"] * 2 + ["list_tracks"] * 2
    series.now += timedelta(days=1)
    await series.view()
    assert series.asked() == ["list_titles"] * 2


@pytest.mark.parametrize("defaults", DEFAULT_PROFILES.values(), ids=DEFAULT_PROFILES)
@pytest.mark.parametrize(
    "show",
    [{"ladder": "off"}, {"ladder": "off", "season_ladders": {"2": HDR}}, {"season_ladders": {"1": "off"}}],
    ids=["series-off", "season-2-profile", "season-1-off"],
)
async def test_off_season_keeps_the_same_unscored_winner(tmp_path: Path, defaults: dict, show: dict) -> None:
    series = Series(tmp_path, {**defaults, "series": show})
    season_profile = "2" in show.get("season_ladders", {})
    if season_profile:
        for titles in series.engine.catalogue.titles.values():
            titles.append({**titles[0], "season": 2})

    fresh = await series.view()
    assert fresh["cached"] is False
    winner = fresh["winners"]["1"]
    assert (winner["service"], "estimate" in winner) == ("BBBB", False)
    assert [alt["service"] for alt in winner["alternatives"]] == ["AAAA"]
    assert all("estimate" not in row["seasons"]["1"]["quality"] for row in fresh["services"])
    if season_profile:
        assert fresh["winners"]["2"]["estimate"]["score"] == 1150

    series.asked()
    for options in ({}, {"cached_only": True}):
        cached = await series.view(**options)
        assert (cached["cached"], cached["winners"]) == (True, fresh["winners"])
    assert series.asked() == []


@pytest.mark.parametrize("defaults", DEFAULT_PROFILES.values(), ids=DEFAULT_PROFILES)
@pytest.mark.parametrize("profile", [None, HDR], ids=["inherit-off", "source-profile"])
async def test_saved_source_on_an_off_series(tmp_path: Path, defaults: dict, profile: str | None) -> None:
    source = {"service": "AAAA", "title": PAGES["AAAA"]}
    if profile:
        source["ladder"] = profile
    series = Series(tmp_path, {**defaults, "series": {"ladder": "off", "sources": [source]}})

    fresh = await series.view()
    assert fresh["cached"] is False
    saved = fresh["configured_winners"]["1"]
    winner = fresh["winners"]["1"]
    assert saved["service"] == "AAAA"
    if profile:
        assert saved["estimate"]["score"] == 850
        assert (winner["service"], winner["estimate"]["score"]) == ("AAAA", 850)
    else:
        assert "estimate" not in saved
        assert (winner["service"], "estimate" in winner) == ("BBBB", False)

    series.asked()
    cached = await series.view(cached_only=True)
    assert (cached["cached"], cached["winners"]) == (True, fresh["winners"])
    assert cached["configured_winners"] == fresh["configured_winners"]
    assert series.asked() == []


async def test_samples_keep_no_url_credential_or_provider_id(tmp_path: Path) -> None:
    series = Series(tmp_path, BELOW_THE_SERIES["sources"])
    await series.view()
    for row in series.saved()["services"]:
        season = row["seasons"]["1"]
        assert all(season["quality"]["sample_parts"][0][kind] for kind in ("video", "audio", "subtitles"))
        assert not [word for word in PRIVATE if word in json.dumps(season)]


async def test_rejected_profile_preserves_probed_season_quality_and_recovers_blanked_cache(tmp_path: Path) -> None:
    series = Series(tmp_path, {"settings": {"quality_ladder": HDR}})
    sdr_listing = _listing("SDR", 3043)
    sdr_listing["video"][0]["codec"] = "AVC"
    sdr_listing["audio"][0]["atmos"] = True
    series.engine.catalogue.tracks[("AAAA", PAGES["AAAA"])] = {"episodes": [sdr_listing]}
    series.engine.catalogue.tracks[("BBBB", PAGES["BBBB"])] = {"episodes": [sdr_listing]}

    fresh = await series.view()

    assert fresh["winners"] == {}
    row = next(item for item in fresh["services"] if item["service"] == "AAAA")
    q = row["seasons"]["1"]["quality"]
    assert q["estimate"]["reasons"]
    assert q["step"] is None and q["matched_track"] is None and q["matched_video"] == ""
    assert q["video"] == "1080p AVC SDR"
    assert q["audio"] == "EC3 5.1 Atmos"

    # Existing caches blanked by the previous release recover labels on re-evaluation without re-probing.
    entry = series.saved()
    for cached_row in entry["services"]:
        cached_row["seasons"]["1"]["quality"]["video"] = ""
        cached_row["seasons"]["1"]["quality"]["audio"] = ""
    seed_availability(series.coord, "403", entry)
    series.asked()

    cached = await series.view(cached_only=True)
    cached_q = next(item for item in cached["services"] if item["service"] == "AAAA")["seasons"]["1"]["quality"]
    assert cached_q["video"] == "1080p AVC SDR"
    assert cached_q["audio"] == "EC3 5.1 Atmos"
    assert series.asked() == []

    # Switching the series off the profile also recovers blanked video/audio labels.
    series.show = {"ladder": "off"}
    unprofiled = series.scored(entry["services"])
    unprofiled_q = next(item for item in unprofiled["services"] if item["service"] == "AAAA")["seasons"]["1"]["quality"]
    assert unprofiled_q["video"] == "1080p AVC SDR"
    assert unprofiled_q["audio"] == "EC3 5.1 Atmos"
