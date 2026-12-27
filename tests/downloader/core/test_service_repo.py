"""Unit tests for remote git service-repo resolution. No network; only the bytecode tests run a real git."""

from __future__ import annotations

import errno
import os
import shutil
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Barrier, Event, Lock
from types import SimpleNamespace

import pytest

from downstream.downloader.core import service_repo


@pytest.mark.parametrize(
    "value, expected",
    [
        ("https://github.com/owner/repo", True),
        ("http://example.com/me/svc", True),
        ("git@gitlab.com:me/my-services.git", True),
        ("ssh://git@host/me/svc", True),
        ("me/svc.git", True),
        ("owner/repo", True),
        ("owner/repo@main", True),
        ("/abs/local/path", False),
        ("~/my-local-services", False),
        (123, False),
    ],
)
def test_is_repo_spec(value, expected):
    assert service_repo.is_repo_spec(value) is expected


def test_is_repo_spec_existing_path_wins(tmp_path):
    # an owner/repo-looking value that exists locally is a path, not a repo
    local = tmp_path / "owner" / "repo"
    local.mkdir(parents=True)
    assert service_repo.is_repo_spec(str(local)) is False


def test_is_repo_spec_keeps_a_configured_repo_when_the_relative_path_probe_fails(monkeypatch):
    from downstream.downloader.core.config import config

    monkeypatch.setattr(config.directories, "services", ["owner/repo"])
    real_stat = Path.stat

    def deny(path, *args, **kwargs):
        if str(path) == "owner/repo":
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", deny)

    assert service_repo.is_repo_spec("owner/repo") is True


@pytest.mark.parametrize(
    "spec, url, branch, dest",
    [
        ("owner/repo@main", "https://github.com/owner/repo", "main", "github.com__owner__repo"),
        ("owner/repo", "https://github.com/owner/repo", None, "github.com__owner__repo"),
        ("git@gitlab.com:me/my-services.git", "git@gitlab.com:me/my-services.git", None, "gitlab.com__me__my-services"),
        ("https://github.com/a/b", "https://github.com/a/b", None, "github.com__a__b"),
    ],
)
def test_parse_spec(spec, url, branch, dest):
    assert service_repo.parse_spec(spec) == (url, branch, dest)


def test_clone_invokes_git(monkeypatch, tmp_path):
    monkeypatch.setattr(service_repo.binaries, "Git", "git")
    monkeypatch.setattr(service_repo, "repos_base", lambda: tmp_path)

    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        (Path(args[-1]) / "service.py").touch()
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(service_repo.subprocess, "run", fake_run)

    dest = service_repo.resolve_service_repo("owner/repo@main")
    assert dest == tmp_path / "github.com__owner__repo"
    assert calls[0][:4] == ["git", "clone", "--depth", "1"]
    assert "-b" in calls[0] and "main" in calls[0]
    assert service_repo.stamp_for(dest).exists()  # stamp written (beside the clone, not inside)


def test_clone_missing_git_returns_none(monkeypatch, tmp_path):
    monkeypatch.setattr(service_repo.binaries, "Git", None)
    monkeypatch.setattr(service_repo, "repos_base", lambda: tmp_path)
    assert service_repo.resolve_service_repo("a/b") is None


def test_refresh_without_git_reports_failure(monkeypatch, tmp_path, stub_clone, caplog):
    monkeypatch.setattr(service_repo.binaries, "Git", None)
    monkeypatch.setattr(service_repo, "repos_base", lambda: tmp_path)
    assert service_repo.refresh_repo("a/b") == (None, [])
    assert "Install Git and try again" in caplog.text
    assert not service_repo.stamp_for(stub_clone).exists()


def test_fresh_clone_skips_pull(monkeypatch, tmp_path):
    dest = tmp_path / "github.com__a__b"
    dest.mkdir(parents=True)
    (dest / "service.py").touch()
    service_repo.stamp_for(dest).write_text(str(time.time()))
    monkeypatch.setattr(service_repo, "repos_base", lambda: tmp_path)
    monkeypatch.setattr(
        service_repo.subprocess, "run", lambda *a, **k: pytest.fail("git should not run for a fresh clone")
    )
    assert service_repo.resolve_service_repo("a/b") == dest


@pytest.fixture
def stub_clone(tmp_path):
    dest = tmp_path / "github.com__a__b"
    (dest / ".git").mkdir(parents=True)
    (dest / "service.py").touch()
    return dest


def git_stub(porcelain=b"", ahead=b""):
    """Fake subprocess.run for git: dirty checks return given output, pull succeeds."""

    def run(args, **kw):
        sub = args[3] if len(args) > 3 else ""
        if sub == "status":
            return subprocess.CompletedProcess(args, 0, porcelain, b"")
        if sub == "rev-list":
            return subprocess.CompletedProcess(args, 0, ahead, b"")
        return subprocess.CompletedProcess(args, 0, b"", b"")  # pull

    return run


def test_is_dirty_uncommitted(monkeypatch, stub_clone):
    monkeypatch.setattr(service_repo.binaries, "Git", "git")
    monkeypatch.setattr(service_repo.subprocess, "run", git_stub(porcelain=b" M EXAMPLE/__init__.py\n"))
    assert service_repo.is_dirty(stub_clone) is True


def test_is_dirty_commits_ahead(monkeypatch, stub_clone):
    monkeypatch.setattr(service_repo.binaries, "Git", "git")
    monkeypatch.setattr(service_repo.subprocess, "run", git_stub(ahead=b"a" * 40 + b"\n"))
    assert service_repo.is_dirty(stub_clone) is True


def test_is_dirty_clean(monkeypatch, stub_clone):
    monkeypatch.setattr(service_repo.binaries, "Git", "git")
    monkeypatch.setattr(service_repo.subprocess, "run", git_stub())
    assert service_repo.is_dirty(stub_clone) is False


def test_auto_refresh_refuses_dirty_clone(monkeypatch, tmp_path, stub_clone):
    """Auto path (force=False): a stale clone with local edits raises instead of clobbering."""
    dest = stub_clone
    service_repo.stamp_for(dest).write_text("0")  # stale → refresh due
    monkeypatch.setattr(service_repo, "repos_base", lambda: tmp_path)
    monkeypatch.setattr(service_repo.binaries, "Git", "git")
    monkeypatch.setattr(service_repo.subprocess, "run", git_stub(porcelain=b" M f\n"))
    with pytest.raises(service_repo.DirtyServiceRepo) as ei:
        service_repo.resolve_service_repo("a/b")
    assert ei.value.path == dest


def test_manual_refresh_force_overwrites(monkeypatch, tmp_path, stub_clone):
    """Force path (services_repo_force): hard-resets a stale clone, never raises; leaves a fresh clone alone."""
    dest = stub_clone
    monkeypatch.setattr(service_repo, "repos_base", lambda: tmp_path)
    monkeypatch.setattr(service_repo.binaries, "Git", "git")
    calls = []
    monkeypatch.setattr(
        service_repo.subprocess,
        "run",
        lambda args, **kw: (calls.append(args[3]), subprocess.CompletedProcess(args, 0, b"", b""))[1],
    )
    assert service_repo.resolve_service_repo("a/b", force=True) == dest
    assert "fetch" in calls and "reset" in calls  # force-sync ran
    assert "status" not in calls  # no dirty gate on the force path
    calls.clear()
    service_repo.write_stamp(service_repo.stamp_for(dest))  # fresh stamp, inside the TTL
    assert service_repo.resolve_service_repo("a/b", force=True) == dest
    assert calls == []  # no network before the TTL expires


def test_changed_services_groups_by_top_dir(monkeypatch, stub_clone):
    monkeypatch.setattr(service_repo.binaries, "Git", "git")

    def run(args, **kw):
        if "--name-status" in args:
            out = b"A\tNEW/__init__.py\nM\tOLD/__init__.py\nM\tOLD/config.yaml\nD\tGONE/__init__.py\n"
        else:
            out = b""
        return subprocess.CompletedProcess(args, 0, out, b"")

    monkeypatch.setattr(service_repo.subprocess, "run", run)
    lines = service_repo.changed_services(stub_clone, "aaa", "bbb")
    assert lines == ["-GONE", "+NEW", "~OLD"]


def test_local_dirty_services_lists_edited_dirs(monkeypatch, stub_clone):
    monkeypatch.setattr(service_repo.binaries, "Git", "git")
    monkeypatch.setattr(
        service_repo.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            a, 0, b"EXAMPLE/__init__.py\nEXAMPLE/config.yaml\nDEMO/__init__.py\n", b""
        ),
    )
    assert service_repo.local_dirty_services(stub_clone) == ["DEMO", "EXAMPLE"]


def test_refresh_reports_discarded_local_edits(monkeypatch, tmp_path, stub_clone):
    """Force refresh with no upstream advance still reports the local edits it wiped."""
    monkeypatch.setattr(service_repo, "repos_base", lambda: tmp_path)
    monkeypatch.setattr(service_repo.binaries, "Git", "git")

    def run(args, **kw):
        if "diff" in args and "--name-only" in args:
            return subprocess.CompletedProcess(args, 0, b"EXAMPLE/__init__.py\n", b"")  # local edit present
        if "rev-parse" in args:
            return subprocess.CompletedProcess(args, 0, b"samehead\n", b"")  # upstream did not advance
        return subprocess.CompletedProcess(args, 0, b"", b"")  # fetch/reset/diff

    monkeypatch.setattr(service_repo.subprocess, "run", run)
    _, changes = service_repo.refresh_repo("a/b")
    assert changes == ["!EXAMPLE"]


@pytest.fixture(scope="session")
def _bytecode_template(tmp_path_factory):
    git = service_repo.binaries.Git
    if not git:
        pytest.skip("git not found")
    root = tmp_path_factory.mktemp("bytecode_clone_tpl")
    upstream, dest = root / "upstream", root / "clone"
    (upstream / "EXAMPLE" / "__pycache__").mkdir(parents=True)
    (upstream / "EXAMPLE" / "__init__.py").write_text("X = 1\n")
    (upstream / "EXAMPLE" / "__pycache__" / "__init__.cpython-312.pyc").write_bytes(b"old")

    def run(*args: str, cwd: Path = upstream) -> None:
        subprocess.run(
            [git, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
        )

    run("init", "-q", "-b", "main")
    run("add", "-A")
    run("commit", "-qm", "init")
    run("clone", "-q", str(upstream), str(dest), cwd=root)
    (dest / "EXAMPLE" / "__pycache__" / "__init__.cpython-312.pyc").write_bytes(b"rewritten")
    return upstream, dest


@pytest.fixture
def bytecode_clone(tmp_path, _bytecode_template):
    """A clone of a repo that commits a ``.pyc``, with that ``.pyc`` rewritten as an import does."""
    git = service_repo.binaries.Git
    tpl_upstream, tpl_dest = _bytecode_template
    upstream, dest = tmp_path / "upstream", tmp_path / "clone"
    shutil.copytree(tpl_upstream, upstream)
    shutil.copytree(tpl_dest, dest)
    cfg = dest / ".git" / "config"
    cfg.write_text(cfg.read_text().replace(str(tpl_upstream), str(upstream)))

    def run(*args: str, cwd: Path = upstream) -> None:
        subprocess.run(
            [git, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
        )

    return upstream, dest, run


def test_rewritten_bytecode_does_not_block_pull(bytecode_clone, tmp_path):
    upstream, dest, run = bytecode_clone
    assert service_repo.is_dirty(dest) is False
    assert service_repo.local_dirty_services(dest) == []
    (upstream / "EXAMPLE" / "__init__.py").write_text("X = 2\n")
    (upstream / "EXAMPLE" / "__pycache__" / "__init__.cpython-312.pyc").write_bytes(b"new")
    run("commit", "-qam", "update")
    service_repo.pull(dest, tmp_path / "stamp")
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = 2\n"


def test_source_edit_still_dirty_beside_bytecode(bytecode_clone):
    _, dest, _ = bytecode_clone
    (dest / "EXAMPLE" / "__init__.py").write_text("X = 3\n")
    assert service_repo.is_dirty(dest) is True
    assert service_repo.local_dirty_services(dest) == ["EXAMPLE"]


def test_untracked_bytecode_does_not_block_pull(bytecode_clone, tmp_path):
    upstream, dest, run = bytecode_clone
    (dest / "EXAMPLE" / "__pycache__" / "__init__.cpython-314.pyc").write_bytes(b"local")
    (dest / "OTHER").mkdir()
    (dest / "OTHER" / "__init__.py").write_text("")
    (dest / "OTHER" / "__init__.cpython-314-x86_64-linux-gnu.so").write_bytes(b"compiled")
    (upstream / "EXAMPLE" / "__init__.py").write_text("X = 2\n")
    (upstream / "EXAMPLE" / "__pycache__" / "__init__.cpython-314.pyc").write_bytes(b"upstream")
    run("add", "-A")
    run("commit", "-qm", "update")
    service_repo.pull(dest, tmp_path / "stamp")
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = 2\n"
    assert (dest / "OTHER" / "__init__.cpython-314-x86_64-linux-gnu.so").read_bytes() == b"compiled"


def test_repos_base_skips_builtin_and_falls_back_to_data(monkeypatch, tmp_path):
    from downstream.downloader.core.config import Config, config

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config.directories, "data", data_dir)
    monkeypatch.setattr(config.directories, "services", [Config._Directories.builtin_services])
    assert service_repo.repos_base() == data_dir / "services_repos"


def test_repos_base_uses_first_override_services_dir(monkeypatch, tmp_path):
    from downstream.downloader.core.config import Config, config

    override_dir = tmp_path / "custom_services"
    monkeypatch.setattr(config.directories, "services", [override_dir, Config._Directories.builtin_services])
    assert service_repo.repos_base() == override_dir / "_repos"


@pytest.fixture(scope="session")
def _upstream_template(tmp_path_factory):
    git = service_repo.binaries.Git
    if not git:
        pytest.skip("git not found")
    repo = tmp_path_factory.mktemp("upstream_svc_tpl") / "svc.git"
    (repo / "EXAMPLE").mkdir(parents=True)
    (repo / "EXAMPLE" / "__init__.py").write_text("X = 1\n")
    # Background maintenance can hold a lock file that vanishes while a test copies the template.
    quiet = ("-c", "maintenance.auto=false", "-c", "commit.gpgsign=false")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-qm", "init")):
        subprocess.run(
            [git, "-c", "user.name=t", "-c", "user.email=t@t", *quiet, *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )
    return repo


@pytest.fixture
def upstream(tmp_path, _upstream_template):
    """A local upstream repo with one service, its ``file://`` spec, and a helper that commits a new revision."""
    git = service_repo.binaries.Git
    repo = tmp_path / "svc.git"
    shutil.copytree(_upstream_template, repo)

    def run(*args: str) -> None:
        subprocess.run(
            [git, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    def commit(text: str, path: str = "EXAMPLE/__init__.py") -> str:
        (repo / path).write_text(text)
        run("add", "-A")
        run("commit", "-qm", text)
        return service_repo.head(repo)

    spec = f"file://{repo}"
    data = tmp_path / "data"
    base = data / "services_repos"
    return SimpleNamespace(
        spec=spec,
        repo=repo,
        data=data,
        base=base,
        dest=base / service_repo.parse_spec(spec)[2],
        commit=commit,
        git=run,
    )


def live_clone(up) -> Path:
    """A live clone with no fetch stamp, so the TTL treats it as stale."""
    service_repo.shallow_clone(up.spec, None, up.dest)
    return up.dest


def staging_dirs(up) -> list[Path]:
    return list(up.base.glob(f"{service_repo.STAGING_PREFIX}*"))


@pytest.mark.parametrize("force", [False, True])
def test_staged_reload_validates_and_loads_untracked_services(upstream, monkeypatch, force):
    import downstream.services as services_pkg
    from downstream.downloader.core import services
    from downstream.downloader.core.api.auth_policy import validate_server_accounts
    from downstream.downloader.core.config import config

    upstream.commit("IGNORED/\n", ".gitignore")
    dest = live_clone(upstream)
    for tag, alias in (("HANDMADE", "by-hand"), ("IGNORED", "private")):
        (dest / tag).mkdir()
        (dest / tag / "__init__.py").write_text(
            "from pathlib import Path\nPath(__file__).with_name('loaded').touch()\n"
            f"class {tag}:\n    ALIASES = ('{alias}',)\n"
        )
    upstream.commit("X = 2\n")

    directories = SimpleNamespace(services=[upstream.spec], data=upstream.data, cookies=upstream.data / "cookies")
    accounts = {key: {"main": "us"} for key in ("by-hand", "HANDMADE", "handmade", "private")}
    creds = {tag: {"main": "u:p"} for tag in ("HANDMADE", "IGNORED")}
    cfg = SimpleNamespace(directories=directories, serve={"server_accounts": accounts}, credentials=creds)
    staging = service_repo.StagedServiceRepos()
    staging.stage(directories.services, data_dir=directories.data, force=force)
    metadata = services.CandidateServiceMetadata.for_server_accounts(directories, cfg.serve, staged=staging.overrides)
    assert validate_server_accounts(cfg, candidate_services=metadata) == accounts
    assert not list(dest.glob("*/loaded"))
    staging.promote()
    staging.commit()
    staging.cleanup()

    monkeypatch.setattr(config.directories, "services", directories.services)
    monkeypatch.setattr(config.directories, "data", directories.data)
    for name in ("SERVICES", "SHADOWED", "LOAD_ERRORS", "MODULES", "ALIASES", "LOADED_COMMITS"):
        monkeypatch.setattr(services, name, getattr(services, name).copy())
    try:
        assert services.reload_services(creds) == []
        assert services.MODULES["HANDMADE"].ALIASES == ("by-hand",)
        assert services.MODULES["IGNORED"].ALIASES == ("private",)
    finally:
        for tag in creds:
            sys.modules.pop(f"downstream.services.{tag}", None)
            if hasattr(services_pkg, tag):
                delattr(services_pkg, tag)


@pytest.fixture
def handmade(upstream, tmp_path, monkeypatch):
    """HANDMADE, added by hand to a live clone and running from it, and a helper that runs the engine's reload."""
    import asyncio

    import yaml

    import downstream.services as services_pkg
    from downstream.downloader.core import config as config_module
    from downstream.downloader.core import services
    from downstream.downloader.core.api.download_manager import get_download_manager
    from downstream.downloader.core.api.session_store import get_session_store
    from downstream.downloader.core.engine import EmbeddedEngine

    local = tmp_path / "local"  # the first local dir holds the clones
    dest = upstream.dest = local / "_repos" / upstream.dest.name
    (upstream.repo / "EXAMPLE" / "__init__.py").unlink()  # a reload would re-import the built-in service's module
    upstream.commit("1\n", "README")
    live_clone(upstream)
    init = dest / "HANDMADE" / "__init__.py"
    init.parent.mkdir()
    init.write_text("class HANDMADE:\n    ALIASES = ('v1',)\n")

    for name in ("SERVICES", "SHADOWED", "LOAD_ERRORS", "MODULES", "ALIASES", "LOADED_COMMITS"):
        monkeypatch.setattr(services, name, type(getattr(services, name))())
    cfg_file = tmp_path / "downstream.yaml"
    monkeypatch.setattr(config_module, "get_config_path", lambda: cfg_file)
    monkeypatch.setattr(get_download_manager(), "list_jobs", lambda: [])
    monkeypatch.setattr(get_session_store(), "list", lambda: [])
    directories = {"services": [str(local), upstream.spec], **{n: str(tmp_path / n) for n in ("cache", "cookies")}}

    def reload(alias: str, *, force: bool = False, stale: bool = True) -> tuple[str, ...]:
        """Reload with a server account under ``alias``; returns the re-imported tags."""
        if stale:
            service_repo.stamp_for(dest).unlink(missing_ok=True)
        cfg = {
            "directories": directories,
            "services_repo_force": force,
            "credentials": {"HANDMADE": {"main": "u:p"}},
            "serve": {"server_accounts": {alias: {"main": "us"}}},
        }
        cfg_file.write_text(yaml.safe_dump(cfg))
        return asyncio.run(EmbeddedEngine().system.reload()).changed_services

    live_config = dict(config_module.config.__dict__)
    builtin = config_module.config.directories.builtin_services  # every config adds it, so a reload finds it unchanged
    monkeypatch.setattr(config_module.config.directories, "services", [*directories["services"], builtin])
    try:
        assert services.reload_services(["HANDMADE"]) == []
        assert services.LOADED_COMMITS["HANDMADE"] == service_repo.head(dest)
        yield SimpleNamespace(init=init, reload=reload)
    finally:
        config_module.config.__dict__.clear()
        config_module.config.__dict__.update(live_config)
        sys.modules.pop("downstream.services.HANDMADE", None)
        if hasattr(services_pkg, "HANDMADE"):
            delattr(services_pkg, "HANDMADE")


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize(
    ("edit", "loads", "refused"),
    [
        ("class HANDMADE:\n    ALIASES = ('v2',)\n", "v2", "v1"),
        ("class HANDMADE(:\n", "v1", "v2"),  # the import fails, so the running module stays
    ],
    ids=["renamed_alias", "broken"],
)
def test_staged_reload_checks_an_edited_untracked_service_as_it_will_load(
    upstream, handmade, force, edit, loads, refused
):
    from downstream.downloader.core import services
    from downstream.downloader.core.engine import EngineError

    handmade.init.write_text(edit)
    for revision in ("2\n", "3\n"):  # after the first, a failed import still runs from an older commit
        upstream.commit(revision, "README")
        running = services.MODULES["HANDMADE"]
        with pytest.raises(EngineError, match=f"server_accounts.{refused}"):
            handmade.reload(refused, force=force)
        assert services.MODULES["HANDMADE"] is running
        assert handmade.reload(loads, force=force) == ("HANDMADE",)
        assert services.ALIASES["HANDMADE"] == (loads,)


def test_staged_reload_back_to_the_loaded_commit_checks_the_running_aliases(upstream, handmade):
    from downstream.downloader.core import services
    from downstream.downloader.core.engine import EngineError

    upstream.commit("2\n", "README")
    service_repo.force_sync(upstream.dest, service_repo.stamp_for(upstream.dest))  # re-imports no untracked service
    subprocess.run(
        [str(service_repo.binaries.Git), "-C", str(upstream.repo), "reset", "-q", "--hard", "@~"], check=True
    )
    handmade.init.write_text("class HANDMADE:\n    ALIASES = ('v2',)\n")

    with pytest.raises(EngineError, match="server_accounts.v2"):
        handmade.reload("v2", force=True)  # without force a clone never goes back to an older commit
    assert handmade.reload("v1", force=True) == ()
    assert services.ALIASES["HANDMADE"] == ("v1",)


@pytest.fixture
def running(upstream, monkeypatch):
    """Pretend one service runs from a path, then ask which tag a staged reload gives an alias."""
    from downstream.downloader.core import services

    def resolve(alias: str, entries: list[str], loaded_from: Path, *, commit: str | None = None) -> str:
        tag = loaded_from.parent.name
        monkeypatch.setattr(services, "SERVICES", [loaded_from])
        monkeypatch.setattr(services, "MODULES", {tag: object()})
        monkeypatch.setattr(services, "ALIASES", {tag: ("running",)})
        monkeypatch.setattr(services, "LOADED_COMMITS", {tag: commit} if commit else {})
        directories = SimpleNamespace(services=entries, data=upstream.data)
        staging = service_repo.StagedServiceRepos()
        staging.stage(entries, data_dir=upstream.data)
        try:
            assert staging.overrides
            metadata = services.CandidateServiceMetadata.from_directories(directories, staged=staging.overrides)
            return metadata.get_tag(alias)
        finally:
            staging.cleanup()

    return resolve


def test_staged_reload_does_not_mix_up_another_repo_with_the_same_folder_name(upstream, running, tmp_path):
    live_clone(upstream)
    mine = tmp_path / "mine" / upstream.dest.name  # a clone made by hand, listed by its path
    subprocess.run([str(service_repo.binaries.Git), "clone", "-q", str(upstream.repo), str(mine)], check=True)
    init = mine / "EXAMPLE" / "__init__.py"
    init.write_text("class EXAMPLE:\n    ALIASES = ('edited',)\n")  # its commit stays, so a reload keeps what runs
    upstream.commit("X = 2\n")
    entries, commit = [str(mine), upstream.spec], service_repo.head(mine)

    assert running("running", entries, init, commit=commit) == "EXAMPLE"
    assert running("edited", entries, init, commit=commit) == "edited"


def test_staged_reload_does_not_give_an_added_service_the_aliases_of_the_one_it_replaces(upstream, running, tmp_path):
    added = live_clone(upstream) / "HANDMADE" / "__init__.py"
    replaced = tmp_path / "local" / "HANDMADE" / "__init__.py"
    for init in (added, replaced):
        init.parent.mkdir(parents=True)
        init.write_text("class HANDMADE:\n    ALIASES = tuple(name for name in ['computed'])\n")
    upstream.commit("X = 2\n")

    assert running("running", [upstream.spec], replaced) == "running"
    assert running("running", [upstream.spec], added) == "HANDMADE"  # it may fail to import, and so keep running


def test_staged_discovery_leaves_out_a_service_removed_while_git_lists_the_files(upstream, monkeypatch):
    from downstream.downloader.core import services

    removed = live_clone(upstream) / "HANDMADE" / "__init__.py"
    removed.parent.mkdir()
    removed.touch()
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    real_git = service_repo._run_git

    def remove_then_list(args, **kwargs):
        removed.unlink(missing_ok=True)
        return real_git(args, **kwargs)

    monkeypatch.setattr(service_repo, "_run_git", remove_then_list)
    found = services.discover_candidate_service_paths([upstream.spec], data_dir=upstream.data, staged=staging.overrides)
    staging.cleanup()

    assert [path.parent.name for path in found] == ["EXAMPLE"]


def test_staged_discovery_works_beside_a_tracked_service_it_cannot_read(upstream):
    from downstream.downloader.core import services

    dest = live_clone(upstream)
    (dest / "HANDMADE").mkdir()
    (dest / "HANDMADE" / "__init__.py").touch()
    shutil.rmtree(dest / "EXAMPLE")
    (dest / "EXAMPLE").symlink_to("EXAMPLE")  # leads only to itself
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    found = services.discover_candidate_service_paths([upstream.spec], data_dir=upstream.data, staged=staging.overrides)
    staging.cleanup()

    assert sorted(path.parent.name for path in found) == ["EXAMPLE", "HANDMADE"]


@pytest.mark.parametrize("force", [False, True])
def test_staged_discovery_offers_the_services_promotion_keeps(upstream, tmp_path, force):
    from downstream.downloader.core import services

    local = tmp_path / "local"  # the first local dir holds the clones
    upstream.dest = local / "_repos" / upstream.dest.name
    upstream.commit("IGNORED/\n", ".gitignore")
    dest = live_clone(upstream)
    for root in (dest / "LOCAL", dest / "IGNORED", dest / "NESTED", local / "LOCAL"):
        root.mkdir()
        (root / "__init__.py").touch()
    git = str(service_repo.binaries.Git)
    subprocess.run([git, "init", "-q", str(dest / "NESTED")], check=True)  # a service cloned in by hand
    (dest / "HARDLINK").mkdir()
    (dest / "HARDLINK" / "__init__.py").hardlink_to(dest / "EXAMPLE" / "__init__.py")
    for name in ("EMPTY", "__pycache__", "_private"):
        (dest / name).mkdir()
    (dest / "__pycache__" / "__init__.py").touch()
    (dest / "_private" / "__init__.py").touch()
    (dest / "stray.py").touch()
    (upstream.repo / "EXAMPLE" / "__init__.py").unlink()
    for name in ("LOCAL", "NEW"):
        (upstream.repo / name).mkdir()
    (upstream.repo / "LOCAL" / "README").touch()  # beside the untracked __init__.py, so both stay
    upstream.commit("X = 1\n", "NEW/__init__.py")

    def discover(staged=None) -> list[Path]:
        return services.discover_candidate_service_paths([upstream.spec, str(local)], staged=staged)

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec, str(local)], force=force)
    [staged] = staging.repos
    kept = [dest / tag / "__init__.py" for tag in ("HARDLINK", "IGNORED", "LOCAL", "NESTED")]
    assert discover(staging.overrides) == [*kept, staged.path / "NEW" / "__init__.py"]
    staging.promote()
    staging.commit()
    staging.cleanup()
    assert discover() == [*kept, dest / "NEW" / "__init__.py"]


def test_staged_discovery_skips_hidden_and_linked_services(upstream, tmp_path):
    from downstream.downloader.core import services

    dest = live_clone(upstream)
    outside = tmp_path / "outside"
    for root in (outside, dest / ".hidden"):
        root.mkdir()
        (root / "__init__.py").touch()
    (dest / "LINK").symlink_to(outside, target_is_directory=True)
    (dest / "LINKED_INIT").mkdir()
    (dest / "LINKED_INIT" / "__init__.py").symlink_to(outside / "__init__.py")
    upstream.commit("X = 2\n")

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [staged] = staging.repos
    assert services.discover_candidate_service_paths(
        [upstream.spec], data_dir=upstream.data, staged=staging.overrides
    ) == [staged.path / "EXAMPLE" / "__init__.py"]
    staging.cleanup()


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize(
    ("tracked", "on_disk"),
    [
        ("FOO/__init__.py", "foo/__init__.py"),
        ("SVC/__INIT__.PY", "SVC/__init__.py"),
        ("CAF\u00c9/__init__.py", "CAFE\u0301/__init__.py"),
    ],
    ids=["folder_case", "file_case", "accent"],
)
def test_staged_discovery_skips_a_tracked_service_the_disk_names_differently(upstream, force, tracked, on_disk):
    from downstream.downloader.core import services

    (upstream.repo / tracked).parent.mkdir()
    upstream.commit("X = 1\n", tracked)
    dest = live_clone(upstream)
    (dest / tracked).parent.rename((dest / on_disk).parent)
    if not ((dest / tracked).exists() and (dest / on_disk).exists()):
        pytest.skip("on this disk the two names are different files")
    (upstream.repo / tracked).unlink()
    upstream.commit("X = 2\n")

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data, force=force)
    [staged] = staging.repos
    assert services.discover_candidate_service_paths(
        [upstream.spec], data_dir=upstream.data, staged=staging.overrides
    ) == [staged.path / "EXAMPLE" / "__init__.py"]
    staging.promote()
    staging.commit()
    staging.cleanup()
    assert not (dest / on_disk).exists()


def test_staged_discovery_skips_an_added_service_a_forced_promotion_removes(upstream):
    from downstream.downloader.core import services

    dest = live_clone(upstream)
    (dest / "ADDED").mkdir()
    (dest / "ADDED" / "__init__.py").touch()
    subprocess.run([str(service_repo.binaries.Git), "-C", str(dest), "add", "ADDED"], check=True)
    (dest / "EXAMPLE" / "__init__.py").unlink()  # still tracked, and put back by the promotion
    upstream.commit("X = 2\n")

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data, force=True)
    [staged] = staging.repos
    assert services.discover_candidate_service_paths(
        [upstream.spec], data_dir=upstream.data, staged=staging.overrides
    ) == [staged.path / "EXAMPLE" / "__init__.py"]
    staging.promote()
    staging.commit()
    staging.cleanup()
    assert not (dest / "ADDED").exists()


