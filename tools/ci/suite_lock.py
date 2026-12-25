"""Run one full test suite at a time per machine, and give `-n auto` as many workers as memory allows. Off in CI.

`DOWNSTREAM_SUITE_LOCK=off` skips the queue, and any other value moves the lock file.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # shortcut: no queue on Windows; lock with msvcrt if suites ever run side by side there
    fcntl = None  # type: ignore[assignment]

from tools.ci.check_local import _total_memory_bytes

ROOT = Path(__file__).resolve().parents[2]
# A run aimed at one of these collects a whole suite. A file or a deeper folder is a targeted run and never waits.
SUITES = {ROOT / name for name in ("", "tests", "tests/downloader", "tests/services", "tests/web", "tests/web/beta")}
HELD = "DOWNSTREAM_SUITE_LOCK_HELD"  # inherited by pytest runs the suite itself starts, which must not queue
# A 4-worker run of the unit suite peaked at 2.7 GB across all its processes.
WORKER_BYTES = 768 * 1024**2
MEMINFO = Path("/proc/meminfo")


def is_full_suite(args: list[str], invocation_dir: Path) -> bool:
    return any("::" not in arg and (invocation_dir / arg).resolve() in SUITES for arg in args)


def _holder(fd: int) -> str:
    try:
        owner = json.loads(os.pread(fd, 4096, 0))
        return f"in {owner['cwd']} (pid {owner['pid']})"
    except (ValueError, KeyError, TypeError):
        return "elsewhere"


def lock_suite(config: Any) -> None:
    """Queue a full-suite run behind the one already running. The kernel frees the lock when its holder dies."""
    if fcntl is None or os.environ.get("GITHUB_ACTIONS") or os.environ.get(HELD) or hasattr(config, "workerinput"):
        return
    lists_only = ("help", "version", "collectonly", "markers", "showfixtures", "show_fixtures_per_test")
    if any(getattr(config.option, name, False) for name in lists_only):
        return
    if not is_full_suite(config.args, config.invocation_params.dir):
        return
    # A fixed path: agent sandboxes set their own TMPDIR, which would hide one run's lock from another.
    path = os.environ.get("DOWNSTREAM_SUITE_LOCK") or f"/tmp/downstream-suite-{os.getuid()}.lock"  # nosec B108
    if path == "off":
        return
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        print(f"Running without the suite lock: {error}", file=sys.stderr, flush=True)
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(
            f"Waiting for the test suite already running {_holder(fd)}: one full suite runs at a time.\n"
            "This run starts by itself. Test files you name run without waiting.",
            file=sys.stderr,
            flush=True,
        )
        started = time.monotonic()
        fcntl.flock(fd, fcntl.LOCK_EX)
        print(f"Starting after {time.monotonic() - started:.0f}s.", file=sys.stderr, flush=True)
    os.ftruncate(fd, 0)
    os.pwrite(fd, json.dumps({"pid": os.getpid(), "cwd": str(config.invocation_params.dir)}).encode(), 0)
    os.environ[HELD] = "1"

    def release() -> None:
        os.environ.pop(HELD, None)
        os.close(fd)

    config.add_cleanup(release)


def _available_bytes() -> int | None:
    try:
        for line in MEMINFO.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def worker_count() -> int | None:
    """Workers for `-n auto`: one per CPU, fewer when memory is short. None leaves the choice to xdist."""
    if os.environ.get("GITHUB_ACTIONS") or os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS"):
        return None
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    total = _total_memory_bytes()
    if total is None:
        return cpus
    available = _available_bytes()
    # macOS has no cheap "available" figure, so allow half of physical memory there.
    free = total // 2 if available is None else min(available, total)
    return max(1, min(cpus, free // WORKER_BYTES))
