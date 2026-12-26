"""Episode-level acceptance checks for ADR 0001. All catalogues and tracks are local fixtures."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from downstream.web import availability, sources

SERIE = {"tvdbId": 911, "title": "9-1-1", "year": 2018}


def episode(season, number=1, **access):
    return {"type": "episode", "season": season, "number": number, "availability": access}


def discover(show, listings):
    def search(tag, name):
        return [{"title": name, "url": url, "year": 2018} for service, url in listings if service == tag]

    return availability.probe_series_availability(
        [{"tag": tag} for tag in sorted({key[0] for key in listings})],
        SERIE,
        show=show,
        search_fn=search,
        list_titles_fn=lambda page: listings[page["service"], page["title"]],
        list_tracks_fn=lambda page, code: [{"video": [{"height": 1080}]}],
        title_key_fn=str.casefold,
    )["services"]


def test_legacy_apple_link_follows_a_purchase_only_match_without_losing_numbering():
    url = "https://tv.apple.com/au/show/secret-city/umc.cmc.secret"
    saved = {"service": "ATVP", "title": url, "season_map": {1: 1}, "service_options": {"--lang": "en"}}
    purchase = {"service": "ATVP", "url": url, "catalog": "itunes", "status": "found", "match": "confident"}
    subscription = {**purchase, "catalog": "subscription"}
    view = availability.recompute_availability_view([purchase], ladder=None, show=saved, config=None)
    (row,) = view["services"]
    assert row["configured"] is True
    assert row["saved_catalog"] == "subscription"
    (source,) = sources.selection_show(saved, [row])["sources"]
    assert source["service_options"] == {"--lang": "en", "--catalog": "itunes"}
    assert source["season_map"] == {1: 1}
    assert saved["service_options"] == {"--lang": "en"}

    pinned = {**saved, "service_options": {"--catalog": "subscription"}}
    for show, results in [(pinned, [purchase]), (saved, [subscription, purchase])]:
        joined = sources.selection_show(show, results)["sources"]
        assert [s["service_options"]["--catalog"] for s in joined] == ["subscription", "itunes"]

    bought = {**saved, "service_options": {"--catalog": "itunes"}, "season_map": {1: 2}}
    joined = sources.selection_show({"sources": [saved, bought]}, [purchase])["sources"]
    assert [s["season_map"] for s in joined] == [{1: 1}, {1: 2}]


def test_911_saved_listing_does_not_own_newer_season():
    saved = {"service": "DSNP", "title": "original", "season_map": {1: 2}, "audio_accept": "en"}
    previous = deepcopy(saved)
    rows = discover(
        saved,
        {
            ("DSNP", "original"): [episode(s, access="granted") for s in range(1, 10)],
            ("OTHER", "new"): [episode(10, access="granted"), episode(10, 3, paid=True)],
        },
    )
    old, new = sorted(rows, key=lambda r: r["service"])
    assert "10" not in old["seasons"]
    assert new["seasons"]["10"]["access"] == {"S10E01": "eligible", "S10E03": "payment_required"}
    stale_dsnp = {"service": "DSNP", "url": "other-dsnp", "status": "found", "match": "confident"}
    joined = sources.series_sources(sources.selection_show(saved, [*rows, stale_dsnp]))
    assert [(s["service"], s["title"], s.get("season_map"), s["audio_accept"]) for s in joined] == [
        ("DSNP", "original", {1: 2}, "en"),
        ("OTHER", "new", None, "en"),
    ]
    # A saved Apple TV+ subscription listing keeps confident iTunes sibling discoveries in selection.
    apple_show = {"service": "ATVP", "title": "subs", "service_options": {"--catalog": "subscription"}}
    itunes_row = {"service": "ATVP", "url": "itu", "catalog": "itunes", "status": "found", "match": "confident"}
    assert [s["title"] for s in sources.selection_show(apple_show, [itunes_row])["sources"]] == ["subs", "itu"]
    # A title-less programmes source does not block a confident discovered listing on that service.
    programmes_show = {"managed": True, "service": "iP", "programmes": True}
    ip_discovered = {
        "service": "iP",
        "url": "https://www.bbc.co.uk/iplayer/episodes/brand",
        "status": "found",
        "match": "confident",
    }
    ip_joined = sources.series_sources(sources.selection_show(programmes_show, [ip_discovered]))
    assert [(s["service"], s.get("title"), s.get("programmes")) for s in ip_joined] == [
        ("iP", "", True),
        ("iP", "https://www.bbc.co.uk/iplayer/episodes/brand", None),
    ]
    assert saved == previous


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ({"access": "granted", "paid": True}, "eligible"),
        ({"access": "granted"}, "eligible"),
        ({"paid": False}, "eligible"),
        ({"access": "unknown", "paid": False}, "needs_confirmation"),
        ({}, "needs_confirmation"),
        ({"paid": True}, "payment_required"),
        ({"access": "denied"}, "denied"),
    ],
)
def test_episode_eligibility(evidence, expected):
    assert sources.episode_access([{"availability": evidence}]) == expected


def test_ambiguous_editions_require_correction_and_exclusions_apply_to_saved_links():
    show = {"managed": True}
    listings = {("TV", url): [episode(1, access="granted")] for url in ["original", "alternate"]}
    rows = discover(show, listings)
    assert rows and all(row["match"] == "needs_confirmation" for row in rows)
    assert not sources.selection_show(show, rows)["sources"]
    show["sources"] = [{"service": "TV", "title": "alternate"}]
    assert [s["title"] for s in sources.selection_show(show, rows)["sources"]] == ["alternate"]
    assert not sources.selection_show({**show, "excluded_services": ["TV"]}, rows)["sources"]


def hayu_listings(episode_first=False):
    series = {"service": "HAYU", "title": "https://www.hayu.com/show/100"}
    link = {"service": "HAYU", "title": "https://www.hayu.com/show/episode/200"}
    show = {"sources": [link, series] if episode_first else [series, link]}
    titles = [dict(episode(1), name="Pilot"), dict(episode(1, 2, access="granted"), name="Finale")]
    return show, discover(show, {("HAYU", page["title"]): titles for page in show["sources"]})


@pytest.mark.parametrize("episode_first", [True, False])
def test_hayu_show_and_episode_links_offer_one_replacement(tmp_path, monkeypatch, episode_first):
    from test_multi_service_sync import _episode, _reload, _stub_sync_runtime, _track_part

    sync, web = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    show, rows = hayu_listings(episode_first)
    series, link = reversed(show["sources"]) if episode_first else show["sources"]
    ep = _episode(101, 1, 1, file_info={"id": 42})
    monkeypatch.setattr(sync, "chosen_episodes", lambda ids: [ep])
    monkeypatch.setattr(sync, "_listed_episode", lambda *args: [episode(1, access="granted")])
    monkeypatch.setattr(sync, "list_tracks", lambda *args, **kwargs: [_track_part(season=1, number=1)])
    tvdb = ep["series"]["tvdbId"]
    config = {"series": {tvdb: show}, "settings": {}}
    report = web._check_episode(sync.current_coordinator(), tvdb, 101, config, rows)
    assert [o["listing_id"] for o in report["offers"]] == [sources.listing_id(show["sources"][0])]
    assert report["offers"][0]["code"] == "S01E01"
    assert report["failures"] == []

    def different_tracks(page, *args, **kwargs):
        height = 720 if page["title"] == series["title"] else 1080
        return [_track_part(season=1, number=1, height=height, width=1280 if height == 720 else 1920)]

    monkeypatch.setattr(sync, "list_tracks", different_tracks)
    report = web._check_episode(sync.current_coordinator(), tvdb, 101, config, rows)
    assert [o["listing_id"] for o in report["offers"]] == [sources.listing_id(link), sources.listing_id(series)]

    def different_mixes(page, *args, **kwargs):
        return [_track_part(season=1, number=1, atmos=page["title"] == link["title"])]

    monkeypatch.setattr(sync, "list_tracks", different_mixes)
    report = web._check_episode(sync.current_coordinator(), tvdb, 101, config, rows)
    assert {o["listing_id"]: o["audio_formats"] for o in report["offers"]} == {
        sources.listing_id(series): ({"language": "en", "format": "DD+ 5.1"},),
        sources.listing_id(link): ({"language": "en", "format": "DD+ 5.1 Atmos"},),
    }

    for kind in ("audio", "subtitles"):
        extra = _track_part(season=1, number=1)
        extra[kind].append({**extra[kind][0], "language": "fr"})

        def different_languages(page, *args, tracks=extra, **kwargs):
            return [tracks if page["title"] == series["title"] else _track_part(season=1, number=1)]

        monkeypatch.setattr(sync, "list_tracks", different_languages)
        report = web._check_episode(sync.current_coordinator(), tvdb, 101, config, rows)
        assert {o["listing_id"]: o[kind] for o in report["offers"]} == {
            sources.listing_id(series): ["en", "fr"],
            sources.listing_id(link): ["en"],
        }


def test_hayu_alias_rechecked_against_saved_numbering_and_cached_access():
    show, rows = hayu_listings()
    series, link = show["sources"]

    def visible(config):
        view = availability.recompute_availability_view(rows, show=config, config={}, ladder=None)
        return [row["url"] for row in view["services"] if not row.get("alias_of")]

    assert visible(show) == [series["title"]]
    both = [series["title"], link["title"]]
    assert visible({"sources": [series, {**link, "season_map": {1: 2}}]}) == both
    rows[1]["label"] = "Alternate edition"
    assert visible(show) == both
    rows[1]["label"] = ""
    rows[1]["seasons"]["1"]["access"]["S01E01"] = "denied"
    assert visible(show) == both


@pytest.mark.parametrize("checked", [0, 1])
def test_reopening_hayu_after_one_exact_check_keeps_access_on_its_own_url(tmp_path, monkeypatch, checked):
    from test_multi_service_sync import _episode, _reload

    sync, web = _reload(tmp_path, monkeypatch)
    coord = sync.current_coordinator()
    ep = _episode(101, 1, 1)
    tvdb = str(ep["series"]["tvdbId"])
    show, rows = hayu_listings()
    web._write_availability_entry(coord, tvdb, {"services": rows})
    candidate = {"show": show["sources"][checked], "service_sxxeyy": "S01E01", "track": {"height": 1080}}
    sync._keep_verified(coord, ep, [candidate], 1)
    cached = web._read_availability_entry(coord, tvdb)
    view = availability.recompute_availability_view(cached["services"], show=show, config={}, ladder=None)
    [visible] = [row for row in view["services"] if not row.get("alias_of")]
    assert visible["eligibility"] == "eligible"
    assert visible["seasons"]["1"]["verified"]["S01E01"].startswith("1080p")
    by_url = {row["url"]: row["seasons"]["1"] for row in cached["services"]}
    selected = by_url[show["sources"][checked]["title"]]
    other = by_url[show["sources"][1 - checked]["title"]]
    assert selected["access"]["S01E01"] == "eligible"
    assert selected["verified"]["S01E01"].startswith("1080p")
    assert other["access"]["S01E01"] == "needs_confirmation"
    assert "S01E01" not in other.get("verified", {})


def test_apple_catalogs_share_url_but_not_numbering_or_identity():
    entries = [
        {"service": "ATVP", "title": "show", "service_options": {"--catalog": catalog}, "episode_offset": offset}
        for catalog, offset in [("itunes", 1), ("subscription", 2)]
    ]
    actual = sources.series_sources({"sources": entries})
    assert [s["episode_offset"] for s in actual] == [1, 2]
    assert len({sources.listing_id(s) for s in actual}) == 2


def test_managed_without_service_roundtrips_and_rejects_invalid_settings(tmp_path, monkeypatch):
    from downstream.web import web
    from aiohttp.web import HTTPBadRequest

    previous = web.read_config()
    show = {"managed": True, "excluded_services": ["DSNP"], "service_priority": ["ABC"]}

    def checked(data):
        return web.checked_config({"series": {911: data}}, previous, {})["series"][911]

    saved = checked(show)
    assert sources.managed(saved) and not saved["service"]
    assert checked(saved) == saved
    for invalid in ({"managed": "yes"}, {"managed": True, "excluded_services": ["###"]}):
        with pytest.raises(HTTPBadRequest):
            checked(invalid)


def test_911_sync_rechecks_exact_episode_and_uses_alternative(tmp_path, monkeypatch):
    from test_multi_service_sync import _episode, _reload, _stub_sync_runtime, _track_part
    from types import SimpleNamespace
    from pathlib import Path

    sync, web = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    show = {
        "service": "DSNP",
        "title": "original",
        "season_map": {1: 2},
        "audio_accept": "en",
        "service_priority": ["DSNP", "UNKNOWN", "PAID", "LOW", "FRENCH", "FIRST", "OTHER"],
        "ladder": "HD",
    }
    config = {"series": {911: show}, "settings": {}, "quality_ladders": [{"name": "HD", "steps": [{"min": 1080}]}]}
    listings = {(tag, tag.lower()): [episode(10, 2, access="granted")] for tag in show["service_priority"][1:]}
    listings["DSNP", "original"] = [episode(9, access="granted")]
    rows = discover(show, listings)
    web._write_availability_entry(sync.current_coordinator(), "911", {"services": rows})
    for tag in show["service_priority"][1:]:
        listings[tag, tag.lower()] = [episode(10, access="granted")]
    listings["PAID", "paid"] = [episode(10, paid=True)]
    listings["UNKNOWN", "unknown"] = [episode(10, access="unknown")]
    attempts = []
    checked = []

    def titles(tag, url, **kwargs):
        return SimpleNamespace(titles=listings[tag, url])

    def tracks(page, cfg, req, ladder=None, engine=None):
        tag = page["service"]
        checked.append((tag, req["wanted"][0]))
        return [
            _track_part(
                height=720 if tag == "LOW" else 1080,
                width=1280 if tag == "LOW" else 1920,
                season=10,
                number=1,
                audio_langs=["fr"] if tag == "FRENCH" else ["en"],
                atmos=tag == "FIRST",
                channels="2.0" if tag == "OTHER" else "5.1",
            )
        ]

    def download(req, run, backend=""):
        attempts.append(req["service"])
        if req["service"] == "FIRST":
            raise sync.JobFailed("temporary outage", "failed")
        out = Path(req["output_dir"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "911.S10E01.mkv").write_bytes(b"fixture")

    monkeypatch.setattr(sync.current_coordinator().engine.catalogue, "list_titles", titles)
    monkeypatch.setattr(sync, "list_tracks", tracks)
    monkeypatch.setattr(sync, "run_job_retrying", download)
    ep = {**_episode(101, 10, 1), "series": {**SERIE, "id": 42}}
    now = datetime.now(timezone.utc)
    show["since"] = (now - timedelta(days=1)).isoformat()
    ep["airDateUtc"] = (now - timedelta(hours=1)).isoformat()
    assert sync.sync(config, {}, [ep], manual=False, replace=False, kind="auto") == 0
    assert attempts == ["FIRST", "OTHER"]
    assert ("DSNP", "S10E01") not in checked
    assert all(code == "S10E01" for _, code in checked)
    assert "sources" not in show
    cache = web._read_availability_entry(sync.current_coordinator(), "911")
    other = next(row for row in cache["services"] if row["service"] == "OTHER")
    assert "1080p" in other["seasons"]["10"]["verified"]["S10E01"]
    assert other["seasons"]["10"]["verified_audio"] == {"S10E01": "DD+ 2.0"}
    assert "10" not in next(row for row in cache["services"] if row["service"] == "DSNP")["seasons"]
    monkeypatch.setattr(sync, "chosen_episodes", lambda *a, **k: [ep])
    report = web._check_episode(sync.current_coordinator(), 911, 101, config, rows)
    assert report["state"] == "Available"
    assert [o["service"] for o in report["offers"]] == ["FIRST", "OTHER"]
    assert [o["audio_formats"] for o in report["offers"]] == [
        ({"language": "en", "format": "DD+ 5.1 Atmos"},),
        ({"language": "en", "format": "DD+ 2.0"},),
    ]
    reasons = {item["service"]: item["reason"] for item in report["failures"]}
    assert reasons["LOW"] == "720p · Below minimum"
    assert reasons["FRENCH"] == "Required audio unavailable"
    assert reasons["PAID"] == "Payment required"
    assert "Needs Confirmation" in reasons["UNKNOWN"]
    ep["episodeNumber"] = 5
    missing = web._check_episode(sync.current_coordinator(), 911, 101, config, rows)
    assert missing == {"state": "Unavailable", "offers": [], "failures": []}


@pytest.mark.parametrize(
    ("height", "dynamic", "priority", "enabled", "expected"),
    [
        (2160, "SDR", [], False, "quality"),
        (1080, "DV", [], False, "quality"),
        (1080, "SDR", ["NEW"], True, "service"),
        (1080, "SDR", ["NEW"], False, None),
        (1080, "SDR", [], True, None),
        (720, "DV", ["NEW"], True, None),
    ],
)
def test_no_ladder_upgrade_requires_evidence_beyond_bitrate(
    tmp_path, monkeypatch, height, dynamic, priority, enabled, expected
):
    from test_multi_service_sync import _episode, _reload

    sync, web = _reload(tmp_path, monkeypatch)
    show = sources.selection_show(
        {
            "sources": [{"service": tag, "title": tag.lower()} for tag in ("ORIGINAL", "NEW")],
            "upgrade_by_service_priority": enabled,
            "service_priority": priority,
        },
        [],
    )
    candidate = {
        "service": "NEW",
        "show": show["sources"][1],
        "track": {"height": height, "range": dynamic, "bitrate": 10000},
    }
    monkeypatch.setattr(sync, "_probe_and_rank_episode_sources", lambda *a, **kw: ([candidate], [], [], True))
    ep = _episode(1, 10, 1, file_info={"id": 501, "sceneName": "911.S10E01.1080p.ORIGINAL.WEB-DL.mkv"})
    item, complete = web._selection_upgrade(
        SERIE, show, {}, ep, {"height": 1080, "range": "SDR", "bitrate": 10}, None, {}
    )
    assert complete
    assert (item["upgrade_reason"] if item else None) == expected
    if item:
        assert item["listing_id"] == sources.listing_id(candidate["show"])
        assert item["episodeFileId"] == 501


async def test_managed_daily_refresh_and_due_discovery_use_separate_clocks(tmp_path, monkeypatch):
    from downstream.web import sonarr
    from downstream.web.coordinator import JobCoordinator
    from tests.web.test_availability import _reload_web, _seed_fbi_fake_engine

    ui = _reload_web(tmp_path, monkeypatch)
    engine = _seed_fbi_fake_engine(tmp_path)
    serie = {"id": 1, "tvdbId": 349422, "title": "FBI", "year": 2018, "monitored": True}
    other = {**serie, "id": 2, "tvdbId": 202, "title": "Other Show"}
    library = sonarr.FakeSonarr(series=[serie, other])
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    coord = JobCoordinator(data_dir=tmp_path, sonarr=library, engine=engine, clock=lambda: now)
    show = {"managed": True}
    ui.write_config(
        {
            **ui.read_config(coord),
            "series": {349422: show, 202: {"managed": False}},
            "settings": {
                "sonarr_url": "http://main",
                "sonarr_api_key": "test",
                "country": "AU",
                "cookies_dir": str(tmp_path / "cookies"),
            },
        },
        coord,
    )
    await ui._refresh_managed(coord)
    entries = ui._read_availability_entries(coord)
    assert set(entries) == {"349422"}
    cache = entries["349422"]
    assert any(row["service"] == "STAN" and row["status"] == "found" for row in cache["services"])
    checked = cache["checked"]
    now += timedelta(hours=23)
    await ui._refresh_managed(coord)
    assert ui._read_availability_entry(coord, "349422")["checked"] == checked
    for row in cache["services"]:
        if row["service"] == "STAN":
            row.update(status="not_found", seasons={}, url="")
    ui._write_availability_entry(coord, "349422", cache)
    await ui._discover_due(coord, serie, show)
    latest = ui._read_availability_entry(coord, "349422")
    assert any(row["service"] == "STAN" and row["status"] == "found" for row in latest["services"])
    now += timedelta(days=1)
    await ui._refresh_managed(coord)
    assert ui._read_availability_entry(coord, "349422")["checked"] == now.isoformat()


@pytest.mark.parametrize("match", [{}, {"service": "STAN", "title": "https://www.stan.com.au/watch/fbi"}])
@pytest.mark.parametrize("before", ["never checked", "failed yesterday"])
async def test_the_daily_refresh_after_a_restart_checks_a_managed_series_with_no_listing(
    tmp_path, monkeypatch, match, before
):
    """#548: opening its pages no longer checks it, so this refresh has to."""
    from downstream.downloader.core.api.errors import APIErrorCode, EngineError
    from downstream.web import sonarr
    from downstream.web.coordinator import JobCoordinator
    from tests.web.test_availability import _reload_web, _seed_fbi_fake_engine

    ui = _reload_web(tmp_path, monkeypatch)
    library = sonarr.FakeSonarr(series=[{"id": 1, "tvdbId": 349422, "title": "FBI", "year": 2018, "monitored": True}])
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)

    def started():
        engine = _seed_fbi_fake_engine(tmp_path)
        return engine, JobCoordinator(data_dir=tmp_path, sonarr=library, engine=engine, clock=lambda: now)

    def stan(coord):
        services = (ui._read_availability_entry(coord, "349422") or {}).get("services", [])
        return {row["status"] for row in services if row["service"] == "STAN"}

    engine, coord = started()
    ui.write_config(
        {
            **ui.read_config(coord),
            "series": {349422: {"managed": True, **match}},
            "settings": {
                "sonarr_url": "http://main",
                "sonarr_api_key": "main",
                "country": "AU",
                "cookies_dir": str(tmp_path / "cookies"),
            },
        },
        coord,
    )
    if before == "failed yesterday":

        def down(*args, **kwargs):
            raise EngineError(APIErrorCode.SERVICE_ERROR, "Stan is down", http_status=502)

        engine.on_call("catalogue.search", down)
        engine.on_call("catalogue.list_titles", down)
        await ui._refresh_managed(coord)
        assert stan(coord) == {"error"}
        now += timedelta(days=1)
    else:
        assert stan(coord) == set()

    _, coord = started()
    await ui._refresh_managed(coord)
    assert stan(coord) == {"found"}