def test_staged_discovery_leaves_out_live_services_when_git_cannot_list_them(upstream, caplog):
    from downstream.downloader.core import services

    dest = live_clone(upstream)
    (dest / "LOCAL").mkdir()
    (dest / "LOCAL" / "__init__.py").touch()
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [staged] = staging.repos
    (dest / ".git" / "index").write_text("not an index")

    assert services.discover_candidate_service_paths(
        [upstream.spec], data_dir=upstream.data, staged=staging.overrides
    ) == [staged.path / "EXAMPLE" / "__init__.py"]
    assert "could not list the untracked services" in caplog.text
    staging.cleanup()


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("ignored", [False, True])
@pytest.mark.parametrize("replacement", ["package", "file", "link", "init_directory"])
def test_staged_reload_replaces_an_untracked_service_only_with_force(upstream, force, ignored, replacement):
    from downstream.downloader.core import services

    if ignored:
        upstream.commit("BOTH\n", ".gitignore")
    dest = live_clone(upstream)
    init = dest / "BOTH" / "__init__.py"
    init.parent.mkdir()
    local = "class BOTH:\n    ALIASES = ('local',)\n"
    init.write_text(local)
    before = git_out(dest, "for-each-ref"), git_out(dest, "ls-files", "--stage")
    (upstream.repo / ".gitignore").unlink(missing_ok=True)
    if replacement == "package":
        (upstream.repo / "BOTH").mkdir()
        upstream.commit("class BOTH:\n    ALIASES = ('upstream',)\n", "BOTH/__init__.py")
    elif replacement == "file":
        upstream.commit("now a file\n", "BOTH")
    elif replacement == "link":
        (upstream.repo / "BOTH").symlink_to("nowhere")
        upstream.commit("now a link\n", "README")
    else:
        (upstream.repo / "BOTH" / "__init__.py").mkdir(parents=True)
        upstream.commit("now a directory\n", "BOTH/__init__.py/README")
    directories = SimpleNamespace(services=[upstream.spec], data=upstream.data)

    def resolved(staged=None) -> list[str]:
        metadata = services.CandidateServiceMetadata.from_directories(directories, staged=staged)
        return [metadata.get_tag(name) for name in ("both", "upstream", "local")]

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data, force=force)
    theirs = ["BOTH", "BOTH", "local"] if replacement == "package" else ["both", "upstream", "local"]
    assert resolved(staging.overrides) == theirs
    if not force:
        with pytest.raises(service_repo.PromotionError) as refused:
            staging.promote()
        collision = "BOTH" if replacement in ("file", "link") else "BOTH/__init__.py"
        assert collision in str(refused.value)
        assert "move or rename" in str(refused.value).lower()
        assert "\n" not in str(refused.value)
        assert (git_out(dest, "for-each-ref"), git_out(dest, "ls-files", "--stage")) == before
        assert git_out(dest, "symbolic-ref", "HEAD").strip() == "refs/heads/main"
        assert not service_repo.stamp_for(dest).exists()
        assert init.read_text() == local
        staging.cleanup()
        assert init.read_text() == local
        assert resolved() == ["BOTH", "upstream", "BOTH"]  # the live clone is as it was
    else:
        staging.promote()
        staging.commit()
        staging.cleanup()
        assert resolved() == theirs


@pytest.mark.parametrize("name", ["local.py", "LOCAL.py"])
def test_promotion_checks_ignored_files_against_the_validated_commit(upstream, name):
    upstream.commit("*.py\n*.pyc\n", ".gitignore")
    dest = live_clone(upstream)
    staging = service_repo.StagedServiceRepos()
    (upstream.repo / ".gitignore").unlink()
    upstream.commit("upstream\n", "EXAMPLE/local.py")
    staging.stage([upstream.spec], data_dir=upstream.data)
    [staged] = staging.repos
    git_out(staged.path, "rm", "EXAMPLE/local.py")
    local = dest / "EXAMPLE" / name
    local.write_text("mine\n")
    if not (dest / "EXAMPLE" / "local.py").exists():
        staging.cleanup()
        pytest.skip("on this disk the two names are different files")
    with pytest.raises(service_repo.PromotionError, match=r"(?i)EXAMPLE/local\.py"):
        staging.promote()
    staging.cleanup()
    assert local.read_text() == "mine\n"

    local.rename(local.with_suffix(".pyc"))
    staging.stage([upstream.spec], data_dir=upstream.data)
    finish_reload(staging)
    assert local.read_text() == "upstream\n"
    assert local.with_suffix(".pyc").read_text() == "mine\n"


@pytest.mark.parametrize(
    ("tracked", "alias"),
    [("local.py", "alias.py"), ("local.py", "LOCAL.py"), ("Café.py", "Cafe\u0301.py"), ("straße.py", "strasse.py")],
)
def test_ignored_hard_link_does_not_block_an_unrelated_update(upstream, tracked, alias):
    upstream.commit("original\n", tracked)
    upstream.commit("*.py\n", ".gitignore")
    dest = live_clone(upstream)
    try:
        (dest / alias).hardlink_to(dest / tracked)
    except OSError as exc:
        pytest.skip(f"cannot create a distinct hard link on this disk: {exc.strerror}")
    new = upstream.commit("unrelated\n", "README")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    finish_reload(staging)
    assert service_repo.head(dest) == new
    assert (dest / alias).samefile(dest / tracked)


@pytest.mark.parametrize("replacement", ["package", "file", "link", "sibling"])
def test_reload_protects_an_ignored_service_inside_a_nested_repo(upstream, replacement):
    upstream.commit("LOCAL/\n" if replacement == "sibling" else "*.py\n", ".gitignore")
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    local = dest / "LOCAL"
    local.mkdir()
    git_out(local, "init", "-q")
    init = local / "__init__.py"
    init.write_text("mine\n")
    (upstream.repo / ".gitignore").unlink()
    incoming = upstream.repo / "LOCAL"
    if replacement == "file":
        upstream.commit("theirs\n", "LOCAL")
    elif replacement == "link":
        incoming.symlink_to("nowhere")
        upstream.commit("added link\n", "README")
    else:
        incoming.mkdir()
        upstream.commit("theirs\n", "LOCAL/extra.py" if replacement == "sibling" else "LOCAL/__init__.py")

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    if replacement == "sibling":
        finish_reload(staging)
        assert (local / "extra.py").read_text() == "theirs\n"
    else:
        with pytest.raises(service_repo.PromotionError) as refused:
            staging.promote()
        assert ("LOCAL/__init__.py" if replacement == "package" else "LOCAL") in str(refused.value)
        assert "move or rename" in str(refused.value).lower()
        staging.cleanup()
        assert service_repo.head(dest) == service_repo.head_of(dest, "@{u}") == old
    assert init.read_text() == "mine\n"
    assert (local / ".git").is_dir()


def test_reload_names_a_tracked_file_edited_after_fetch(upstream, monkeypatch):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    local = dest / "EXAMPLE" / "__init__.py"
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    run_git = service_repo._run_git

    def edit_after_fetch(args, **kwargs):
        result = run_git(args, **kwargs)
        if args[1:4] == ["-C", str(dest), "fetch"]:
            local.write_text("X = local\n")
        return result

    monkeypatch.setattr(service_repo, "_run_git", edit_after_fetch)
    with pytest.raises(service_repo.PromotionError) as refused:
        staging.promote()
    staging.cleanup()
    assert local.read_text() == "X = local\n"
    assert service_repo.head(dest) == service_repo.head_of(dest, "@{u}") == old
    assert not service_repo.stamp_for(dest).exists()
    message = str(refused.value)
    assert "EXAMPLE/__init__.py" in message
    assert "services_repo_force" in message and "discard" in message.lower()
    assert "\n" not in message


@pytest.mark.parametrize("ignore", [".git/info/exclude", "EXAMPLE/.gitignore"])
@pytest.mark.parametrize("link", [False, True])
def test_reload_keeps_ignored_files_created_after_fetch(upstream, monkeypatch, ignore, link):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    (dest / ignore).write_text("local.py\n")
    local = dest / "EXAMPLE" / "local.py"
    upstream.commit("theirs\n", "EXAMPLE/local.py")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    run_git = service_repo._run_git

    def write_after_fetch(args, **kwargs):
        result = run_git(args, **kwargs)
        if args[1:4] == ["-C", str(dest), "fetch"]:
            if link:
                local.symlink_to("missing")
            else:
                local.write_text("mine\n")
        return result

    monkeypatch.setattr(service_repo, "_run_git", write_after_fetch)
    with pytest.raises(service_repo.PromotionError, match=r"EXAMPLE/local\.py.*Move or rename"):
        staging.promote()
    staging.cleanup()
    assert service_repo.head(dest) == service_repo.head_of(dest, "@{u}") == old
    if link:
        assert local.readlink() == Path("missing")
    else:
        assert local.read_text() == "mine\n"


@pytest.mark.parametrize("detached", [False, True])
def test_promotion_and_rollback_keep_branch_and_tracking_settings(upstream, detached):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    git_out(dest, "branch", "-m", "custom/name")
    if detached:
        git_out(dest, "checkout", "-q", "--detach")
    new = upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    staging.promote()

    def assert_tracking(commit):
        assert service_repo.head(dest) == commit
        assert git_out(dest, "branch", "--show-current").strip() == ("" if detached else "custom/name")
        assert git_out(dest, "config", "branch.custom/name.remote").strip() == "origin"
        assert git_out(dest, "config", "branch.custom/name.merge").strip() == "refs/heads/main"
        assert service_repo.upstream_ref(dest) == (None if detached else "refs/remotes/origin/main")
        assert service_repo.head_of(dest, "origin/main") == (old if detached else commit)

    assert_tracking(new)
    staging.cleanup()
    assert_tracking(old)


