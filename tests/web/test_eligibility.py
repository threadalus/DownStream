"""Tests for unified provider eligibility shared by series availability and movie search."""

from __future__ import annotations

import threading
import time

import pytest

from downstream.web import eligibility


def test_has_usable_cookie_checks_expiry_unreadable_and_session():
    assert eligibility.has_usable_cookie(None) is False
    assert eligibility.has_usable_cookie([]) is False
    assert (
        eligibility.has_usable_cookie([{"expired": False, "unreadable": False, "expires": None, "session": 0}]) is False
    )
    assert (
        eligibility.has_usable_cookie([{"expired": True, "unreadable": False, "expires": 2500000000, "session": 0}])
        is False
    )
    assert (
        eligibility.has_usable_cookie([{"expired": False, "unreadable": True, "expires": 2500000000, "session": 0}])
        is False
    )
    assert (
        eligibility.has_usable_cookie([{"expired": False, "unreadable": False, "expires": 2500000000, "session": 0}])
        is True
    )
    assert (
        eligibility.has_usable_cookie([{"expired": False, "unreadable": False, "expires": None, "session": 2}]) is True
    )


def test_is_anonymous_service_respects_geofence_and_geoblock():
    assert eligibility.is_anonymous_service({"auth_methods": [], "geofence": ["au"]}, "AU") is True
    assert eligibility.is_anonymous_service({"auth_methods": [], "geofence": ["GB"]}, "AU") is False
    assert eligibility.is_anonymous_service({"auth_methods": [], "geoblock": ["au"]}, "AU") is False
    assert eligibility.is_anonymous_service({"auth_methods": [], "geoblock": ["AU"]}, "DE") is True
    assert (
        eligibility.is_anonymous_service({"needs_auth": False, "geofence": ["AU"], "geoblock": ["AU"]}, "AU") is False
    )
    assert eligibility.is_anonymous_service({"needs_auth": True, "auth_methods": ["cookies"]}, "AU") is False
    assert eligibility.is_anonymous_service({"tag": "UNKNOWN"}, "AU") is False
    assert eligibility.is_anonymous_service({"auth_methods": [], "geofence": ["AU"]}, "") is False


def test_series_used_services_counts_only_the_plain_series_service():
    config = {"series": {123: {"service": "NF", "title": "plain"}, "123": {"service": "MAX", "title": "quoted"}}}
    assert eligibility.series_used_services(config) == ["NF"]


def test_series_used_services_uses_sources_and_legacy_fallbacks():
    config = {
        "series": {
            1: {
                "sources": [
                    {
                        "service": "STAN",
                        "title": "https://stan/show",
                        "season_pages": {1: {"service": "PMTP", "url": "https://pmtp/s1"}},
                    },
                    {"service": "ATVP", "title": "https://tv.apple.com/show"},
                    {"service": "INVALID_NO_TITLE"},
                ]
            },
            2: {
                "service": "BINGE",
                "title": "https://binge/show",
                "fallback": {"service": "NF", "title": "https://nf/show"},
                "season_pages": {2: {"service": "DSNP", "url": "https://dsnp/s2"}},
            },
            3: {
                "service": "LEGACY_NO_TITLE",
                "fallback": {"service": "FALLBACK_NO_TITLE"},
                "season_pages": {1: {"service": "PAGE_NO_TITLE"}},
            },
            4: {
                "service": "MIXED_PRIMARY_UNTITLED",
                "fallback": {"service": "MIXED_FALLBACK_TITLED", "title": "https://fb/4"},
            },
            5: {
                "service": "MIXED_PRIMARY_TITLED",
                "title": "https://prim/5",
                "fallback": {"service": "UNTITLED_FALLBACK_IGNORED"},
            },
        }
    }
    assert eligibility.series_used_services(config) == [
        "ATVP",
        "BINGE",
        "DSNP",
        "FALLBACK_NO_TITLE",
        "LEGACY_NO_TITLE",
        "MIXED_FALLBACK_TITLED",
        "MIXED_PRIMARY_TITLED",
        "MIXED_PRIMARY_UNTITLED",
        "NF",
        "PAGE_NO_TITLE",
        "PMTP",
        "STAN",
    ]