def test_priority_ties_use_alphabetical_service_and_then_verified_match():
    config = {"settings": {"service_priority": ["ZZZ"]}}
    show = {"service_priority": []}
    candidates = [
        {"service": tag, "show": {"title": url, "_saved": saved}, "track": {"height": 1080, "bitrate": 6000}}
        for tag, url, saved in [("ZZZ", "z", True), ("ABC", "auto", False), ("ABC", "saved", True)]
    ]
    ranked = sources.rank_candidates(candidates, show=show, config=config, ladder=None)
    assert [item["show"]["title"] for item in ranked] == ["saved", "auto", "z"]


def test_pinned_catalog_uses_its_own_map_and_cannot_fall_back_to_sibling(tmp_path, monkeypatch):
    from test_multi_service_sync import _episode, _reload, _stub_sync_runtime, _track_part

    sync, _ = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    entries = [
        {"service": "ATVP", "title": "show", "service_options": {"--catalog": catalog}, "episode_offset": offset}
        for catalog, offset in [("itunes", 1), ("subscription", 2)]
    ]
    show = sources.selection_show({"sources": entries}, [])
    ep = _episode(101, 1, 1)
    calls = []

    def check(page, code, config, engine):
        calls.append((page["service_options"]["--catalog"], code))
        return [episode(1, 2, paid=True)] if code == "S01E02" else [episode(1, 3, access="granted")]

    monkeypatch.setattr(sync, "_listed_episode", check)
    monkeypatch.setattr(sync, "list_tracks", lambda *a: [_track_part(season=1, number=3)])
    chosen = {**show, "_listing_id": sources.listing_id(entries[0])}
    ranked, errors, _, _ = sync._probe_and_rank_episode_sources(
        chosen, ep, {}, tmp_path, target_service="ATVP", strict_target=True
    )
    assert not ranked and str(errors[0][2]) == "Payment required"
    assert calls == [("itunes", "S01E02")]
    ranked, _, _, _ = sync._probe_and_rank_episode_sources(show, ep, {}, tmp_path)
    assert [item["service_sxxeyy"] for item in ranked] == ["S01E03"]


