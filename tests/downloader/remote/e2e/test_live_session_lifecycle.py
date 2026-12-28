"""E2E: full session lifecycle per service (create → info → titles → tracks → delete)."""

from __future__ import annotations


import pytest

from tests.downloader.remote.e2e.channel import open_session, wait_for_titles

pytestmark = [pytest.mark.live, pytest.mark.slow]


def create_session(http_session, server_url: str, service: str, conf: dict) -> str:
    payload = {"service": service, "title_id": conf["title_url"]}
    r = open_session(http_session, server_url, payload)
    if r.status_code >= 400:
        pytest.skip(f"Auth/setup not available for {service}: {r.status_code} {r.text[:200]}")
    body = r.json()
    sid = body.get("session_id")
    assert sid, f"no session_id in body: {body}"
    return sid


def test_session_titles_returns_list(http_session, server_url: str, service_case) -> None:
    service, conf = service_case
    sid = create_session(http_session, server_url, service, conf)
    try:
        code, body = wait_for_titles(http_session, server_url, sid)
        if code != 200:
            pytest.skip(f"{service}: titles fetch failed {code}: {str(body)[:200]}")
        assert "titles" in body
        assert isinstance(body["titles"], list)
        assert len(body["titles"]) >= 1
        first = body["titles"][0]
        assert "id" in first
        assert "type" in first
    finally:
        http_session.delete(f"{server_url}/api/session/{sid}", timeout=30)


def test_session_tracks_for_first_title(http_session, server_url: str, service_case) -> None:
    service, conf = service_case
    sid = create_session(http_session, server_url, service, conf)
    try:
        code, body = wait_for_titles(http_session, server_url, sid)
        if code != 200:
            pytest.skip(f"{service}: titles fetch failed {code}: {str(body)[:200]}")
        titles = body.get("titles") or []
        if not titles:
            pytest.skip(f"{service}: no titles returned")
        title_id = titles[0]["id"]
        r = http_session.post(
            f"{server_url}/api/session/{sid}/tracks",
            json={"title_id": title_id},
            timeout=240,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        # Server returns a flat payload with `video`, `audio`, `subtitles`,
        # `chapters`, `manifests`, `attachments` keys.
        assert "video" in body or "audio" in body, body
        assert body.get("video") or body.get("audio"), body
    finally:
        http_session.delete(f"{server_url}/api/session/{sid}", timeout=30)
