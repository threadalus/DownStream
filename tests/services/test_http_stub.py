"""Unit tests for the shared BaseAdapter HTTP test seam in service_helpers.py."""

from __future__ import annotations

import pytest
import requests

from service_helpers import StubHTTPAdapter, make_response


def test_stub_http_adapter_serves_json_bytes_and_custom_responses_through_real_session() -> None:
    adapter = StubHTTPAdapter()
    adapter.add("GET", "https://api.example.test/items", {"items": [1, 2]})
    adapter.add("POST", "https://api.example.test/raw", b"raw-bytes")
    adapter.add(
        "GET",
        "https://api.example.test/redirect",
        make_response(b"", status_code=302, headers={"Location": "https://api.example.test/final"}),
    )
    adapter.add("GET", "https://api.example.test/final", {"ok": True})

    session = adapter.session()
    session.headers["X-Test"] = "1"

    first = session.get("https://api.example.test/items", timeout=5)
    assert first.json() == {"items": [1, 2]}
    assert adapter.calls[0].headers["X-Test"] == "1"
    assert adapter.calls[0].timeout == 5

    second = session.post("https://api.example.test/raw", data={"k": "v"})
    assert second.content == b"raw-bytes"
    assert adapter.calls[1].body == "k=v"

    # Real requests.Session follows redirects by default and stops when allow_redirects=False.
    redirected = session.get("https://api.example.test/redirect")
    assert redirected.json() == {"ok": True}
    assert redirected.url == "https://api.example.test/final"

    adapter.add(
        "GET",
        "https://api.example.test/no-follow",
        make_response(b"", status_code=302, headers={"Location": "https://api.example.test/final"}),
    )
    unfollowed = session.get("https://api.example.test/no-follow", allow_redirects=False)
    assert unfollowed.status_code == 302


def test_stub_http_adapter_streams_chunks_and_raises_exceptions() -> None:
    adapter = StubHTTPAdapter()
    adapter.add("GET", "https://api.example.test/stream", b"hello world")
    adapter.add("GET", "https://api.example.test/down", requests.ConnectionError("reset"))
    session = adapter.session()

    with session.get("https://api.example.test/stream", stream=True) as response:
        assert b"".join(response.iter_content(chunk_size=5)) == b"hello world"
    assert adapter.calls[0].stream is True

    with pytest.raises(requests.ConnectionError, match="reset"):
        session.get("https://api.example.test/down")
