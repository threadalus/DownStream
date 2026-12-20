"""An unreadable folder is neither a missing clone nor a removed service."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from aiohttp import web
from click.testing import CliRunner

import downstream.services as services_pkg
from downstream.downloader.commands import util
from downstream.downloader.core import config as config_module
from downstream.downloader.core import service_repo, services
from downstream.downloader.core.api.download_manager import get_download_manager
from downstream.downloader.core.api.routes import setup_routes
from downstream.downloader.core.api.session_store import get_session_store
from downstream.downloader.core.config import config
from downstream.downloader.core.engine import EmbeddedEngine, EngineError
from downstream.downloader.core.remote_protocol import APIErrorCode

pytestmark = pytest.mark.unit
BROKEN = "https://reader:madeup@example.com/team/broken.git"
GOOD = "https://example.com/team/working.git"


def write_service(folder, tag, alias):
    init = folder / tag / "__init__.py"
    init.parent.mkdir(parents=True, exist_ok=True)
    init.write_text(f"class {tag}:\n    ALIASES = ('{alias}',)\n")
    return init


@pytest.fixture(params=["local", "repo"])
def folders(request, tmp_path, monkeypatch):
    root = tmp_path / "services"
    monkeypatch.setattr(config_module, "config_path", None)
    monkeypatch.setattr(config_module, "config_load_error", None)
    base = root / "_repos"
    repo = request.param == "repo"
    broken = base / "example.com__team__broken" if repo else tmp_path / "custom-services"
    working = base / "example.com__team__working"
    edit = write_service(broken, "HELD", "local-edit")
    write_service(working, "WORKING", "old")
    for folder in (broken, working):
        service_repo.write_stamp(service_repo.stamp_for(folder))
    entries = [str(root), BROKEN if repo else str(broken), GOOD]
    cfg = tmp_path / "downstream.yaml"
    cfg.write_text(yaml.safe_dump({"directories": {"services": entries}, "services_repo_force": True}))
    monkeypatch.setattr(config_module, "get_config_path", lambda: cfg)
    monkeypatch.setattr(get_download_manager(), "list_jobs", lambda: [])
    monkeypatch.setattr(get_session_store(), "list", lambda: [])
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setattr(
        config.directories, "services", [root, BROKEN if repo else broken, GOOD, config.directories.builtin_services]
    )
    monkeypatch.setattr(config, "services_repo_force", False)
    for name in (
        "SERVICES",
        "SHADOWED",
        "LOAD_ERRORS",
        "MODULES",
        "ALIASES",
        "LOADED_COMMITS",
        "PENDING",
        "PENDING_SINCE",
    ):
        monkeypatch.setattr(services, name, type(getattr(services, name))())
    original = dict(vars(config))
    try:
        yield SimpleNamespace(
            broken=broken,
            working=working,
            repo=repo,
            edit=edit,
            name="example.com/team/broken" if repo else "custom-services",
        )
    finally:
        vars(config).clear()
        vars(config).update(original)
        for tag in ("HELD", "WORKING"):
            sys.modules.pop(f"downstream.services.{tag}", None)
            if hasattr(services_pkg, tag):
                delattr(services_pkg, tag)


@pytest.fixture(
    params=[("stat", errno.EACCES), ("stat", errno.EIO), ("scandir", errno.EACCES)],
    ids=["denied", "io", "unlistable"],
)
def fail_access(request, folders, monkeypatch):
    operation, error = request.param
    original = getattr(os, operation)

    def denied(path, *args, **kwargs):
        if path == folders.broken or path == str(folders.broken):
            raise OSError(error, os.strerror(error), str(path))
        return original(path, *args, **kwargs)

    def fail(enabled=True):
        monkeypatch.setattr(os, operation, denied if enabled else original)
        return os.strerror(error)

    return fail


def test_start_loads_the_other_sources(folders, fail_access, caplog):
    reason = fail_access()
    paths, _ = services.discover_services()
    assert folders.edit not in paths
    assert folders.working / "WORKING" / "__init__.py" in paths
    assert config.directories.builtin_services / "SBS" / "__init__.py" in paths
    [error] = [r.message for r in caplog.records if r.levelno >= logging.ERROR]
    assert folders.name in error and reason in error and "DownStream" in error
    assert "madeup" not in caplog.text
    assert "local-edit" in folders.edit.read_text()


def test_refresh_finds_a_recovered_folder_without_git_changes(folders, fail_access, monkeypatch):
    monkeypatch.setattr(service_repo.binaries, "Git", None)
    fail_access()
    services.SERVICES[:], services.SHADOWED[:] = services.discover_services()
    assert "HELD" not in services.Services.get_tags()
    fail_access(False)
    write_service(folders.working, "HELD", "fallback")
    repos = services.refresh_and_reload()
    assert repos and all(repo["updated"] and not repo["changes"] for repo in repos)
    assert services.Services.get_path("HELD") == folders.edit.parent
    assert services.Services.get_tag("local-edit") == "HELD"
    assert any(line.startswith("HELD:") for line in services.SHADOWED)


@pytest.mark.parametrize("folders", ["local"], indirect=True)
def test_refresh_discovers_local_services_without_any_repos(folders, monkeypatch):
    monkeypatch.setattr(config.directories, "services", [folders.broken])
    assert services.refresh_and_reload() == []
    assert services.Services.get_path("HELD") == folders.edit.parent


@pytest.mark.parametrize("folders", ["repo"], indirect=True)
def test_failed_listing_of_a_new_clone_does_not_stop_the_next_repo(folders, fail_access, monkeypatch):
    def refresh(spec):
        if spec == BROKEN:
            fail_access()
            return folders.broken, ["cloned (new)"]
        return folders.working, ["~WORKING"]

    monkeypatch.setattr(services, "refresh_repo", refresh)
    failed, healthy = services.refresh_and_reload()
    assert not failed["updated"] and folders.name in str(failed["load_errors"])
    assert healthy["updated"] and services.MODULES["WORKING"].ALIASES == ("old",)
    assert "local-edit" in folders.edit.read_text()


@pytest.fixture
def working_repo(folders):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")

    identity = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]

    def git(*args):
        command = [service_repo.binaries.Git, "-C", folders.working, *identity, *args]
        subprocess.run(command, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    write_service(folders.working, "WORKING", "upstream")
    git("add", "WORKING/__init__.py")
    git("commit", "-qm", "test")
    git("remote", "add", "origin", folders.working.as_uri())
    git("fetch", "origin")
    git("branch", "--set-upstream-to=origin/main")
    return git


@pytest.fixture
def edited_repo(folders, working_repo):
    # The working repo has a tracked edit. Refresh must reset it even when the previous repo failed.
    return write_service(folders.working, "WORKING", "edited")


@pytest.mark.parametrize("folders", ["local"], indirect=True)
def test_refresh_retries_after_discovery_loses_access(folders, edited_repo, monkeypatch):
    assert services.reload_services(["WORKING"]) == []
    assert services.MODULES["WORKING"].ALIASES == ("edited",)
    scan = os.scandir

    def deny_after_reset(path):
        if Path(path) == folders.working and "upstream" in edited_repo.read_text():
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return scan(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", deny_after_reset)
        [repo] = services.refresh_and_reload()
        assert repo["changes"] == ["!WORKING"] and not repo["updated"] and repo["load_errors"]
        assert services.apply_pending() == []
        assert services.MODULES["WORKING"].ALIASES == ("edited",)
    assert services.apply_pending({"WORKING"}) == []
    assert services.apply_pending() == ["WORKING"]
    assert services.MODULES["WORKING"].ALIASES == ("upstream",)
    assert services.apply_pending() == []


@pytest.mark.parametrize("folders", ["local"], indirect=True)
def test_overlapping_refreshes_report_a_discarded_edit_once(folders, edited_repo, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    sync = service_repo.force_sync

    def pause_first(dest, stamp):
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
        return sync(dest, stamp)

    monkeypatch.setattr(service_repo, "force_sync", pause_first)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(service_repo.refresh_repo, GOOD)
        assert entered.wait(10)
        second = workers.submit(service_repo.refresh_repo, GOOD)
        wait([second], timeout=1)
        release.set()
        assert first.result()[1] == ["!WORKING"]
        assert second.result()[1] == []
    assert "upstream" in edited_repo.read_text()


@pytest.mark.parametrize("folders", ["local"], indirect=True)
@pytest.mark.parametrize("fault", ["stamp", "rev-parse", "diff", "offline", "offline-dirty", "before-reset"])
def test_refresh_reloads_a_completed_reset_after_a_disk_error(folders, working_repo, fault, monkeypatch):
    git = working_repo
    git("checkout", "-qb", "next")
    source = write_service(folders.working, "WORKING", "new-revision")
    git("commit", "-qam", "update")
    new_head = service_repo.head(folders.working)
    git("checkout", "-q", "main")
    git("fetch", "origin")
    git("branch", "--set-upstream-to=origin/next")
    if fault == "offline-dirty":
        write_service(folders.working, "WORKING", "dirty")
    assert services.reload_services(["WORKING"]) == []
    initial = "dirty" if fault == "offline-dirty" else "upstream"
    assert services.MODULES["WORKING"].ALIASES == (initial,)

    operation = "write_stamp" if fault == "stamp" else "_run_git"
    original = getattr(service_repo, operation)
    failed = False

    def fail_during_refresh(*args, **kwargs):
        nonlocal failed
        if fault == "before-reset" and "reset" in args[0]:
            failed = True
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        affected = fault.startswith("offline") or (not failed and (fault == "stamp" or fault in args[0]))
        if affected and "new-revision" in source.read_text():
            failed = True
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service_repo, operation, fail_during_refresh)
        [repo] = services.refresh_and_reload()
    assert failed
    if fault == "before-reset":
        assert not repo["updated"] and repo["load_errors"] and repo["changes"] == []
        assert services.MODULES["WORKING"].ALIASES == ("upstream",)
        [repo] = services.refresh_and_reload()
    assert service_repo.head(folders.working) == new_head
    if fault.startswith("offline"):
        assert not repo["updated"] and repo["load_errors"]
        assert services.MODULES["WORKING"].ALIASES == (initial,)
        [repo] = services.refresh_and_reload()
    assert repo["changes"] == (["!WORKING", "~WORKING"] if fault == "offline-dirty" else ["~WORKING"])
    assert services.MODULES["WORKING"].ALIASES == ("new-revision",)
    assert services.LOADED_COMMITS["WORKING"] == new_head
    assert services.refresh_and_reload()[0]["changes"] == []


@pytest.mark.parametrize("folders", ["repo"], indirect=True)
def test_cli_refresh_continues(folders, fail_access, caplog, edited_repo):
    reason = fail_access()
    caplog.set_level(logging.INFO)
    result = CliRunner().invoke(util.refresh_services)
    assert result.exit_code == 0
    assert "example.com/team/broken" in caplog.text and reason in caplog.text
    assert "madeup" not in caplog.text
    assert "Updated example.com/team/working !WORKING" in caplog.messages
    assert "upstream" in edited_repo.read_text()
    assert "local-edit" in folders.edit.read_text()


async def test_refresh_updates_the_other_repo_and_keeps_the_running_service(
    folders, fail_access, caplog, edited_repo, monkeypatch, aiohttp_client
):
    assert services.reload_services(["HELD", "WORKING"]) == []
    held = services.MODULES["HELD"]
    reason = fail_access()

    monkeypatch.setattr(config, "serve", {"api_secret": "admin"})
    app = web.Application()
    app["config"] = {"users": {}}
    setup_routes(app)
    client = await aiohttp_client(app)
    response = await client.post("/api/maintenance/refresh-services", headers={"X-Secret-Key": "admin"})
    assert response.status == 200
    result = await response.json()
    assert result["refreshed"] is (not folders.repo)
    assert result["repos"][-1]["updated"] and result["repos"][-1]["changes"] == ["!WORKING"]
    if folders.repo:
        failed = result["repos"][0]
        assert failed["spec"] == folders.name and failed["updated"] is False
        assert reason in str(failed["load_errors"])
    assert "madeup" not in str(result) + caplog.text
    assert sum(reason in line for line in caplog.messages) == 1
    assert services.Services.get_tag("upstream") == "WORKING"
    assert services.Services.get_tag("local-edit") == "HELD"
    assert services.Services.get_path("HELD") == folders.edit.parent
    assert services.ensure_loaded("HELD") is held
    assert "local-edit" in folders.edit.read_text()


def test_pending_update_waits_until_the_folder_can_be_checked(folders, fail_access):
    assert services.reload_services(["HELD"]) == []
    running = services.MODULES["HELD"]
    write_service(folders.working, "HELD", "fallback")
    services.PENDING.add("HELD")
    write_service(folders.broken, "HELD", "replacement")
    fail_access()
    assert services.apply_pending() == []
    assert services.ensure_loaded("HELD") is running
    assert services_pkg.HELD.HELD is running
    assert services.Services.get_path("HELD") == folders.edit.parent
    assert services.PENDING == {"HELD"}
    fail_access(False)
    assert services.apply_pending() == ["HELD"]
    assert services.Services.get_tag("replacement") == "HELD"


def test_pending_update_reports_an_unrelated_unreadable_folder_once(folders, fail_access, caplog):
    assert services.reload_services(["HELD", "WORKING"]) == []
    running = services.MODULES["HELD"]
    services.PENDING.add("WORKING")
    write_service(folders.working, "WORKING", "replacement")
    reason = fail_access()
    assert services.apply_pending() == ["WORKING"]
    assert services.MODULES["WORKING"].ALIASES == ("replacement",)
    assert services.ensure_loaded("HELD") is running
    [error] = [r.message for r in caplog.records if r.levelno >= logging.ERROR]
    assert folders.name in error and reason in error and "madeup" not in error
    caplog.clear()
    failures = {}
    assert services.reload_services(["WORKING"], unreadable=failures) == []
    assert failures == {folders.broken: error} and not caplog.records


@pytest.mark.parametrize("light", [False, True], ids=["full", "config-only"])
def test_reload_refuses_the_config_before_applying_it_then_recovers(folders, fail_access, light):
    assert services.reload_services(["HELD"]) == []
    running = services.MODULES["HELD"]
    directories = config.directories
    engine = EmbeddedEngine()
    reason = fail_access()

    def reload():
        return asyncio.run(engine.system.reload(drain=not light, reload_services=not light))

    if light:
        outcome = reload()
        assert not outcome.applied
        message = outcome.error
    else:
        with pytest.raises(EngineError) as refused:
            reload()
        message = str(refused.value)
    assert config.directories is directories and not config.services_repo_force
    assert folders.name in message and reason in message and "madeup" not in message
    assert "DownStream" in message and "try again" in message
    assert services.ensure_loaded("HELD") is running
    assert services.Services.get_path("HELD") == folders.edit.parent
    fail_access(False)
    assert reload().applied and config.services_repo_force
    assert "local-edit" in folders.edit.read_text()


@pytest.mark.parametrize("error", [errno.EACCES, errno.EIO])
def test_unreadable_relative_folder_is_not_mistaken_for_github_shorthand(tmp_path, monkeypatch, error):
    monkeypatch.chdir(tmp_path)
    folder = Path("team/private")
    folder.mkdir(parents=True)
    stat = os.stat

    def unreadable(path, *args, **kwargs):
        if path == folder:
            raise OSError(error, os.strerror(error), str(path))
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", unreadable)
    candidate = config_module.Config(directories={"services": [str(folder)]})
    assert candidate.directories.services == [folder, config.directories.builtin_services]


def test_reload_without_a_config_file_keeps_the_running_service(folders, fail_access, monkeypatch):
    monkeypatch.setattr(config_module, "get_config_path", lambda: None)
    assert services.reload_services(["HELD"]) == []
    running = services.MODULES["HELD"]
    engine = EmbeddedEngine()
    monkeypatch.setattr(config_module, "config_load_error", "previous error")
    reason = fail_access()
    with pytest.raises(EngineError) as refused:
        asyncio.run(engine.system.reload())
    assert config_module.config_load_error == "previous error"
    assert folders.name in str(refused.value) and reason in str(refused.value)
    assert services.ensure_loaded("HELD") is running
    fail_access(False)
    assert asyncio.run(engine.system.reload()).applied
    assert config_module.config_load_error is None


def test_service_stays_loaded_if_access_fails_after_config_commit(folders, fail_access, monkeypatch):
    assert services.reload_services(["HELD"]) == []
    running = services.MODULES["HELD"]
    commit = service_repo.StagedServiceRepos.commit

    def commit_then_lose_access(staging):
        commit(staging)
        fail_access()

    monkeypatch.setattr(service_repo.StagedServiceRepos, "commit", commit_then_lose_access)
    result = asyncio.run(EmbeddedEngine().system.reload())
    assert result.applied and "HELD" not in result.changed_services
    assert services.ensure_loaded("HELD") is running
    assert services.Services.get_path("HELD") == folders.edit.parent


@pytest.mark.parametrize("folders", ["repo"], indirect=True)
def test_moved_root_refuses_an_unreadable_fallback(folders, fail_access, monkeypatch, tmp_path):
    monkeypatch.setattr(service_repo.binaries, "Git", None)
    original = config.directories
    candidate = {
        "directories": {"services": [str(tmp_path / "new"), BROKEN]},
        "serve": {"server_accounts": {"HELD": True}},
    }
    config_module.get_config_path().write_text(yaml.safe_dump(candidate))
    reason = fail_access()
    with pytest.raises(EngineError) as refused:
        asyncio.run(EmbeddedEngine().system.reload())
    assert refused.value.code == APIErrorCode.INVALID_INPUT
    assert folders.name in str(refused.value) and reason in str(refused.value) and "try again" in str(refused.value)
    assert "madeup" not in str(refused.value) and config.directories is original


@pytest.mark.parametrize("folders", ["local"], indirect=True)
def test_local_folder_under_my_repos_keeps_its_name(folders, monkeypatch, tmp_path, caplog):
    local = tmp_path / "my_repos" / "custom-services"
    local.parent.mkdir()
    folders.broken.rename(local)
    monkeypatch.setattr(config.directories, "services", [local])
    scan = os.scandir

    def denied(path):
        if path == local:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return scan(path)

    monkeypatch.setattr(os, "scandir", denied)
    services.discover_services()
    assert "services folder" in caplog.text and "custom-services" in caplog.text


@pytest.mark.parametrize("folders", ["repo"], indirect=True)
def test_refresh_denied_symlink_target(folders, monkeypatch, tmp_path):
    target = tmp_path / "target"
    folders.broken.rename(target)
    folders.broken.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(config.directories, "services", [folders.broken.parent.parent, BROKEN])
    monkeypatch.setattr(service_repo.binaries, "Git", None)
    original = os.stat

    def denied(path, *args, **kwargs):
        if path == folders.broken and kwargs.get("follow_symlinks", True):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", denied)
    [repo] = services.refresh_and_reload()
    assert not repo["updated"] and repo["load_errors"]
    assert "madeup" not in str(repo)


@pytest.mark.parametrize("folders", ["local"], indirect=True)
@pytest.mark.parametrize("operation", ["rev-parse", "--name-status"])
def test_git_failure_after_reset_keeps_the_original_revision(folders, working_repo, operation, monkeypatch):
    git = working_repo
    git("checkout", "-qb", "next")
    source = write_service(folders.working, "WORKING", "new-revision")
    git("commit", "-qam", "update")
    git("checkout", "-q", "main")
    git("fetch", "origin")
    git("branch", "--set-upstream-to=origin/next")
    assert services.reload_services(["WORKING"]) == []
    original = service_repo._run_git

    def inaccessible(args, **kwargs):
        if operation in args and "new-revision" in source.read_text():
            return subprocess.CompletedProcess(args, 128, b"", b"unreadable")
        return original(args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service_repo, "_run_git", inaccessible)
        [repo] = services.refresh_and_reload()
    assert not repo["updated"] and repo["load_errors"] and repo["changes"] == []
    assert services.MODULES["WORKING"].ALIASES == ("upstream",)
    assert services.refresh_and_reload()[0]["changes"] == ["~WORKING"]
    assert services.MODULES["WORKING"].ALIASES == ("new-revision",)
    assert services.refresh_and_reload()[0]["changes"] == []


@pytest.mark.parametrize("folders", ["local"], indirect=True)
@pytest.mark.parametrize("busy", [False, True])
def test_recovered_folder_replaces_a_loaded_fallback(folders, busy, monkeypatch):
    monkeypatch.setattr(service_repo.binaries, "Git", None)
    write_service(folders.working, "HELD", "fallback")
    with monkeypatch.context() as patch:
        patch.setattr(config.directories, "services", [folders.working])
        assert services.reload_services(["HELD"]) == []
    assert services.MODULES["HELD"].ALIASES == ("fallback",)
    services.refresh_and_reload({"HELD"} if busy else set())
    if busy:
        assert services.MODULES["HELD"].ALIASES == ("fallback",)
        assert services.apply_pending() == ["HELD"]
    assert services.Services.get_path("HELD") == folders.edit.parent
    assert services.MODULES["HELD"].ALIASES == ("local-edit",)
    assert services.Services.get_tag("local-edit") == "HELD"


@pytest.mark.parametrize("folders", ["local"], indirect=True)
def test_cli_reports_an_unsearchable_clone(folders, working_repo, caplog, monkeypatch):
    original = os.stat

    def denied(path, *args, **kwargs):
        if path == folders.working / ".git":
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", denied)
    caplog.set_level(logging.INFO)
    result = CliRunner().invoke(util.refresh_services)
    assert result.exit_code == 0
    assert "Up to date" not in caplog.text
    assert os.strerror(errno.EACCES) in caplog.text