def test_stage_new_spec_then_promote_pins_the_staged_commit(upstream, monkeypatch):
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [staged] = staging.repos
    assert not upstream.dest.exists()  # staging never creates the live clone
    assert staging.overrides == {upstream.dest.name: staged.path}
    assert (staged.path / "EXAMPLE" / "__init__.py").read_text() == "X = 1\n"

    upstream.commit("X = 2\n")  # upstream moves on after validation
    staging.promote()
    staging.commit()
    staging.cleanup()
    assert service_repo.head(upstream.dest) == staged.sha
    assert staging_dirs(upstream) == []

    # discovery after promotion keeps the staged commit: the fresh stamp skips the network
    monkeypatch.setattr(service_repo, "repos_base", lambda: upstream.base)
    assert service_repo.resolve_service_repo(upstream.spec) == upstream.dest
    assert (upstream.dest / "EXAMPLE" / "__init__.py").read_text() == "X = 1\n"


def test_stage_stale_clone_leaves_it_alone_until_promotion(upstream):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    (dest / "notes.txt").write_text("mine")  # untracked: must survive promotion
    new = upstream.commit("X = 2\n")

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [staged] = staging.repos
    assert staged.sha == new
    assert service_repo.head(dest) == old
    assert service_repo.upstream_ref(dest) == "refs/remotes/origin/main"
    assert not service_repo.stamp_for(dest).exists()

    upstream.commit("X = 3\n")
    staging.promote()
    assert not service_repo.stamp_for(dest).exists()  # stamped only once the reload commits
    staging.commit()
    staging.cleanup()
    assert service_repo.head(dest) == new
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = 2\n"
    assert (dest / "notes.txt").read_text() == "mine"
    assert service_repo.is_dirty(dest) is False  # the upstream ref moved with HEAD
    assert not service_repo.is_stale(service_repo.stamp_for(dest), service_repo.DEFAULT_TTL)
    assert staging_dirs(upstream) == []


def test_stage_skips_fresh_and_dirty_clones(upstream):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    upstream.commit("X = 2\n")
    service_repo.write_stamp(service_repo.stamp_for(dest))
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [pinned] = staging.repos
    assert (pinned.path, pinned.sha, pinned.live_head, pinned.stamp) == (dest, old, old, False)
    assert staging.overrides == {} and staging.root is None
    assert staging_dirs(upstream) == []

    service_repo.stamp_for(dest).unlink()
    (dest / "EXAMPLE" / "__init__.py").write_text("X = local\n")
    staging.stage([upstream.spec], data_dir=upstream.data)
    [pinned] = staging.repos
    assert (pinned.path, pinned.sha, pinned.live_head, pinned.stamp) == (dest, old, old, False)
    assert staging.overrides == {} and staging.root is None

    staging.stage([upstream.spec], data_dir=upstream.data, force=True)
    [staged] = staging.repos
    assert staged.force is True and staged.path != dest and staged.stamp is True
    staging.cleanup()
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = local\n"

    # services_repo_force promotion discards the local edit, as force_sync does
    staging.stage([upstream.spec], data_dir=upstream.data, force=True)
    staging.promote()
    staging.commit()
    staging.cleanup()
    assert service_repo.head(dest) == staged.sha
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = 2\n"


def test_cleanup_without_promotion_leaves_live_state_untouched(upstream):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec, "file:///nowhere/missing.git"], data_dir=upstream.data)
    assert len(staging.repos) == 1  # the failed clone is skipped, not left half-cloned
    staging.cleanup()
    assert service_repo.head(dest) == old
    assert not service_repo.stamp_for(dest).exists()
    assert staging_dirs(upstream) == []


def test_promotion_refuses_a_clone_dirtied_after_staging(upstream):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [staged] = staging.repos
    (dest / "EXAMPLE" / "__init__.py").write_text("X = local\n")

    with pytest.raises(service_repo.DirtyServiceRepo):
        service_repo.promote_staged_repo(staged)
    with pytest.raises(service_repo.PromotionError, match="local changes"):
        staging.promote()  # the reload fails instead of applying a config validated against another revision
    staging.cleanup()
    assert service_repo.head(dest) == old
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = local\n"
    assert not service_repo.stamp_for(dest).exists()


@pytest.mark.parametrize("tracked", [False, True])
@pytest.mark.parametrize("folder", ["EXTRA", "certs (old)", "[x]", "c++", "my_repos", "privatefolder", "user@host"])
def test_nested_repo_conflict_keeps_local_file_and_shows_only_safe_paths(upstream, monkeypatch, tracked, folder):
    url = "https://git.invalid/privatefolder/files/services.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    dest = upstream.base / service_repo.parse_spec(url)[2]
    path = f"{folder}/__init__.py"
    (upstream.repo / folder).mkdir(exist_ok=True)
    if tracked:
        upstream.commit("X = 'old'\n", path)
    service_repo.shallow_clone(url, None, dest)
    old = service_repo.head(dest)
    upstream.commit("X = 'new'\n", path)
    staging = service_repo.StagedServiceRepos()
    staging.stage([url], data_dir=upstream.data)
    run_git = service_repo._run_git

    def edit_after_fetch(args, **kwargs):
        result = run_git(args, **kwargs)
        if args[1:4] == ["-C", str(dest), "fetch"]:
            (dest / folder).mkdir(exist_ok=True)
            (dest / path).write_text("my edits\n")
        return result

    monkeypatch.setattr(service_repo, "_run_git", edit_after_fetch)
    with pytest.raises(service_repo.PromotionError) as failed:
        staging.promote()
    staging.cleanup()
    assert (dest / path).read_text() == "my edits\n"
    assert service_repo.head(dest) == service_repo.head_of(dest, "@{u}") == old
    message = str(failed.value)
    assert service_repo.HIDDEN_ADDRESS in message
    assert "git.invalid" not in message and "privatefolder" not in message and "user@host" not in message
    if folder not in ("privatefolder", "user@host"):
        assert path in message and "reload the configuration" in message
        assert ("Back up your edits" if tracked else "Move or rename") in message
    else:
        assert service_repo.HIDDEN_ERROR in message


@pytest.mark.parametrize("path", ["{clone}/key.txt", "/private/key.txt", "C:/private/key.txt", "SVC/key.txt"])
def test_conflict_path_hides_the_clone_name_and_absolute_paths(tmp_path, path):
    spec = "https://github.com/team/providers"
    dest = tmp_path / service_repo.parse_spec(spec)[2]
    staged = service_repo.StagedServiceRepo(spec=spec, dest=dest, path=tmp_path / "staged", sha="0" * 40)
    path = path.format(clone=dest.name)
    said = f"error: The following untracked working tree files would be overwritten by checkout:\n\t{path}\n"
    error = subprocess.CalledProcessError(1, ["git"], stderr=said.encode())
    message = service_repo._checkout_conflict(error, staged)
    assert message and (path in message) == (path == "SVC/key.txt")
    assert (message == service_repo.HIDDEN_ERROR) == (path != "SVC/key.txt")


def test_promotion_keeps_an_untracked_file_the_staged_commit_tracks(upstream):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    (dest / "notes.txt").write_text("mine")
    upstream.commit("theirs\n", "notes.txt")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)

    with pytest.raises(service_repo.PromotionError, match="notes.txt"):
        staging.promote()
    staging.cleanup()
    assert service_repo.head(dest) == old
    assert (dest / "notes.txt").read_text() == "mine"
    assert service_repo.is_dirty(dest) is False  # the upstream ref did not move either
    assert not service_repo.stamp_for(dest).exists()

    staging.stage([upstream.spec], data_dir=upstream.data, force=True)
    staging.promote()
    staging.commit()
    staging.cleanup()
    assert (dest / "notes.txt").read_text() == "theirs\n"


@pytest.fixture
def race_refresh(upstream, monkeypatch):
    """Give a competing refresh the chance to finish while the reload is paused."""
    settled = Event()
    lock = service_repo.exclusive_file_lock

    @contextmanager
    def observe_contention(path, **kwargs):
        with ExitStack() as stack:
            try:
                stack.enter_context(lock(path, timeout=0, **kwargs))
            except TimeoutError:
                settled.set()
                stack.enter_context(lock(path, **kwargs))
            yield

    with ThreadPoolExecutor(max_workers=1) as pool:

        def race(spec=upstream.spec):
            with monkeypatch.context() as patch:
                patch.setattr(service_repo, "exclusive_file_lock", observe_contention)
                pending = pool.submit(service_repo.refresh_repo, spec)
                pending.add_done_callback(lambda _: settled.set())
                assert settled.wait(timeout=10), "Refresh neither finished nor waited for the clone"
                return pending

        yield race


@pytest.mark.parametrize("case", ["checkout", "force", "pinned", "other"])
def test_promotion_excludes_refresh_after_reading_head(upstream, monkeypatch, race_refresh, case):
    from downstream.downloader.core.config import config

    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [upstream.spec])
    dest = live_clone(upstream)
    spec = upstream.spec
    refreshed = dest
    if case == "other":
        spec = "https://git.invalid/team/other.git"
        set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", spec)
        refreshed = service_repo.resolve_service_repo(spec)
        assert refreshed and refreshed != dest
    if case == "pinned":
        service_repo.write_stamp(service_repo.stamp_for(dest))
    staged = upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data, force=case == "force")
    newer = upstream.commit("X = 3\n")
    original_head = service_repo.head
    pending = None

    def pause_after_read(path):
        nonlocal pending
        revision = original_head(path)
        if path == dest:
            monkeypatch.setattr(service_repo, "head", original_head)
            pending = race_refresh(spec)
            if case == "other":
                assert pending.done()
            if case == "pinned":
                assert original_head(dest) == revision
        return revision

    monkeypatch.setattr(service_repo, "head", pause_after_read)
    finish_reload(staging)
    assert pending.result(timeout=10)[0] == refreshed
    assert service_repo.head(refreshed) == service_repo.head_of(refreshed, "@{u}") == newer
    if case == "other":
        assert service_repo.head(dest) == staged


def test_pinned_reload_needs_no_lock_file(upstream):
    dest = live_clone(upstream)
    service_repo.write_stamp(service_repo.stamp_for(dest))
    old = service_repo.head(dest)
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    assert [repo.path for repo in staging.repos] == [dest]
    lock = dest.with_name(f".lock-{dest.name}")
    lock.unlink(missing_ok=True)
    lock.mkdir()
    finish_reload(staging)
    assert service_repo.head(dest) == old


def test_promotion_explains_an_unavailable_lock(upstream):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    lock = dest.with_name(f".lock-{dest.name}")
    lock.unlink(missing_ok=True)
    lock.mkdir()
    with pytest.raises(service_repo.PromotionError, match="Check write access to the services folder") as failed:
        staging.promote()
    staging.cleanup()
    assert dest.name not in str(failed.value)
    assert service_repo.head(dest) == old


@pytest.mark.parametrize("new_clone", [False, True])
def test_rollback_keeps_completed_refresh(upstream, monkeypatch, new_clone):
    from downstream.downloader.core.config import config

    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [upstream.spec])
    if not new_clone:
        live_clone(upstream)
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    staging.promote()
    newer = upstream.commit("X = 3\n")
    dest, _ = service_repo.refresh_repo(upstream.spec)
    assert dest == upstream.dest
    assert service_repo.head(dest) == service_repo.head_of(dest, "@{u}") == newer
    staging.cleanup()
    assert service_repo.head(dest) == service_repo.head_of(dest, "@{u}") == newer


def test_rollback_keeps_a_newer_fetch(upstream):
    dest = live_clone(upstream)
    staged = upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    staging.promote()
    newer = upstream.commit("X = 3\n")
    git_out(dest, "fetch", "origin")
    staging.cleanup()
    assert service_repo.head(dest) == staged
    assert service_repo.head_of(dest, "@{u}") == newer


@pytest.mark.parametrize("new_clone", [False, True])
def test_rollback_excludes_refresh_after_reading_head(upstream, monkeypatch, race_refresh, new_clone):
    from downstream.downloader.core.config import config

    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [upstream.spec])
    if not new_clone:
        live_clone(upstream)
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    staging.promote()
    newer = upstream.commit("X = 3\n")
    last_guard = "head" if new_clone else "head_of"
    read = getattr(service_repo, last_guard)
    pending = []

    def pause_after_read(path, *ref):
        revision = read(path, *ref)
        if not pending and path == upstream.dest and ref != ("HEAD",):
            pending.append(None)
            pending[0] = race_refresh()
        return revision

    monkeypatch.setattr(service_repo, last_guard, pause_after_read)
    staging.cleanup()
    refreshed, _ = pending[0].result(timeout=20)
    if new_clone:
        assert refreshed is None and not upstream.dest.exists()
    else:
        assert refreshed == upstream.dest
        assert service_repo.head(refreshed) == service_repo.head_of(refreshed, "@{u}") == newer


def test_promotion_refuses_a_clone_whose_head_moved_after_staging(upstream):
    dest = live_clone(upstream)
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    newer = upstream.commit("X = 3\n")
    subprocess.run([str(service_repo.binaries.Git), "-C", str(dest), "pull", "-q", "--ff-only"], check=True)

    with pytest.raises(service_repo.PromotionError, match="changed"):
        staging.promote()
    staging.cleanup()
    assert service_repo.head(dest) == newer  # never rolled back to the older staged revision


def test_locked_index_hides_clone_on_update_and_restore_and_allows_retry(upstream, monkeypatch, caplog):
    url = "https://git.invalid/team/providers.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    dest = upstream.base / service_repo.parse_spec(url)[2]
    service_repo.shallow_clone(url, None, dest)
    old = service_repo.head(dest)
    newer = upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([url], data_dir=upstream.data, force=True)
    lock = dest / ".git/index.lock"
    lock.touch()
    with pytest.raises(service_repo.PromotionError) as failed:
        staging.promote()
    staging.cleanup()
    assert service_repo.head(dest) == service_repo.head_of(dest, "@{u}") == old
    assert lock.exists()
    lock.unlink()
    staging.stage([url], data_dir=upstream.data, force=True)
    finish_reload(staging)
    assert service_repo.head(dest) == service_repo.head_of(dest, "@{u}") == newer
    assert "could not restore service repo" in caplog.text
    for message in (str(failed.value), caplog.text):
        assert str(dest.parent) not in message and dest.name not in message
        assert "index" in message.lower() and "lock" in message.lower()
        assert "try again" in message.lower()


def test_failed_upstream_ref_update_puts_the_clone_head_back(upstream):
    """Checkout already moved HEAD when update-ref fails, and the caller never gets this clone's undo."""
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    old_upstream = service_repo.head_of(dest, "refs/remotes/origin/main")
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    lock = dest / ".git" / "refs" / "remotes" / "origin" / "main.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")  # another git process holds the upstream ref

    with pytest.raises(service_repo.PromotionError, match=r"^could not update service repo \(address hidden\): "):
        staging.promote()
    assert service_repo.head(dest) == old
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = 1\n"
    assert service_repo.head_of(dest, "refs/remotes/origin/main") == old_upstream
    lock.unlink()
    staging.cleanup()
    assert service_repo.head(dest) == old
    assert service_repo.is_dirty(dest) is False


def test_failed_or_uncommitted_promotion_puts_every_clone_back(upstream, tmp_path):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    old_upstream = service_repo.head_of(dest, "refs/remotes/origin/main")
    upstream.commit("X = 2\n")
    other_repo = tmp_path / "other.git"
    subprocess.run([str(service_repo.binaries.Git), "clone", "-q", upstream.spec, str(other_repo)], check=True)
    other_spec = f"file://{other_repo}"
    other_dest = upstream.base / service_repo.parse_spec(other_spec)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec, other_spec], data_dir=upstream.data)
    assert [s.dest for s in staging.repos] == [dest, other_dest]
    # the second repo fails: the first, already promoted, goes back
    staging.repos[1] = service_repo.StagedServiceRepo(spec=other_spec, dest=other_dest, path=tmp_path / "gone", sha="0")
    with pytest.raises(service_repo.PromotionError, match=r"^could not update service repo \(address hidden\): "):
        staging.promote()
    assert service_repo.head(dest) == old
    assert service_repo.head_of(dest, "refs/remotes/origin/main") == old_upstream
    assert not other_dest.exists()
    staging.cleanup()

    # promoted but never committed (the config was rejected): cleanup puts both back
    staging.stage([upstream.spec, other_spec], data_dir=upstream.data)
    staging.promote()
    assert other_dest.exists() and service_repo.head(dest) != old
    staging.cleanup()
    assert service_repo.head(dest) == old
    assert service_repo.head_of(dest, "refs/remotes/origin/main") == old_upstream
    assert service_repo.is_dirty(dest) is False
    assert not other_dest.exists()
    assert not service_repo.stamp_for(dest).exists() and not service_repo.stamp_for(other_dest).exists()
    assert staging_dirs(upstream) == []


def test_unchanged_stale_clone_validates_against_the_live_aliases(upstream, monkeypatch):
    """An expired stamp with no upstream change keeps the aliases the loaded service computed at import."""
    from downstream.downloader.core import services as services_mod

    dest = live_clone(upstream)
    loaded = dest / "EXAMPLE" / "__init__.py"  # declares no ALIASES that static extraction could read
    monkeypatch.setattr(services_mod, "SERVICES", [loaded])
    monkeypatch.setattr(services_mod, "MODULES", {"EXAMPLE": object()})
    monkeypatch.setattr(services_mod, "ALIASES", {"EXAMPLE": ("computed",)})
    monkeypatch.setattr(services_mod, "LOADED_COMMITS", {"EXAMPLE": service_repo.head(dest)})
    directories = SimpleNamespace(services=[upstream.spec], data=upstream.data)
    serve = {"server_accounts": {"computed": {"p1": "us"}}}

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [staged] = staging.repos
    assert staged.sha == staged.live_head
    assert staging.overrides == {}
    metadata = services_mod.CandidateServiceMetadata.for_server_accounts(directories, serve, staged=staging.overrides)
    assert metadata is not None and metadata.get_tag("computed") == "EXAMPLE"
    staging.promote()
    staging.commit()
    staging.cleanup()
    assert service_repo.head(dest) == staged.sha
    assert not service_repo.is_stale(service_repo.stamp_for(dest), service_repo.DEFAULT_TTL)


def test_stale_clone_that_cannot_be_staged_is_pinned(upstream, tmp_path):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    Path(upstream.spec.removeprefix("file://")).rename(tmp_path / "moved.git")  # the remote is unreachable

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [pinned] = staging.repos
    assert pinned.path == dest and pinned.sha == old
    assert staging.overrides == {}
    staging.promote()
    staging.commit()
    staging.cleanup()
    assert service_repo.head(dest) == old
    # stamped, so discovery after the reload keeps the validated copy instead of fetching again
    assert not service_repo.is_stale(service_repo.stamp_for(dest), service_repo.DEFAULT_TTL)


def test_stage_skips_a_spec_whose_clone_dir_name_is_not_a_plain_name(upstream):
    live_clone(upstream)
    staging = service_repo.StagedServiceRepos()
    staging.stage(["https://..", "https://."], data_dir=upstream.data)
    assert staging.repos == []
    assert service_repo.head(upstream.dest)  # the repos base and its clones are untouched


REFUSED, UNCHECKED = "does not descend", "could not check"


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(
        [str(service_repo.binaries.Git), "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def clone_state(dest: Path) -> tuple[str, ...]:
    """Everything a check could leave behind in the live clone: HEAD, refs, shallow boundary, fetch results, objects."""
    files = (dest / ".git" / name for name in ("HEAD", "shallow", "FETCH_HEAD"))
    return (
        git_out(dest, "for-each-ref"),
        git_out(dest, "count-objects", "-v"),
        *(f.read_text() if f.exists() else "" for f in files),
    )


def warnings_in(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "services" and r.levelname == "WARNING"]


def set_git_config(monkeypatch, folder: Path, key: str, value: str) -> None:
    cfg = folder / "gitconfig"
    subprocess.run([service_repo.binaries.Git, "config", "--file", cfg, key, value], check=True)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))


@pytest.fixture
def tagged_repo(upstream, monkeypatch):
    from downstream.downloader.core.config import config

    url = "https://git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [f"{url}@v2"])
    upstream.git("tag", "v1")
    upstream.commit("X = 2\n")
    upstream.git("tag", "v2")
    dest = service_repo.resolve_service_repo(f"{url}@v2")
    assert service_repo.head(dest) == service_repo.head(upstream.repo)
    return url, dest


def test_refresh_cannot_clone_a_missing_tag(upstream, monkeypatch):
    monkeypatch.setattr(service_repo, "repos_base", lambda: upstream.base)
    assert service_repo.refresh_repo(f"{upstream.spec}@missing") == (None, [])
    assert not upstream.dest.exists()


