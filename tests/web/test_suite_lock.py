"""One full suite per machine, and `-n auto` workers that fit its memory (tools/ci/suite_lock.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools.ci import suite_lock

ROOT = Path(__file__).resolve().parents[2]
GIB = 1024**3
needs_lock = pytest.mark.skipif(suite_lock.fcntl is None, reason="no suite lock on Windows")


@pytest.mark.parametrize(
    ("args", "full"),
    [
        (["tests/downloader", "tests/services", "tests/web"], True),  # testpaths, when no path is named
        (["."], True),
        (["tests"], True),
        (["tests/web/beta"], True),
        ([str(ROOT / "tests/web")], True),
        (["tests/web/test_release.py"], False),
        (["tests/web/test_release.py", "tests/web/test_sync.py"], False),
        (["tests/web/test_release.py::test_a_breaking_change_is_always_released_and_told"], False),
        (["tests/downloader/core"], False),
    ],
)
def test_only_a_whole_suite_queues(args, full):
    assert suite_lock.is_full_suite(args, ROOT) is full


@pytest.mark.parametrize(
    ("cpus", "total", "available", "workers"),
    [
        (4, 8, 4, 4),
        (8, 8, 3, 4),
        (4, 8, 1.5, 2),
        (4, 8, 0.2, 1),
        (8, 8, None, 5),  # macOS: half of physical memory
        (10, 32, None, 10),
        (8, 4, 64, 5),  # a container limit under the host's free memory
    ],
)
def test_workers_fit_the_cpus_and_the_free_memory(monkeypatch, tmp_path, cpus, total, available, workers):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    monkeypatch.setattr(suite_lock.os, "sched_getaffinity", lambda _pid: set(range(cpus)), raising=False)
    monkeypatch.setattr(suite_lock, "_total_memory_bytes", lambda: total * GIB)
    meminfo = tmp_path / "meminfo"
    if available is not None:
        meminfo.write_text(f"MemTotal: {total * GIB // 1024} kB\nMemAvailable: {int(available * GIB) // 1024} kB\n")
    monkeypatch.setattr(suite_lock, "MEMINFO", meminfo)
    assert suite_lock.worker_count() == workers


@pytest.mark.parametrize("name", ["GITHUB_ACTIONS", "PYTEST_XDIST_AUTO_NUM_WORKERS"])
def test_ci_and_a_chosen_worker_count_are_left_to_xdist(monkeypatch, name):
    monkeypatch.setenv(name, "3")
    assert suite_lock.worker_count() is None


def test_the_root_conftest_wires_the_lock_and_the_worker_count(request, monkeypatch):
    conftest = next(
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None) and Path(plugin.__file__).resolve() == ROOT / "conftest.py"
    )
    impls = request.config.hook.pytest_cmdline_main.get_hookimpls()
    assert [impl.tryfirst for impl in impls if impl.plugin is conftest] == [True]
    locked = []
    monkeypatch.setattr(suite_lock, "lock_suite", locked.append)
    monkeypatch.setattr(suite_lock, "worker_count", lambda: 3)
    conftest.pytest_cmdline_main(request.config)
    assert locked == [request.config]
    assert request.config.hook.pytest_xdist_auto_num_workers(config=request.config) == 3


@pytest.fixture
def project(tmp_path):
    """A tiny project whose whole folder counts as a suite, with a lock of its own."""
    folder = tmp_path.resolve()
    (folder / "pytest.ini").write_text("[pytest]\n")
    (folder / "conftest.py").write_text(
        "from pathlib import Path\n"
        "from tools.ci import suite_lock\n"
        "suite_lock.SUITES = {Path(__file__).resolve().parent}\n"
        "def pytest_cmdline_main(config):\n"
        "    suite_lock.lock_suite(config)\n"
    )
    (folder / "test_hold.py").write_text(
        "import time\n"
        "from pathlib import Path\n"
        "def test_hold():\n"
        "    Path('started').touch()\n"
        "    deadline = time.monotonic() + 60\n"
        "    while not Path('release').exists():\n"
        "        assert time.monotonic() < deadline\n"
        "        time.sleep(0.05)\n"
    )
    (folder / "test_other.py").write_text("def test_other():\n    pass\n")
    return folder


@pytest.fixture
def start(project):
    """Start a pytest run in the project, as a developer's shell would: not in CI and not inside another suite."""
    runs = []

    def _start(*args, **env):
        base = {k: v for k, v in os.environ.items() if k not in {"GITHUB_ACTIONS", "PYTEST_ADDOPTS", suite_lock.HELD}}
        base.update(
            PYTHONPATH=str(ROOT),
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
            DOWNSTREAM_SUITE_LOCK=str(project / "lock"),
        )
        runs.append(
            subprocess.Popen(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
                cwd=project,
                env={**base, **env},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        )
        return runs[-1]

    yield _start
    for run in runs:
        run.kill()
        run.communicate()


def _hold(project, start):
    holder = start(".")
    deadline = time.monotonic() + 30
    while not (project / "started").exists():
        assert holder.poll() is None and time.monotonic() < deadline, "the holder never started its test"
        time.sleep(0.05)
    return holder


@needs_lock
def test_a_second_full_suite_waits_for_the_first(project, start):
    holder = _hold(project, start)
    waiter = start()  # a bare pytest is a full suite too
    message = waiter.stderr.readline()
    assert f"already running in {project} (pid {holder.pid})" in message
    assert waiter.poll() is None
    (project / "release").touch()
    assert holder.wait(timeout=30) == 0
    out, err = waiter.communicate(timeout=30)
    assert waiter.returncode == 0, out + err
    assert "Starting after" in err


@needs_lock
def test_a_killed_holder_frees_the_lock(project, start):
    holder = _hold(project, start)
    holder.kill()
    holder.wait(timeout=30)
    (project / "release").touch()
    second = start(".")
    out, err = second.communicate(timeout=30)
    assert second.returncode == 0, out + err
    assert "Waiting" not in err


@needs_lock
@pytest.mark.parametrize(
    ("args", "env"),
    [
        (["test_other.py"], {}),
        ([".", "-k", "other"], {"GITHUB_ACTIONS": "true"}),
        ([".", "-k", "other"], {"DOWNSTREAM_SUITE_LOCK": "off"}),
        ([".", "-k", "other"], {suite_lock.HELD: "1"}),  # a run the suite itself starts
        ([".", "--collect-only"], {}),
    ],
)
def test_runs_that_do_not_queue_behind_a_full_suite(project, start, args, env):
    holder = _hold(project, start)
    run = start(*args, **env)
    out, err = run.communicate(timeout=30)
    assert run.returncode == 0, out + err
    assert "Waiting" not in err
    assert holder.poll() is None
