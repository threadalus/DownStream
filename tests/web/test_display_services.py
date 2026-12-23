"""Tests for the shared display-service contract across movies and TV series."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from downstream.web import display_services, sources
from test_multi_service_sync import _episode, _reload, _stub_sync_runtime, _track_part


def test_shared_display_service_registry_and_helpers_across_movie_and_tv_shapes():
    # Sources module re-exports the shared display-service contract without duplicating it.
    assert sources.DisplayService is display_services.DisplayService
    assert sources.DEFAULT_CATALOGS is display_services.DEFAULT_CATALOGS
    assert sources.CATALOG_DISPLAY_SERVICES is display_services.CATALOG_DISPLAY_SERVICES
    assert sources.DISPLAY_SERVICE_NAMES is display_services.DISPLAY_SERVICE_NAMES
    assert sources.catalog_of is display_services.catalog_of
    assert sources.display_service_for is display_services.display_service_for
    assert sources.display_service_for_entry is display_services.display_service_for_entry
    assert sources.display_tag is display_services.display_tag
    assert sources.display_fields is display_services.display_fields
    assert sources.display_key is display_services.display_key
    assert sources.display_sort_key is display_services.display_sort_key

    # Search result catalog detection (explicit catalog, legacy Purchase/Purchased label, non-string inputs).
    assert display_services.search_result_catalog("ATVP", {"catalog": " ITUNES "}) == "itunes"
    assert display_services.search_result_catalog("ATVP", {"label": "Purchase"}) == "itunes"
    assert display_services.search_result_catalog("ATVP", {"label": "Purchased"}) == "itunes"
    assert display_services.search_result_catalog("STAN", {"label": "Purchased"}) == ""
    assert display_services.search_result_catalog("ATVP", {"catalog": 123, "label": None}) == ""

    # Catalog resolution across movie match dicts, TV source configs, display_service-only dicts, and defaults.
    movie_itunes = {"service": "ATVP", "title": "Dune", "catalog": "itunes"}
    movie_sub = {"service": "ATVP", "title": "Dune", "catalog": "subscription"}
    tv_itunes_cfg = {"service": "ATVP", "title": "Severance", "service_options": {"--catalog": "itunes"}}
    tv_sub_cfg = {"service": "ATVP", "title": "Severance"}
    decision_itunes = {"service": "ATVP", "display_service": "ITUNES"}
    display_only = {"display_service": "ITUNES"}
    stan_row = {"service": "STAN", "title": "FBI"}

    assert display_services.catalog_of(movie_itunes) == "itunes"
    assert display_services.catalog_of(movie_sub) == "subscription"
    assert display_services.catalog_of(tv_itunes_cfg) == "itunes"
    assert display_services.catalog_of(tv_sub_cfg) == "subscription"
    assert display_services.catalog_of(decision_itunes) == "itunes"
    assert display_services.catalog_of(display_only) == "itunes"
    assert display_services.catalog_of({"service": "STAN", "display_service": "ITUNES"}) == ""
    assert display_services.catalog_of(stan_row) == ""
    assert display_services.catalog_of({"service": 99, "catalog": ["bad"]}) == ""

    # Display service and display tag resolution.
    itunes_ds = display_services.CATALOG_DISPLAY_SERVICES[("ATVP", "itunes")]
    assert display_services.display_service_for("ATVP", {"catalog": "itunes"}) == itunes_ds
    assert display_services.display_service_for("ATVP", {"catalog": "subscription"}) is None
    assert display_services.display_service_for_entry(tv_itunes_cfg) == itunes_ds
    assert display_services.display_service_for_entry(display_only) == itunes_ds
    assert display_services.display_service_for_entry(tv_sub_cfg) is None
    assert display_services.display_tag(movie_itunes) == "ITUNES"
    assert display_services.display_tag(tv_itunes_cfg) == "ITUNES"
    assert display_services.display_tag(tv_sub_cfg) == "ATVP"
    assert display_services.display_tag(stan_row) == "STAN"
    assert display_services.display_services_for_adapter("ATVP") == (itunes_ds,)
    assert display_services.display_services_for_adapter("STAN") == ()
    assert display_services.offer_catalog("ATVP", None) == "subscription"
    assert display_services.offer_catalog("ATVP", itunes_ds) == "itunes"
    assert display_services.offer_catalog("STAN", None) == ""

    # Catalog service options validation.
    assert display_services.catalog_service_options("ATVP", None) == {}
    assert display_services.catalog_service_options("ATVP", "subscription") == {"--catalog": "subscription"}
    assert display_services.catalog_service_options("ATVP", "itunes") == {"--catalog": "itunes"}
    with pytest.raises(ValueError, match="Invalid catalog"):
        display_services.catalog_service_options("ATVP", "rent")
    with pytest.raises(ValueError, match="Invalid catalog"):
        display_services.catalog_service_options("STAN", "itunes")

    # Display fields helper with optional catalog/name.
    assert display_services.display_fields(tv_itunes_cfg) == {"display_service": "ITUNES"}
    assert display_services.display_fields(tv_itunes_cfg, include_catalog=True) == {
        "display_service": "ITUNES",
        "catalog": "itunes",
    }
    assert display_services.display_fields(tv_itunes_cfg, include_name=True) == {
        "display_service": "ITUNES",
        "name": "iTunes",
    }
    assert display_services.display_fields(decision_itunes, include_catalog=True) == {
        "display_service": "ITUNES",
        "catalog": "itunes",
    }
    assert display_services.display_fields(tv_sub_cfg) == {}
    assert display_services.display_fields(tv_sub_cfg, include_catalog=True) == {"catalog": "subscription"}
    assert display_services.display_fields(stan_row, include_catalog=True, include_name=True) == {}

    # Display key and deterministic Apple TV+ before iTunes ordering.
    assert display_services.display_key(tv_sub_cfg) == ("ATVP", "")
    assert display_services.display_key(tv_itunes_cfg) == ("ATVP", "ITUNES")
    assert display_services.display_key(stan_row) == ("STAN", "")

    rows = [
        ("ATVP", "ITUNES"),
        ("STAN", None),
        ("ATVP", None),
        ("NF", None),
    ]
    rows.sort(key=lambda pair: display_services.display_sort_key(pair[0], pair[1], ["STAN", "ATVP"]))
    assert rows == [("STAN", None), ("ATVP", None), ("ATVP", "ITUNES"), ("NF", None)]

    # Partitioning search results always puts default Apple TV+ before iTunes and ignores non-mappings.
    partitioned = display_services.partition_search_results(
        "ATVP",
        [
            {"id": "buy", "catalog": "itunes"},
            "ignore-me",
            {"id": "sub", "catalog": "subscription"},
        ],
    )
    assert [(ds.tag if ds else None, [r["id"] for r in items]) for ds, items in partitioned] == [
        (None, ["sub"]),
        ("ITUNES", ["buy"]),
    ]


def test_check_episode_emits_itunes_display_service_and_keeps_catalog_failures_separate(tmp_path, monkeypatch):
    sync, web = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    ep = _episode(101, 1, 1, file_info={"id": 42})
    tvdb = ep["series"]["tvdbId"]
    monkeypatch.setattr(sync, "chosen_episodes", lambda ids: [ep])

    apple_show = {"service": "ATVP", "title": "show-url", "service_options": {"--catalog": "subscription"}}
    itunes_show = {"service": "ATVP", "title": "show-url", "service_options": {"--catalog": "itunes"}}
    config = {"series": {tvdb: {"sources": [apple_show, itunes_show]}}, "settings": {}}

    # Case 1: Apple TV+ has a verified offer while iTunes row needs confirmation -> iTunes failure is NOT hidden.
    rows_apple_offer_itunes_confirm = [
        {"service": "ATVP", "status": "found", "url": "show-url", "catalog": "subscription"},
        {
            "service": "ATVP",
            "display_service": "ITUNES",
            "status": "found",
            "url": "show-url",
            "catalog": "itunes",
            "match": "needs_confirmation",
        },
    ]
    ranked = [
        {
            "service": "ATVP",
            "show": apple_show,
            "track": {"height": 2160, "range": "DV", "codec": "HEVC"},
            "service_sxxeyy": "S01E01",
            "cached_parts": [_track_part(season=1, number=1, height=2160, width=3840)],
        }
    ]
    monkeypatch.setattr(sync, "_probe_and_rank_episode_sources", lambda *a, **kw: (ranked, [], [], True))
    report = web._check_episode(sync.current_coordinator(), tvdb, 101, config, rows_apple_offer_itunes_confirm)
    assert report["state"] == "Available"
    assert [(o["service"], o.get("display_service"), o["catalog"]) for o in report["offers"]] == [
        ("ATVP", None, "subscription")
    ]
    assert report["failures"] == [{"service": "ATVP", "display_service": "ITUNES", "reason": "Needs Confirmation"}]

    # Case 2: iTunes has a verified offer while Apple TV+ fails with an error AND a row error -> both stay visible.
    rows_itunes_offer_apple_error = [
        {"service": "ATVP", "status": "error", "url": "show-url", "catalog": "subscription"},
        {"service": "ATVP", "display_service": "ITUNES", "status": "found", "url": "show-url", "catalog": "itunes"},
    ]
    ranked_itunes = [
        {
            "service": "ATVP",
            "show": itunes_show,
            "track": {"height": 2160, "range": "DV", "codec": "HEVC"},
            "service_sxxeyy": "S01E01",
            "cached_parts": [_track_part(season=1, number=1, height=2160, width=3840)],
        }
    ]
    errors_itunes = [(itunes_show, "S01E01", ValueError("Payment required"))]
    monkeypatch.setattr(
        sync, "_probe_and_rank_episode_sources", lambda *a, **kw: (ranked_itunes, errors_itunes, [], True)
    )
    report_itunes = web._check_episode(sync.current_coordinator(), tvdb, 101, config, rows_itunes_offer_apple_error)
    assert [(o["service"], o.get("display_service"), o["catalog"]) for o in report_itunes["offers"]] == [
        ("ATVP", "ITUNES", "itunes")
    ]
    assert report_itunes["failures"] == [
        {"service": "ATVP", "display_service": "ITUNES", "reason": "Payment required"},
        {"service": "ATVP", "reason": "Check incomplete"},
    ]


def test_profile_episode_emits_itunes_display_service_on_matches_and_failures(tmp_path, monkeypatch):
    sync, web = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    ep = _episode(101, 1, 1, file_info={"id": 42})
    itunes_show = {"service": "ATVP", "title": "show-url", "service_options": {"--catalog": "itunes"}}
    apple_show = {"service": "ATVP", "title": "show-url", "service_options": {"--catalog": "subscription"}}
    ranked = [
        {
            "service": "ATVP",
            "show": itunes_show,
            "service_sxxeyy": "S01E01",
            "review": {"service": "ATVP", "tier": 1, "score": 900, "parts": [], "unknown": [], "contributions": []},
        },
        {
            "service": "ATVP",
            "show": apple_show,
            "service_sxxeyy": "S01E01",
            "review": {"service": "ATVP", "tier": 1, "score": 850, "parts": [], "unknown": [], "contributions": []},
        },
    ]
    errors = [(itunes_show, "S01E01", ValueError("Payment required"))]
    absent = [{"service": "ATVP", "display_service": "ITUNES"}]
    monkeypatch.setattr(sync, "_probe_and_rank_episode_sources", lambda *a, **kw: (ranked, errors, absent, True))

    report = web.profile_episode(
        {"_selection": True, "sources": [itunes_show, apple_show]},
        ep,
        {"settings": {}},
        sync.current_coordinator(),
    )
    assert [(m["service"], m.get("display_service"), m["listing_id"]) for m in report["matches"]] == [
        ("ATVP", "ITUNES", sources.listing_id(itunes_show)),
        ("ATVP", None, sources.listing_id(apple_show)),
    ]
    assert report["failures"] == [
        {"service": "ATVP", "display_service": "ITUNES", "reason": "Payment required"},
        {
            "service": "ATVP",
            "display_service": "ITUNES",
            "reason": "Episode unavailable. Choose another source or check the episode numbering.",
        },
    ]


def test_probe_absent_episode_preserves_itunes_display_service(tmp_path, monkeypatch):
    sync, _ = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    itunes_show = {"sources": [{"service": "ATVP", "title": "show-url", "service_options": {"--catalog": "itunes"}}]}
    ep = {
        "id": 101,
        "seasonNumber": 1,
        "episodeNumber": 1,
        "series": {"id": 12, "tvdbId": 900001, "title": "Severance"},
    }
    monkeypatch.setattr(sync, "list_tracks", lambda *a, **kw: [])

    ranked, errors, absent, complete = sync._probe_and_rank_episode_sources(
        itunes_show, ep, {"settings": {}}, tmp_path, manual=True
    )
    assert ranked == []
    assert errors == []
    assert absent == [{"service": "ATVP", "display_service": "ITUNES"}]
    assert complete is True


def test_upgrade_paths_emit_itunes_display_service_and_catalog(tmp_path, monkeypatch):
    sync, web = _reload(tmp_path, monkeypatch)
    _stub_sync_runtime(sync, tmp_path, monkeypatch)
    serie = {"id": 12, "tvdbId": 900001, "title": "Severance"}
    ep = {
        "id": 101,
        "seasonNumber": 1,
        "episodeNumber": 1,
        "title": "Pilot",
        "episodeFileId": 501,
        "episodeFile": {"id": 501, "path": "/tv/Severance.S01E01.1080p.mkv"},
    }
    track = {"height": 1080, "range": "SDR", "bitrate": 4000}
    ladder = {
        "name": "4K, then 1080p",
        "steps": [
            {"codec": "HEVC", "range": "", "min": 2160, "max": 2160},
            {"codec": "", "range": "", "min": 1080, "max": 1080},
        ],
    }
    itunes_src = {"service": "ATVP", "title": "show-url", "service_options": {"--catalog": "itunes"}}
    now = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(web, "UPGRADE_PAUSE", 0)

    # 1. _selection_upgrade path
    sel_show = sources.selection_show({"sources": [itunes_src]}, [])
    sel_candidate = {
        "service": "ATVP",
        "show": sel_show["sources"][0],
        "step": 1,
        "track": {"height": 2160, "width": 3840, "codec": "HEVC", "range": "DV", "bitrate": 16000},
    }
    monkeypatch.setattr(sync, "_probe_and_rank_episode_sources", lambda *a, **kw: ([sel_candidate], [], [], True))
    sel_item, complete = web._selection_upgrade(serie, sel_show, ladder, ep, track, 2, {"settings": {}})
    assert complete is True
    assert sel_item is not None
    assert (sel_item["service"], sel_item["display_service"], sel_item["catalog"]) == ("ATVP", "ITUNES", "itunes")
    assert sel_item["listing_id"] == sources.listing_id(sel_show["sources"][0])

    # 2. Profile upgrade scan path in _scan_episode_upgrades
    profile_ladder = {
        "name": "Profile 4K",
        "steps": [],
        "profile": {"version": 1, "tiers": [{"name": "4K", "rules": []}], "scoring": []},
    }
    profile_config = {"series": {900001: sel_show}, "settings": {}, "scoring_rules": []}
    monkeypatch.setattr(web, "upgrade_candidates", lambda cfg, only: [(serie, sel_show, profile_ladder, ep, track, 2)])
    monkeypatch.setattr(web, "profile_fingerprint", lambda show, cfg: "fp-1")
    monkeypatch.setattr(web.stream_profiles, "disk", lambda lad, f: {"stamp": "disk-1"})
    monkeypatch.setattr(
        web,
        "profile_episode",
        lambda *a, **kw: {
            "id": 101,
            "code": "S01E01",
            "complete": True,
            "failures": [],
            "matches": [
                {
                    "service": "ATVP",
                    "display_service": "ITUNES",
                    "listing_id": sources.listing_id(sel_show["sources"][0]),
                    "tier": 1,
                    "ladder": "Profile 4K",
                    "parts": [{"video": {"height": 2160, "range": "DV", "codec": "HEVC"}}],
                    "comparison": {
                        "current": {"tier": 2, "service": "STAN"},
                        "upgrade": "quality",
                        "gain": 200,
                    },
                }
            ],
        },
    )
    prof_res = web._scan_episode_upgrades(None, profile_config, 0, now)
    assert prof_res is not None and len(prof_res.items) == 1
    prof_item = prof_res.items[0]
    assert (prof_item["service"], prof_item["display_service"], prof_item["catalog"]) == ("ATVP", "ITUNES", "itunes")
    assert prof_item["listing_id"] == sources.listing_id(sel_show["sources"][0])

    # 3. Legacy single-source scan path in _scan_episode_upgrades
    legacy_show = {**itunes_src}
    legacy_config = {"series": {900001: legacy_show}, "settings": {}}
    monkeypatch.setattr(web, "upgrade_candidates", lambda cfg, only: [(serie, legacy_show, ladder, ep, track, 2)])
    monkeypatch.setattr(
        sync,
        "list_tracks",
        lambda *a, **kw: [_track_part(season=1, number=1, height=2160, width=3840, codec="HEVC")],
    )
    legacy_res = web._scan_episode_upgrades(None, legacy_config, 0, now)
    assert legacy_res is not None and len(legacy_res.items) == 1
    legacy_item = legacy_res.items[0]
    assert (legacy_item["display_service"], legacy_item["catalog"]) == ("ITUNES", "itunes")

    # 4. Multi-source scan path in _scan_episode_upgrades
    stan_src = {"service": "STAN", "title": "stan-url"}
    multi_show = {"sources": [stan_src, itunes_src]}
    multi_config = {"series": {900001: multi_show}, "settings": {}}
    monkeypatch.setattr(web, "upgrade_candidates", lambda cfg, only: [(serie, multi_show, ladder, ep, track, 2)])
    monkeypatch.setattr(
        sync,
        "list_tracks",
        lambda page, *a, **kw: [
            _track_part(
                season=1,
                number=1,
                height=2160 if page["service"] == "ATVP" else 1080,
                width=3840 if page["service"] == "ATVP" else 1920,
                codec="HEVC",
            )
        ],
    )
    multi_res = web._scan_episode_upgrades(None, multi_config, 0, now)
    assert multi_res is not None and len(multi_res.items) == 1
    multi_item = multi_res.items[0]
    assert (multi_item["service"], multi_item["display_service"], multi_item["catalog"]) == (
        "ATVP",
        "ITUNES",
        "itunes",
    )