def test_series_and_movie_eligibility_share_rules_with_explicit_parameter_differences():
    catalogue = [
        {"tag": "CRED", "name": "Cred", "has_search": True, "auth_methods": ["credentials"]},
        {"tag": "SESS", "name": "Session", "has_search": True, "auth_methods": ["cookies"]},
        {"tag": "NOISE", "name": "Noise", "has_search": True, "auth_methods": ["cookies"]},
        {"tag": "BLOCKED", "name": "Blocked", "has_search": True, "auth_methods": [], "geoblock": ["AU"]},
        {"tag": "OPEN", "name": "Open", "has_search": True, "auth_methods": [], "geofence": ["AU"]},
        {"tag": "SRC_SVC", "name": "Source", "has_search": True, "auth_methods": ["cookies"]},
        {"tag": "PLAIN_DEF", "name": "Plain", "has_search": True, "auth_methods": ["cookies"]},
        {"tag": "OBS", "name": "Observed", "has_search": True, "auth_methods": ["cookies"]},
        {"tag": "NOSEARCH_WORKER", "name": "Worker", "has_search": False, "auth_methods": ["cookies"]},
    ]
    config = {
        "series": {
            10: {"sources": [{"service": "SRC_SVC", "title": "https://src/10"}]},
        },
        "service_defaults": {
            "PLAIN_DEF": {"options": {"--workers": 2}},
            "NOSEARCH_WORKER": {"backend": "nas"},
            "OFFLINE_WORKER": {"worker": "remote-box"},
        },
    }
    cookie_files = {
        "SESS": [{"profile": "", "expired": False, "unreadable": False, "expires": None, "session": 1}],
        "NOISE": [{"profile": "", "expired": False, "unreadable": False, "expires": None, "session": 0}],
    }
    auth_profiles = {"CRED": ["default"]}
    auth_status = {"OBS": {"state": "validated", "needs_user_action": False}}
    validated = eligibility.validated_observed_services(
        {"": {"OBS": {"state": "validated", "observed_at": "2026-01-02T00:00:00+00:00"}}},
        {"": {}},
    )

    series_tags = [
        s["tag"]
        for s in eligibility.eligible_services(
            catalogue,
            config=config,
            cookie_files=cookie_files,
            auth_profiles=auth_profiles,
            auth_status=auth_status,
            country="AU",
            include_service_defaults=True,
            order="tag",
        )
    ]
    movie_tags = [
        s["tag"]
        for s in eligibility.eligible_services(
            catalogue,
            config=config,
            cookie_files=cookie_files,
            auth_profiles=auth_profiles,
            validated_services=validated,
            country="AU",
            include_worker_routed=True,
            order="tag",
        )
    ]

    # Shared core rules: CRED (auth profile), SESS (session cookie), OPEN (geofence AU),
    # SRC_SVC (multi-source show["sources"]), OBS (validated observation) — and NOISE / BLOCKED excluded in both.
    shared_expected = {"CRED", "OBS", "OPEN", "SESS", "SRC_SVC"}
    assert shared_expected <= set(series_tags)
    assert shared_expected <= set(movie_tags)
    assert "NOISE" not in series_tags and "NOISE" not in movie_tags
    assert "BLOCKED" not in series_tags and "BLOCKED" not in movie_tags
    # Explicit differences: service_defaults without worker for series, deferred worker-routed for movies.
    assert "PLAIN_DEF" in series_tags and "PLAIN_DEF" not in movie_tags
    assert {"NOSEARCH_WORKER", "OFFLINE_WORKER"} <= set(movie_tags)
    assert "OFFLINE_WORKER" not in series_tags

    # require_explicit_search excludes services whose has_search is missing/falsey, while default keeps omitted.
    unknown_search = [{"tag": "BARE", "auth_methods": []}]
    assert [s["tag"] for s in eligibility.eligible_services(unknown_search, country="AU")] == ["BARE"]
    assert eligibility.eligible_services(unknown_search, country="AU", require_explicit_search=True) == []