def test_episode_without_evidence_does_not_download_even_on_a_legacy_link(tmp_path, monkeypatch):
    from test_multi_service_sync import _episode, _reload, _stub_sync_runtime, _track_part

    sync, _ = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    legacy = {"service": "DSNP", "title": "original"}
    show = sync.selection_for_series(legacy, 911, sync.current_coordinator(), automatic=True)
    monkeypatch.setattr(sync, "_listed_episode", lambda *a: [episode(1)])
    monkeypatch.setattr(sync, "list_tracks", lambda *a: [_track_part()])
    ranked, errors, _, _ = sync._probe_and_rank_episode_sources(show, _episode(101, 1, 1), {}, tmp_path)
    assert not ranked and "Needs Confirmation" in str(errors[0][2])


def test_manual_download_confirms_unknown_access_but_not_a_denial(tmp_path, monkeypatch):
    # Netflix & co. give no access evidence (ADR 0001): a hand-picked download is the confirmation.
    from test_multi_service_sync import _episode, _reload, _stub_sync_runtime, _track_part

    sync, _ = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    legacy = {"service": "NF", "title": "original", "managed": True}
    show = sync.selection_for_series(legacy, 911, sync.current_coordinator(), automatic=False)
    monkeypatch.setattr(sync, "_listed_episode", lambda *a: [episode(1)])
    monkeypatch.setattr(sync, "list_tracks", lambda *a: [_track_part()])
    ranked, errors, _, _ = sync._probe_and_rank_episode_sources(show, _episode(101, 1, 1), {}, tmp_path, confirmed=True)
    assert not errors and [item["service"] for item in ranked] == ["NF"]
    denied = _track_part()
    denied["title"] = {**episode(1, access="denied")}
    monkeypatch.setattr(sync, "list_tracks", lambda *a: [denied])
    ranked, errors, _, _ = sync._probe_and_rank_episode_sources(show, _episode(101, 1, 1), {}, tmp_path, confirmed=True)
    assert not ranked and str(errors[0][2]) == "Access denied"
    # Confirmation waives missing evidence only: a different episode's tracks still block it.
    monkeypatch.setattr(sync, "_listed_episode", lambda *a: [{**episode(1), "id": "requested"}])
    other = _track_part()
    other["title"] = {"season": 1, "number": 1, "id": "another-episode"}
    monkeypatch.setattr(sync, "list_tracks", lambda *a: [other])
    ranked, errors, _, _ = sync._probe_and_rank_episode_sources(show, _episode(101, 1, 1), {}, tmp_path, confirmed=True)
    assert not ranked and "Needs Confirmation" in str(errors[0][2])


