import atexit
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest
from filelock import FileLock

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _dist_is_ready(dist_dir: Path) -> bool:
    return (dist_dir / "index.html").is_file() and (dist_dir / "manifest.json").is_file()


def _ensure_frontend_dist(config: pytest.Config, *, root: Path | None = None) -> None:
    if hasattr(config, "workerinput") or os.environ.get("DOWNSTREAM_SKIP_FRONTEND_AUTO_BUILD") == "1":
        return
    repo_root = _REPO_ROOT if root is None else root
    dist_dir = repo_root / "downstream" / "web" / "dist"
    if _dist_is_ready(dist_dir):
        return
    frontend = repo_root / "frontend"
    if not (frontend / "package.json").is_file() or not (frontend / "node_modules" / ".modules.yaml").is_file():
        return
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        return
    lock_path = repo_root / ".pytest_cache" / "frontend-dist-build.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(lock_path)):
        if _dist_is_ready(dist_dir):
            return
        subprocess.run([pnpm, "--dir", "frontend", "run", "build"], cwd=repo_root, check=True)


def pytest_configure(config: pytest.Config) -> None:
    _ensure_frontend_dist(config)


# Importing the app loads config.yaml from its data folder, by default this machine's install (#585): every test gets a
# temporary one, and a test that needs its own sets DOWNSTREAM_DATA itself. A DOWNSTREAM_DATA exported in the shell
# would win over both and send the tests' writes to a real install.
os.environ.pop("DOWNSTREAM_DATA", None)
DATA = tempfile.TemporaryDirectory(prefix="downstream-tests-")
atexit.register(DATA.cleanup)  # removed when the run ends, without the ResourceWarning of an implicit cleanup
os.environ["DOWNSTREAM_DATA"] = DATA.name

import downstream.downloader.core.config as _core_config
from downstream.downloader.core.utils import user_paths
from downstream.migration import DEPRECATED_ENV_VARS, LEGACY_ENV_ALIASES, resolve_env

# DOWNSTREAM_CONFIG_DIR is also a setting, popped below: without it the downloader keeps the temporary config folder
# that the repository's conftest.py imported it with, not this user's real one.
_core_config.get_user_config_dir = lambda: (
    user_paths.get_user_config_dir() if resolve_env("DOWNSTREAM_CONFIG_DIR") else user_paths.USER_CONFIG_DIR
)

# The settings the app reads from the environment (sync.SETTINGS_FROM_ENV, TZ aside): exported in the shell, they would
# send the tests to a real Sonarr or downloader (#581). A test that needs one sets it itself.
_LEGACY_NAMES = (*DEPRECATED_ENV_VARS, *(a for aliases in LEGACY_ENV_ALIASES.values() for a in aliases))
for name in (
    *_LEGACY_NAMES,
    "DOWNSTREAM_DL_URL",
    "DOWNSTREAM_DL_API_KEY",
    "DOWNLOADS",
    "DOWNSTREAM_DOWNLOADS",
    "COOKIES_DIR",
    "CACHE_DIR",
    "DOWNSTREAM_CONFIG_DIR",
    "DOWNSTREAM_TEMP_DIR",
    "SONARR_URL",
    "SONARR_API_KEY",
    "SONARR_DOWNLOADS",
):
    if name != "DOWNSTREAM_DATA_DIR":  # the repository's conftest.py points it at a temporary folder
        os.environ.pop(name, None)


@pytest.fixture(autouse=True)
def push_example_resolves(monkeypatch):
    """The tests' push endpoints are on push.example, which Push now resolves (#187): a public answer here, no real DNS."""
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host == "push.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.215.14", port))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


# asyncio's own default pool and the one web.configure_executor installs in its place.
_DEFAULT_EXECUTOR_THREADS = ("asyncio_", "downstream-io")


@pytest.fixture(autouse=True)
def no_engine_bridge_on_the_default_executor(monkeypatch):
    """Fail a test whose code blocks a default-executor thread on a SyncEngine call (#89).

    The in-process Engine runs its own blocking steps on that pool, so enough such callers at once starve it.
    """
    from downstream.downloader.core.engine.sync_adapter import LoopBridge

    blocked: list[str] = []
    run = LoopBridge.run

    def guarded(self, coro, timeout=120.0):
        if threading.current_thread().name.startswith(_DEFAULT_EXECUTOR_THREADS):
            blocked.append(threading.current_thread().name)
        return run(self, coro, timeout)

    monkeypatch.setattr(LoopBridge, "run", guarded)
    yield
    assert not blocked, "SyncEngine called on a default-executor thread: run the caller with web._run_ui_sync"


@pytest.fixture(autouse=True)
def reset_default_sonarr_client():
    """Restore a fresh default HttpSonarrClient after tests that inject a FakeSonarr via sync.set_sonarr()."""
    yield
    sync = sys.modules.get("downstream.web.sync")
    if sync is not None and hasattr(sync, "set_sonarr") and hasattr(sync, "HttpSonarrClient"):
        sync.set_sonarr(sync.HttpSonarrClient(on_response=sync._trace_sonarr_response))