def test_configured_media_services_preserves_tv_and_movie_selection_flags(tmp_path):
    catalogue = [
        {"tag": "STAN", "name": "Stan", "has_search": True, "auth_methods": ["cookies"], "geofence": ["AU"]},
        {"tag": "ATVP", "name": "Apple TV+", "has_search": True, "auth_methods": ["cookies"], "geofence": []},
        {"tag": "NF", "name": "Netflix", "has_search": True, "auth_methods": ["cookies"], "geofence": []},
        {"tag": "IVIEW", "name": "ABC iview", "has_search": True, "auth_methods": [], "geofence": ["AU"]},
        {"tag": "BBC", "name": "BBC iPlayer", "has_search": True, "auth_methods": [], "geofence": ["GB"]},
        {"tag": "PLAIN_DEF", "name": "Plain", "has_search": True, "auth_methods": ["cookies"]},
        {"tag": "BARE", "name": "Bare", "auth_methods": []},
    ]
    config = {
        "settings": {"service_priority": ["STAN", "ATVP"]},
        "service_defaults": {
            "PLAIN_DEF": {"options": {"--workers": 2}},
            "WORK_ONLY": {"worker": "remote-box"},
        },
    }
    cookie_files = {
        "ATVP": [{"profile": "default", "expired": False, "unreadable": False, "expires": 2500000000, "session": 0}],
    }
    auth_profiles = {"STAN": ["default"]}
    auth_status = {"NF": {"state": "validated", "needs_user_action": False}}

    tv_selected = eligibility.configured_media_services(
        catalogue,
        config=config,
        cookie_files=cookie_files,
        auth_profiles=auth_profiles,
        auth_status=auth_status,
        country="AU",
        include_service_defaults=True,
        require_explicit_search=True,
        order="priority",
    )
    assert [s["tag"] for s in tv_selected] == ["STAN", "ATVP", "IVIEW", "NF", "PLAIN_DEF"]

    shared = eligibility.ServiceInputs(
        tv={
            "all_services": catalogue,
            "config": config,
            "cookie_files": cookie_files,
            "auth_profiles": auth_profiles,
            "auth_status": auth_status,
            "used_services": [],
            "country": "AU",
            "service_name_fn": None,
        },
        validated_services=set(),
        cookie_folder=str(tmp_path / "tv-cookies"),
    )
    movie_selected = eligibility.configured_media_services(shared=shared, include_worker_routed=True, order="tag")
    assert [s["tag"] for s in movie_selected] == ["ATVP", "BARE", "IVIEW", "STAN", "WORK_ONLY"]


def test_configured_media_services_requires_a_service_source():
    with pytest.raises(ValueError, match="all_services, shared, or coord"):
        eligibility.configured_media_services()


def test_bounded_service_fanout_contract_empty_order_cancellation_and_redaction():
    assert eligibility.bounded_service_fanout([], lambda s: s) == ([], [])

    release, started = threading.Event(), []
    try:
        q_ok, q_fail = eligibility.bounded_service_fanout(
            ["SLOW", "QUEUED"],
            lambda t: started.append(t) or (release.wait(5.0) if t == "SLOW" else t),
            deadline=time.monotonic() + 0.1,
            max_workers=1,
            timeout_label="No answer within 0.1 s",
        )
    finally:
        release.set()
    assert q_ok == [] and started == ["SLOW"]
    assert [(f.service, f.reason) for f in q_fail] == [
        ("SLOW", "No answer within 0.1 s"),
        ("QUEUED", "No answer within 0.1 s"),
    ]

    ok, fail = eligibility.bounded_service_fanout(
        [{"tag": "AA"}, {"tag": "BAD"}, {"tag": "CC"}],
        lambda i: (
            (_ for _ in ()).throw(RuntimeError("Fail https://u:pw@host/?token=secret"))
            if i["tag"] == "BAD"
            else f"ok:{i['tag']}"
        ),
        deadline=time.monotonic() + 5.0,
        max_workers=3,
    )
    assert ok == ["ok:AA", "ok:CC"] and len(fail) == 1 and fail[0].service == "BAD"
    assert "pw" not in fail[0].reason and "secret" not in fail[0].reason
