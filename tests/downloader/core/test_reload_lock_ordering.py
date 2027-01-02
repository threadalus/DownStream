"""Behavioral concurrency tests for reload/clone lock ordering (Issue #1046)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace

import pytest
import yaml

from downstream.downloader.core import config as config_module
from downstream.downloader.core import service_repo, services
from downstream.downloader.core.api.download_manager import get_download_manager
from downstream.downloader.core.api.session_store import get_session_store
from downstream.downloader.core.engine import EmbeddedEngine, EngineError
from downstream.downloader.core.remote_protocol import APIErrorCode

# Capture the real production function before root conftest._isolate_service_reloads wraps it in RELOAD_LOCK.
_REAL_RELOAD_SERVICES = services.reload_services


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return res.stdout.strip()


@pytest.fixture
def reload_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Real git service repo + local unrelated services wired to EmbeddedEngine().system.reload()."""
    import downstream.services as services_pkg

    upstream_repo = tmp_path / "upstream.git"
    upstream_repo.mkdir()
    _git(upstream_repo, "init", "-q", "-b", "main")
    (upstream_repo / "HANDMADE").mkdir()
    (upstream_repo / "HANDMADE" / "__init__.py").write_text("class HANDMADE:\n    ALIASES = ('v1',)\n    VERSION = 1\n")
    _git(upstream_repo, "add", ".")
    _git(upstream_repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "initial")

    local_dir = tmp_path / "local"
    local_dir.mkdir()
    (local_dir / "UNRELATED").mkdir()
    (local_dir / "UNRELATED" / "__init__.py").write_text("class UNRELATED:\n    VERSION = 1\n")
    (local_dir / "OTHER").mkdir()
    (local_dir / "OTHER" / "__init__.py").write_text("class OTHER:\n    VERSION = 1\n")

    spec = f"file://{upstream_repo}"
    assert service_repo.is_repo_spec(spec)
    _, _, slug_name = service_repo.parse_spec(spec)
    dest = local_dir / "_repos" / slug_name
    service_repo.shallow_clone(spec, None, dest)

    for name in (
        "SERVICES",
        "SHADOWED",
        "LOAD_ERRORS",
        "MODULES",
        "ALIASES",
        "LOADED_COMMITS",
        "DIRTY_REPOS",
        "PENDING",
        "PENDING_SINCE",
        "FOLDER_ERROR_RETRIES",
    ):
        monkeypatch.setattr(services, name, type(getattr(services, name))())
    monkeypatch.setattr(services, "DEFERRED_ACCOUNTS", None)
    monkeypatch.setattr(services, "reload_services", _REAL_RELOAD_SERVICES)

    cfg_file = tmp_path / "downstream.yaml"
    monkeypatch.setattr(config_module, "get_config_path", lambda: cfg_file)
    monkeypatch.setattr(get_download_manager(), "list_jobs", lambda: [])
    monkeypatch.setattr(get_session_store(), "list", lambda: [])

    directories = {
        "services": [str(local_dir), spec],
        "cache": str(tmp_path / "cache"),
        "cookies": str(tmp_path / "cookies"),
    }

    def commit(content: str, rel: str = "HANDMADE/__init__.py") -> str:
        target = upstream_repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        _git(upstream_repo, "add", rel)
        _git(upstream_repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "update")
        return _git(upstream_repo, "rev-parse", "HEAD")

    def write_cfg(*, alias: str = "v1", force: bool = False) -> None:
        cfg = {
            "directories": directories,
            "services_repo_force": force,
            "credentials": {"HANDMADE": {"main": "u:p"}},
            "serve": {"server_accounts": {alias: {"main": "us"}}},
        }
        cfg_file.write_text(yaml.safe_dump(cfg))

    def reload(*, alias: str = "v1", force: bool = False, stale: bool = True) -> tuple[str, ...]:
        if stale:
            service_repo.stamp_for(dest).unlink(missing_ok=True)
        write_cfg(alias=alias, force=force)
        return asyncio.run(EmbeddedEngine().system.reload()).changed_services

    live_config = dict(config_module.config.__dict__)
    builtin = config_module.config.directories.builtin_services
    monkeypatch.setattr(config_module.config.directories, "services", [*directories["services"], builtin])
    try:
        assert services.reload_services(["HANDMADE"]) == []
        assert "UNRELATED" not in services.MODULES
        assert "OTHER" not in services.MODULES
        yield SimpleNamespace(
            repo=upstream_repo,
            dest=dest,
            spec=spec,
            local=local_dir,
            cfg_file=cfg_file,
            commit=commit,
            write_cfg=write_cfg,
            reload=reload,
        )
    finally:
        config_module.config.__dict__.clear()
        config_module.config.__dict__.update(live_config)
        for tag in ("HANDMADE", "UNRELATED", "OTHER"):
            sys.modules.pop(f"downstream.services.{tag}", None)
            if hasattr(services_pkg, tag):
                delattr(services_pkg, tag)


