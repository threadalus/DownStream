"""The server CDM must reach every WRM header on the routes that bypass the batch loop.

Three regressions found by review of the absorb fix: the single-track route stripped the
track's other PlayReady objects before the absorb could see them, the batch cache keyed on
the first PSSH alone and so handed one track another track's narrower key set, and a track
with no readable PSSH told the client nothing.
"""

import json
from types import SimpleNamespace
from uuid import UUID

import pytest

import downstream.downloader.core.cdm as cdm_mod
import downstream.downloader.core.cdm.detect as detect_mod
import downstream.downloader.core.drm as drm_mod
from tests.downloader.remote.sessions import session_entry
from tests.downloader.remote.unit.test_server_cdm_manifest_kid import KID_A, KID_B, PSSH, _FakePlayReady
from downstream.downloader.core.api import server_keys, session_handlers, session_licensing
from downstream.downloader.core.config import config

pytestmark = pytest.mark.unit

KID_C = UUID("75982fac2cd8412a990a59c0ef2d4bb1")


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(drm_mod, "PlayReady", _FakePlayReady)
    monkeypatch.setitem(cdm_mod.__dict__, "load_cdm", lambda *a, **k: object())
    monkeypatch.setattr(detect_mod, "is_playready_cdm", lambda cdm: True)
    monkeypatch.setattr(session_licensing, "ensure_track_drm", lambda track, session=None, init_data=None, **_: None)
    monkeypatch.setattr(server_keys, "ensure_track_drm", lambda track, session=None, init_data=None, **_: None)
    monkeypatch.setattr(server_keys, "resolve_device_name", lambda *a, **k: "dev")
    monkeypatch.setattr(server_keys, "check_vaults", lambda kids, name, **_: None)
    monkeypatch.setattr(server_keys, "cache_to_vaults", lambda keys, name, **_: None)
    monkeypatch.setattr(server_keys, "find_title_for_track", lambda tid, session: SimpleNamespace())
    monkeypatch.setattr(config, "serve", {"users": {}}, raising=False)


@pytest.mark.parametrize(
    ("manifest_kid", "kids"), [(False, (KID_A, KID_B)), (True, (KID_B, KID_C))], ids=["header-only", "manifest-kid"]
)
async def test_single_track_path_keeps_siblings(env, monkeypatch, manifest_kid, kids):
    """`proxy_license` always sends `pssh`, so this route must not discard the other headers."""
    if not manifest_kid:
        monkeypatch.delattr(_FakePlayReady, "kid")
    track = SimpleNamespace(id="vid", drm=[_FakePlayReady(pssh_b64=PSSH, kid=kid) for kid in kids])
    session = session_entry(service_tag="EX", tracks={"vid": track})

    async def fake_get_session(sid, req):
        return session

    monkeypatch.setattr(session_handlers, "get_validated_session", fake_get_session)

    resp = await session_licensing.session_license_handler(
        {"track_id": "vid", "mode": "server_cdm", "drm_type": "playready", "pssh": PSSH},
        "sess",
        None,
    )
    keys = json.loads(resp.body)["keys"]
    assert set(keys) == {kid.hex for kid in kids}, f"lost sibling headers: {sorted(keys)}"


async def test_batch_cache_does_not_starve_second_track(env, monkeypatch):
    """Two tracks sharing a first PSSH but holding different headers need separate licences."""
    vid = SimpleNamespace(id="vid", drm=[_FakePlayReady(pssh_b64=PSSH, kid=KID_A)])
    aud = SimpleNamespace(
        id="aud",
        drm=[
            _FakePlayReady(pssh_b64=PSSH, kid=KID_A),
            _FakePlayReady(pssh_b64=PSSH, kid=KID_B),
            _FakePlayReady(pssh_b64=PSSH, kid=KID_C),
        ],
    )
    tracks = {"vid": vid, "aud": aud}
    session = session_entry(service_tag="EX", tracks=tracks)

    async def fake_get_session(sid, req):
        return session

    monkeypatch.setattr(session_handlers, "get_validated_session", fake_get_session)
    monkeypatch.setattr(server_keys, "detect_cdm_type_for_service", lambda tag, cfg, client=None: "playready")
    monkeypatch.setattr(server_keys, "drm_preference_name", lambda track: None)
    monkeypatch.setattr(server_keys, "fetch_init_segment", lambda track, sess: None)

    resp = await session_licensing.session_license_handler(
        {"mode": "server_cdm", "track_ids": ["vid", "aud"], "drm_type": "playready"},
        "sess",
        None,
    )
    keys = json.loads(resp.body)["keys"]
    assert set(keys["aud"]) == {KID_A.hex, KID_B.hex, KID_C.hex}, f"audio starved: {sorted(keys['aud'])}"


async def test_no_pssh_tells_the_client_why(env, monkeypatch):
    """A track with DRM but no readable PSSH must give the client a reason, not silence."""
    from downstream.downloader.core.api.session_log import SessionLogBuffer

    buf = SessionLogBuffer()
    track = SimpleNamespace(id="vid", drm=[object()])
    session = session_entry(service_tag="EX", tracks={"vid": track}, log_buffer=buf)

    async def fake_get_session(sid, req):
        return session

    monkeypatch.setattr(session_handlers, "get_validated_session", fake_get_session)
    monkeypatch.setattr(server_keys, "detect_cdm_type_for_service", lambda tag, cfg, client=None: "playready")
    monkeypatch.setattr(server_keys, "drm_preference_name", lambda track: None)
    monkeypatch.setattr(server_keys, "fetch_init_segment", lambda track, sess: None)
    monkeypatch.setattr(server_keys, "track_pssh", lambda track, drm: None)

    await session_licensing.session_license_handler(
        {"mode": "server_cdm", "track_ids": ["vid"], "drm_type": "playready"}, "sess", None
    )
    assert buf.since(0), "client gets no reason why the track produced no keys"