def test_hand_picked_sync_downloads_unknown_access_and_does_not_cache_it_as_verified(tmp_path, monkeypatch):
    from test_multi_service_sync import _episode, _reload, _stub_sync_runtime, _track_part
    from types import SimpleNamespace
    from pathlib import Path

    sync, web = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    show = {"service": "NF", "title": "original", "managed": True}
    config = {"series": {911: show}, "settings": {}}
    entry = {"services": [{"service": "NF", "url": "original", "status": "found", "seasons": {}}]}
    web._write_availability_entry(sync.current_coordinator(), "911", entry)
    monkeypatch.setattr(
        sync.current_coordinator().engine.catalogue, "list_titles", lambda *a, **k: SimpleNamespace(titles=[episode(1)])
    )
    monkeypatch.setattr(sync, "list_tracks", lambda *a, **k: [_track_part(season=1, number=1)])
    attempts = []

    def download(req, run, backend=""):
        attempts.append(req["service"])
        out = Path(req["output_dir"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "911.S01E01.mkv").write_bytes(b"fixture")

    monkeypatch.setattr(sync, "run_job_retrying", download)
    ep = {**_episode(101, 1, 1), "series": {**SERIE, "id": 42}}
    assert sync.sync(config, {}, [ep], manual=True, replace=True, kind="manual") == 0
    assert attempts == ["NF"]
    saved = web._read_availability_entry(sync.current_coordinator(), "911")["services"][0]
    assert "eligible" not in (saved.get("seasons", {}).get("1", {}).get("access") or {}).values()


def test_refresh_keeps_verified_quality_only_for_still_eligible_episodes_of_that_listing():
    now = datetime.now(timezone.utc).isoformat()
    common = dict(current_tags=["TV"], service_signatures={"TV": "v1"}, full_probe_signature="v1", checked=now)
    base = {"service": "TV", "status": "found", "url": "saved", "probed_at": now}
    old = {**base, "seasons": {"1": {"verified": {"S01E01": "720p", "S01E02": "1080p", "S01E03": "2160p"}}}}
    old["seasons"]["1"]["verified_audio"] = {"S01E01": "AAC 2.0", "S01E02": "DD+ 5.1", "S01E03": "DD+ 5.1 Atmos"}
    old["seasons"]["1"]["verified_tracks"] = {
        "S01E01": {"audio": ["en"], "subtitles": ["ja"]},
        "S01E02": {"audio": ["fr"]},
        "S01E03": {"audio": ["it"]},
    }
    current = {**base, "seasons": {"1": {"access": {"S01E01": "eligible", "S01E02": "denied"}}}}
    cache = availability.merge_availability_cache_entry(None, probed_rows=[old], probe_started=1, **common)
    updated = availability.merge_availability_cache_entry(
        cache, probed_rows=[current, {**current, "url": "other"}], probe_started=2, **common
    )
    saved, other = updated["services"]
    assert saved["seasons"]["1"]["verified"] == {"S01E01": "720p"}
    assert saved["seasons"]["1"]["verified_audio"] == {"S01E01": "AAC 2.0"}
    assert saved["seasons"]["1"]["verified_tracks"] == {"S01E01": {"audio": ["en"], "subtitles": ["ja"]}}
    assert "verified_tracks" not in other["seasons"]["1"]
    assert "verified_audio" not in other["seasons"]["1"]
    assert "verified" not in other["seasons"]["1"]


def test_programme_with_no_series_url_must_also_verify_access(tmp_path, monkeypatch):
    from test_multi_service_sync import _episode, _reload, _stub_sync_runtime, _track_part

    sync, _ = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    show = sync.selection_for_series(
        {"service": "iP", "programmes": True}, 911, sync.current_coordinator(), automatic=True
    )
    monkeypatch.setattr(sync, "programme_for", lambda *a: {"title": "documentary", "code": "S01E01"})
    monkeypatch.setattr(sync, "list_tracks", lambda *a: [_track_part()])
    ranked, errors, _, _ = sync._probe_and_rank_episode_sources(show, _episode(101, 1, 1), {}, tmp_path)
    assert not ranked and "Needs Confirmation" in str(errors[0][2])


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ([{"access": "unknown"}, {"access": "granted"}], "eligible"),
        ([{"access": "granted"}, {"access": "unknown"}, {"access": "denied"}], "denied"),
        ([{"access": "unknown"}, {"paid": True}], "payment_required"),
        ([{"paid": True}, {"access": "denied"}], "denied"),
        ([{"paid": True}, {"access": "granted"}], "payment_required"),
    ],
)
def test_episode_access_decisions_are_order_independent(evidence, expected):
    rows = [{"availability": item} for item in evidence]
    assert sources.episode_access(rows) == sources.episode_access(reversed(rows)) == expected