@pytest.mark.parametrize("via", ["cli", "force"])
@pytest.mark.parametrize("change", ["older", "lightweight", "annotated"])
def test_force_refresh_follows_the_upstream_tag(upstream, tagged_repo, caplog, monkeypatch, via, change):
    from click.testing import CliRunner

    from downstream.downloader.commands.util import util
    from downstream.downloader.core.config import config

    url, dest = tagged_repo
    if change == "older":
        spec = f"{url}@v1"
        expected = service_repo.head_of(upstream.repo, "v1")
    else:
        spec = f"{url}@v2"
        expected = upstream.commit("X = 3\n")
        annotate = ["-a", "-m", "release"] if change == "annotated" else []
        upstream.git("tag", "-f", *annotate, "v2")
    source = dest / "EXAMPLE" / "__init__.py"
    source.write_text("X = 'local'\n")
    if via == "cli":
        monkeypatch.setattr(config.directories, "services", [spec])
        caplog.set_level("INFO")
        assert CliRunner().invoke(util, ["refresh-services"]).exit_code == 0
        assert "!EXAMPLE ~EXAMPLE" in caplog.text
    else:
        assert service_repo.resolve_service_repo(spec, force=True, ttl=0) == dest
    assert service_repo.head(dest) == expected
    assert source.read_text() == git_out(upstream.repo, "show", f"{expected}:EXAMPLE/__init__.py")


@pytest.mark.parametrize("failure", ["deleted", "offline", "reset"])
def test_failed_tag_refresh_keeps_the_copy_and_reports_failure(upstream, tagged_repo, caplog, failure):
    from click.testing import CliRunner

    from downstream.downloader.commands.util import util
    from downstream.downloader.core import services

    url, dest = tagged_repo
    old = service_repo.head(dest)
    if failure == "deleted":
        upstream.git("tag", "-d", "v2")
    elif failure == "offline":
        upstream.repo.rename(upstream.repo.with_name("offline.git"))
    else:
        upstream.git("tag", "-f", "v2", "v1")
        (dest / ".git" / "index.lock").touch()
    caplog.clear()
    caplog.set_level("INFO")
    assert CliRunner().invoke(util, ["refresh-services"]).exit_code == 0
    assert "Up to date" not in caplog.text
    assert "DownStream could not refresh" in caplog.text and "try again" in caplog.text
    assert (
        "DownStream could not update git.invalid/o/svc. Check your connection and the repository address, "
        "branch or tag in directories.services, then try again."
    ) in caplog.messages
    [result] = services.refresh_and_reload()
    assert result["updated"] is False and result["changes"] == []
    assert service_repo.head_of(dest, "refs/tags/v2") == old
    assert service_repo.resolve_service_repo(f"{url}@v2", force=True, ttl=0) == dest
    assert service_repo.head(dest) == old
    for private in (url, dest.name, str(upstream.repo), "fatal:", "error:"):
        assert private not in caplog.text + str(result)


def test_failed_automatic_refresh_waits_for_the_ttl_but_manual_refresh_retries(upstream, tagged_repo):
    url, dest = tagged_repo
    spec = f"{url}@v2"
    old = service_repo.head(dest)
    service_repo.stamp_for(dest).unlink()
    upstream.git("tag", "-d", "v2")
    assert service_repo.resolve_service_repo(spec, force=True) == dest
    new = upstream.commit("X = 3\n")
    upstream.git("tag", "v2")
    assert service_repo.resolve_service_repo(spec, force=True) == dest
    assert service_repo.head(dest) == old
    assert service_repo.refresh_repo(spec) == (dest, ["~EXAMPLE"])
    assert service_repo.head(dest) == new


@pytest.mark.parametrize("ref", ["main", "v2"])
@pytest.mark.parametrize("failure", ["offline", "missing-git"])
@pytest.mark.parametrize("pending", [False, True], ids=["discovery", "apply-pending"])
def test_failed_automatic_refresh_keeps_services_available(upstream, monkeypatch, ref, failure, pending):
    from downstream.downloader.core import services
    from downstream.downloader.core.config import config

    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", "https://github.com/o/svc")
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [f"o/svc@{ref}"])
    monkeypatch.setattr(config, "services_repo_force", True)
    registry = ("SERVICES", "SHADOWED", "LOAD_ERRORS", "MODULES", "ALIASES", "LOADED_COMMITS")
    for name in (*registry, "PENDING", "PENDING_SINCE", "FOLDER_ERROR_RETRIES"):
        monkeypatch.setattr(services, name, type(getattr(services, name))())
    (upstream.repo / "EXAMPLE" / "__init__.py").unlink()
    (upstream.repo / "SAMPLE").mkdir()
    upstream.commit("class SAMPLE:\n    VERSION = 1\n", "SAMPLE/__init__.py")
    upstream.git("tag", "v2")
    try:
        assert services.reload_services(["SAMPLE"]) == []
        assert services.MODULES["SAMPLE"].VERSION == 1
        [init] = services.SERVICES
        if pending:
            upstream.commit("class SAMPLE:\n    VERSION = 22\n", "SAMPLE/__init__.py")
            upstream.git("tag", "-f", "v2")
            [result] = services.refresh_and_reload(busy={"SAMPLE"})
            assert result["deferred"] == ["SAMPLE"]
            assert services.MODULES["SAMPLE"].VERSION == 1
        stamp = service_repo.stamp_for(init.parent.parent)
        stamp.unlink()
        if failure == "offline":
            upstream.repo.rename(upstream.repo.with_name("offline.git"))
        else:
            monkeypatch.setattr(service_repo.binaries, "Git", None)
        if pending:
            assert services.apply_pending() == ["SAMPLE"]
            assert services.MODULES["SAMPLE"].VERSION == 22
        else:
            assert services.discover_services() == ([init], [])
        assert stamp.exists() == (failure == "offline")
    finally:
        config.directories.services = []
        services.reload_services(["SAMPLE"])


def test_forced_refresh_follows_a_named_branch_even_with_a_matching_tag(upstream, monkeypatch):
    monkeypatch.setattr(service_repo, "repos_base", lambda: upstream.base)
    upstream.git("tag", "main")
    spec = f"{upstream.spec}@main"
    dest = service_repo.resolve_service_repo(spec)
    new = upstream.commit("X = 2\n")
    assert service_repo.refresh_repo(spec) == (dest, ["~EXAMPLE"])
    assert service_repo.head(dest) == new
    assert git_out(dest, "symbolic-ref", "HEAD").strip() == "refs/heads/main"


def test_invalid_tag_cannot_fetch_every_tag(upstream, tagged_repo):
    url, dest = tagged_repo
    upstream.git("tag", "other")
    assert service_repo.refresh_repo(f"{url}@*") == (None, [])
    assert git_out(dest, "tag", "--list", "other") == ""


@pytest.mark.parametrize("suffix", ["@main", ""])
def test_switching_a_tag_checkout_to_a_branch_explains_recovery(upstream, tagged_repo, caplog, suffix):
    url, dest = tagged_repo
    old = service_repo.head(dest)
    upstream.commit("X = 3\n")
    assert service_repo.refresh_repo(url + suffix) == (None, [])
    assert service_repo.head(dest) == old
    assert "switched to a branch" in caplog.text and "move the clone folder aside" in caplog.text
    assert dest.name not in caplog.text and url not in caplog.text


def finish_reload(staging) -> None:
    staging.promote()
    staging.commit()
    staging.cleanup()


def assert_live_copy_stays(up, staging, before: tuple[str, ...], old: str) -> None:
    """The reload validates and keeps the live copy, nothing of the other one is left, and the next check waits."""
    dest = up.dest
    [pinned] = staging.repos
    assert (pinned.path, pinned.sha) == (dest, old)
    assert staging.overrides == {}  # validation reads the live copy
    assert list(staging.root.iterdir()) == []
    assert clone_state(dest) == before
    assert not service_repo.stamp_for(dest).exists()
    finish_reload(staging)
    assert service_repo.head(dest) == old
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = 'live'\n"
    assert clone_state(dest) == before
    assert service_repo.is_dirty(dest) is False
    assert staging_dirs(up) == []
    assert not service_repo.is_stale(service_repo.stamp_for(dest), service_repo.DEFAULT_TTL)


def rewrite_unrelated(up) -> None:
    up.git("checkout", "-q", "--orphan", "new")
    up.commit("X = 'rewritten'\n")
    up.git("branch", "-M", "new", "main")


def rewrite_last_commit(up) -> None:
    (up.repo / "EXAMPLE" / "__init__.py").write_text("X = 'rewritten'\n")
    up.git("commit", "-q", "--amend", "-am", "amended")
    up.commit("X = 'rewritten again'\n")


def rewrite_and_forget_the_live_commit(up) -> None:
    rewrite_last_commit(up)
    up.git("reflog", "expire", "--expire=now", "--all")
    up.git("gc", "-q", "--prune=now")


def go_back(up) -> None:
    up.git("reset", "-q", "--hard", "@~")


REWRITES = [rewrite_unrelated, rewrite_last_commit, rewrite_and_forget_the_live_commit, go_back]


@pytest.mark.parametrize("already_fetched", [False, True])
def test_daily_refresh_and_reload_keep_a_rewritten_repo(upstream, handmade, monkeypatch, caplog, already_fetched):
    from downstream.downloader.core import services

    dest = upstream.dest
    old = service_repo.head(dest)
    monkeypatch.setattr(services, "DIRTY_REPOS", [])
    (upstream.repo / "README").write_text("2\n")
    upstream.git("commit", "--amend", "-qam", "amended")
    if already_fetched:
        git_out(dest, "fetch", "origin")
        assert service_repo.head_of(dest, "@{u}") == service_repo.head(upstream.repo) != old
    else:
        git_out(dest, "config", "core.logAllRefUpdates", "false")

    for _ in range(2):
        caplog.clear()
        assert service_repo.resolve_service_repo(upstream.spec, ttl=0) == dest
        [warning] = warnings_in(caplog)
        assert "using existing copy" in warning
        assert REFUSED in warning and "services_repo_force" in warning and "discard local changes" in warning
        assert all(text not in warning for text in (upstream.spec, dest.name, "fatal:"))
        assert service_repo.head(dest) == old
        assert service_repo.head_of(dest, "@{u}") == old
        assert service_repo.is_dirty(dest) is False

    service_repo.stamp_for(dest).unlink()
    paths, _ = services.discover_services()
    assert handmade.init in paths
    services.check_load_errors("HANDMADE")
    caplog.clear()
    assert handmade.reload("v1") == ()
    [warning] = warnings_in(caplog)
    assert REFUSED in warning
    assert service_repo.head(dest) == old


def test_daily_refresh_reports_an_offline_repo_after_a_rewrite_was_fetched(upstream, caplog):
    dest = live_clone(upstream)
    live = service_repo.head(dest)
    rewrite_last_commit(upstream)
    git_out(dest, "fetch", "origin")
    fetched = service_repo.head(upstream.repo)
    assert service_repo.head_of(dest, "@{u}") == fetched != live
    upstream.repo.rename(upstream.repo.with_name("offline.git"))

    service_repo.pull(dest, service_repo.stamp_for(dest))

    [warning] = warnings_in(caplog)
    assert "could not update service repo" in warning and REFUSED not in warning
    assert service_repo.head_of(dest, "@{u}") == fetched
    assert service_repo.head(dest) == live
    assert service_repo.is_dirty(dest) is False


@pytest.mark.parametrize("commit", [False, True], ids=["edit", "commit"])
def test_daily_refresh_refuses_local_work_before_and_after_a_rewrite(upstream, monkeypatch, commit):
    monkeypatch.setattr(service_repo, "repos_base", lambda: upstream.base)
    upstream.commit("X = 'live'\n")
    dest = live_clone(upstream)
    source = dest / "EXAMPLE" / "__init__.py"
    source.write_text("X = 'mine'\n")
    if commit:
        upstream.git("-C", str(dest), "commit", "-qam", "mine")
    mine = service_repo.head(dest)

    for rewritten in (False, True):
        if rewritten:
            rewrite_last_commit(upstream)
            git_out(dest, "fetch", "origin")
        with pytest.raises(service_repo.DirtyServiceRepo):
            service_repo.resolve_service_repo(upstream.spec, ttl=0)
        assert service_repo.head(dest) == mine
        assert source.read_text() == "X = 'mine'\n"


@pytest.mark.parametrize("manual", [False, True])
def test_force_refresh_follows_a_rewrite_after_a_refused_pull(upstream, monkeypatch, manual):
    monkeypatch.setattr(service_repo, "repos_base", lambda: upstream.base)
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    rewrite_last_commit(upstream)
    service_repo.resolve_service_repo(upstream.spec, ttl=0)
    assert service_repo.head(dest) == old
    if manual:
        service_repo.refresh_repo(upstream.spec)
    else:
        service_repo.resolve_service_repo(upstream.spec, force=True, ttl=0)
    assert service_repo.head(dest) == service_repo.head(upstream.repo)


def test_daily_refresh_follows_the_configured_branch(upstream):
    dest = live_clone(upstream)
    git_out(dest, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/alias")
    git_out(dest, "fetch", "origin")
    expected = upstream.commit("X = 2\n")
    service_repo.pull(dest, service_repo.stamp_for(dest))
    assert service_repo.head_of(dest, "@{u}") == service_repo.head(dest) == expected


def test_daily_refresh_still_refuses_edits_when_the_clone_cannot_be_locked(upstream, monkeypatch, caplog):
    monkeypatch.setattr(service_repo, "repos_base", lambda: upstream.base)
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    upstream.commit("X = 2\n")
    dest.with_name(f".lock-{dest.name}").mkdir()

    assert service_repo.resolve_service_repo(upstream.spec, ttl=0) == dest
    [warning] = warnings_in(caplog)
    assert "could not lock" in warning and dest.name not in warning
    assert service_repo.head(dest) == old
    assert not service_repo.stamp_for(dest).exists()

    source = dest / "EXAMPLE" / "__init__.py"
    source.write_text("X = 'mine'\n")
    with pytest.raises(service_repo.DirtyServiceRepo):
        service_repo.resolve_service_repo(upstream.spec, ttl=0)
    assert source.read_text() == "X = 'mine'\n"


def test_force_refresh_reports_a_lock_failure_and_retries(upstream, handmade, caplog):
    from downstream.downloader.core import services

    dest = upstream.dest
    old = service_repo.head(dest)
    new = upstream.commit("2\n", "README")
    stamp = service_repo.stamp_for(dest)
    stamp.unlink(missing_ok=True)
    lock = dest.with_name(f".lock-{dest.name}")
    lock.unlink(missing_ok=True)
    lock.mkdir()

    [failed] = services.refresh_and_reload()
    assert failed["updated"] is False and failed["changes"] == []
    [message] = failed["folder_errors"]
    assert "DownStream could not lock" in message and "Check write access" in message
    with pytest.raises(OSError) as exc:
        service_repo.resolve_service_repo(upstream.spec, force=True, ttl=0)
    assert str(exc.value) == message
    assert all(text not in message + caplog.text for text in (upstream.spec, dest.name, str(dest.parent)))
    assert service_repo.head(dest) == old and not stamp.exists()

    lock.rmdir()
    [recovered] = services.refresh_and_reload()
    assert recovered["updated"] and recovered["folder_errors"] == []
    assert service_repo.head(dest) == new and stamp.exists()


@pytest.mark.parametrize("pause_before", ["update-ref", "reset"])
def test_daily_refresh_and_force_refresh_take_turns_on_the_same_clone(upstream, monkeypatch, pause_before):
    monkeypatch.setattr(service_repo, "repos_base", lambda: upstream.base)
    dest = live_clone(upstream)
    if pause_before == "update-ref":
        git_out(dest, "config", "core.logAllRefUpdates", "false")
    rewrite_last_commit(upstream)
    newer = service_repo.head(upstream.repo)
    run = service_repo._run_git
    paused = Barrier(2, timeout=10)
    finished = Event()
    counter = Lock()
    active = peak = 0

    def overlap(args, **kwargs):
        nonlocal active, peak
        if args[3] not in ("pull", "update-ref", "fetch", "reset"):
            return run(args, **kwargs)
        with counter:
            active += 1
            peak = max(peak, active)
        try:
            if args[3] == pause_before:
                paused.wait()
                finished.wait(timeout=1)
            return run(args, **kwargs)
        finally:
            with counter:
                active -= 1

    def daily():
        assert service_repo.resolve_service_repo(upstream.spec, ttl=0) == dest

    def forced():
        service_repo.refresh_repo(upstream.spec)

    first, second = (daily, forced) if pause_before == "update-ref" else (forced, daily)
    monkeypatch.setattr(service_repo, "_run_git", overlap)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(first)
        paused.wait()
        second()
        finished.set()
        pending.result()

    assert service_repo.head_of(dest, "@{u}") == service_repo.head(dest) == newer
    assert peak == 1
    daily()


@pytest.mark.parametrize("rewrite", REWRITES)
def test_rewritten_upstream_keeps_the_live_copy(upstream, caplog, rewrite):
    """#244: without force, a reload refuses an upstream commit that does not descend from the live one."""
    old = upstream.commit("X = 'live'\n")
    dest = live_clone(upstream)
    rewrite(upstream)
    if rewrite is rewrite_and_forget_the_live_commit:
        with pytest.raises(subprocess.CalledProcessError):
            git_out(upstream.repo, "cat-file", "-e", old)
    before = clone_state(dest)

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [warning] = warnings_in(caplog)
    assert REFUSED in warning and f"EXAMPLE (at {old[:12]})" in warning and "services_repo_force" in warning
    assert dest.name not in warning
    assert_live_copy_stays(upstream, staging, before, old)

    caplog.clear()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [pinned] = staging.repos
    assert (pinned.path, pinned.stamp) == (dest, False)
    assert staging.overrides == {} and staging.root is None and warnings_in(caplog) == []


@pytest.mark.parametrize("rewrite", REWRITES)
def test_force_still_moves_to_a_rewritten_upstream(upstream, caplog, rewrite):
    upstream.commit("X = 'live'\n")
    dest = live_clone(upstream)
    rewrite(upstream)
    new = service_repo.head(upstream.repo)
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data, force=True)
    assert staging.overrides == {dest.name: staging.repos[0].path}
    finish_reload(staging)
    assert service_repo.head(dest) == new
    assert warnings_in(caplog) == []


