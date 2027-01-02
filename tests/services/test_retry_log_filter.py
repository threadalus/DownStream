"""One process-wide filter keeps every provider's signed query out of urllib3's retry logs."""

import importlib
import importlib.util
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from downstream.services._common import retry_log_filter  # importing installs the filter under test

FILTER_NAME = "retry-log-query"
SIGNED_MANIFEST = "https://cdn.example.test/vod/stream.mpd?sig=fake-signature&Expires=1&Key-Pair-Id=fake-key"
REPOSITORY_ROOT = Path(__file__).resolve().parents[2] / "downstream" / "services"
SERVICE_ENTRY_POINTS = sorted(REPOSITORY_ROOT.glob("*/__init__.py"))


@pytest.mark.parametrize(
    ("method", "url", "kwargs"),
    [
        ("GET", SIGNED_MANIFEST, {}),
        ("GET", "https://api.example.test/streams?jwToken=fake-stan-token&programId=1234", {}),
        (
            "POST",
            "https://android.example.test/verify",
            {
                "params": {
                    "userLoginId": "fake-user@example.test",
                    "password": "fake-nf-password",
                    "netflixId": "fake-netflix-id",
                },
                "data": "message",
            },
        ),
    ],
    ids=["signed-manifest", "session-token", "login-params"],
)
def test_retries_log_the_path_and_no_query(
    retry_log_messages: Callable[..., list[str]], method: str, url: str, kwargs: dict[str, object]
) -> None:
    messages = retry_log_messages(FILTER_NAME, method, url, **kwargs)

    path = urlsplit(url).path
    assert any(path in message for message in messages)
    assert not any("?" in message or "fake-" in message for message in messages)


def test_query_with_parentheses_and_apostrophes_leaves_no_suffix(retry_log_messages: Callable[..., list[str]]) -> None:
    url = "https://cdn.example.test/vod/stream.mpd?option=(hd)&note=it's&sig=fake-signature"

    messages = retry_log_messages(FILTER_NAME, "GET", url)

    assert any(message.endswith("/vod/stream.mpd") for message in messages if "Retrying" in message)
    assert not any("(hd)" in message or "fake-signature" in message or "it's" in message for message in messages)


def test_only_the_shared_filter_is_installed_on_each_transport_logger() -> None:
    # #480: four services kept a filter of their own beside this one, and PMTP added another on every reload.
    for entry_point in SERVICE_ENTRY_POINTS:
        importlib.import_module(f"downstream.services.{entry_point.parent.name}")
    # A second import of one service, as the server's reload_services does after a repository refresh.
    source = REPOSITORY_ROOT / "PMTP" / "__init__.py"
    spec = importlib.util.spec_from_file_location(
        "pmtp_reloaded", source, submodule_search_locations=[str(source.parent)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["pmtp_reloaded"] = module
    try:
        spec.loader.exec_module(module)
    finally:
        for name in [name for name in sys.modules if name.startswith("pmtp_reloaded")]:
            del sys.modules[name]

    for logger_name in ("urllib3.connectionpool", "urllib3.util.retry"):
        assert [item.name for item in logging.getLogger(logger_name).filters] == [FILTER_NAME]


def test_reload_tolerates_callable_filters_without_name_attribute() -> None:
    logger = logging.getLogger("urllib3.connectionpool")

    def allow_all(_record: logging.LogRecord) -> bool:
        return True

    logger.filters.insert(0, allow_all)
    try:
        importlib.reload(retry_log_filter)
    finally:
        logger.removeFilter(allow_all)

    assert sum(getattr(item, "name", None) == FILTER_NAME for item in logger.filters) == 1
