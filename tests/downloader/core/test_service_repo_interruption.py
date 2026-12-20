"""A first service download inside a real, edited checkout. All Git traffic stays on disk."""

from __future__ import annotations

import ctypes
import errno
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from downstream.downloader.core import service_repo
from downstream.downloader.core.config import config

ROUTES = ("start", "force", "refresh-services", "reload")


def git(*args):
    return subprocess.check_output([service_repo.binaries.Git, *args], text=True).strip()


def commit(repo):
    identity = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    git("-C", repo, *identity, "commit", "--allow-empty", "-qm", "test")


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    repo, outer = tmp_path / "services.git", tmp_path / "local"
    git("init", "-q", "-b", "main", repo)
    for tag in ("ONE", "TWO"):
        (repo / tag).mkdir()
        (repo / tag / "__init__.py").write_text(f"# {tag}\n")
    (repo / ".gitattributes").write_text("TWO/* filter=pause\n")
    git("-C", repo, "add", ".")
    commit(repo)
    git("clone", "-q", repo, outer)
    edit = outer / "ONE" / "__init__.py"
    edit.write_text("# unsaved\n")
    spec = repo.as_uri()
    entries = [outer, spec]
    monkeypatch.setattr(config.directories, "services", entries)
    base = outer / "_repos"
    dest = base / service_repo.parse_spec(spec)[2]
    return SimpleNamespace(repo=repo, spec=spec, entries=entries, edit=edit, outer=outer, base=base, dest=dest)


def run_route(up, route):
    if route in ("reload", "forced-reload"):
        staging = service_repo.StagedServiceRepos()
        try:
            staging.stage(up.entries, force=route == "forced-reload")
            staging.promote()
            staging.commit()
        finally:
            staging.cleanup()
    elif route == "refresh-services":
        service_repo.refresh_repo(up.spec)
    else:
        service_repo.resolve_service_repo(up.spec, force=route == "force")


def assert_complete(up):
    assert up.edit.read_text() == "# unsaved\n"
    assert git("-C", up.dest, "rev-parse", "--show-toplevel") == str(up.dest.resolve())
    for tag in ("ONE", "TWO"):
        assert (up.dest / tag / "__init__.py").read_text() == f"# {tag}\n"
    assert service_repo.resolve_service_repo(up.spec, ttl=0) == up.dest
    assert git("-C", up.dest, "status", "--porcelain") == ""


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("left", ["empty", "no-head", "unborn"])
def test_retry_unfinished_clone(checkout, route, left):
    up = checkout
    up.dest.mkdir(parents=True)
    if left == "no-head":
        (up.dest / ".git").mkdir()
    if left == "unborn":
        git("init", "-q", up.dest)
        git("-C", up.dest, "pack-refs", "--all")
        service_repo.write_stamp(service_repo.stamp_for(up.dest))  # a previous failed pull can leave a fresh stamp
    run_route(up, route)
    assert_complete(up)


@pytest.mark.parametrize("route", ROUTES)
def test_local_folder_cannot_refresh_the_checkout_around_it(checkout, route):
    up = checkout
    up.dest.mkdir(parents=True)
    local = up.dest / "mine"
    local.write_text("keep")
    before = (up.outer / ".git" / "HEAD").read_bytes()
    run_route(up, route)
    assert up.edit.read_text() == "# unsaved\n"
    assert (up.outer / ".git" / "HEAD").read_bytes() == before
    assert not (up.outer / ".git" / "FETCH_HEAD").exists()
    assert local.read_text() == "keep"
    assert service_repo.head(up.dest) is None


@pytest.mark.parametrize("actual, configured", [("OuterRepo", "outerrepo"), ("Café", "Cafe\u0301")])
@pytest.mark.parametrize("route", ["refresh-services", "forced-reload"])
@pytest.mark.parametrize("partial_git", [False, True])
def test_another_spelling_of_the_parent_cannot_redirect_git(checkout, actual, configured, route, partial_git):
    up = checkout
    outer = up.outer.rename(up.outer.with_name(actual))
    up.entries[0] = outer.with_name(configured)
    if not up.entries[0].exists() or not up.entries[0].samefile(outer):
        pytest.skip("the filesystem distinguishes the two spellings")
    commit(outer)
    before = git("-C", outer, "rev-parse", "HEAD")
    dest = outer / "_repos" / up.dest.name
    dest.mkdir(parents=True)
    (dest / "mine").write_text("keep")
    if partial_git:
        (dest / ".git").mkdir()
    run_route(up, route)
    assert git("-C", outer, "rev-parse", "HEAD") == before
    assert (outer / "ONE" / "__init__.py").read_text() == "# unsaved\n"
    assert not (outer / ".git" / "FETCH_HEAD").exists()
    assert service_repo.head(up.entries[0] / "_repos" / dest.name) is None