def test_a_local_commit_on_a_detached_head_is_not_dropped(upstream, caplog):
    """A detached HEAD has no upstream branch, so the dirty check cannot see a commit made on it."""
    dest = live_clone(upstream)
    git_out(dest, "checkout", "-q", "--detach")
    (dest / "EXAMPLE" / "__init__.py").write_text("X = 'live'\n")
    git_out(dest, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qam", "mine")
    mine = service_repo.head(dest)
    upstream.commit("X = 2\n")
    before = clone_state(dest)

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [warning] = warnings_in(caplog)
    assert REFUSED in warning
    assert_live_copy_stays(upstream, staging, before, mine)


def test_local_edits_are_kept_when_upstream_is_rewritten(upstream, caplog):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    (dest / "EXAMPLE" / "__init__.py").write_text("X = 'mine'\n")
    rewrite_unrelated(upstream)
    before = clone_state(dest)
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [pinned] = staging.repos
    assert (pinned.path, pinned.sha, pinned.stamp) == (dest, old, False)
    assert staging.overrides == {} and staging.root is None and staging_dirs(upstream) == []
    assert clone_state(dest) == before
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = 'mine'\n"
    assert warnings_in(caplog) == []


def add_many(up) -> None:
    """300 commits at once, more than any depth a check would guess."""
    stream = "".join(
        f"commit refs/heads/main\ncommitter t <t@t> {1_700_000_000 + n} +0000\ndata 1\n{n % 10}\n"
        + ("from refs/heads/main^0\n" if n == 0 else "")
        + f"M 644 inline COUNT\ndata {len(str(n))}\n{n}\n"
        for n in range(300)
    )
    subprocess.run(
        [str(service_repo.binaries.Git), "fast-import", "--quiet"], cwd=up.repo, input=stream.encode(), check=True
    )
    up.git("reset", "-q", "--hard")


def merge_the_live_commit(up) -> None:
    """The live commit is only the second parent of a merge, beside a longer first-parent line."""
    up.git("checkout", "-q", "-b", "long", "@~")
    up.commit("1\n", "A")
    up.commit("2\n", "A")
    up.git("merge", "-q", "--no-edit", "main")
    up.git("branch", "-M", "long", "main")
    up.commit("3\n", "A")


def tag_like_the_branch(up) -> None:
    up.git("tag", "main", "@~")
    up.commit("1\n", "A")


def detach_live_head(up) -> None:
    git_out(up.dest, "checkout", "-q", "--detach")
    add_many(up)


@pytest.mark.parametrize("protocol", ["0", "2"])
@pytest.mark.parametrize("advance", [add_many, merge_the_live_commit, tag_like_the_branch, detach_live_head])
def test_upstream_ahead_of_the_live_commit_is_adopted(upstream, caplog, monkeypatch, advance, protocol):
    """Shallow history never hides that upstream moved forward, also when it moves again during the check.

    With protocol 0 a server refuses to send a commit asked for by its hash, unless a branch is at it.
    """
    set_git_config(monkeypatch, upstream.repo.parent, "protocol.version", protocol)
    upstream.commit("X = 'live'\n")
    dest = live_clone(upstream)
    advance(upstream)
    new = service_repo.head(upstream.repo)
    real_clone = service_repo.shallow_clone

    def clone_then_upstream_moves(*args) -> None:
        real_clone(*args)
        upstream.commit("later\n", "LATER")

    monkeypatch.setattr(service_repo, "shallow_clone", clone_then_upstream_moves)
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [staged] = staging.repos
    assert staged.sha == new and staging.overrides == {dest.name: staged.path}
    assert list(staging.root.iterdir()) == [staged.path]
    assert git_out(staged.path, "rev-list", "--count", "--all") == "1\n"  # neither clone got the history
    finish_reload(staging)
    assert service_repo.head(dest) == new
    assert git_out(dest, "rev-list", "--count", "HEAD") == "1\n"
    assert not service_repo.is_stale(service_repo.stamp_for(dest), service_repo.DEFAULT_TTL)
    assert warnings_in(caplog) == []


@pytest.mark.parametrize("annotate", [[], ["-a", "-m", "v1"]], ids=["lightweight", "annotated"])
def test_a_spec_pinned_to_a_tag_follows_the_tag_forward_only(upstream, caplog, monkeypatch, annotate):
    url = "https://git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    dest = upstream.base / service_repo.parse_spec(f"{url}@v1")[2]

    def move_tag(text: str, *checkout: str) -> str:
        """Tag a new commit on a branch that the default one, checked out again afterwards, does not contain."""
        upstream.git("checkout", "-q", *checkout)
        commit = upstream.commit(text)
        upstream.git("tag", "-f", *annotate, "v1")
        upstream.git("checkout", "-q", "main")
        return commit

    def reload() -> str:
        service_repo.stamp_for(dest).unlink(missing_ok=True)
        staging = service_repo.StagedServiceRepos()
        staging.stage([f"{url}@v1"], data_dir=upstream.data)
        assert staging.repos
        finish_reload(staging)
        return service_repo.head(dest)

    old = move_tag("X = 'live'\n", "-b", "release")
    service_repo.shallow_clone(url, "v1", dest)
    assert reload() == old  # the tag did not move
    new = move_tag("X = 2\n", "release")
    assert reload() == new
    assert warnings_in(caplog) == []
    move_tag("X = 'rewritten'\n", "--orphan", "other")
    assert reload() == new
    [warning] = warnings_in(caplog)
    assert REFUSED in warning


def test_unchanged_upstream_is_not_checked(upstream, caplog, monkeypatch):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    real_git, commands = service_repo._run_git, []

    def record(args, **kwargs):
        commands.append(args)
        return real_git(args, **kwargs)

    staging = service_repo.StagedServiceRepos()
    with monkeypatch.context() as patched:
        patched.setattr(service_repo, "_run_git", record)
        staging.stage([upstream.spec], data_dir=upstream.data)
    assert commands and not any("fetch" in args for args in commands)
    assert staging.overrides == {}
    finish_reload(staging)
    assert service_repo.head(dest) == old
    assert not service_repo.is_stale(service_repo.stamp_for(dest), service_repo.DEFAULT_TTL)
    assert warnings_in(caplog) == []


def drop_the_network(up) -> None:
    up.repo.rename(up.repo.with_name("gone"))


def break_part_way(up) -> None:
    """The server still has its newest commit, and fails while it sends the older ones."""
    blob = git_out(up.repo, "rev-parse", "@~:BETWEEN").strip()
    (up.repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()


def cut_the_history(up) -> None:
    """The upstream is itself a shallow clone, so it cannot show what came before."""
    full = up.repo.with_name("full")
    up.repo.rename(full)
    git_out(full, "clone", "-q", "--depth", "1", f"file://{full}", str(up.repo))


@pytest.mark.parametrize("fault", [drop_the_network, break_part_way, cut_the_history, rewrite_unrelated])
def test_a_check_that_cannot_finish_keeps_the_live_copy(upstream, caplog, monkeypatch, fault):
    """The upstream moved forward, but the history that proves it cannot be read. That is not a rewrite."""
    old = upstream.commit("X = 'live'\n")
    dest = live_clone(upstream)
    upstream.commit("1\n", "BETWEEN")
    upstream.commit("X = 2\n")
    real_clone = service_repo.shallow_clone
    monkeypatch.setattr(service_repo, "shallow_clone", lambda *args: (real_clone(*args), fault(upstream)))
    before = clone_state(dest)

    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [warning] = warnings_in(caplog)
    assert UNCHECKED in warning and f"EXAMPLE (at {old[:12]})" in warning and dest.name not in warning
    assert REFUSED not in warning and "services_repo_force" not in warning
    assert_live_copy_stays(upstream, staging, before, old)


def test_a_check_with_no_room_for_the_history_keeps_the_live_copy(upstream, caplog, monkeypatch):
    old = upstream.commit("X = 'live'\n")
    dest = live_clone(upstream)
    upstream.commit("X = 2\n")
    before = clone_state(dest)

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device", str(dest))

    monkeypatch.setattr(service_repo.tempfile, "TemporaryDirectory", full)
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [warning] = warnings_in(caplog)
    assert UNCHECKED in warning and str(dest) not in warning
    assert_live_copy_stays(upstream, staging, before, old)


@pytest.mark.parametrize(
    "url",
    [
        "https://bob:hunter2@git.invalid/o/svc.git",
        "https://bob:hun@ter2@git.invalid/o/svc.git",
        "https://git.invalid/o/svc.git?private_token=hunter2",
        "https://git.invalid/o/svc.git?k=hunter2",
        # an @ or a quote in the query, which the clone folder's name keeps
        "https://git.invalid/o/svc.git?mail=u@d.test&k=hunter2",
        "https://git.invalid/o/svc.git?k=a@hunter2",
        'https://git.invalid/o/svc.git?k=a"hunter2',
        # the addresses #244 was parked for; the fifth, in DownStream's own folder, is in test_service_repo_credentials.py
        'https://git.invalid/o/svc.git?k=a"b@hunter2',
        "https://git.invalid/o/svc.git;jsessionid=hunter2",
        "ssh://hunter2?tail@git.invalid/o/svc.git",
        "file:///srv/my repos/my svc.git",
    ],
)
@pytest.mark.parametrize("fails", [False, True])
def test_the_new_warnings_hide_the_credentials_of_the_url(upstream, caplog, monkeypatch, url, fails):
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    spec = f"{url}@main" if url.startswith("https://") else url  # the other two can't name a branch
    dest = upstream.base / service_repo.parse_spec(spec)[2]
    service_repo.shallow_clone(url, service_repo.parse_spec(spec)[1], dest)
    old = service_repo.head(dest)
    rewrite_unrelated(upstream)
    real_git = service_repo._run_git

    def git_fails_with_the_url(args, **kwargs):
        if fails and "fetch" in args:
            raise subprocess.CalledProcessError(128, args, stderr=f"fatal: unable to access '{url}/'".encode())
        return real_git(args, **kwargs)

    monkeypatch.setattr(service_repo, "_run_git", git_fails_with_the_url)
    staging = service_repo.StagedServiceRepos()
    staging.stage([spec], data_dir=upstream.data)
    finish_reload(staging)
    assert service_repo.head(dest) == old
    [warning] = warnings_in(caplog)
    assert (UNCHECKED if fails else REFUSED) in warning and f"EXAMPLE (at {old[:12]})" in warning
    assert not any(part in warning for part in (url, dest.name, "git.invalid", "svc"))
    assert not any(secret in caplog.text for secret in ("hunter2", "ter2", "bob"))


def test_promotion_uses_the_checked_commit_whatever_moves_after_staging(upstream):
    dest = live_clone(upstream)
    checked = upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    [staged] = staging.repos
    rewrite_unrelated(upstream)
    (staged.path / "EXAMPLE" / "__init__.py").write_text("X = 'swapped'\n")
    git_out(
        staged.path, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qam", "x"
    )
    assert service_repo.head(staged.path) != checked
    finish_reload(staging)
    assert service_repo.head(dest) == checked
    assert (dest / "EXAMPLE" / "__init__.py").read_text() == "X = 2\n"


@pytest.mark.parametrize("pinned", [False, True])
def test_reload_imports_checked_revision_before_refresh(upstream, handmade, monkeypatch, race_refresh, pinned):
    from downstream.downloader.core import services

    (upstream.repo / "HANDMADE").mkdir()
    path = "HANDMADE/__init__.py"
    checked = upstream.commit("class HANDMADE:\n    ALIASES = ('checked',)\n", path)
    if pinned:
        assert service_repo.refresh_repo(upstream.spec)[0] == upstream.dest
    commit = service_repo.StagedServiceRepos.commit
    pending = None

    def refresh_before_import(staging):
        nonlocal pending
        commit(staging)
        assert service_repo.head(upstream.dest) == checked
        upstream.commit("class HANDMADE:\n    ALIASES = ('unchecked',)\n", path)
        pending = race_refresh()

    monkeypatch.setattr(service_repo.StagedServiceRepos, "commit", refresh_before_import)
    assert handmade.reload("checked", force=True, stale=not pinned) == ("HANDMADE",)
    assert pending.result(timeout=10)[0] == upstream.dest
    assert service_repo.head(upstream.dest) == service_repo.head(upstream.repo) != checked
    assert services.MODULES["HANDMADE"].ALIASES == ("checked",)
    assert services.LOADED_COMMITS["HANDMADE"] == checked


def test_reload_never_checks_or_imports_a_rewritten_upstream(upstream, handmade, caplog, tmp_path):
    from downstream.downloader.core import services
    from downstream.downloader.core.engine import EngineError

    old = service_repo.head(upstream.dest)
    imported = tmp_path / "imported"
    upstream.git("checkout", "-q", "--orphan", "new")
    (upstream.repo / "ROGUE").mkdir()
    upstream.commit(
        f"open({str(imported)!r}, 'w').close()\nclass ROGUE:\n    ALIASES = ('rogue',)\n", "ROGUE/__init__.py"
    )
    upstream.git("branch", "-M", "new", "main")

    # only the rejected commit has this alias: had the check read it, the message would name credentials.ROGUE
    with pytest.raises(EngineError, match=r"credentials\.rogue"):
        handmade.reload("rogue")
    assert not service_repo.stamp_for(upstream.dest).exists()
    assert handmade.reload("v1") == ()
    assert service_repo.head(upstream.dest) == old
    assert "ROGUE" not in services.MODULES and not imported.exists()
    assert [REFUSED in w for w in warnings_in(caplog)] == [True, True]
    assert not service_repo.is_stale(service_repo.stamp_for(upstream.dest), service_repo.DEFAULT_TTL)
    assert not list(upstream.dest.parent.glob(f"{service_repo.STAGING_PREFIX}*"))


@pytest.mark.parametrize("case", ["fresh", "fetch_failed", "rewritten", "dirty"])
def test_reload_refuses_when_refresh_moves_an_unpromoted_live_repo(upstream, handmade, monkeypatch, tmp_path, case):
    import downstream.services as services_pkg
    from downstream.downloader.core import config as config_module
    from downstream.downloader.core import services
    from downstream.downloader.core.engine import EngineError
    from downstream.downloader.core.remote_protocol import APIErrorCode

    dest = upstream.dest
    stamp = service_repo.stamp_for(dest)
    old = service_repo.head(dest)
    running = services.MODULES["HANDMADE"]
    imported = tmp_path / "rogue_imported"
    rogue_code = f"open({str(imported)!r}, 'w').close()\nclass ROGUE:\n    ALIASES = ('rogue',)\n"
    if case == "rewritten":
        upstream.git("checkout", "-q", "--orphan", "new")
        (upstream.repo / "ROGUE").mkdir()
        new = upstream.commit(rogue_code, "ROGUE/__init__.py")
        upstream.git("branch", "-M", "new", "main")
    else:
        (upstream.repo / "ROGUE").mkdir()
        new = upstream.commit(rogue_code, "ROGUE/__init__.py")
    assert new != old

    offline = upstream.repo.with_name("offline.git")
    if case == "fresh":
        service_repo.write_stamp(stamp)
    elif case == "dirty":
        (dest / "README").write_text("local edit\n")
    elif case == "fetch_failed":
        upstream.repo.rename(offline)

    checked, refreshed = Event(), Event()
    real_for_accounts = services.CandidateServiceMetadata.for_server_accounts

    def check_then_wait_for_refresh(cls, *args, **kwargs):
        result = real_for_accounts(*args, **kwargs)
        if case == "fetch_failed" and offline.exists():
            offline.rename(upstream.repo)
        checked.set()
        assert refreshed.wait(timeout=10), "refresh did not finish"
        return result

    monkeypatch.setattr(
        services.CandidateServiceMetadata, "for_server_accounts", classmethod(check_then_wait_for_refresh)
    )
    before_serve = dict(config_module.config.serve or {})

    def run_refresh() -> tuple[Path | None, list[str]]:
        try:
            assert checked.wait(timeout=10), "reload did not reach check"
            return service_repo.refresh_repo(upstream.spec)
        finally:
            refreshed.set()

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(run_refresh)
            with pytest.raises(EngineError) as failed:
                handmade.reload("v1", stale=case != "fresh")
            refreshed_dest, changes = pending.result()

        assert refreshed_dest == dest and "+ROGUE" in changes
        assert failed.value.code == APIErrorCode.CONFLICT
        assert "could not update service repo" in failed.value.message
        assert "it changed while the reload ran. Reload the configuration again." in failed.value.message
        assert service_repo.head(dest) == new
        assert services.MODULES["HANDMADE"] is running
        assert services.ALIASES["HANDMADE"] == ("v1",)
        assert services.LOADED_COMMITS["HANDMADE"] == old
        assert "ROGUE" not in services.MODULES and not imported.exists()
        assert dict(config_module.config.serve or {}) == before_serve
        assert not list(dest.parent.glob(f"{service_repo.STAGING_PREFIX}*"))
    finally:
        if offline.exists() and not upstream.repo.exists():
            offline.rename(upstream.repo)
        sys.modules.pop("downstream.services.ROGUE", None)
        if hasattr(services_pkg, "ROGUE"):
            delattr(services_pkg, "ROGUE")


@pytest.mark.parametrize("case", ["fresh", "fetch_failed", "rewritten", "dirty"])
def test_reload_keeps_unpromoted_live_repo_when_nothing_moves(upstream, handmade, monkeypatch, case):
    from downstream.downloader.core import services

    monkeypatch.setattr(services, "DIRTY_REPOS", [])
    dest = upstream.dest
    stamp = service_repo.stamp_for(dest)
    old = service_repo.head(dest)
    running = services.MODULES["HANDMADE"]
    offline = upstream.repo.with_name("offline.git")

    if case == "fresh":
        stamp.write_text(str(time.time() - 3600))
        stamp_before = stamp.read_text()
        upstream.commit("2\n", "README")
    elif case == "dirty":
        (dest / "README").write_text("local edit\n")
        upstream.commit("2\n", "README")
    elif case == "rewritten":
        upstream.git("checkout", "-q", "--orphan", "new")
        upstream.commit("rewritten\n", "README")
        upstream.git("branch", "-M", "new", "main")
    elif case == "fetch_failed":
        upstream.repo.rename(offline)

    try:
        changed = handmade.reload("v1", stale=case != "fresh")
        assert service_repo.head(dest) == old
        if case == "dirty":
            assert changed == ("HANDMADE",)
            assert services.DIRTY_REPOS == [service_repo.shown_address(upstream.spec)]
            assert not stamp.exists()
        else:
            assert changed == ()
            assert services.MODULES["HANDMADE"] is running
            assert services.ALIASES["HANDMADE"] == ("v1",)
            assert services.LOADED_COMMITS["HANDMADE"] == old
            if case == "fresh":
                assert stamp.read_text() == stamp_before
            else:
                assert not service_repo.is_stale(stamp, service_repo.DEFAULT_TTL)
        assert not list(dest.parent.glob(f"{service_repo.STAGING_PREFIX}*"))
    finally:
        if offline.exists() and not upstream.repo.exists():
            offline.rename(upstream.repo)


@pytest.mark.parametrize("case", ["fresh", "fetch_failed", "rewritten", "dirty"])
def test_promotion_rolls_back_earlier_repo_when_unpromoted_live_repo_moved(upstream, tmp_path, case):
    dest1 = live_clone(upstream)
    old1 = service_repo.head(dest1)
    old1_upstream = service_repo.head_of(dest1, "refs/remotes/origin/main")
    upstream.commit("X = 2\n")

    other_repo = tmp_path / "other.git"
    subprocess.run([str(service_repo.binaries.Git), "clone", "-q", upstream.spec, str(other_repo)], check=True)
    other_spec = f"file://{other_repo}"
    dest2 = upstream.base / service_repo.parse_spec(other_spec)[2]
    service_repo.shallow_clone(other_spec, None, dest2)
    old2 = service_repo.head(dest2)
    stamp2 = service_repo.stamp_for(dest2)

    if case == "rewritten":
        git_out(other_repo, "checkout", "-q", "--orphan", "new")
        (other_repo / "EXAMPLE" / "__init__.py").write_text("X = 'rewritten'\n")
        git_out(other_repo, "add", "-A")
        git_out(
            other_repo, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qm", "rw"
        )
        git_out(other_repo, "branch", "-M", "new", "main")
    else:
        (other_repo / "EXAMPLE" / "__init__.py").write_text("X = 3\n")
        git_out(
            other_repo,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qam",
            "new",
        )
    new2 = service_repo.head(other_repo)
    assert new2 != old2

    offline = tmp_path / "other-offline.git"
    if case == "fresh":
        service_repo.write_stamp(stamp2)
    elif case == "dirty":
        (dest2 / "EXAMPLE" / "__init__.py").write_text("X = 'local'\n")
    elif case == "fetch_failed":
        other_repo.rename(offline)

    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage([upstream.spec, other_spec], data_dir=upstream.data)
        if case == "fetch_failed":
            offline.rename(other_repo)
        assert service_repo.force_sync(dest2, stamp2) is True
        assert service_repo.head(dest2) == new2

        with pytest.raises(
            service_repo.PromotionError, match=r"it changed while the reload ran\. Reload the configuration again\."
        ):
            staging.promote()
        assert service_repo.head(dest1) == old1
        assert service_repo.head_of(dest1, "refs/remotes/origin/main") == old1_upstream
        assert service_repo.is_dirty(dest1) is False
        assert not service_repo.stamp_for(dest1).exists()
        assert service_repo.head(dest2) == new2
    finally:
        if offline.exists() and not other_repo.exists():
            offline.rename(other_repo)
        staging.cleanup()
    assert staging_dirs(upstream) == []


@pytest.mark.parametrize("case", ["dirty", "fresh"])
def test_reload_refuses_when_refresh_resets_dirty_pinned_clone_to_same_head(upstream, handmade, monkeypatch, case):
    from downstream.downloader.core import config as config_module
    from downstream.downloader.core import services
    from downstream.downloader.core.engine import EngineError
    from downstream.downloader.core.remote_protocol import APIErrorCode

    dest = upstream.dest
    stamp = service_repo.stamp_for(dest)
    loaded_commit = services.LOADED_COMMITS["HANDMADE"]
    running = services.MODULES["HANDMADE"]
    (upstream.repo / "HANDMADE").mkdir()
    upstream.commit("class HANDMADE:\n    ALIASES = ('v1',)\n", "HANDMADE/__init__.py")
    handmade.init.unlink()
    refreshed_init, _ = service_repo.refresh_repo(upstream.spec)
    assert refreshed_init == dest

    old = service_repo.head(dest)
    assert old != loaded_commit
    handmade.init.write_text("class HANDMADE:\n    ALIASES = ('v1', 'dirty')\n")
    if case == "fresh":
        service_repo.write_stamp(stamp)

    checked, refreshed = Event(), Event()
    real_for_accounts = services.CandidateServiceMetadata.for_server_accounts

    def check_then_wait_for_refresh(cls, *args, **kwargs):
        result = real_for_accounts(*args, **kwargs)
        checked.set()
        assert refreshed.wait(timeout=10), "refresh did not finish"
        return result

    monkeypatch.setattr(
        services.CandidateServiceMetadata, "for_server_accounts", classmethod(check_then_wait_for_refresh)
    )
    before_serve = dict(config_module.config.serve or {})

    def run_refresh() -> tuple[Path | None, list[str]]:
        try:
            assert checked.wait(timeout=10), "reload did not reach check"
            return service_repo.refresh_repo(upstream.spec)
        finally:
            refreshed.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(run_refresh)
        with pytest.raises(EngineError) as failed:
            handmade.reload("dirty", stale=case != "fresh")
        refreshed_dest, changes = pending.result()

    assert refreshed_dest == dest and "!HANDMADE" in changes
    assert service_repo.head(dest) == old
    assert failed.value.code == APIErrorCode.CONFLICT
    assert "could not update service repo" in failed.value.message
    assert "it changed while the reload ran. Reload the configuration again." in failed.value.message
    assert services.MODULES["HANDMADE"] is running
    assert services.ALIASES["HANDMADE"] == ("v1",)
    assert services.LOADED_COMMITS["HANDMADE"] == loaded_commit
    assert dict(config_module.config.serve or {}) == before_serve
    assert not list(dest.parent.glob(f"{service_repo.STAGING_PREFIX}*"))


def test_stage_empty_upstream_pins_the_live_clone(upstream, caplog):
    dest = live_clone(upstream)
    old = service_repo.head(dest)
    git_out(dest, "checkout", "-q", "--detach")
    full = upstream.repo.with_name("full.git")
    upstream.repo.rename(full)
    git_out(upstream.repo.parent, "init", "-q", "--bare", str(upstream.repo))

    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage([upstream.spec], data_dir=upstream.data)
        [pinned] = staging.repos
        assert (pinned.path, pinned.sha, pinned.live_head, pinned.stamp) == (dest, old, old, True)
        assert pinned.live_state is not None
        assert staging.overrides == {}
        assert staging.root is not None and list(staging.root.iterdir()) == []
        assert "could not stage service repo" not in caplog.text
        staging.promote()
        staging.commit()
    finally:
        staging.cleanup()

    assert service_repo.head(dest) == old
    assert not service_repo.is_stale(service_repo.stamp_for(dest), service_repo.DEFAULT_TTL)
    assert staging.root is None
    assert staging_dirs(upstream) == []


def test_promotion_refuses_pinned_clone_with_unreadable_live_state(upstream, monkeypatch):
    dest = live_clone(upstream)
    service_repo.write_stamp(service_repo.stamp_for(dest))
    monkeypatch.setattr(service_repo, "_worktree_state", lambda _dest: None)
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage([upstream.spec], data_dir=upstream.data)
        [pinned] = staging.repos
        assert pinned.path == dest and pinned.live_state is None
        with pytest.raises(
            service_repo.PromotionError, match=r"it changed while the reload ran\. Reload the configuration again\."
        ):
            staging.promote()
    finally:
        staging.cleanup()


def test_pinned_promotion_ignores_bytecode_rewritten_by_import(upstream):
    (upstream.repo / "EXAMPLE" / "__pycache__").mkdir()
    upstream.commit("old", "EXAMPLE/__pycache__/__init__.cpython-312.pyc")
    dest = live_clone(upstream)
    service_repo.write_stamp(service_repo.stamp_for(dest))
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage([upstream.spec], data_dir=upstream.data)
        [pinned] = staging.repos
        assert pinned.path == dest and pinned.live_state is not None
        (dest / "EXAMPLE" / "__pycache__" / "__init__.cpython-312.pyc").write_bytes(b"rewritten")
        staging.promote()
        staging.commit()
    finally:
        staging.cleanup()
    assert (dest / "EXAMPLE" / "__pycache__" / "__init__.cpython-312.pyc").read_bytes() == b"rewritten"


def _make_offline_repo(root: Path, tag: str, *, gitignore: str | None = None) -> tuple[Path, str]:
    git = str(service_repo.binaries.Git)
    (root / tag).mkdir(parents=True)
    (root / tag / "__init__.py").write_text(f"class {tag}:\n    ALIASES = ('{tag.lower()}',)\n")
    if gitignore is not None:
        (root / ".gitignore").write_text(gitignore)
    identity = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    subprocess.run([git, "init", "-q", "-b", "main", str(root)], check=True, capture_output=True)
    subprocess.run([git, "-C", str(root), "add", "-A"], check=True, capture_output=True)
    subprocess.run([git, "-C", str(root), *identity, "commit", "-qm", "init"], check=True, capture_output=True)
    return root, f"file://{root}"


def _recovered_dirs(base: Path) -> list[Path]:
    return sorted(base.glob(f"{service_repo.RECOVERY_PREFIX}*"))


def _apply_post_publish_write(dest: Path, kind: str) -> tuple[str, str, object | None]:
    """Mutate ``dest`` after publication and return (relative_path, expected_content, open_handle_or_None)."""
    if kind == "untracked":
        target = dest / "notes.txt"
        target.write_text("added after publish\n")
        return "notes.txt", "added after publish\n", None
    if kind == "ignored":
        target = dest / "ignored" / "debug.log"
        target.parent.mkdir(parents=True)
        target.write_text("ignored write\n")
        return "ignored/debug.log", "ignored write\n", None
    if kind == "metadata":
        target = dest / ".git" / "hooks" / "post-merge"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("#!/bin/sh\necho local hook\n")
        return ".git/hooks/post-merge", "#!/bin/sh\necho local hook\n", None
    if kind == "tracked-edit":
        target = dest / "ALPHA" / "__init__.py"
        original = target.read_text()
        edited = original.replace("alpha", "LOCAL")
        assert len(edited) == len(original)
        target.write_text(edited)
        return "ALPHA/__init__.py", edited, None
    if kind == "open-new-file":
        handle = (dest / "stream.log").open("w")
        return "stream.log", "written after rollback\n", handle
    if kind == "open-existing-append":
        target = dest / "ALPHA" / "__init__.py"
        original = target.read_text()
        handle = target.open("a")
        handle.write("# part 1\n")
        handle.flush()
        return "ALPHA/__init__.py", original + "# part 1\n# part 2\n", handle
    raise AssertionError(f"unknown write kind: {kind}")


@pytest.mark.parametrize(
    "kind",
    ["untracked", "ignored", "metadata", "tracked-edit", "open-new-file", "open-existing-append"],
)
def test_second_promotion_failure_preserves_writes_to_newly_published_repo(tmp_path, monkeypatch, caplog, kind):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    caplog.set_level("WARNING")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA", gitignore="ignored/\n*.log\n")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)
    assert [s.dest for s in staging.repos] == [dest1, dest2]

    real_promote = service_repo.promote_staged_repo
    open_handle = None
    rel_file = ""
    expected = ""

    def promote_with_post_publish_write(staged):
        nonlocal open_handle, rel_file, expected
        if staged.dest == dest2:
            rel_file, expected, open_handle = _apply_post_publish_write(dest1, kind)
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", promote_with_post_publish_write)
    try:
        with pytest.raises(service_repo.PromotionError) as failed:
            staging.promote()
        staging.cleanup()
        if open_handle is not None:
            open_handle.write("# part 2\n" if kind == "open-existing-append" else "written after rollback\n")
            open_handle.flush()
            open_handle.close()
            open_handle = None
    finally:
        if open_handle is not None:
            open_handle.close()

    assert not dest1.exists() and not dest2.exists()
    assert list(base.glob(f"{service_repo.STAGING_PREFIX}*")) == []
    [recovery] = _recovered_dirs(base)
    saved = recovery / "original"
    assert (saved / rel_file).read_text() == expected

    relative_name = f"{recovery.name}/{saved.name}"
    assert relative_name in str(failed.value)
    assert any(relative_name in msg for msg in warnings_in(caplog))
    for private in (str(base), str(dest1), dest1.name, spec1):
        assert private not in str(failed.value)
        assert all(private not in msg for msg in warnings_in(caplog))

    with service_repo._workspace(base):
        pass
    assert (saved / rel_file).read_text() == expected


def test_second_promotion_failure_keeps_untouched_new_repo_rollback_contract(tmp_path, monkeypatch, caplog):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    caplog.set_level("WARNING")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)
    real_promote = service_repo.promote_staged_repo

    def fail_second(staged):
        if staged.dest == dest2:
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", fail_second)
    with pytest.raises(service_repo.PromotionError) as failed:
        staging.promote()
    staging.cleanup()

    assert not dest1.exists() and not dest2.exists()
    assert _recovered_dirs(base) == []
    assert list(base.glob(f"{service_repo.STAGING_PREFIX}*")) == []
    assert ".recovered-" not in str(failed.value)
    assert warnings_in(caplog) == []


@pytest.mark.parametrize("replacement", ["dir", "rmtree-mkdir", "symlink", "file", "raced-swap"])
def test_rollback_does_not_take_a_concurrent_replacement(tmp_path, monkeypatch, caplog, replacement):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    caplog.set_level("WARNING")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)

    moved_aside = tmp_path / "aside"
    symlink_target = tmp_path / "external_target"
    symlink_target.mkdir()
    replacement_stat = None

    def swap_in_replacement() -> os.stat_result:
        if replacement == "rmtree-mkdir":
            shutil.rmtree(dest1)
            dest1.mkdir()
            (dest1 / "concurrent.txt").write_text("from another actor\n")
            return os.lstat(dest1)
        dest1.rename(moved_aside)
        if replacement in ("dir", "raced-swap"):
            dest1.mkdir()
            (dest1 / "concurrent.txt").write_text("from another actor\n")
        elif replacement == "symlink":
            dest1.symlink_to(symlink_target, target_is_directory=True)
        else:
            dest1.write_text("plain file replacement\n")
        return os.lstat(dest1)

    real_promote = service_repo.promote_staged_repo
    real_mkdtemp = service_repo.tempfile.mkdtemp

    def promote_and_replace(staged):
        nonlocal replacement_stat
        if staged.dest == dest2:
            if replacement != "raced-swap":
                replacement_stat = swap_in_replacement()
            else:

                def swap_during_rollback(*args, **kwargs):
                    nonlocal replacement_stat
                    result = real_mkdtemp(*args, **kwargs)
                    if kwargs.get("prefix") == service_repo.RECOVERY_PREFIX and replacement_stat is None:
                        replacement_stat = swap_in_replacement()
                    return result

                monkeypatch.setattr(service_repo.tempfile, "mkdtemp", swap_during_rollback)
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", promote_and_replace)
    with pytest.raises(service_repo.PromotionError):
        staging.promote()
    staging.cleanup()

    assert replacement_stat is not None
    assert os.path.samestat(os.lstat(dest1), replacement_stat)
    if replacement in ("dir", "rmtree-mkdir", "raced-swap"):
        assert (dest1 / "concurrent.txt").read_text() == "from another actor\n"
    elif replacement == "symlink":
        assert dest1.is_symlink() and os.readlink(dest1) == str(symlink_target)
    else:
        assert dest1.read_text() == "plain file replacement\n"
    assert _recovered_dirs(base) == []
    assert list(base.glob(f"{service_repo.STAGING_PREFIX}*")) == []


