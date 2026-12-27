"""Offline responses and saved sessions for Disney+ tests."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import requests
from requests.cookies import RequestsCookieJar


class FakeResponse:
    def __init__(
        self,
        *,
        payload: dict[str, Any] | None = None,
        text: str = "",
        content: bytes = b"",
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        url: str = "",
    ) -> None:
        self.payload = payload
        self.text = text
        self.content = content
        self.status_code = status_code
        self.headers = headers or {}
        self.ok = status_code < 400
        self.url = url

    def raise_for_status(self) -> None:
        if not self.ok:
            raise requests.HTTPError(response=SimpleNamespace(status_code=self.status_code))

    def json(self) -> dict[str, Any]:
        if self.payload is None:
            raise AssertionError("No JSON payload configured")
        return self.payload


class FakeSession:
    def __init__(self, responses: dict[tuple[str, str], FakeResponse | list[FakeResponse]]) -> None:
        self.responses = responses
        self.cookies = RequestsCookieJar()
        self.headers: dict[str, str] = {}
        self.proxies: dict[str, str] = {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def _response(self, method: str, url: str) -> FakeResponse:
        response = self.responses[(method, url)]
        if isinstance(response, list):
            if not response:
                raise AssertionError(f"No response left for {method} {url}")
            return response.pop(0)
        return response

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append(("GET", url, kwargs))
        return self._response("GET", url)

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append(("POST", url, kwargs))
        return self._response("POST", url)


def session_file_config(session_file: Path, content: Mapping[str, object]) -> Path:
    session_file.write_text(json.dumps(content), encoding="utf-8")
    os.chmod(session_file, 0o600)
    return session_file