@pytest.mark.parametrize("partial_git", [False, True])
def test_a_bare_destination_cannot_redirect_refs_to_the_parent(checkout, partial_git):
    up = checkout
    commit(up.outer)
    before = git("-C", up.outer, "rev-parse", "HEAD")
    up.dest.mkdir(parents=True)
    (up.dest / "HEAD").write_text("ref: refs/heads/main\n")
    (up.dest / "commondir").write_text(f"{up.outer / '.git'}\n")
    if partial_git:
        (up.dest / ".git").mkdir()
    run_route(up, "refresh-services")
    assert git("-C", up.outer, "rev-parse", "HEAD") == before
    assert not (up.dest / "FETCH_HEAD").exists()


def test_git_still_checks_ownership_of_the_local_clone(checkout, monkeypatch):
    up = checkout
    service_repo.shallow_clone(up.spec, None, up.dest)
    assert service_repo.head(up.dest)
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    assert service_repo.head(up.dest) is None


def test_a_worktree_file_named_commondir_is_not_a_git_redirect(checkout):
    up = checkout
    service_repo.shallow_clone(up.spec, None, up.dest)
    (up.dest / "commondir").write_text("ordinary file")
    assert service_repo.head(up.dest) == git("-C", up.repo, "rev-parse", "HEAD")


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS path lookup")
def test_git_cannot_use_a_folder_when_its_kernel_path_is_unavailable(checkout, monkeypatch):
    up = checkout
    service_repo.shallow_clone(up.spec, None, up.dest)
    original = os.open

    def unreadable(path, *args, **kwargs):
        if path == up.dest:
            raise OSError(errno.EIO, os.strerror(errno.EIO), str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", unreadable)
    assert service_repo.head(up.dest) is None


@pytest.mark.parametrize("key", ["GIT_QUARANTINE_PATH", "GIT_ALTERNATE_OBJECT_DIRECTORIES"])
def test_first_clone_owns_its_objects_even_inside_a_git_hook(checkout, monkeypatch, key):
    up = checkout
    with monkeypatch.context() as hook:
        hook.setenv(key, str(up.outer / ".git" / "objects"))
        assert service_repo.resolve_service_repo(up.spec) == up.dest
    assert git("-C", up.dest, "cat-file", "-t", "HEAD") == "commit"
    assert_complete(up)


@pytest.mark.parametrize("relative", ["Head", "Refs/heads/main", "Objects/01/abc", "Logs/HEAD", "Packed-Refs"])
def test_git_metadata_on_a_case_insensitive_disk_is_preserved(checkout, relative):
    up = checkout
    metadata = up.dest / ".git"
    keep = metadata / relative
    keep.parent.mkdir(parents=True)
    sha = git("-C", up.repo, "rev-parse", "HEAD")
    keep.write_text(f"{sha} refs/heads/main\n" if relative == "Packed-Refs" else f"{sha}\n")
    if not (metadata / relative.swapcase()).exists():
        pytest.skip("the filesystem distinguishes case")
    original = keep.stat()
    service_repo.write_stamp(service_repo.stamp_for(up.dest))
    assert service_repo.resolve_service_repo(up.spec) == up.dest
    assert os.path.samestat(keep.stat(), original)


@pytest.mark.parametrize("route", ROUTES)
def test_inherited_git_paths_cannot_redirect_a_refresh(checkout, monkeypatch, route):
    up = checkout
    service_repo.shallow_clone(up.spec, None, up.dest)
    redirects = {
        "GIT_DIR": ".git",
        "GIT_WORK_TREE": ".",
        "GIT_INDEX_FILE": ".git/index",
        "GIT_COMMON_DIR": ".git",
        "GIT_OBJECT_DIRECTORY": ".git/objects",
        "GIT_SHALLOW_FILE": ".git/shallow",
        "GIT_NAMESPACE": "probe",
    }
    for key, path in redirects.items():
        monkeypatch.setenv(key, str(up.outer / path))
    assert redirects.keys().isdisjoint(service_repo._git_env())
    run_route(up, route)
    assert up.edit.read_text() == "# unsaved\n"
    assert not (up.outer / ".git" / "FETCH_HEAD").exists()


@pytest.mark.parametrize("failure", ["missing", "timeout", "ownership"])
@pytest.mark.parametrize("left", ["file", "loose", "packed", "detached", "commit"])
def test_git_failure_never_makes_a_folder_disposable(checkout, monkeypatch, failure, left):
    up = checkout
    sha = git("-C", up.repo, "rev-parse", "HEAD")
    if left == "commit":
        service_repo.shallow_clone(up.spec, None, up.dest)
        keep = up.dest / "ONE" / "__init__.py"
        keep.write_text("local edit")
    else:
        keep = (
            up.dest
            / {
                "file": "mine",
                "loose": ".git/refs/tags/v1",
                "packed": ".git/packed-refs",
                "detached": ".git/HEAD",
            }[left]
        )
        keep.parent.mkdir(parents=True)
        keep.write_text(f"{sha} refs/tags/v1\n" if left == "packed" else f"{sha}\n")
    folder, file, contents = up.dest.stat(), keep.stat(), keep.read_bytes()

    def refuse(args, **kwargs):
        assert "clone" not in args
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        error = b"fatal: detected dubious ownership in repository"
        if kwargs.get("check"):
            raise subprocess.CalledProcessError(128, args, stderr=error)
        return subprocess.CompletedProcess(args, 128, b"", error)

    if failure == "missing":
        monkeypatch.setattr(service_repo.binaries, "Git", None)
    else:
        monkeypatch.setattr(service_repo.subprocess, "run", refuse)
    for route in ROUTES:
        try:
            run_route(up, route)
        except service_repo.DirtyServiceRepo:
            assert failure == "timeout" and route == "start"
        assert os.path.samestat(up.dest.stat(), folder)
        assert os.path.samestat(keep.stat(), file) and keep.read_bytes() == contents


@contextmanager
def paused_clone(up, stage, *, reload=False):
    """Block real Git on a FIFO while reading config, serving the pack or checking out the second service."""
    pipe = up.repo.parent / "pause"
    os.mkfifo(pipe)
    cfg = up.repo.parent / "gitconfig"
    if stage == "transfer":
        cfg.write_text(f'[includeIf "gitdir:{up.repo}/.git"]\n    path = "{pipe}"\n')
    elif stage == "history":
        cfg.write_text(f'[includeIf "gitdir:**/.history-*"]\n    path = "{pipe}"\n')
    elif stage == "checkout":
        cfg.write_text('[filter "pause"]\n    smudge = cat < "$PAUSE"\n')
    else:
        cfg = pipe
    env = dict(os.environ, GIT_CONFIG_GLOBAL=str(cfg), PAUSE=str(pipe))
    code = """
import sys
from pathlib import Path
from downstream.downloader.core import service_repo
dest = Path(sys.argv[2])
spec = sys.argv[1]
if sys.argv[3] == "reload":
    service_repo.StagedServiceRepos().stage([dest.parent.parent, spec])
else:
    service_repo.repos_base = lambda: dest.parent
    service_repo.refresh_repo(spec)
"""
    cmd = [sys.executable, "-c", code, up.spec, up.dest, "reload" if reload else "refresh"]
    with subprocess.Popen(cmd, env=env, start_new_session=True) as worker:
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
                    break
                except OSError as e:
                    if e.errno != errno.ENXIO or worker.poll() is not None or time.monotonic() > deadline:
                        raise
                    time.sleep(0.01)
            with os.fdopen(fd, "w"):
                yield worker
            worker.wait(timeout=5)
        finally:
            if worker.poll() is None:
                os.killpg(worker.pid, signal.SIGKILL)


@pytest.mark.skipif(os.name != "posix", reason="requires FIFOs and SIGKILL")
@pytest.mark.parametrize("stage", ["setup", "transfer", "checkout"])
@pytest.mark.parametrize("reload", [False, True], ids=["refresh", "reload"])
def test_killed_first_clone_recovers_on_restart(checkout, stage, reload):
    up = checkout
    with paused_clone(up, stage, reload=reload) as worker:
        if stage == "setup":
            assert any(p.is_dir() for p in up.base.iterdir())
            assert not list(up.base.rglob(".git"))
        else:
            [metadata] = up.base.rglob(".git")
            assert (metadata / "HEAD").is_file()
            if stage == "transfer":
                assert service_repo.head(metadata.parent) is None
            else:
                assert service_repo.head(metadata.parent)
                assert (metadata / "index.lock").is_file()
                assert (metadata.parent / "ONE" / "__init__.py").is_file()
        os.killpg(worker.pid, signal.SIGKILL)
        assert worker.wait(timeout=5) == -signal.SIGKILL
    run_route(up, "start")
    assert_complete(up)
    assert [p for p in up.base.iterdir() if p.is_dir()] == [up.dest]


@pytest.mark.skipif(os.name != "posix", reason="requires FIFOs")
def test_concurrent_first_downloads_keep_the_active_clone_and_the_winner(checkout):
    up = checkout
    with paused_clone(up, "checkout") as worker:
        [active] = up.base.rglob("index.lock")
        run_route(up, "refresh-services")
        assert active.exists()
        assert_complete(up)
        winner = up.dest.stat()
    assert worker.returncode == 0
    assert os.path.samestat(up.dest.stat(), winner)
    assert_complete(up)


def test_reload_rechecks_the_unfinished_folder_before_publishing(checkout):
    up = checkout
    git("init", "-q", up.dest)
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage(up.entries)
        assert staging.overrides
        assert not (up.dest / "ONE").exists()
        mine = up.dest / "mine"
        mine.write_text("created during validation")
        with pytest.raises(service_repo.PromotionError):
            staging.promote()
    finally:
        staging.cleanup()
    assert mine.read_text() == "created during validation"


def test_older_checkout_with_a_commit_and_index_lock_needs_manual_repair(checkout):
    up = checkout
    service_repo.shallow_clone(up.spec, None, up.dest)
    (up.dest / "TWO" / "__init__.py").unlink()
    lock = up.dest / ".git" / "index.lock"
    lock.touch()
    with pytest.raises(service_repo.DirtyServiceRepo):
        run_route(up, "start")
    assert lock.exists() and not (up.dest / "TWO" / "__init__.py").exists()


@pytest.mark.skipif(os.name != "posix", reason="requires FIFOs and SIGKILL")
def test_git_still_owns_the_download_if_only_downstream_dies(checkout):
    up = checkout
    with paused_clone(up, "checkout") as worker:
        [active] = up.base.rglob("index.lock")
        worker.kill()
        worker.wait(timeout=5)
        try:
            run_route(up, "refresh-services")
            assert active.exists()
        finally:
            os.killpg(worker.pid, signal.SIGKILL)
    assert_complete(up)


@pytest.mark.skipif(os.name != "posix", reason="requires FIFOs and SIGKILL")
def test_history_check_keeps_its_workspace_if_downstream_dies(checkout):
    up = checkout
    service_repo.shallow_clone(up.spec, None, up.dest)
    commit(up.repo)
    with paused_clone(up, "history", reload=True) as worker:
        [active] = up.base.rglob(".history-*")
        worker.kill()
        worker.wait(timeout=5)
        try:
            with service_repo._workspace(up.base):
                assert active.is_dir()
        finally:
            os.killpg(worker.pid, signal.SIGKILL)


def test_failed_cleanup_is_retried_by_the_next_download(checkout, monkeypatch):
    up = checkout
    original = os.rmdir

    def fail_once(path, *args, **kwargs):
        if path == root:
            raise PermissionError(errno.EACCES, "busy")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as busy:
        with service_repo._workspace(up.base) as (root, _):
            busy.setattr(os, "rmdir", fail_once)
    assert root.is_dir()
    run_route(up, "start")
    assert not root.exists()
    assert not list(up.base.glob(".lock.staging-*"))


def test_a_sweep_removes_an_orphaned_marker_but_keeps_unrelated_files(checkout):
    up = checkout
    up.base.mkdir()
    orphan = up.base / ".lock.staging-deadbeef"
    orphan.write_bytes(b"123456")
    mine = up.base / ".lock.staging-personal"
    mine.write_text("keep")
    run_route(up, "start")
    assert not orphan.exists()
    assert mine.read_text() == "keep"


def test_existing_service_repo_with_only_git_objects_is_preserved(checkout):
    up = checkout
    git("init", "-q", up.dest)
    tree = git("-C", up.dest, "write-tree")
    sha = git("-C", up.dest, "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-m", "unreferenced")
    for route in ROUTES:
        run_route(up, route)
        assert git("-C", up.dest, "cat-file", "-t", sha) == "commit"
        assert service_repo.head(up.dest) is None


@pytest.mark.parametrize("link", ["gitfile", "symlink", "clone"])
def test_a_redirect_to_the_parent_checkout_is_never_followed(checkout, link):
    up = checkout
    up.base.mkdir()
    if link == "clone":
        up.dest.symlink_to(up.outer, target_is_directory=True)
    else:
        up.dest.mkdir()
        metadata = up.dest / ".git"
        if link == "gitfile":
            metadata.write_text(f"gitdir: {up.outer / '.git'}\n")
        else:
            metadata.symlink_to(up.outer / ".git", target_is_directory=True)
    run_route(up, "refresh-services")
    assert up.edit.read_text() == "# unsaved\n"
    assert not (up.outer / ".git" / "FETCH_HEAD").exists()


def test_workspaces_only_remove_their_own_folders(checkout):
    up = checkout
    mine = up.base / ".staging-personal"
    mine.mkdir(parents=True)
    (mine / "keep").write_text("unrelated")
    (up.base / ".lock.staging-personal").touch()
    run_route(up, "start")
    assert (mine / "keep").read_text() == "unrelated"
    assert_complete(up)


@pytest.mark.parametrize("route", ROUTES)
def test_a_spec_cannot_name_the_parent_of_the_clone_directory(checkout, route):
    up = checkout
    up.base.mkdir()
    up.spec = "https://.."
    up.entries[1] = up.spec
    run_route(up, route)
    assert up.edit.read_text() == "# unsaved\n"
    assert not (up.outer / ".git" / "FETCH_HEAD").exists()


def test_inherited_command_config_cannot_change_clone(checkout, monkeypatch):
    up = checkout
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.bare")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.worktree'='.'")
    assert service_repo.resolve_service_repo(up.spec) == up.dest
    assert service_repo.head(up.dest) == git("-C", up.repo, "rev-parse", "HEAD")
    assert not any(k.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")) for k in service_repo._git_env())


def test_dangling_clone_link_is_preserved(checkout):
    up = checkout
    up.base.mkdir()
    up.dest.symlink_to(up.base / "offline", target_is_directory=True)
    for route in ROUTES:
        run_route(up, route)
        assert up.dest.is_symlink()
        assert not up.dest.exists()


def test_recovery_keeps_local_git_metadata(checkout):
    up = checkout
    git("init", "-q", up.dest)
    (up.dest / ".git" / "personal").write_text("keep")
    run_route(up, "start")
    [saved] = up.base.rglob("personal")
    assert saved.read_text() == "keep"
    assert_complete(up)


@pytest.mark.parametrize("relative", ["mine", ".git/refs/heads/mine"])
def test_publish_preserves_changes_after_last_check(checkout, monkeypatch, relative):
    up = checkout
    git("init", "-q", up.dest)
    metadata = (up.dest / ".git").stat()
    original = service_repo._clone_state
    calls = 0

    def changed(dest, spec):
        nonlocal calls
        state = original(dest, spec)
        if dest == up.dest:
            calls += 1
            if calls == 2:
                (dest / relative).write_text("added")
        return state

    monkeypatch.setattr(service_repo, "_clone_state", changed)
    assert service_repo.resolve_service_repo(up.spec) is None
    assert (up.dest / relative).read_text() == "added"
    assert os.path.samestat(metadata, (up.dest / ".git").stat())


def test_concurrent_winner_is_used_and_never_rolled_back(checkout):
    up = checkout
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage(up.entries)
        run_route(up, "start")
        winner = up.dest.stat()
        assert service_repo.clone(up.spec, None, up.dest, service_repo.stamp_for(up.dest)) == up.dest
        staging.promote()
        staging.rollback()
        assert os.path.samestat(up.dest.stat(), winner)
        assert_complete(up)
    finally:
        staging.cleanup()


@pytest.mark.parametrize("change", ["origin", "local edit"])
def test_reload_rejects_a_different_winner_at_the_same_commit(checkout, change):
    up = checkout
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage(up.entries)
        [staged] = staging.repos
        run_route(up, "start")
        winner = up.dest.stat()
        edit = up.dest / "ONE" / "__init__.py"
        if change == "origin":
            git("-C", up.dest, "remote", "set-url", "origin", up.outer.as_uri())
        else:
            edit.write_text("# local edit\n")
        assert service_repo.head(up.dest) == staged.sha
        with pytest.raises(service_repo.PromotionError):
            staging.promote()
        staging.rollback()
    finally:
        staging.cleanup()
    assert os.path.samestat(up.dest.stat(), winner)
    assert service_repo.head(up.dest) == staged.sha
    assert git("-C", up.dest, "remote", "get-url", "origin") == (up.outer.as_uri() if change == "origin" else up.spec)
    assert edit.read_text() == ("# local edit\n" if change == "local edit" else "# ONE\n")


@pytest.mark.skipif(os.pathsep != ":", reason="POSIX path separator")
def test_colon_in_parent_still_isolates_git(checkout):
    up = checkout
    dest = up.base / "media:local" / "repo"
    dest.mkdir(parents=True)
    assert service_repo.head(dest) is None
    service_repo.shallow_clone(up.spec, None, dest)
    assert service_repo.head(dest) == git("-C", up.repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("route", ROUTES)
def test_first_download_loses_empty_folder_between_stat_and_scan(checkout, monkeypatch, route):
    up = checkout
    up.dest.mkdir(parents=True)
    original = service_repo.clone_stat

    def raced(dest, spec, **kwargs):
        found = original(dest, spec, **kwargs)
        if dest == up.dest and found is not None:
            monkeypatch.setattr(service_repo, "clone_stat", original)
            dest.rmdir()  # a second publisher is about to rename its clone here
        return found

    monkeypatch.setattr(service_repo, "clone_stat", raced)
    run_route(up, route)
    assert_complete(up)


@pytest.mark.parametrize("relative", [False, True])
@pytest.mark.parametrize("failure", ["second promotion", "config rejected"])
def test_rollback_preserves_writes_to_a_published_checkout(checkout, tmp_path, monkeypatch, caplog, failure, relative):
    up = checkout
    entries = up.entries
    if relative:
        monkeypatch.chdir(tmp_path)
        entries = [up.outer.relative_to(tmp_path), up.spec]
    other = tmp_path / "other.git"
    git("clone", "-q", up.repo, other)
    staging = service_repo.StagedServiceRepos()
    staging.stage([*entries, other.as_uri()])
    root = staging.root
    first, second = staging.repos
    promote = service_repo.promote_staged_repo

    def fail_second(staged):
        if staged == first:
            return promote(staged)
        (up.dest / "personal").write_text("keep")
        (up.dest / ".git" / "info" / "exclude").write_text("personal\n")
        if failure == "second promotion":
            raise service_repo.PromotionError("second promotion failed")
        return promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", fail_second)
    try:
        if failure == "second promotion":
            with pytest.raises(service_repo.PromotionError, match="second promotion failed"):
                staging.promote()
        else:
            staging.promote()
    finally:
        staging.cleanup()
    assert not up.dest.exists()
    assert not second.dest.exists()
    assert not root.exists()
    assert not list(up.base.glob(".lock.staging-*"))
    assert up.edit.read_text() == "# unsaved\n"
    run_route(up, "start")  # a later sweep must not delete recovery files
    assert_complete(up)
    [saved] = up.base.rglob("personal")
    assert not saved.parent.samefile(up.dest)
    assert not (up.dest / "personal").exists()
    assert saved.read_text() == "keep"
    assert (saved.parent / ".git" / "info" / "exclude").read_text() == "personal\n"
    assert str(saved.parent.relative_to(up.base)) in caplog.text
    assert str(tmp_path) not in caplog.text
    assert up.dest.name not in caplog.text


@contextmanager
def rejected_reload(entries, **kwargs):
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage(entries, **kwargs)
        staging.promote()
        yield staging
    finally:
        staging.cleanup()


def test_rollback_retains_an_untouched_checkout_outside_staging(checkout, tmp_path, monkeypatch, caplog):
    up = checkout
    monkeypatch.chdir(tmp_path)
    with rejected_reload([up.spec], data_dir=up.outer.relative_to(tmp_path)) as staging:
        [staged] = staging.repos
        published = staged.dest.stat()
    assert not staged.dest.exists()
    base = up.outer / "services_repos"
    [saved] = base.glob(".recovered-*/checkout")
    assert os.path.samestat(saved.stat(), published)
    assert service_repo.head(saved) == staged.sha
    assert git("-C", saved, "status", "--porcelain") == ""
    assert str(saved.relative_to(base)) in caplog.text
    assert str(tmp_path) not in caplog.text


def test_rollback_holds_the_publish_lock_while_moving_the_checkout(checkout, monkeypatch):
    up = checkout
    rename = service_repo.Path.rename

    def can_publish():
        try:
            with service_repo.exclusive_file_lock(up.base / service_repo.PUBLISH_LOCK, timeout=0):
                return True
        except TimeoutError:
            return False

    with ThreadPoolExecutor(max_workers=1) as publisher:
        attempts = []

        def check_lock(path, target):
            if path == up.dest:
                attempts.append(publisher.submit(can_publish).result())
            return rename(path, target)

        with rejected_reload(up.entries):
            monkeypatch.setattr(service_repo.Path, "rename", check_lock)
        assert attempts == [False]
        assert publisher.submit(can_publish).result()


@pytest.mark.parametrize("remove", ["move", "delete"])
def test_rollback_leaves_a_replacement_checkout_at_its_live_path(checkout, tmp_path, remove):
    up = checkout
    with rejected_reload(up.entries):
        if remove == "move":
            up.dest.rename(tmp_path / "moved")
        else:
            shutil.rmtree(up.dest)  # Linux can immediately reuse the deleted directory's inode.
        up.dest.mkdir()
        (up.dest / "mine").write_text("keep")
    assert (up.dest / "mine").read_text() == "keep"
    assert not list(up.base.glob(".recovered-*"))


def test_rollback_leaves_a_symlink_to_the_published_checkout_in_place(checkout, tmp_path, monkeypatch):
    up = checkout
    rename = service_repo.Path.rename

    def protect_link(path, target):
        assert path != up.dest, "even briefly moving the link takes the replacement offline"
        return rename(path, target)

    with rejected_reload(up.entries):
        moved = up.dest.rename(tmp_path / "moved")
        up.dest.symlink_to(moved, target_is_directory=True)
        monkeypatch.setattr(service_repo.Path, "rename", protect_link)
    assert up.dest.is_symlink()
    assert up.dest.samefile(moved)
    assert not list(up.base.glob(".recovered-*"))


def test_single_promotion_undo_leaves_a_recreated_directory(checkout):
    up = checkout
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage(up.entries)
        [staged] = staging.repos
        undo = service_repo.promote_staged_repo(staged)
        shutil.rmtree(up.dest)
        up.dest.mkdir()
        (up.dest / "mine").write_text("keep")
        undo()
    finally:
        staging.cleanup()
    assert (up.dest / "mine").read_text() == "keep"
    assert not list(up.base.glob(".recovered-*"))


def test_non_posix_undo_recovers_the_directory_pinned_before_publication(tmp_path, monkeypatch):
    source, dest = tmp_path / "staged", tmp_path / "live"
    source.mkdir()
    published = source.lstat()
    staged = service_repo.StagedServiceRepo(spec="owner/repo", path=source, dest=dest, sha="1")
    with monkeypatch.context() as patch:
        patch.setattr(service_repo, "os", SimpleNamespace(name="nt", stat=os.stat))
        undo = service_repo.promote_staged_repo(staged)
    undo()
    [saved] = tmp_path.glob(".recovered-*/checkout")
    assert os.path.samestat(saved.lstat(), published)
    assert not dest.exists()


@pytest.mark.parametrize("winner", [False, True])
def test_replacement_arrives_during_withdrawal(checkout, tmp_path, monkeypatch, caplog, winner):
    up = checkout
    rename = service_repo.Path.rename
    moved = tmp_path / "moved"
    competing = tmp_path / "winner"
    competing.mkdir()
    identity = competing.stat()

    def race(path, target):
        if path != up.dest:
            return rename(path, target)
        rename(path, moved)
        path.mkdir()
        (path / "mine").write_text("replacement")
        saved = rename(path, target)
        if winner:
            rename(competing, path)  # even an empty directory belongs to the new publisher
        return saved

    with rejected_reload(up.entries):
        monkeypatch.setattr(service_repo.Path, "rename", race)
    assert (moved / "ONE" / "__init__.py").read_text() == "# ONE\n"
    if winner:
        assert os.path.samestat(identity, up.dest.stat())
        [saved] = up.base.glob(".recovered-*/checkout")
        assert (saved / "mine").read_text() == "replacement"
        assert str(saved.relative_to(up.base)) in caplog.text
        assert "replacement" in caplog.text.lower()
    else:
        assert (up.dest / "mine").read_text() == "replacement"
        assert not list(up.base.glob(".recovered-*"))
    assert str(tmp_path) not in caplog.text
    assert up.dest.name not in caplog.text


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32", "unsupported"])
def test_restore_uses_only_exclusive_renames(tmp_path, monkeypatch, platform):
    saved, dest = tmp_path / "saved", tmp_path / "live"
    libc = Mock()
    libc.renameat2.return_value = libc.renamex_np.return_value = 0
    monkeypatch.setattr(service_repo, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(ctypes, "CDLL", Mock(return_value=libc))

    if platform == "unsupported":
        with pytest.raises(OSError) as failure:
            service_repo._restore_replacement(saved, dest)
        assert failure.value.errno == errno.ENOTSUP
    elif platform == "win32":
        rename = Mock()
        monkeypatch.setattr(service_repo.Path, "rename", rename)
        service_repo._restore_replacement(saved, dest)
        rename.assert_called_once_with(dest)
        assert not libc.mock_calls
    else:
        service_repo._restore_replacement(saved, dest)
        if platform == "darwin":
            libc.renamex_np.assert_called_once_with(os.fsencode(saved), os.fsencode(dest), 4)
        else:
            libc.renameat2.assert_called_once_with(-100, os.fsencode(saved), -100, os.fsencode(dest), 1)


def test_rollback_names_the_recovery_folder_when_it_cannot_verify_the_move(checkout, monkeypatch, caplog):
    up = checkout
    lstat = service_repo.Path.lstat

    def unreadable(path):
        if path.name == "checkout" and path.parent.name.startswith(".recovered-"):
            raise PermissionError(errno.EACCES, "Access denied", str(path))
        return lstat(path)

    with rejected_reload(up.entries):
        (up.dest / "edit").write_text("keep")
        monkeypatch.setattr(service_repo.Path, "lstat", unreadable)
    [saved] = up.base.glob(".recovered-*/checkout")
    assert not up.dest.exists()
    assert (saved / "edit").read_text() == "keep"
    assert "could not verify" in caplog.text
    assert str(saved.relative_to(up.base)) in caplog.text
    assert str(up.base) not in caplog.text


def test_rollback_reports_a_failed_move_when_the_destination_reappears(checkout, tmp_path, monkeypatch, caplog):
    up = checkout
    rename = service_repo.Path.rename
    moved = tmp_path / "moved"

    def race(path, target):
        if path != up.dest:
            return rename(path, target)
        rename(path, moved)
        path.mkdir()
        (path / "winner").write_text("new")
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))

    with rejected_reload(up.entries):
        (up.dest / "edit").write_text("keep")
        monkeypatch.setattr(service_repo.Path, "rename", race)
    assert (moved / "edit").read_text() == "keep"
    assert (up.dest / "winner").read_text() == "new"
    assert not list(up.base.glob(".recovered-*"))
    assert "could not restore service repo" in caplog.text
    assert ".recovered-" not in caplog.text
    assert str(up.base) not in caplog.text


@pytest.mark.parametrize("when", ["before rollback", "during rename"])
def test_rollback_of_an_already_absent_checkout(checkout, tmp_path, monkeypatch, caplog, when):
    up = checkout
    rename = service_repo.Path.rename
    moved = tmp_path / "moved"

    def vanish(path, target):
        if path == up.dest:
            rename(path, moved)
        return rename(path, target)

    with rejected_reload(up.entries):
        if when == "before rollback":
            up.dest.rename(moved)
        else:
            monkeypatch.setattr(service_repo.Path, "rename", vanish)
    assert (moved / "ONE" / "__init__.py").read_text() == "# ONE\n"
    assert not list(up.base.glob(".recovered-*"))
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_write_through_an_open_file_survives_rollback(checkout):
    up = checkout
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage(up.entries)
        staging.promote()
        with (up.dest / "ONE" / "__init__.py").open("a") as handle:
            staging.rollback()
            handle.write("# last edit\n")
    finally:
        staging.cleanup()
    assert not up.dest.exists()
    [saved] = up.base.rglob("ONE/__init__.py")
    assert saved.read_text() == "# ONE\n# last edit\n"


@pytest.mark.parametrize("failure", ["create", "move"])
def test_failed_withdrawal_keeps_the_only_copy(checkout, monkeypatch, caplog, failure):
    up = checkout
    staging = service_repo.StagedServiceRepos()
    staging.stage(up.entries)
    try:
        staging.promote()
        (up.dest / "mine").write_text("keep")
        if failure == "create":

            def full(*args, **kwargs):
                raise OSError(errno.ENOSPC, "No space left on device", str(up.dest))

            monkeypatch.setattr(service_repo.tempfile, "mkdtemp", full)
        else:
            rename = service_repo.Path.rename

            def locked(path, target):
                if path == up.dest:
                    raise PermissionError(errno.EACCES, "Access denied", str(path))
                return rename(path, target)

            monkeypatch.setattr(service_repo.Path, "rename", locked)
    finally:
        staging.cleanup()
    assert (up.dest / "mine").read_text() == "keep"
    assert not list(up.base.glob(".recovered-*"))
    assert "could not restore service repo" in caplog.text
    assert str(up.outer.parent) not in caplog.text
    assert up.dest.name not in caplog.text
