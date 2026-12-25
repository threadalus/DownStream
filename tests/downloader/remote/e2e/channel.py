"""Open a remote session as the dl --remote client does: a create with its own session_id, then the channel."""

from __future__ import annotations

import asyncio
import threading
import uuid
from time import monotonic, sleep
from typing import Any

import aiohttp
import requests

from downstream.downloader.core.remote_protocol import CHANNEL_ROUTE, SESSION_CREATE_ROUTE, TITLES_ROUTE


def open_session(http_session: requests.Session, server_url: str, payload: dict[str, Any]) -> requests.Response:
    """POST create and hold the remote session channel open on a daemon thread; the create reply."""
    session_id = str(uuid.uuid4())
    body = {**payload, "session_id": session_id}
    reply = http_session.post(server_url + SESSION_CREATE_ROUTE, json=body, timeout=120)
    if reply.ok:
        attached = threading.Event()
        headers = {k: str(v) for k, v in http_session.headers.items() if k.startswith("X-")}
        url = server_url + CHANNEL_ROUTE.format(session_id=session_id)
        threading.Thread(target=asyncio.run, args=(hold_channel(url, headers, attached),), daemon=True).start()
        assert attached.wait(30), f"the remote session channel of {session_id} did not open"
    return reply


async def hold_channel(url: str, headers: dict[str, str], attached: threading.Event) -> None:
    """Read the channel until the server closes it, as the remote session ends."""
    async with aiohttp.ClientSession(headers=headers) as http, http.ws_connect(url) as ws:
        attached.set()
        async for _ in ws:
            pass


def _poll_titles(http_session: requests.Session, server_url: str, sid: str, timeout: float) -> requests.Response | None:
    """Retry only the 400 that signals login is still in progress."""
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        reply = http_session.get(server_url + TITLES_ROUTE.format(session_id=sid), timeout=30)
        if reply.status_code != 400:
            return reply
        try:
            body = reply.json()
        except ValueError:
            return reply
        if (body.get("details") or {}).get("auth_status") != "authenticating":
            return reply
        sleep(2.0)
    return None


def wait_titles(
    http_session: requests.Session, server_url: str, sid: str, timeout: float = 120.0
) -> dict[str, Any] | None:
    reply = _poll_titles(http_session, server_url, sid, timeout)
    return reply.json() if reply is not None and reply.status_code == 200 else None


def wait_for_titles(
    http_session: requests.Session,
    server_url: str,
    sid: str,
    timeout: float = 120.0,
    *,
    timeout_message: str = "timeout waiting for auth",
) -> tuple[int, dict[str, Any]]:
    """Return the HTTP status and body, or a 408 when login times out."""
    reply = _poll_titles(http_session, server_url, sid, timeout)
    if reply is None:
        return 408, {"message": timeout_message}
    if reply.status_code != 200 and not reply.text:
        return reply.status_code, {}
    return reply.status_code, reply.json()


def pick_target_title(titles: list[dict[str, Any]], season: int = 1, episode: int = 1) -> dict[str, Any] | None:
    """Pick the configured episode or fall back to the first title."""
    for t in titles:
        if t.get("type") == "episode" and t.get("season") == season and t.get("number") == episode:
            return t
    return titles[0] if titles else None