def test_unknown_listing_rechecks_the_corrected_episode_and_requires_its_own_grant(tmp_path, monkeypatch):
    from test_multi_service_sync import _episode, _reload, _stub_sync_runtime, _track_part

    sync, _ = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    saved = {"service": "DSNP", "title": "original", "episode_offset": 1}
    show = sources.selection_show(saved, [])
    listed = {**episode(1, 2, access="unknown"), "id": "episode-2"}
    monkeypatch.setattr(sync, "_listed_episode", lambda *a: [listed])
    part = _track_part(season=1, number=2)
    part["title"].update(id="episode-2", availability={"access": "granted"})
    monkeypatch.setattr(sync, "list_tracks", lambda *a: [part])

    def probe():
        return sync._probe_and_rank_episode_sources(show, _episode(101, 1, 1), {}, tmp_path)[:2]

    ranked, errors = probe()
    assert not errors and [row["service_sxxeyy"] for row in ranked] == ["S01E02"]
    part["title"]["id"] = "other"
    assert not probe()[0]
    part["title"]["id"] = "episode-2"
    part["availability"] = {"access": "denied"}
    ranked, errors = probe()
    assert not ranked and str(errors[0][2]) == "Access denied"
    assert saved == {"service": "DSNP", "title": "original", "episode_offset": 1}


