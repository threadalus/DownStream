"""E2E: track quality probing per service.

Sends a session_create with the full track-selection knob set (range_,
vcodec, best_available) so the server returns every available track.
Picks S01E01 for series, first title for movies, then asserts that the
discovered video tracks meet the expected_quality limits declared in
fixtures.yaml. If no expected block is present, the test prints what was
discovered and skips so you can copy values back into the fixture.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.downloader.remote.e2e.channel import open_session, pick_target_title, wait_for_titles

pytestmark = [pytest.mark.live, pytest.mark.slow]


def create_session(http_session, server_url: str, service: str, title_id: str) -> str:
    payload = {
        "service": service,
        "title_id": title_id,
        # Quality knobs: send enum names the server's session_create parser accepts.
        "range_": ["SDR", "HDR10", "DV"],
        "vcodec": ["AVC", "HEVC"],
        "best_available": True,
    }
    r = open_session(http_session, server_url, payload)
    if r.status_code >= 400:
        pytest.skip(f"{service}: session create failed {r.status_code}: {r.text[:200]}")
    return r.json()["session_id"]


def summarize(video_tracks: list[dict[str, Any]]) -> dict[str, Any]:
    max_height = max((v.get("height") or 0 for v in video_tracks), default=0)
    max_width = max((v.get("width") or 0 for v in video_tracks), default=0)
    codecs = sorted({v.get("codec") for v in video_tracks if v.get("codec")})
    ranges = sorted({v.get("range") for v in video_tracks if v.get("range")})
    bitrates = sorted({v.get("bitrate") for v in video_tracks if v.get("bitrate")})
    return {
        "track_count": len(video_tracks),
        "max_width": max_width,
        "max_height": max_height,
        "codecs": codecs,
        "ranges": ranges,
        "bitrate_min_kbps": min(bitrates) if bitrates else None,
        "bitrate_max_kbps": max(bitrates) if bitrates else None,
    }


def resolve_title_id(conf: dict) -> str | None:
    """Prefer series_url so S01E01 logic kicks in; fall back to movie title_url."""
    return conf.get("series_url") or conf.get("title_url")


def test_track_quality_meets_expected(http_session, server_url: str, service_case, capsys) -> None:
    service, conf = service_case
    title_input = resolve_title_id(conf)
    if not title_input:
        pytest.skip(f"{service}: no title_url/series_url in fixture")

    sid = create_session(http_session, server_url, service, title_input)
    try:
        code, body = wait_for_titles(http_session, server_url, sid, timeout_message="auth timeout")
        if code != 200:
            pytest.skip(f"{service}: titles fetch failed {code}: {str(body)[:200]}")

        titles = body.get("titles") or []
        target = pick_target_title(titles, season=conf.get("target_season", 1), episode=conf.get("target_episode", 1))
        if not target:
            pytest.skip(f"{service}: no titles returned")

        # Movies appear with type=='movie'; episodes with type=='episode'.
        kind = target.get("type")
        title_id = target.get("id")
        if not title_id:
            pytest.skip(f"{service}: target title has no id")

        r = http_session.post(
            f"{server_url}/api/session/{sid}/tracks",
            json={"title_id": title_id},
            timeout=300,
        )
        if r.status_code != 200:
            pytest.skip(f"{service}: tracks fetch failed {r.status_code}: {r.text[:200]}")

        tracks = r.json()
        video = tracks.get("video") or []
        summary = summarize(video)
        # Print summary even when the test passes, as a discovery aid.
        with capsys.disabled():
            print(f"\n[{service}] target={kind} '{target.get('name')}' -> {summary}")

        expected = conf.get("expected_quality") or {}
        if not expected:
            pytest.skip(f"{service}: no expected_quality in fixtures.yaml; discovered={summary}")

        if "min_height" in expected:
            assert summary["max_height"] >= expected["min_height"], (
                f"{service}: max height {summary['max_height']} < expected min {expected['min_height']}"
            )
        if "min_codecs" in expected:
            missing = set(expected["min_codecs"]) - set(summary["codecs"])
            assert not missing, f"{service}: missing codecs {missing}, got {summary['codecs']}"
        if "min_ranges" in expected:
            missing = set(expected["min_ranges"]) - set(summary["ranges"])
            assert not missing, f"{service}: missing ranges {missing}, got {summary['ranges']}"
        if "min_track_count" in expected:
            assert summary["track_count"] >= expected["min_track_count"], (
                f"{service}: only {summary['track_count']} video tracks, expected >= {expected['min_track_count']}"
            )
    finally:
        http_session.delete(f"{server_url}/api/session/{sid}", timeout=30)