@pytest.mark.parametrize(
    "kind",
    ["untracked", "ignored", "metadata", "open-new-file", "open-existing-append"],
)
def test_config_rejection_after_promotion_preserves_writes_and_cleans_untouched(tmp_path, monkeypatch, caplog, kind):
    import asyncio

    import yaml

    from downstream.downloader.core import config as config_module
    from downstream.downloader.core import services
    from downstream.downloader.core.api.download_manager import get_download_manager
    from downstream.downloader.core.api.session_store import get_session_store
    from downstream.downloader.core.engine import EmbeddedEngine, EngineError
    from downstream.downloader.core.remote_protocol import APIErrorCode

    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    caplog.set_level("WARNING")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA", gitignore="ignored/\n*.log\n")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    local_dir = tmp_path / "local"
    local_dir.mkdir()
    base = local_dir / "_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    cfg_file = tmp_path / "downstream.yaml"
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "directories": {
                    "services": [str(local_dir), spec1, spec2],
                    "cache": str(tmp_path / "cache"),
                    "cookies": str(tmp_path / "cookies"),
                },
            }
        )
    )

    for name in ("SERVICES", "SHADOWED", "LOAD_ERRORS", "DIRTY_REPOS"):
        monkeypatch.setattr(services, name, list(getattr(services, name)))
    for name in ("MODULES", "ALIASES", "LOADED_COMMITS"):
        monkeypatch.setattr(services, name, dict(getattr(services, name)))
    monkeypatch.setattr(config_module, "get_config_path", lambda: cfg_file)
    monkeypatch.setattr(get_download_manager(), "list_jobs", lambda: [])
    monkeypatch.setattr(get_session_store(), "list", lambda: [])

    live_config = dict(config_module.config.__dict__)
    builtin = config_module.config.directories.builtin_services
    monkeypatch.setattr(config_module.config.directories, "services", [str(local_dir), builtin])
    before_services = list(services.SERVICES)

    real_check = config_module.check_service_folders
    calls = 0
    open_handle = None
    rel_file = ""
    expected = ""

    def reject_after_promotion(candidate):
        nonlocal calls, open_handle, rel_file, expected
        calls += 1
        real_check(candidate)
        if calls == 3:
            assert dest1.is_dir() and dest2.is_dir()
            rel_file, expected, open_handle = _apply_post_publish_write(dest1, kind)
            raise ValueError("DownStream could not read services folder: Input/output error")

    monkeypatch.setattr(config_module, "check_service_folders", reject_after_promotion)
    try:
        with pytest.raises(EngineError) as failed:
            asyncio.run(EmbeddedEngine().system.reload())
        if open_handle is not None:
            open_handle.write("# part 2\n" if kind == "open-existing-append" else "written after rollback\n")
            open_handle.flush()
            open_handle.close()
            open_handle = None
        discovered, _ = services.discover_services()
    finally:
        if open_handle is not None:
            open_handle.close()
        config_module.config.__dict__.clear()
        config_module.config.__dict__.update(live_config)

    assert calls == 3
    assert failed.value.code == APIErrorCode.INVALID_INPUT
    assert not dest1.exists() and not dest2.exists()
    assert services.SERVICES == before_services
    assert "ALPHA" not in services.MODULES and "BETA" not in services.MODULES
    discovered_tags = {path.parent.stem for path in discovered}
    assert "ALPHA" not in discovered_tags and "BETA" not in discovered_tags
    assert list(base.glob(f"{service_repo.STAGING_PREFIX}*")) == []

    [recovery] = _recovered_dirs(base)
    saved = recovery / "original"
    assert (saved / rel_file).read_text() == expected
    assert not (saved / "BETA").exists()

    relative_name = f"{recovery.name}/{saved.name}"
    assert relative_name in failed.value.message
    assert any(relative_name in msg for msg in warnings_in(caplog))
    for private in (str(base), str(dest1), dest1.name, spec1):
        assert private not in failed.value.message
        assert all(private not in msg for msg in warnings_in(caplog))

    with service_repo._workspace(base):
        pass
    assert (saved / rel_file).read_text() == expected


@pytest.mark.parametrize(
    "spec, expected_name",
    [
        ("https://someuser:madeup@git.invalid/o/first.git", "git.invalid/o/first"),
        ("https://git.invalid/o/first.git?token=madeup", "(address hidden)"),
    ],
)
def test_recovery_notice_hides_credentials_and_folder_names(tmp_path, monkeypatch, caplog, spec, expected_name):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    caplog.set_level("WARNING")
    repo1, file_spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    url1 = service_repo.parse_spec(spec)[0]
    set_git_config(monkeypatch, tmp_path, f"url.{file_spec1}.insteadOf", url1)
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec, spec2], data_dir=data)
    real_promote = service_repo.promote_staged_repo

    def fail_second(staged):
        if staged.dest == dest2:
            (dest1 / "notes.txt").write_text("keep\n")
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", fail_second)
    with pytest.raises(service_repo.PromotionError) as failed:
        staging.promote()
    staging.cleanup()

    [recovery] = _recovered_dirs(base)
    relative_name = f"{recovery.name}/original"
    combined = str(failed.value) + "\n" + "\n".join(warnings_in(caplog))
    assert expected_name in str(failed.value) and relative_name in str(failed.value)
    assert any(expected_name in msg and relative_name in msg for msg in warnings_in(caplog))
    for secret in ("someuser", "madeup", str(base), str(dest1), dest1.name, str(repo1)):
        assert secret not in combined


def _set_test_xattr(path: Path, name: str, value: bytes) -> None:
    setxattr = getattr(os, "setxattr", None)
    if setxattr is not None:
        try:
            setxattr(path, name, value, follow_symlinks=False)
        except OSError as error:
            if error.errno in service_repo._XATTR_UNSUPPORTED:
                pytest.skip(f"filesystem does not support xattrs: {error}")
            raise
        return
    if sys.platform == "darwin":
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        libc.setxattr.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        libc.setxattr.restype = ctypes.c_int
        rc = libc.setxattr(os.fsencode(path), name.encode(), value, len(value), 0, 0x0001)
        if rc != 0:
            err = ctypes.get_errno()
            if err in service_repo._XATTR_UNSUPPORTED:
                pytest.skip(f"filesystem does not support xattrs: errno={err}")
            raise OSError(err, os.strerror(err), str(path))
        return
    pytest.skip("platform does not support xattr testing")


@pytest.mark.parametrize("kind", ["root-chmod", "subdir-utime", "root-xattr", "subdir-xattr"])
def test_rollback_preserves_directory_metadata_and_xattr_changes(tmp_path, monkeypatch, kind):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)
    real_promote = service_repo.promote_staged_repo
    expected_mtime_ns = 0

    def mutate_and_fail(staged):
        nonlocal expected_mtime_ns
        if staged.dest == dest2:
            if kind == "root-chmod":
                os.chmod(dest1, 0o700)
            elif kind == "subdir-utime":
                sub = dest1 / "ALPHA"
                st = os.lstat(sub)
                target_ns = st.st_mtime_ns + 60_000_000_000
                os.utime(sub, ns=(st.st_atime_ns, target_ns))
                expected_mtime_ns = os.lstat(sub).st_mtime_ns
            elif kind == "root-xattr":
                _set_test_xattr(dest1, "user.downstream_test", b"root-val")
            else:
                _set_test_xattr(dest1 / "ALPHA", "user.downstream_test", b"sub-val")
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", mutate_and_fail)
    with pytest.raises(service_repo.PromotionError):
        staging.promote()
    staging.cleanup()

    assert not dest1.exists() and not dest2.exists()
    [recovery] = _recovered_dirs(base)
    saved = recovery / "original"
    if kind == "root-chmod":
        assert stat.S_IMODE(os.lstat(saved).st_mode) == 0o700
    elif kind == "subdir-utime":
        assert os.lstat(saved / "ALPHA").st_mtime_ns == expected_mtime_ns
    elif kind == "root-xattr":
        assert (b"user.downstream_test", b"root-val") in service_repo._xattrs(saved)
    else:
        assert (b"user.downstream_test", b"sub-val") in service_repo._xattrs(saved / "ALPHA")


def test_rollback_removes_and_preserves_published_dir_when_all_top_level_entries_replaced(tmp_path, monkeypatch):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)
    real_promote = service_repo.promote_staged_repo

    def replace_all_entries_and_fail(staged):
        if staged.dest == dest2:
            for child in list(dest1.iterdir()):
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            (dest1 / "replacement.txt").write_text("replaced all contents\n")
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", replace_all_entries_and_fail)
    with pytest.raises(service_repo.PromotionError):
        staging.promote()
    staging.cleanup()

    assert not dest1.exists() and not dest2.exists()
    [recovery] = _recovered_dirs(base)
    assert (recovery / "original" / "replacement.txt").read_text() == "replaced all contents\n"


@pytest.mark.parametrize("mode", ["buffered-flush-after", "post-rollback-only"])
def test_rollback_preserves_open_handle_with_buffered_or_post_rollback_writes(tmp_path, monkeypatch, mode):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)
    real_promote = service_repo.promote_staged_repo
    open_handle = None
    original = ""

    def open_and_fail(staged):
        nonlocal open_handle, original
        if staged.dest == dest2:
            target = dest1 / "ALPHA" / "__init__.py"
            original = target.read_text()
            open_handle = target.open("a")
            if mode == "buffered-flush-after":
                open_handle.write("# buffered before rollback\n")
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", open_and_fail)
    try:
        with pytest.raises(service_repo.PromotionError):
            staging.promote()
        staging.cleanup()
        assert open_handle is not None
        open_handle.write("# written after rollback\n")
        open_handle.flush()
        open_handle.close()
        open_handle = None
    finally:
        if open_handle is not None:
            open_handle.close()

    assert not dest1.exists() and not dest2.exists()
    [recovery] = _recovered_dirs(base)
    saved_file = recovery / "original" / "ALPHA" / "__init__.py"
    expected_tail = (
        "# buffered before rollback\n# written after rollback\n"
        if mode == "buffered-flush-after"
        else "# written after rollback\n"
    )
    assert saved_file.read_text() == original + expected_tail