def test_no_entitlement_can_be_shared_across_parts():
    from downstream.web import sync

    first = {**episode(1), "id": "first", "part": 1}
    last = {**episode(1), "id": "last", "part": 2}
    parts = [{"title": dict(first, availability={"access": "granted"})}, {"title": last}]
    page = {"_selection": True}
    assert "Needs Confirmation" in sync._episode_rejection(page, {}, {}, "S01E01", [first, last], parts)
    assert "Needs Confirmation" in sync._episode_rejection(page, {}, {}, "S01E01", [first, last], parts[:1])


def test_discovery_records_authorization_only_for_the_sampled_episode():
    episodes = [{**episode(1, n, access="unknown"), "id": f"ep-{n}"} for n in (1, 2)]

    def discover_sample(identifier):
        [service] = availability.probe_series_availability(
            [{"tag": "DSNP"}],
            SERIE,
            show={"service": "DSNP", "title": "original"},
            search_fn=lambda *args: [],
            list_titles_fn=lambda page: episodes,
            list_tracks_fn=lambda page, code: [
                {"title": {**episode(1, 2, access="granted"), "id": identifier}, "video": [{"height": 1080}]}
            ],
            title_key_fn=str.casefold,
        )["services"]
        return service["seasons"]["1"]["access"]

    assert discover_sample("ep-2") == {"S01E01": "needs_confirmation", "S01E02": "eligible"}
    assert discover_sample("other") == {"S01E01": "needs_confirmation", "S01E02": "needs_confirmation"}