def test_reload_waiting_on_slow_refresh_does_not_block_unrelated_service_import(
    reload_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While reload waits on a slow repo refresh holding the clone lock, unrelated service imports still run."""
    newer = reload_env.commit("class HANDMADE:\n    ALIASES = ('v1',)\n    VERSION = 2\n")

    refresh_holding_lock = Event()
    release_refresh = Event()
    promote_waiting_for_lock = Event()

    real_run_git = service_repo._run_git

    def slow_fetch(args: list[str], **kwargs):
        if args[1:4] == ["-C", str(reload_env.dest), "fetch"] and "origin" in args:
            refresh_holding_lock.set()
            assert release_refresh.wait(timeout=10), "test timed out waiting to release slow refresh"
        return real_run_git(args, **kwargs)

    real_hold_for_import = service_repo.StagedServiceRepos.hold_for_import

    @contextmanager
    def observe_promote_wait(self):
        promote_waiting_for_lock.set()
        with real_hold_for_import(self):
            yield

    monkeypatch.setattr(service_repo, "_run_git", slow_fetch)
    monkeypatch.setattr(service_repo.StagedServiceRepos, "hold_for_import", observe_promote_wait)

    # Pin the staged clone before the slow refresh moves HEAD, so promotion will wait on the clone lock
    # and then cleanly reject because the concurrent refresh moved HEAD (#845/#883).
    service_repo.write_stamp(service_repo.stamp_for(reload_env.dest))

    with ThreadPoolExecutor(max_workers=3) as pool:
        refresh_future = pool.submit(service_repo.refresh_repo, reload_env.spec)
        assert refresh_holding_lock.wait(timeout=10), "refresh never acquired the clone lock"

        reload_future = pool.submit(reload_env.reload, stale=False)
        assert promote_waiting_for_lock.wait(timeout=10), "reload never reached _promote"

        # Wait until _promote is actually contending on the clone lock before importing UNRELATED.
        clone_lock = service_repo.in_process_file_lock(service_repo._refresh_lock_path(reload_env.dest))
        assert not clone_lock.acquire(blocking=False)

        import_future = pool.submit(services.ensure_loaded, "UNRELATED")
        # Must succeed immediately while the slow refresh still holds the clone lock.
        loaded = import_future.result(timeout=5)
        assert loaded is not None and loaded.__name__ == "UNRELATED"
        assert not refresh_future.done()

        release_refresh.set()
        refreshed_dest, _ = refresh_future.result(timeout=10)
        assert refreshed_dest == reload_env.dest
        assert service_repo.head(reload_env.dest) == newer

        with pytest.raises(EngineError) as exc_info:
            reload_future.result(timeout=10)
        assert exc_info.value.code == APIErrorCode.CONFLICT
        # Completed refresh must not be undone (#845).
        assert service_repo.head(reload_env.dest) == newer


def test_concurrent_promote_and_reload_services_do_not_deadlock(reload_env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Promoting a staged repo while reload_services resolves the same stale repo must not AB-BA deadlock."""
    newer = reload_env.commit("class HANDMADE:\n    ALIASES = ('v1',)\n    VERSION = 2\n")
    service_repo.stamp_for(reload_env.dest).unlink(missing_ok=True)

    # Synchronize the exact AB-BA window:
    # - Reload thread acquires CloneLock(dest) in hold_for_import(), then pauses BEFORE taking RELOAD_LOCK.
    # - reload_services thread enters resolve_service_repo() for the same stale repo concurrently.
    # Under a naive lock reversal in _promote alone, reload_services would hold RELOAD_LOCK while
    # calling resolve_service_repo() -> pull() -> CloneLock(dest), causing a deterministic deadlock.
    both_entered = Barrier(2, timeout=10)
    synced_resolve = Event()
    real_hold_for_import = service_repo.StagedServiceRepos.hold_for_import
    real_resolve = services.resolve_service_repo
    unrelated_loaded_during_resolve = Event()

    @contextmanager
    def sync_after_clone_lock(self):
        with real_hold_for_import(self):
            both_entered.wait()
            yield

    def sync_during_resolve(spec: str, **kwargs):
        if spec == reload_env.spec and not synced_resolve.is_set():
            synced_resolve.set()
            both_entered.wait()
            # Behavioral proof that RELOAD_LOCK is NOT held while resolve_service_repo runs:
            # another thread can immediately load an unrelated service before resolve returns.
            with ThreadPoolExecutor(max_workers=1) as probe_pool:
                probe = probe_pool.submit(services.ensure_loaded, "UNRELATED")
                assert probe.result(timeout=5) is not None
                unrelated_loaded_during_resolve.set()
        return real_resolve(spec, **kwargs)

    monkeypatch.setattr(service_repo.StagedServiceRepos, "hold_for_import", sync_after_clone_lock)
    monkeypatch.setattr(services, "resolve_service_repo", sync_during_resolve)

    with ThreadPoolExecutor(max_workers=2) as pool:
        reload_future = pool.submit(reload_env.reload, stale=True)
        reload_services_future = pool.submit(services.reload_services, ["OTHER"])

        changed = reload_future.result(timeout=15)
        errors = reload_services_future.result(timeout=15)

    assert errors == []
    assert "HANDMADE" in changed
    assert unrelated_loaded_during_resolve.is_set()
    assert service_repo.head(reload_env.dest) == newer
    assert services.MODULES["HANDMADE"].VERSION == 2
    assert services.LOADED_COMMITS["HANDMADE"] == newer
    assert "OTHER" in services.MODULES
    assert "UNRELATED" in services.MODULES


def test_reload_without_config_file_does_not_hold_reload_lock_during_repo_resolution(
    reload_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_sync_live_and_reload (config_file=None) resolves service repos outside RELOAD_LOCK."""
    monkeypatch.setattr(config_module, "get_config_path", lambda: None)
    service_repo.stamp_for(reload_env.dest).unlink(missing_ok=True)

    real_resolve = services.resolve_service_repo
    probed = Event()

    def probe_during_resolve(spec: str, **kwargs):
        if spec == reload_env.spec and not probed.is_set():
            with ThreadPoolExecutor(max_workers=1) as probe_pool:
                loaded = probe_pool.submit(services.ensure_loaded, "UNRELATED").result(timeout=5)
                assert loaded is not None and loaded.__name__ == "UNRELATED"
            probed.set()
        return real_resolve(spec, **kwargs)

    monkeypatch.setattr(services, "resolve_service_repo", probe_during_resolve)

    result = asyncio.run(EmbeddedEngine().system.reload(reload_services=True, drain=True))
    assert result.applied is True
    assert probed.is_set()
    assert "UNRELATED" in services.MODULES


def test_cleanup_rollback_acquires_clone_lock_before_reload_lock(reload_env, monkeypatch: pytest.MonkeyPatch) -> None:
    """If an unexpected failure triggers finally-cleanup rollback while a refresh holds the clone lock,
    unrelated imports are not blocked and the completed refresh is kept."""
    reload_env.commit("class HANDMADE:\n    ALIASES = ('v1',)\n    VERSION = 2\n")
    reload_env.write_cfg(alias="v1", force=False)
    service_repo.stamp_for(reload_env.dest).unlink(missing_ok=True)

    refresh_holding_lock = Event()
    release_refresh = Event()
    cleanup_waiting = Event()
    refresh_future_holder: list = []

    real_run_git = service_repo._run_git
    real_hold_for_rollback = service_repo.StagedServiceRepos.hold_for_rollback

    def slow_refresh_fetch(args: list[str], **kwargs):
        if args[1:4] == ["-C", str(reload_env.dest), "fetch"] and "origin" in args:
            refresh_holding_lock.set()
            assert release_refresh.wait(timeout=10), "test timed out waiting to release refresh"
        return real_run_git(args, **kwargs)

    def fail_before_commit(self) -> None:
        raise RuntimeError("injected failure after promotion before commit")

    @contextmanager
    def start_slow_refresh_before_rollback(self):
        if self._undo:
            newer = reload_env.commit("class HANDMADE:\n    ALIASES = ('v1',)\n    VERSION = 3\n")
            refresh_future_holder.append((newer, pool.submit(service_repo.refresh_repo, reload_env.spec)))
            assert refresh_holding_lock.wait(timeout=10), "refresh did not acquire clone lock"
            cleanup_waiting.set()
        with real_hold_for_rollback(self):
            yield

    monkeypatch.setattr(service_repo, "_run_git", slow_refresh_fetch)
    monkeypatch.setattr(service_repo.StagedServiceRepos, "commit", fail_before_commit)
    monkeypatch.setattr(service_repo.StagedServiceRepos, "hold_for_rollback", start_slow_refresh_before_rollback)

    with ThreadPoolExecutor(max_workers=3) as pool:
        reload_future = pool.submit(lambda: asyncio.run(EmbeddedEngine().system.reload()))
        assert cleanup_waiting.wait(timeout=10), "cleanup rollback never started"

        # Cleanup is now waiting for the clone lock held by refresh; UNRELATED must still import freely.
        loaded = pool.submit(services.ensure_loaded, "UNRELATED").result(timeout=5)
        assert loaded is not None and loaded.__name__ == "UNRELATED"

        release_refresh.set()
        newer, refresh_future = refresh_future_holder[0]
        assert refresh_future.result(timeout=10)[0] == reload_env.dest

        with pytest.raises(EngineError, match="injected failure"):
            reload_future.result(timeout=10)

    assert service_repo.head(reload_env.dest) == newer
    assert "UNRELATED" in services.MODULES


def test_concurrent_reload_refresh_and_imports_under_contention(reload_env) -> None:
    """Stress-test concurrent EmbeddedSystem.reload, refresh_repo, reload_services, and ensure_loaded."""
    final_head = reload_env.commit("class HANDMADE:\n    ALIASES = ('v1',)\n    VERSION = 2\n")
    reload_env.write_cfg(alias="v1", force=True)
    start = Barrier(4, timeout=10)

    def run_reload() -> None:
        start.wait()
        for _ in range(3):
            try:
                reload_env.reload(alias="v1", force=True, stale=True)
            except EngineError as exc:
                # Expected when a concurrent refresh moves HEAD between stage and promote (#845/#883).
                assert exc.code == APIErrorCode.CONFLICT

    def run_refresh() -> None:
        start.wait()
        for _ in range(3):
            dest, _ = service_repo.refresh_repo(reload_env.spec)
            assert dest == reload_env.dest

    def run_reload_services() -> None:
        start.wait()
        for _ in range(3):
            assert services.reload_services(["OTHER"]) == []

    def run_imports() -> None:
        start.wait()
        for _ in range(6):
            loaded = services.ensure_loaded("UNRELATED")
            assert loaded is not None and loaded.__name__ == "UNRELATED"

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(run_reload),
            pool.submit(run_refresh),
            pool.submit(run_reload_services),
            pool.submit(run_imports),
        ]
        for fut in futures:
            fut.result(timeout=30)

    assert service_repo.head(reload_env.dest) == final_head
    assert "UNRELATED" in services.MODULES
    assert "OTHER" in services.MODULES