def test_post_rename_lstat_failure_preserves_undo_and_rolls_back(tmp_path, monkeypatch):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)

    real_lstat = service_repo.os.lstat
    failed_once = False

    def flaky_lstat(path, *args, **kwargs):
        nonlocal failed_once
        result = real_lstat(path, *args, **kwargs)
        if not failed_once and Path(path) == dest1 and stat.S_ISDIR(result.st_mode):
            failed_once = True
            raise OSError(errno.EACCES, "denied", str(path))
        return result

    real_promote = service_repo.promote_staged_repo

    def promote_and_fail(staged):
        if staged.dest == dest2:
            (dest1 / "after_lstat_error.txt").write_text("saved\n")
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo.os, "lstat", flaky_lstat)
    monkeypatch.setattr(service_repo, "promote_staged_repo", promote_and_fail)
    with pytest.raises(service_repo.PromotionError):
        staging.promote()
    staging.cleanup()

    assert failed_once
    assert not dest1.exists() and not dest2.exists()
    [recovery] = _recovered_dirs(base)
    assert (recovery / "original" / "after_lstat_error.txt").read_text() == "saved\n"


def test_rollback_releases_publish_lock_before_snapshotting_saved_checkout(tmp_path, monkeypatch):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)

    real_snapshot = service_repo._snapshot_tree
    lock_free_during_rollback_snapshot = False

    def check_lock_on_rollback_snapshot(root):
        nonlocal lock_free_during_rollback_snapshot
        if root.parent.name.startswith(service_repo.RECOVERY_PREFIX):
            with ThreadPoolExecutor(max_workers=1) as pool:

                def try_lock() -> bool:
                    with service_repo.exclusive_file_lock(base / service_repo.PUBLISH_LOCK):
                        return True

                lock_free_during_rollback_snapshot = pool.submit(try_lock).result(timeout=5)
        return real_snapshot(root)

    real_promote = service_repo.promote_staged_repo

    def fail_second(staged):
        if staged.dest == dest2:
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "_snapshot_tree", check_lock_on_rollback_snapshot)
    monkeypatch.setattr(service_repo, "promote_staged_repo", fail_second)
    with pytest.raises(service_repo.PromotionError):
        staging.promote()
    staging.cleanup()

    assert lock_free_during_rollback_snapshot
    assert not dest1.exists() and _recovered_dirs(base) == []


def test_snapshot_failure_during_promote_fails_safe_to_recovery(tmp_path, monkeypatch):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)

    def fail_snapshot(_root):
        raise OSError(errno.EIO, "snapshot failed")

    real_promote = service_repo.promote_staged_repo

    def fail_second(staged):
        if staged.dest == dest2:
            (dest1 / "kept.txt").write_text("must survive\n")
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "_snapshot_tree", fail_snapshot)
    monkeypatch.setattr(service_repo, "promote_staged_repo", fail_second)
    with pytest.raises(service_repo.PromotionError):
        staging.promote()
    staging.cleanup()

    assert not dest1.exists() and not dest2.exists()
    [recovery] = _recovered_dirs(base)
    assert (recovery / "original" / "kept.txt").read_text() == "must survive\n"


def test_promote_noop_undo_when_identical_clone_already_live(tmp_path, monkeypatch, caplog):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    caplog.set_level("WARNING")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)

    service_repo.shallow_clone(spec1, None, dest1)
    preexisting_stat = os.lstat(dest1)
    preexisting_head = service_repo.head(dest1)

    real_promote = service_repo.promote_staged_repo

    def fail_second(staged):
        if staged.dest == dest2:
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", fail_second)
    with pytest.raises(service_repo.PromotionError):
        staging.promote()
    staging.cleanup()

    assert dest1.is_dir()
    assert os.path.samestat(os.lstat(dest1), preexisting_stat)
    assert service_repo.head(dest1) == preexisting_head
    assert _recovered_dirs(base) == []
    assert warnings_in(caplog) == []


@pytest.mark.parametrize("mode", ["open-file", "cwd"])
def test_rollback_preserves_checkout_held_by_child_process(tmp_path, monkeypatch, mode):
    if not service_repo.binaries.Git:
        pytest.skip("git not found")
    _, spec1 = _make_offline_repo(tmp_path / "first.git", "ALPHA")
    _, spec2 = _make_offline_repo(tmp_path / "second.git", "BETA")
    data = tmp_path / "data"
    base = data / "services_repos"
    dest1 = base / service_repo.parse_spec(spec1)[2]
    dest2 = base / service_repo.parse_spec(spec2)[2]

    staging = service_repo.StagedServiceRepos()
    staging.stage([spec1, spec2], data_dir=data)
    real_promote = service_repo.promote_staged_repo
    proc: subprocess.Popen[str] | None = None
    original = ""

    def spawn_child_and_fail(staged):
        nonlocal proc, original
        if staged.dest == dest2:
            if mode == "open-file":
                target = dest1 / "ALPHA" / "__init__.py"
                original = target.read_text()
                script = (
                    "import sys; "
                    "fh = open(sys.argv[1], 'a'); "
                    "print('ready', flush=True); "
                    "sys.stdin.readline(); "
                    "fh.write('# written by child\\n'); "
                    "fh.flush(); "
                    "fh.close()"
                )
                proc = subprocess.Popen(
                    [sys.executable, "-c", script, str(target)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                )
            else:
                script = (
                    "import sys; "
                    "from pathlib import Path; "
                    "print('ready', flush=True); "
                    "sys.stdin.readline(); "
                    "Path('from_cwd.txt').write_text('written via cwd\\n')"
                )
                proc = subprocess.Popen(
                    [sys.executable, "-c", script],
                    cwd=str(dest1 / "ALPHA"),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                )
            assert proc.stdout is not None and proc.stdout.readline().strip() == "ready"
            raise service_repo.PromotionError("second repo promotion failed")
        return real_promote(staged)

    monkeypatch.setattr(service_repo, "promote_staged_repo", spawn_child_and_fail)
    try:
        with pytest.raises(service_repo.PromotionError):
            staging.promote()
        staging.cleanup()
        assert proc is not None and proc.stdin is not None
        proc.stdin.write("\n")
        proc.stdin.flush()
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
        proc = None
    finally:
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=5)

    assert not dest1.exists() and not dest2.exists()
    [recovery] = _recovered_dirs(base)
    if mode == "open-file":
        assert (recovery / "original" / "ALPHA" / "__init__.py").read_text() == original + "# written by child\n"
    else:
        assert (recovery / "original" / "ALPHA" / "from_cwd.txt").read_text() == "written via cwd\n"


@pytest.mark.parametrize("ref", ["main", "v2"])
def test_refresh_runs_same_second_change(upstream, monkeypatch, ref):
    import importlib.util

    from downstream.downloader.core import services
    from downstream.downloader.core.config import config

    url = "https://git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    monkeypatch.setattr(config.directories, "services", [f"{url}@{ref}"])
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    for name in (
        "SERVICES",
        "SHADOWED",
        "LOAD_ERRORS",
        "MODULES",
        "ALIASES",
        "LOADED_COMMITS",
        "PENDING",
        "PENDING_SINCE",
        "FOLDER_ERROR_RETRIES",
    ):
        monkeypatch.setattr(services, name, type(getattr(services, name))())
    (upstream.repo / "OTHER").mkdir()
    (upstream.repo / "OTHER" / "__init__.py").write_text("class OTHER: pass\n")
    upstream.commit("class EXAMPLE: VERSION = 2\n")
    upstream.git("tag", "v2")
    try:
        assert services.reload_services(["EXAMPLE", "OTHER"]) == []
        assert services.MODULES["EXAMPLE"].VERSION == 2
        root = services.service_source_dir("EXAMPLE")
        source = root / "EXAMPLE" / "__init__.py"
        stamp = source.stat().st_mtime
        assert Path(importlib.util.cache_from_source(source)).exists()
        other = Path(importlib.util.cache_from_source(root / "OTHER" / "__init__.py"))
        assert other.exists()
        new = upstream.commit("class EXAMPLE: VERSION = 3\n")
        upstream.git("tag", "-f", "v2")
        refresh = services.refresh_repo

        def same_second(spec):
            result = refresh(spec)
            os.utime(source, (stamp, stamp))
            return result

        monkeypatch.setattr(services, "refresh_repo", same_second)
        [result] = services.refresh_and_reload()
        assert result["changes"] == ["~EXAMPLE"] and not result["load_errors"]
        assert service_repo.head(root) == new
        assert services.MODULES["EXAMPLE"].VERSION == 3
        assert other.exists()
    finally:
        config.directories.services = []
        services.reload_services(["EXAMPLE", "OTHER"])


@pytest.mark.parametrize("commit", [False, True], ids=["unchanged", "local-commit"])
def test_forgotten_upstream_explains_how_to_keep_local_work(upstream, monkeypatch, commit):
    import click

    from downstream.downloader.core import services
    from downstream.downloader.core.config import config

    monkeypatch.setattr(config.directories, "services", [upstream.spec])
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(services, "DIRTY_REPOS", [])
    dest = live_clone(upstream)
    if commit:
        (dest / "EXAMPLE" / "__init__.py").write_text("X = 'mine'\n")
        upstream.git("-C", str(dest), "commit", "-qam", "mine")
    rewrite_last_commit(upstream)
    git_out(dest, "fetch", "origin")
    git_out(dest, "reflog", "expire", "--expire=now", "--all")
    before = clone_state(dest)
    assert services.discover_services() == ([], [])
    with pytest.raises(click.ClickException) as refused:
        services.check_load_errors()
    assert clone_state(dest) == before
    message = refused.value.message
    assert "git log" in message and "git status" in message
    assert "back up" in message.lower() and "refresh-services" in message and "discard" in message
    assert dest.name not in message and upstream.spec not in message


@pytest.mark.parametrize(
    "initial, requested",
    [("@main", "@v1"), ("", "@v1"), ("@v1", "@main"), ("@v1", ""), ("@release", ""), ("@main", "@release")],
)
def test_switching_pin_refuses_before_using_or_replacing_a_clone(upstream, monkeypatch, caplog, initial, requested):
    from downstream.downloader.core.config import config

    url = "https://user:madeup@git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [url + initial])
    upstream.git("tag", "v1")
    upstream.git("branch", "release")
    upstream.commit("X = 2\n")
    dest = service_repo.resolve_service_repo(url + initial)
    local = dest / "EXAMPLE" / "__init__.py"
    local.write_text("X = 'mine'\n")
    (dest / "notes").write_text("keep")
    before = clone_state(dest)
    assert service_repo.resolve_service_repo(url + initial) == dest
    spec = url + requested
    config.directories.services = [spec]
    assert service_repo.resolve_service_repo(spec) is None
    with monkeypatch.context() as offline:
        offline.setattr(service_repo.binaries, "Git", None)
        assert service_repo.resolve_service_repo(spec) is None
        with pytest.raises(service_repo.PromotionError, match="move the clone folder aside"):
            service_repo.StagedServiceRepos().stage([spec], data_dir=upstream.data)
    assert service_repo.resolve_service_repo(spec, ttl=0, force=True) is None
    assert service_repo.refresh_repo(spec) == (None, [])
    staging = service_repo.StagedServiceRepos()
    try:
        with pytest.raises(service_repo.PromotionError, match="move the clone folder aside"):
            staging.stage([spec], data_dir=upstream.data, force=True)
    finally:
        staging.cleanup()
    assert clone_state(dest) == before
    assert local.read_text() == "X = 'mine'\n" and (dest / "notes").read_text() == "keep"
    assert "directories.services" in caplog.text and "move the clone folder aside" in caplog.text
    assert "madeup" not in caplog.text and dest.name not in caplog.text


def test_conflicting_pins_leave_both_revisions_alone_and_other_repos_work(upstream, monkeypatch, caplog):
    from downstream.downloader.core.config import config

    url = "https://git.invalid/o/svc.git"
    other = "https://git.invalid/o/other.git"
    cfg = upstream.repo.parent / "gitconfig"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    upstream.git("config", "--file", str(cfg), "--add", f"url.{upstream.spec}.insteadOf", other)
    monkeypatch.setattr(config.directories, "data", upstream.data)
    specs = [url + "@v1", url + "@v2"]
    monkeypatch.setattr(config.directories, "services", [*specs, other])
    upstream.git("tag", "v1")
    upstream.commit("X = 2\n")
    upstream.git("tag", "v2")
    for spec in specs:
        assert service_repo.resolve_service_repo(spec) is None
        assert service_repo.refresh_repo(spec) == (None, [])
    assert "directories.services" in caplog.text
    assert not (upstream.base / service_repo.parse_spec(url)[2]).exists()
    dest = service_repo.resolve_service_repo(other)
    assert dest and service_repo.head(dest) == service_repo.head(upstream.repo)
    staging = service_repo.StagedServiceRepos()
    try:
        with pytest.raises(service_repo.PromotionError, match="directories.services"):
            staging.stage(specs, data_dir=upstream.data)
    finally:
        staging.cleanup()


@pytest.mark.parametrize("git_available", [True, False])
def test_switching_back_to_original_tag_does_not_reuse_another_revision(tagged_repo, monkeypatch, git_available):
    url, dest = tagged_repo
    assert service_repo.refresh_repo(f"{url}@v1") == (dest, ["~EXAMPLE"])
    if not git_available:
        git_out(dest, "reflog", "expire", "--expire=now", "--all")
        monkeypatch.setattr(service_repo.binaries, "Git", None)
    assert service_repo.resolve_service_repo(f"{url}@v2") is None
    assert service_repo.resolve_service_repo(f"{url}@v1") == dest


def test_offline_reuse_refuses_an_unverified_annotated_tag(upstream, tagged_repo, monkeypatch):
    url, dest = tagged_repo
    upstream.git("tag", "-f", "-a", "-m", "release", "v1", "v1^{}")
    assert service_repo.refresh_repo(f"{url}@v1") == (dest, ["~EXAMPLE"])
    monkeypatch.setattr(service_repo.binaries, "Git", None)
    assert service_repo.resolve_service_repo(f"{url}@v1") is None
    assert service_repo.resolve_service_repo(f"{url}@v2") is None
    upstream.git("-C", str(dest), "pack-refs", "--all")
    assert service_repo.resolve_service_repo(f"{url}@v1") == dest
    assert service_repo.resolve_service_repo(f"{url}@v2") is None


@pytest.mark.parametrize("git_available", [True, False])
def test_reuse_refuses_a_branch_that_no_longer_tracks_the_pin(upstream, monkeypatch, git_available):
    monkeypatch.setattr(service_repo, "repos_base", lambda: upstream.base)
    dest = service_repo.resolve_service_repo(upstream.spec)
    git_out(dest, "checkout", "-qb", "mine")
    with monkeypatch.context() as offline:
        if not git_available:
            offline.setattr(service_repo.binaries, "Git", None)
        assert service_repo.resolve_service_repo(upstream.spec) is None
    assert git_out(dest, "branch", "--show-current").strip() == "mine"


def test_reload_rejects_another_origin_before_validation(upstream, handmade):
    from downstream.downloader.core.engine import APIErrorCode, EngineError

    git_out(upstream.dest, "remote", "set-url", "origin", "https://user:madeup@git.invalid/o/svc.git")
    before = clone_state(upstream.dest)
    with pytest.raises(EngineError, match="move the clone folder aside") as exc:
        handmade.reload("v1", stale=False)
    assert exc.value.code == APIErrorCode.CONFLICT
    assert "madeup" not in str(exc.value)
    assert clone_state(upstream.dest) == before


@pytest.mark.parametrize("when", ["new", "existing"])
def test_promotion_rechecks_the_pin_at_the_same_revision(upstream, when):
    upstream.git("branch", "release")
    if when == "existing":
        live_clone(upstream)
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage([upstream.spec], data_dir=upstream.data)
        if when == "new":
            service_repo.shallow_clone(upstream.spec, "release", upstream.dest)
        else:
            git_out(upstream.dest, "remote", "set-url", "origin", (upstream.repo.parent / "other.git").as_uri())
        before = clone_state(upstream.dest)
        with pytest.raises(service_repo.PromotionError):
            staging.promote()
    finally:
        staging.cleanup()
    assert clone_state(upstream.dest) == before


def test_cannot_reset_when_git_stops_verifying_the_checkout_after_staging(upstream, monkeypatch):
    dest = live_clone(upstream)
    upstream.commit("X = 2\n")
    staging = service_repo.StagedServiceRepos()
    run = service_repo._run_git

    def timeout(args, **kwargs):
        if "remote.origin.url" in args:
            raise subprocess.TimeoutExpired(args, 1)
        return run(args, **kwargs)

    try:
        staging.stage([upstream.spec], data_dir=upstream.data, force=True)
        source = dest / "EXAMPLE" / "__init__.py"
        source.write_text("local work")
        before = clone_state(dest)
        monkeypatch.setattr(service_repo, "_run_git", timeout)
        with pytest.raises(service_repo.PromotionError, match="check the service repo"):
            staging.promote()
        assert clone_state(dest) == before
        assert source.read_text() == "local work"
    finally:
        staging.cleanup()


@pytest.mark.parametrize("git_available", [True, False])
def test_reuse_requires_one_unambiguous_origin_and_fetch_ref(upstream, monkeypatch, git_available):
    monkeypatch.setattr(service_repo, "repos_base", lambda: upstream.base)
    dest = service_repo.resolve_service_repo(upstream.spec)
    if not git_available:
        monkeypatch.setattr(service_repo.binaries, "Git", None)
    assert service_repo.resolve_service_repo(upstream.spec) == dest
    upstream.git(
        "-C", str(dest), "config", "--add", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other"
    )
    assert service_repo.resolve_service_repo(upstream.spec) is None
    upstream.git("-C", str(dest), "config", "--unset", "remote.origin.fetch", "other")
    upstream.git("-C", str(dest), "remote", "set-url", "origin", "https://git.invalid/another/repo")
    assert service_repo.resolve_service_repo(upstream.spec) is None


@pytest.mark.parametrize(
    "case", ["owner", "timeout", "upstream-timeout", "symlink", "manual", "reftable", "remote", "no-config"]
)
def test_existing_service_survives_an_inconclusive_git_check(upstream, monkeypatch, caplog, case):
    from downstream.downloader.core import services
    from downstream.downloader.core.config import config

    monkeypatch.setattr(config.directories, "services", [upstream.spec])
    monkeypatch.setattr(config.directories, "data", upstream.data)
    if case == "remote":
        set_git_config(monkeypatch, upstream.repo.parent, "clone.defaultRemoteName", "custom")
    if case == "reftable":
        if (
            "ref-format"
            not in subprocess.run([service_repo.binaries.Git, "clone", "-h"], capture_output=True, text=True).stdout
        ):
            pytest.skip("Git does not support reftable")
        monkeypatch.setenv("GIT_DEFAULT_REF_FORMAT", "reftable")
    dest = upstream.dest
    if case == "manual":
        upstream.git("clone", "-q", upstream.spec, str(dest))
    else:
        live_clone(upstream)
    if case == "owner":
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")  # GitHub's runners trust every folder in the system config
        monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    elif case in ("timeout", "upstream-timeout"):
        run = service_repo._run_git

        def timeout(args, **kwargs):
            if case == "timeout" or ("rev-parse" in args and "@{u}" in args):
                raise subprocess.TimeoutExpired(args, 1)
            return run(args, **kwargs)

        monkeypatch.setattr(service_repo, "_run_git", timeout)
    elif case == "symlink":
        dest.symlink_to(dest.rename(dest.with_name("elsewhere")), target_is_directory=True)
    elif case == "no-config":
        (dest / ".git" / "config").unlink()
    service_repo.write_stamp(service_repo.stamp_for(dest))
    caplog.clear()
    assert services.discover_services() == ([dest / "EXAMPLE" / "__init__.py"], [])
    if case in ("owner", "timeout", "upstream-timeout", "symlink", "no-config", "remote"):
        [warning] = warnings_in(caplog)
        assert "existing copy" in warning and dest.name not in warning and str(upstream.repo) not in warning
        source = dest / "EXAMPLE" / "__init__.py"
        source.write_text("local work")
        service_repo.stamp_for(dest).unlink()
        assert service_repo.resolve_service_repo(upstream.spec, force=True) == dest
        staging = service_repo.StagedServiceRepos()
        try:
            staging.stage([upstream.spec], data_dir=upstream.data, force=True)
            staging.promote()
            assert source.read_text() == "local work"
        finally:
            staging.cleanup()