def test_legacy_apple_link_only_probes_its_subscription_catalog():
    saved = {"service": "ATVP", "title": "show", "service_options": {"--other": "keep"}}
    [page] = sources.series_sources(sources.selection_show(saved, []))
    assert page["service_options"] == {"--other": "keep", "--catalog": "subscription"}
    assert saved["service_options"] == {"--other": "keep"}


@pytest.mark.parametrize("access", [{"access": "granted"}, {"paid": False}])
def test_a_positive_probe_must_name_the_listed_episode(access):
    listed = [episode(1, access="unknown")]
    assert sources.checked_episode_access([], [{"availability": access}]) == "needs_confirmation"
    assert sources.checked_episode_access(listed, [{"availability": access}]) == "needs_confirmation"
    assert sources.checked_episode_access(listed, [{"title": episode(1, **access)}]) == "eligible"
    assert sources.checked_episode_access(listed, [{"title": episode(1, 2, **access)}]) == "needs_confirmation"


def test_newer_service_discovery_wins_over_inflight_episode_check(tmp_path, monkeypatch):
    from test_multi_service_sync import _reload

    sync, web = _reload(tmp_path, monkeypatch)
    coord = sync.current_coordinator()
    row = {"service": "STAN", "url": "show", "status": "empty", "seasons": {}}
    entry = {"services": [row], "service_probe_started": {"STAN": 200}}
    web._write_availability_entry(coord, "911", entry)
    candidate = {"show": {"service": "STAN", "title": "show"}, "service_sxxeyy": "S01E01", "track": {}}
    sync._keep_verified(coord, {"series": SERIE}, [candidate], 100)
    assert web._read_availability_entry(coord, "911")["services"] == [row]


def test_rechecking_without_audio_clears_only_that_episodes_old_mix(tmp_path, monkeypatch):
    from test_multi_service_sync import _reload

    sync, web = _reload(tmp_path, monkeypatch)
    coord = sync.current_coordinator()
    season = {
        "verified": {"S01E01": "720p", "S01E02": "1080p"},
        "verified_audio": {"S01E01": "DD+ 5.1 Atmos", "S01E02": "AAC 2.0"},
        "verified_tracks": {"S01E01": {"audio": ["fr"], "subtitles": ["de"]}, "S01E02": {"audio": ["en"]}},
    }
    row = {"service": "STAN", "url": "show", "status": "found", "seasons": {"1": season}}
    web._write_availability_entry(coord, "911", {"services": [row]})
    candidate = {"show": {"service": "STAN", "title": "show"}, "service_sxxeyy": "S01E01", "track": {"height": 1080}}
    candidate["cached_parts"] = [{"subtitles": [{"language": "it", "id": "private"}]}]
    sync._keep_verified(coord, {"series": SERIE}, [candidate], 100)
    current = web._read_availability_entry(coord, "911")["services"][0]["seasons"]["1"]
    assert current["verified_audio"] == {"S01E02": "AAC 2.0"}
    assert current["verified_tracks"] == {
        "S01E01": {"audio": [], "audio_formats": [], "subtitles": ["it"]},
        "S01E02": {"audio": ["en"]},
    }
    assert current["verified"]["S01E01"].startswith("1080p")
    candidate.pop("cached_parts")
    sync._keep_verified(coord, {"series": SERIE}, [candidate], 200)
    current = web._read_availability_entry(coord, "911")["services"][0]["seasons"]["1"]
    assert current["verified_tracks"] == {"S01E02": {"audio": ["en"]}}


