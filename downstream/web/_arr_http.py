"""Keep Sonarr and Radarr connections warm without sharing cookies or mutable sessions between threads."""

import json
import threading
from collections.abc import Callable
from typing import Any

import requests

from .files import no_credentials

_local = threading.local()
_REQUEST_IMPL = requests.request


def arr_answered(error: Exception, protocol_error: type[Exception]) -> bool:
    """Whether an *arr server answered with an error status or unreadable reply."""
    if isinstance(error, requests.RequestException):
        return error.response is not None or isinstance(
            error,
            (
                requests.JSONDecodeError,
                requests.exceptions.ContentDecodingError,
                requests.exceptions.ChunkedEncodingError,
            ),
        )
    return isinstance(error, (protocol_error, json.JSONDecodeError))


def arr_failure(
    error: Exception,
    *,
    service: str,
    key_error: type[Exception],
    protocol_error: type[Exception],
) -> str:
    """Format a credential-redacted actionable error message for Sonarr/Radarr failures."""
    if isinstance(error, key_error):
        return no_credentials(error)
    detail = no_credentials(error)
    if not arr_answered(error, protocol_error):
        return (
            f"Can't reach {service}. Check its address in Settings › {service} and that {service} is running, "
            f"then try again. ({detail})"
        )
    if (
        isinstance(error, requests.HTTPError)
        and error.response is not None
        and error.response.status_code == 401
        and not error.response.headers.get("WWW-Authenticate", "").strip()
    ):
        return f"{service} refused the API key. Copy it again from {service}'s Settings › General, then try again."
    return f"{service} answered with an error. Check its address and {service}'s log, then try again. ({detail})"


def request(method: str, url: str, **kwargs: Any) -> requests.Response:
    if requests.request is not _REQUEST_IMPL:
        return requests.request(method, url, **kwargs)
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
    session = _local.session
    try:
        return session.request(method, url, **kwargs)
    finally:
        session.cookies.clear()


def confirmed_monitoring(
    rows: Any, identity: int, monitored: bool, read_back: Callable[[], dict[str, Any]]
) -> dict[str, Any] | None:
    """Verify an ambiguous editor response once, without repeating the write."""

    def matches(row: Any) -> bool:
        return isinstance(row, dict) and row.get("id") == identity and row.get("monitored") is monitored

    if isinstance(rows, list) and len(rows) == 1 and matches(rows[0]):
        return rows[0]
    current = read_back()
    return current if matches(current) else None