@pytest.mark.parametrize("alternate", ["default", "suffix", "password", "token"])
def test_equivalent_repo_entries_share_the_existing_checkout(upstream, monkeypatch, alternate):
    from downstream.downloader.core.config import config

    url = "https://git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    monkeypatch.setattr(config.directories, "data", upstream.data)
    other = {
        "default": url + "@main",
        "suffix": url.removesuffix(".git"),
        "password": url.replace("://", "://user:madeup@"),
        "token": url.replace("://", "://madeup@"),
    }[alternate]
    monkeypatch.setattr(config.directories, "services", [url])
    dest = service_repo.resolve_service_repo(url)
    assert dest is not None
    for entries in ([other], [url, other], [other, url]):
        config.directories.services = entries
        for spec in entries:
            assert service_repo.resolve_service_repo(spec) == dest
        staging = service_repo.StagedServiceRepos()
        try:
            staging.stage(entries, data_dir=upstream.data)
            assert [repo.dest for repo in staging.repos] == [dest]
            staging.promote()
        finally:
            staging.cleanup()


def test_attached_branch_at_the_requested_tag_is_not_a_tag_checkout(tagged_repo, monkeypatch):
    url, dest = tagged_repo
    git_out(dest, "checkout", "-qb", "mine")
    before = clone_state(dest)
    assert service_repo.resolve_service_repo(f"{url}@v2") is None
    assert service_repo.refresh_repo(f"{url}@v2") == (None, [])
    assert clone_state(dest) == before
    monkeypatch.setattr(service_repo.binaries, "Git", None)
    assert service_repo.resolve_service_repo(f"{url}@v2") is None


@pytest.mark.parametrize("annotated", [False, True])
def test_tag_promotion_and_rollback_preserve_the_tag_object(upstream, tagged_repo, annotated):
    url, dest = tagged_repo
    spec = f"{url}@v1"
    if annotated:
        upstream.git("tag", "-fa", "-m", "first", "v1", "v1^{}")
    assert service_repo.refresh_repo(spec) == (dest, ["~EXAMPLE"])
    old, old_tag = service_repo.head(dest), service_repo.head_of(dest, "refs/tags/v1")
    upstream.git("tag", "-f", *(["-a", "-m", "second"] if annotated else []), "v1")
    new_tag = service_repo.head_of(upstream.repo, "refs/tags/v1")
    service_repo.stamp_for(dest).unlink()
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage([spec], data_dir=upstream.data)
        staging.promote()
        assert service_repo.head(dest) == service_repo.head(upstream.repo)
        assert service_repo.head_of(dest, "refs/tags/v1") == new_tag
        service_repo.write_stamp(service_repo.stamp_for(dest))
        assert service_repo.resolve_service_repo(spec) == dest
    finally:
        staging.cleanup()
    assert service_repo.head(dest) == old
    assert service_repo.head_of(dest, "refs/tags/v1") == old_tag
    assert service_repo.resolve_service_repo(f"{url}@v2") is None


def test_running_server_recovers_a_refused_pin_and_follows_a_moved_tag(upstream, handmade, monkeypatch):
    import asyncio

    import yaml

    from downstream.downloader.core import config as config_module
    from downstream.downloader.core import services
    from downstream.downloader.core.engine import EmbeddedEngine, EngineError

    url = "https://git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    (upstream.repo / "RELEASE").mkdir()
    for version in (1, 2):
        upstream.commit(f"class RELEASE: VERSION = {version}\n", "RELEASE/__init__.py")
        upstream.git("tag", f"v{version}")
    local = upstream.dest.parent.parent
    dest = local / "_repos" / service_repo.slug(url)
    engine = EmbeddedEngine()

    def reload(pin):
        entries = [str(local), f"{url}@{pin}"]
        config_module.get_config_path().write_text(yaml.safe_dump({"directories": {"services": entries}}))
        assert asyncio.run(engine.system.reload()).applied
        return services.MODULES["RELEASE"].VERSION

    try:
        assert reload("v1") == 1
        (dest / "notes").write_text("keep")
        with pytest.raises(EngineError) as error:
            reload("v2")
        assert "move the clone folder aside" in str(error.value)
        assert "reload the configuration" in str(error.value)
        assert services.MODULES["RELEASE"].VERSION == 1
        saved = dest.rename(upstream.repo.parent / "saved")
        assert reload("v2") == 2
        assert (saved / "notes").read_text() == "keep"

        assert service_repo.refresh_repo(f"{url}@v1") == (dest, ["~RELEASE"])
        assert reload("v1") == 1
        upstream.commit("class RELEASE: VERSION = 3\n", "RELEASE/__init__.py")
        upstream.git("tag", "-f", "v1")
        service_repo.stamp_for(dest).unlink()
        assert reload("v1") == 3
        assert reload("v1") == 3
        with pytest.raises(EngineError):
            reload("v2")
        assert services.MODULES["RELEASE"].VERSION == 3
    finally:
        sys.modules.pop("downstream.services.RELEASE", None)


@pytest.mark.parametrize("via", ["refresh", "discovery", "reload"])
def test_incomplete_service_list_keeps_accounts_when_a_dirty_clone_returns(upstream, monkeypatch, via):
    from downstream.downloader.core import services
    from downstream.downloader.core.api.auth_policy import validate_server_accounts
    from downstream.downloader.core.config import config

    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [upstream.spec])
    monkeypatch.setattr(config, "serve", {"server_accounts": {"EXAMPLE": True, "TYPO": True}})
    monkeypatch.setattr(service_repo, "_FOLDER_ERROR_LOGS", {})
    monkeypatch.setattr(services, "DEFERRED_ACCOUNTS", None)
    for name in ("SERVICES", "MODULES", "ALIASES", "DIRTY_REPOS", "FOLDER_ERROR_RETRIES", "SHADOWED"):
        monkeypatch.setattr(services, name, type(getattr(services, name))())
    dest = live_clone(upstream)
    source = dest / "EXAMPLE" / "__init__.py"
    source.write_text("class EXAMPLE: pass\n")
    with monkeypatch.context() as startup:
        startup.setattr(services, "_STARTUP_DISCOVERY", True)

        def denied(*args, **kwargs):
            raise PermissionError(errno.EACCES, "unreadable")

        startup.setattr(services, "resolve_service_repo", denied)
        assert services.discover_services() == ([], [])
        accounts = validate_server_accounts()
    upstream.repo.rename(upstream.repo.with_name("offline.git"))
    if via == "refresh":
        assert services.refresh_and_reload()[0]["updated"] is False
    elif via == "reload":
        services.reload_services(["UNRELATED"])
    else:
        services.discover_services()
    assert accounts == {"EXAMPLE": True, "TYPO": True}
    assert source.read_text() == "class EXAMPLE: pass\n"
    service_repo.write_stamp(service_repo.stamp_for(dest))
    services.discover_services()
    assert accounts == {"EXAMPLE": True}


@pytest.mark.parametrize("pin", ["main", "dev", "v2"])
@pytest.mark.parametrize("pinned_first", [False, True])
def test_a_first_clone_decides_whether_two_entries_agree(upstream, monkeypatch, caplog, pinned_first, pin):
    from downstream.downloader.core import services
    from downstream.downloader.core.config import config

    upstream.git("branch", "dev")
    upstream.git("tag", "v2")
    url = "https://git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    entries = [url, f"{url}@{pin}"]
    if pinned_first:
        entries.reverse()
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", entries)
    staging = service_repo.StagedServiceRepos()
    staging.stage(entries, data_dir=upstream.data)
    finish_reload(staging)
    paths, _ = services.discover_services()
    if pin != "main" and not pinned_first:
        assert paths == [] and "conflicting entries" in caplog.text
        return
    assert [path.parent.stem for path in paths] == ["EXAMPLE"]
    assert services.discover_services()[0] == paths
    [dest] = {path.parent.parent for path in paths}
    assert git_out(dest, "branch", "--show-current").strip() == ("" if pin == "v2" else pin)
    if pin != "main":
        assert "could not match" in caplog.text


def test_a_pinned_reload_survives_a_git_check_that_turns_inconclusive(upstream, monkeypatch):
    dest = live_clone(upstream)
    service_repo.write_stamp(service_repo.stamp_for(dest))
    old = service_repo.head(dest)
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    assert [repo.path for repo in staging.repos] == [dest]
    run = service_repo._run_git

    def timeout(args, **kwargs):
        if "remote.origin.url" in args:
            raise subprocess.TimeoutExpired(args, 1)
        return run(args, **kwargs)

    monkeypatch.setattr(service_repo, "_run_git", timeout)
    finish_reload(staging)
    assert service_repo.head(dest) == old


@pytest.mark.parametrize("release_tag", [False, True])
@pytest.mark.parametrize("stopped", ["promotion", "rollback"])
def test_a_tag_checkout_left_between_two_git_steps_keeps_running_and_updates(
    upstream, monkeypatch, caplog, stopped, release_tag
):
    """Promotions before this version always left the first state: the new commit beside the old local tag."""
    from downstream.downloader.core.config import config

    url = "https://git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    spec = f"{url}@v1"
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [spec])
    old = service_repo.head(upstream.repo)
    upstream.git("tag", "v1")
    dest = service_repo.resolve_service_repo(spec)
    if release_tag:
        git_out(dest, "tag", "v1.0.0")
    new = upstream.commit("X = 2\n")
    upstream.git("tag", "-f", "v1")
    service_repo.stamp_for(dest).unlink(missing_ok=True)
    staging = service_repo.StagedServiceRepos()
    staging.stage([spec], data_dir=upstream.data)
    run = service_repo._run_git

    class Killed(BaseException):
        pass

    def kill(args, **kwargs):
        moves = [word for word in ("reset", "checkout", "update-ref") if word in args]
        if moves and seen and moves[0] != seen[0]:
            raise Killed
        seen.extend(moves)
        return run(args, **kwargs)

    seen = []
    if stopped == "rollback":
        staging.promote()
    monkeypatch.setattr(service_repo, "_run_git", kill)
    with pytest.raises(Killed):
        staging.promote() if stopped == "promotion" else staging.rollback()
    monkeypatch.setattr(service_repo, "_run_git", run)
    assert (service_repo.head(dest) == service_repo.head_of(dest, "v1")) is False
    service_repo.write_stamp(service_repo.stamp_for(dest))
    caplog.clear()
    assert service_repo.resolve_service_repo(spec) == dest and not warnings_in(caplog)
    assert service_repo.head(dest) in (old, new)
    service_repo.stamp_for(dest).unlink()
    again = service_repo.StagedServiceRepos()
    again.stage([spec], data_dir=upstream.data)
    finish_reload(again)
    assert service_repo.head(dest) == service_repo.head_of(dest, "v1") == new


def test_a_moved_tag_from_an_older_promotion_keeps_running(upstream, tagged_repo, caplog):
    url, dest = tagged_repo
    assert service_repo.refresh_repo(f"{url}@v1") == (dest, ["~EXAMPLE"])
    moved = upstream.commit("X = 3\n")
    git_out(dest, "fetch", "-q", "--no-tags", "--depth", "1", upstream.spec, moved)
    git_out(dest, "reset", "-q", "--hard", moved)
    service_repo.write_stamp(service_repo.stamp_for(dest))
    caplog.clear()
    assert service_repo.resolve_service_repo(f"{url}@v1") == dest
    assert not warnings_in(caplog)
    assert service_repo.resolve_service_repo(f"{url}@v2") is None
    # Git can drop old reflog entries. Then nothing names the tag, and the copy still runs.
    git_out(dest, "reflog", "expire", "--expire=now", "--all")
    assert service_repo.resolve_service_repo(f"{url}@v1") == dest
    [warning] = warnings_in(caplog)
    assert "could not check" in warning and dest.name not in warning


def test_a_clone_published_meanwhile_is_kept_when_git_cannot_check_it(upstream, monkeypatch):
    staging = service_repo.StagedServiceRepos()
    staging.stage([upstream.spec], data_dir=upstream.data)
    service_repo.shallow_clone(upstream.spec, None, upstream.dest)
    published = upstream.dest.stat().st_ino
    run = service_repo._run_git

    def timeout(args, **kwargs):
        if "remote.origin.fetch" in args:
            raise subprocess.TimeoutExpired(args, 1)
        return run(args, **kwargs)

    monkeypatch.setattr(service_repo, "_run_git", timeout)
    finish_reload(staging)
    assert upstream.dest.stat().st_ino == published


def stale_discovery(dest, spec):
    service_repo.stamp_for(dest).unlink(missing_ok=True)
    return service_repo.resolve_service_repo(spec)


@pytest.mark.parametrize("annotated", [False, True])
@pytest.mark.parametrize("why", ["older", "rewritten", "blocked", "rolled back", "killed refresh"])
def test_a_pinned_tag_that_cannot_be_followed_keeps_its_service(upstream, monkeypatch, why, annotated):
    from downstream.downloader.core.config import config

    url = "https://git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    spec = f"{url}@stable"
    upstream.git("tag", "v1")
    upstream.commit("X = 2\n")
    tag = ("tag", "-f", *(("-a", "-m", "release") if annotated else ()), "stable")
    upstream.git(*tag)
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [spec])
    dest = service_repo.resolve_service_repo(spec)
    git_out(dest, "tag", "-f", "v2.0.0")
    old = service_repo.head(dest)
    if why == "older":
        git_out(dest, "fetch", "-q", "--unshallow")  # with its history, Git calls HEAD up to date
        upstream.git(*tag, "v1^{}")
    elif why == "rewritten":
        upstream.git("checkout", "-q", "--orphan", "rewritten")
        upstream.commit("X = 9\n")
        upstream.git(*tag)
    else:
        (upstream.repo / "NEW").mkdir()
        upstream.commit("X = 3\n", "NEW/__init__.py")
        upstream.git(*tag)
    if why == "blocked":
        (dest / "NEW").mkdir()
        (dest / "NEW" / "__init__.py").write_text("mine")
    if why == "rolled back":
        service_repo.stamp_for(dest).unlink(missing_ok=True)
        staging = service_repo.StagedServiceRepos()
        staging.stage([spec], data_dir=upstream.data)
        staging.promote()
        staging.cleanup()
    elif why == "killed refresh":
        run = service_repo._run_git

        def kill(args, **kwargs):
            if "reset" in args:
                raise KeyboardInterrupt
            return run(args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(service_repo, "_run_git", kill)
            with pytest.raises(KeyboardInterrupt):
                service_repo.refresh_repo(spec)
    else:
        assert stale_discovery(dest, spec) == dest
        assert git_out(dest, "rev-parse", "stable^{commit}").strip() == old
    assert service_repo.head(dest) == old
    for _ in range(2):
        assert service_repo.resolve_service_repo(spec) == dest
    service_repo.stamp_for(dest).unlink(missing_ok=True)
    staging = service_repo.StagedServiceRepos()
    try:
        staging.stage([spec], data_dir=upstream.data)
    finally:
        staging.cleanup()
    assert service_repo.resolve_service_repo(f"{url}@v1") is None


@pytest.mark.parametrize("annotated", [False, True])
def test_the_daily_update_follows_the_configured_tag(upstream, tagged_repo, monkeypatch, annotated):
    from downstream.downloader.core.config import config

    url, dest = tagged_repo  # cloned at v2
    spec = f"{url}@stable"
    tag = ("tag", "-f", *(("-a", "-m", "release") if annotated else ()))
    upstream.git(*tag, "stable")
    monkeypatch.setattr(config.directories, "services", [spec])
    assert service_repo.refresh_repo(spec)[0] == dest
    kept = service_repo.head(dest)
    moved = upstream.commit("X = 3\n")
    upstream.git(*tag, "v2")
    assert stale_discovery(dest, spec) == dest and service_repo.head(dest) == kept
    assert service_repo.resolve_service_repo(spec) == dest
    upstream.git(*tag, "stable")
    assert stale_discovery(dest, spec) == dest and service_repo.head(dest) == moved
    assert git_out(dest, "rev-parse", "stable^{commit}").strip() == moved
    assert service_repo.resolve_service_repo(spec) == dest


def test_a_clone_an_older_version_moved_to_another_tag_is_refused(upstream, tagged_repo):
    url, dest = tagged_repo  # cloned at v2
    upstream.commit("X = 3\n")
    upstream.git("tag", "stable")
    assert service_repo.refresh_repo(f"{url}@stable")[0] == dest
    upstream.commit("X = 4\n")
    upstream.git("tag", "-f", "v2")
    git_out(dest, "pull", "-q", "--ff-only")  # what older versions ran each day
    service_repo.write_stamp(service_repo.stamp_for(dest))
    assert "v2" in git_out(dest, "tag", "--points-at", "HEAD").split()
    assert service_repo.resolve_service_repo(f"{url}@stable") is None


@pytest.mark.parametrize("detached", [False, True])
def test_the_daily_update_follows_a_named_branch(upstream, monkeypatch, detached):
    from downstream.downloader.core.config import config

    url = "https://git.invalid/o/svc.git"
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", url)
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [f"{url}@main"])
    dest = service_repo.resolve_service_repo(f"{url}@main")
    if detached:
        git_out(dest, "checkout", "-q", "--detach")
    newer = upstream.commit("X = 2\n")
    assert stale_discovery(dest, f"{url}@main") == dest and service_repo.head(dest) == newer


def test_a_branch_checkout_with_a_detached_head_keeps_running(upstream, monkeypatch):
    from downstream.downloader.core.config import config

    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", [upstream.spec])
    dest = live_clone(upstream)
    git_out(dest, "checkout", "-q", "--detach")
    service_repo.write_stamp(service_repo.stamp_for(dest))
    assert service_repo.resolve_service_repo(upstream.spec) == dest


@pytest.mark.parametrize("command", [("checkout", "-q"), ("reset", "-q", "--hard")])
def test_a_tag_checked_out_by_hand_is_refused_under_another_pin(upstream, tagged_repo, command):
    url, dest = tagged_repo  # cloned at v2
    git_out(dest, "fetch", "-q", "--depth", "1", "origin", "refs/tags/v1:refs/tags/v1")
    git_out(dest, *command, "v1")
    assert service_repo.resolve_service_repo(f"{url}@v2") is None
    assert service_repo.resolve_service_repo(f"{url}@v1") == dest


def test_a_switched_tag_without_a_reflog_runs_with_a_warning(tagged_repo, caplog):
    url, dest = tagged_repo
    assert service_repo.refresh_repo(f"{url}@v1")[0] == dest
    git_out(dest, "reflog", "expire", "--expire=now", "--all")
    caplog.clear()
    assert service_repo.resolve_service_repo(f"{url}@v2") == dest
    [warning] = warnings_in(caplog)
    assert "could not check" in warning


def test_a_daily_update_stopped_before_it_moved_the_tag_keeps_updating(upstream, tagged_repo):
    url, dest = tagged_repo  # cloned at v2
    spec = f"{url}@stable"
    upstream.commit("X = 3\n")
    upstream.git("tag", "stable")
    assert service_repo.refresh_repo(spec)[0] == dest
    first = service_repo.head(dest)
    upstream.commit("X = 4\n")
    upstream.git("tag", "-f", "stable")
    assert stale_discovery(dest, spec) == dest
    git_out(dest, "update-ref", "refs/tags/stable", first)
    git_out(dest, "reflog", "delete", "HEAD@{1}")  # the refresh to stable, so only the daily update names it
    newer = upstream.commit("X = 5\n")
    upstream.git("tag", "-f", "stable")
    assert stale_discovery(dest, spec) == dest and service_repo.head(dest) == newer


def test_a_branch_made_by_hand_from_a_tag_is_refused(tagged_repo):
    url, dest = tagged_repo
    assert service_repo.refresh_repo(f"{url}@v1")[0] == dest
    git_out(dest, "checkout", "-q", "-b", "mine")
    assert service_repo.resolve_service_repo(f"{url}@v1") is None


def test_two_addresses_for_one_clone_folder_conflict(upstream, monkeypatch, caplog):
    from downstream.downloader.core.config import config

    specs = ["https://git.invalid/o/svc.git", "http://git.invalid/o/svc.git"]
    [name] = {service_repo.parse_spec(spec)[2] for spec in specs}
    set_git_config(monkeypatch, upstream.repo.parent, f"url.{upstream.spec}.insteadOf", specs[0])
    monkeypatch.setattr(config.directories, "data", upstream.data)
    monkeypatch.setattr(config.directories, "services", specs)
    assert [service_repo.resolve_service_repo(spec) for spec in specs] == [None, None]
    assert "conflicting entries" in caplog.text and not (upstream.base / name).exists()