@pytest.mark.parametrize(("access", "signature"), [("denied", "v1"), ("eligible", "v2")])
def test_refresh_drops_episode_evidence_without_allowing_an_older_check_to_restore_it(
    tmp_path, monkeypatch, access, signature
):
    from test_multi_service_sync import _reload

    sync, web = _reload(tmp_path, monkeypatch)
    coord = sync.current_coordinator()

    def refresh(started, state, version):
        season = {"access": {"S01E01": state, "S01E02": "eligible"}}
        row = {"service": "STAN", "url": "show", "status": "found", "seasons": {"1": season}}
        web._merge_availability_cache(
            coord,
            "911",
            probed_rows=[row],
            probe_started=started,
            current_tags=["STAN"],
            service_signatures={"STAN": version},
            full_probe_signature=version,
            checked="2026-01-01T00:00:00+00:00",
        )

    def check(started, code):
        part = {"audio": [{"language": "en", "codec": "AAC", "channels": "2.0"}], "subtitles": [{"language": "fr"}]}
        candidate = {
            "show": {"service": "STAN", "title": "show"},
            "service_sxxeyy": code,
            "track": {"height": 720 if started == 100 else 1080, "codec": "AVC", "range": "SDR"},
            "cached_parts": [] if started == 200 else [part],
        }
        sync._keep_verified(coord, {"series": SERIE}, [candidate], started)

    def read():
        saved = web._read_availability_entry(coord, "911")
        view = availability.recompute_availability_view(saved["services"], ladder=None, show={}, config={})
        assert "_verified_started" not in str(view)
        return view["services"][0]["seasons"]["1"]

    refresh(50, "eligible", "v1")
    check(200, "S01E01")
    refresh(75, access, signature)
    assert read() == {"access": {"S01E01": access, "S01E02": "eligible"}}
    check(100, "S01E01")
    assert read() == {"access": {"S01E01": access, "S01E02": "eligible"}}
    check(100, "S01E02")
    assert read()["verified"] == {"S01E02": "720p AVC SDR"}
    check(250, "S01E01")
    current = read()
    assert current["access"]["S01E01"] == "eligible"
    assert current["verified"] == {"S01E01": "1080p AVC SDR", "S01E02": "720p AVC SDR"}
    assert current["verified_tracks"]["S01E01"] == {
        "audio": ["en"],
        "audio_formats": [{"language": "en", "format": "AAC 2.0"}],
        "subtitles": ["fr"],
    }


@pytest.mark.parametrize("order", [(100, 200), (200, 100)])
@pytest.mark.parametrize("no_audio_at", [None, 100, 200])
def test_latest_episode_check_wins_across_refreshes_per_listing_and_episode(tmp_path, monkeypatch, order, no_audio_at):
    from test_multi_service_sync import _reload

    sync, web = _reload(tmp_path, monkeypatch)
    coord = sync.current_coordinator()
    common = dict(
        current_tags=["STAN"],
        service_signatures={"STAN": "v1"},
        full_probe_signature="v1",
        checked="2026-01-01T00:00:00+00:00",
    )
    season = {"access": {"S01E01": "eligible", "S01E02": "eligible"}}
    rows = [{"service": "STAN", "url": url, "status": "found", "seasons": {"1": season}} for url in ("a", "b")]

    def refresh(started):
        previous = web._read_availability_entry(coord, "911")
        merged = availability.merge_availability_cache_entry(
            previous, probed_rows=rows, probe_started=started, **common
        )
        web._write_availability_entry(coord, "911", merged)

    def check(started, listing="a", code="S01E01"):
        audio = {"language": "en", "codec": "AAC", "channels": "2.0", "id": "private"}
        parts = [{"audio": [audio]}]
        if started == 200:
            parts.append(
                {
                    "audio": [audio, {"language": "fr", "codec": "DD+", "channels": "5.1"}, {"language": "nl"}],
                    "subtitles": [{"language": "en", "forced": True}, {"language": "de", "data": {"private": True}}],
                }
            )
        candidate = {
            "show": {"service": "STAN", "title": listing},
            "service_sxxeyy": code,
            "track": {"height": 1080 if started == 200 else 720, "codec": "AVC", "range": "SDR"},
            "cached_parts": [] if started == no_audio_at else parts,
        }
        sync._keep_verified(coord, {"series": SERIE}, [candidate], started)

    refresh(50)
    check(order[0])
    refresh(75)
    check(order[1])
    check(90, code="S01E02")
    check(90, listing="b")
    saved = web._read_availability_entry(coord, "911")["services"]
    view = availability.recompute_availability_view(saved, ladder=None, show={}, config={})
    seasons = {row["url"]: row["seasons"]["1"] for row in view["services"]}
    assert seasons["a"]["verified"] == {"S01E01": "1080p AVC SDR", "S01E02": "720p AVC SDR"}
    assert seasons["a"]["verified_audio"] == (
        {"S01E02": "AAC 2.0"} if no_audio_at == 200 else {"S01E01": "DD+ 5.1", "S01E02": "AAC 2.0"}
    )
    assert seasons["b"]["verified_audio"] == {"S01E01": "AAC 2.0"}
    stereo = {"audio": ["en"], "audio_formats": [{"language": "en", "format": "AAC 2.0"}], "subtitles": []}
    multilingual = {
        "audio": ["en", "fr", "nl"],
        "audio_formats": [*stereo["audio_formats"], {"language": "fr", "format": "DD+ 5.1"}],
        "subtitles": ["de"],
    }
    assert seasons["a"]["verified_tracks"] == (
        {"S01E02": stereo} if no_audio_at == 200 else {"S01E01": multilingual, "S01E02": stereo}
    )
    assert seasons["b"]["verified_tracks"] == {"S01E01": stereo}
    assert set(seasons["a"]) == {"access", "verified", "verified_audio", "verified_tracks"}

    monkeypatch.setattr(sync.time, "time_ns", lambda: 150)
    check(125)
    saved = web._read_availability_entry(coord, "911")["services"]
    assert saved[0]["seasons"]["1"]["verified"]["S01E01"] == "720p AVC SDR"
