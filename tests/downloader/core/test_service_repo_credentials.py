"""No part of a service repo address that could be a password reaches a log line, an exception or the API.

Every credential here is made up. A fake Git repeats the address it was given, as the real one can; the tests
that start the real Git only ever connect to a closed port on this machine.
"""

from __future__ import annotations

import logging
import random
import subprocess
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, unquote

import click
import pytest
from click.testing import CliRunner

from downstream.downloader.core import service_repo, services
from downstream.downloader.core.config import config

HOST = "example.com/x/repo"
FOLDER = "example.com__x__repo"


@pytest.mark.parametrize(
    "spec, url, branch, folder",
    [
        # credentials: the address as given, and a folder without them
        *(
            (f"{url}{suffix}", url, branch, FOLDER)
            for url in (
                f"https://someuser:madeup@{HOST}.git",
                f"https://madetoken@{HOST}",
                f"http://someuser:made%40up@{HOST}.git",
                f"https://someuser:made@up@{HOST}.git",
                f"ftp://someuser:madeup@{HOST}.git",
                f"https://someuser:made?up@{HOST}.git",  # Git can't read these two, but the folder stays clean
                f"https://someuser:made/up@{HOST}.git",
            )
            for suffix, branch in (("", None), ("@main", "main"), ("@feature/one", "feature/one"))
        ),
        # every other form reads as it always has
        (f"https://{HOST}.git", f"https://{HOST}.git", None, FOLDER),
        (f"https://{HOST}@feature/one", f"https://{HOST}", "feature/one", FOLDER),
        (f"https://{HOST}@a@b", f"https://{HOST}@a", "b", "a"),
        ("http://[::1]:8443/x/repo@main", "http://[::1]:8443/x/repo", "main", "[__1]__8443__x__repo"),
        (
            "https://example.com:8443/x/repo@main",
            "https://example.com:8443/x/repo",
            "main",
            "example.com__8443__x__repo",
        ),
        ("https://example.com?repo=x@main", "https://example.com?repo=x", "main", "example.com?repo=x"),
        (f"https://{HOST}?token=madeup@main", f"https://{HOST}?token=madeup", "main", f"{FOLDER}?token=madeup"),
        (f"https://{HOST}.git;id=madeup", f"https://{HOST}.git;id=madeup", None, f"{FOLDER}.git;id=madeup"),
        ("owner/repo", "https://github.com/owner/repo", None, "github.com__owner__repo"),
        ("owner/repo@branch", "https://github.com/owner/repo", "branch", "github.com__owner__repo"),
        ("git@example.com:x/repo.git", "git@example.com:x/repo.git", None, FOLDER),
        (f"ssh://git@{HOST}.git", f"ssh://git@{HOST}.git", None, FOLDER),
        (f"ssh://someuser:madeup@{HOST}", f"ssh://someuser:madeup@{HOST}", None, FOLDER),
        ("file:///srv/x/repo.git@main", "file:///srv/x/repo.git", "main", "srv__x__repo"),
        ("file://srv@feature/one", "file://srv", "feature/one", "srv"),
    ],
)
def test_parse_spec_never_reads_credentials_as_a_branch(spec, url, branch, folder):
    assert service_repo.parse_spec(spec) == (url, branch, folder)


class FakeGit:
    """Stands in for Git. A command in ``fails`` exits 128 and repeats the address, whole, decoded and in pieces."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, remote: str = "") -> None:
        self.remote = remote
        self.fails: set[str] = set()
        self.dirty = False
        self.calls: list[list[str]] = []
        monkeypatch.setattr(service_repo.binaries, "Git", "git")
        monkeypatch.setattr(service_repo.subprocess, "run", self.run)

    def run(self, args: list[str], **kwargs) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(args)
        command = args[1] if args[1] == "clone" else args[3]
        url, folder = (args[-2], args[-1]) if command == "clone" else (self.remote, args[2])
        if command in self.fails:
            encoded = quote(unquote(url), safe="").lower()
            error = "\n".join(
                f"fatal: unable to access '{text}' in '{folder}/.git': no such host"
                for text in (url, unquote(url), encoded, *url.replace("?", "@").split("@"))
            )
            raise subprocess.CalledProcessError(128, args, stderr=error.encode())
        out = b""
        if command == "clone":
            Path(folder).mkdir(parents=True, exist_ok=True)
        elif command == "remote":
            out = f"origin\t{url} (fetch)\norigin\t{url} (push)\n".encode()
        elif command == "status" and self.dirty:
            out = b" M EXAMPLE/__init__.py\n"
        elif command == "rev-parse":
            out = b"0123abc\n"
        return subprocess.CompletedProcess(args, 0, out, b"")


@pytest.fixture
def base(tmp_path, monkeypatch, caplog) -> Path:
    """The folder that holds the clones, with every log line captured."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(config.directories, "data", tmp_path)
    monkeypatch.setattr(config.directories, "services", [])
    monkeypatch.setattr(config, "services_repo_force", False)
    for name in ("DIRTY_REPOS", "SHADOWED", "LOAD_ERRORS", "SERVICES"):
        monkeypatch.setattr(services, name, [])
    for name in ("MODULES", "ALIASES", "LOADED_COMMITS"):
        monkeypatch.setattr(services, name, {})
    return tmp_path / "services_repos"


def drive(spec: str, git: FakeGit, base: Path, caplog) -> str:
    """Take ``spec`` through every message a service repo has, and return all the text a person could read."""
    caplog.clear()
    said: list[object] = []
    config.directories.services = [spec]
    url, branch, folder = service_repo.parse_spec(spec)
    git.remote, git.fails, git.dirty = url, set(), False
    dest, stamp = base / folder, service_repo.stamp_for(base / folder)

    service_repo.binaries.Git = None
    service_repo.clone(url, branch, dest, stamp)
    service_repo.binaries.Git = "git"
    git.fails = {"clone"}
    service_repo.clone(url, branch, dest, stamp)
    said.append(services.refresh_and_reload())
    service_repo.stage_service_repo(spec, base, base / ".staging-x")
    git.fails = set()
    assert service_repo.clone(url, branch, dest, stamp) == dest
    assert [call for call in git.calls if call[1] == "clone"][-1][-2] == url  # Git still gets the real address

    git.fails = {"pull", "fetch", "ls-files", "clone"}
    service_repo.pull(dest, stamp)
    service_repo.force_sync(dest, stamp)
    said.append(services.refresh_and_reload())
    (dest / "EXAMPLE").mkdir(exist_ok=True)
    (dest / "EXAMPLE" / "__init__.py").write_text("raise ImportError(f'cannot import name x ({__file__})')\n")
    service_repo.surviving_untracked_services(dest, base / ".staging-x")
    stamp.unlink()
    service_repo.stage_service_repo(spec, base, base / ".staging-x")

    said.append(services._scan_service_dirs([dest, dest])[1])
    with pytest.raises(RuntimeError) as broken:
        services.load_service(dest / "EXAMPLE" / "__init__.py")
    said.append(broken.value)

    staging = service_repo.StagedServiceRepos()
    staged = service_repo.StagedServiceRepo(
        spec=spec, dest=dest, path=base / ".staging-x" / folder, sha="1", live_head="0123abc"
    )
    for fails in ({"fetch"}, {"reset"}, {"update-ref"}, set()):
        git.fails, git.dirty = fails, not fails
        staging.repos = [staged]
        with pytest.raises(service_repo.PromotionError) as refused:
            staging.promote()
        assert refused.value.__cause__ is None and refused.value.__suppress_context__
        said.append(refused.value)
    with pytest.raises(service_repo.DirtyServiceRepo) as local:
        service_repo.pull(dest, stamp)
    said.append(local.value)
    services.DIRTY_REPOS.clear()
    services.discover_services()
    with pytest.raises(click.ClickException) as refused_load:
        services.check_load_errors()
    said.append(refused_load.value.message)
    services.log_load_issues()
    return "\n".join([caplog.text, *map(str, said)])


ORDINARY = [
    ("https://someuser:madeup@example.com/x/repo.git", "example.com/x/repo"),
    ("https://someuser:madeup@example.com/x/repo.git@main", "example.com/x/repo"),
    ("https://madetoken@example.com/x/repo", "example.com/x/repo"),
    ("https://madetoken@example.com/x/repo@main", "example.com/x/repo"),
    ("https://someuser:made%40up@example.com/x/repo", "example.com/x/repo"),
    ("http://someuser:madeup@example.com:8443/x/repo", "example.com/x/repo"),
    ("ssh://someuser:madeup@example.com:22/x/repo.git", "example.com/x/repo"),
    ("https://example.com/x/repo.git", "example.com/x/repo"),
    ("ssh://git@example.com/x/repo.git", "example.com/x/repo"),
    ("git@example.com:x/repo.git", "example.com/x/repo"),
    ("owner/repo", "github.com/owner/repo"),
    ("owner/repo@branch", "github.com/owner/repo"),
]

# the addresses that #658 failed on, and others that Git, parse_spec() and the redaction each split their own way
UNUSUAL = [
    'https://git.invalid/o/svc.git?k=a"b@madeup@main',
    "https://git.invalid/o/svc.git;jsessionid=madeup@main",
    "ssh://madeup?tail@git.invalid/o/svc.git",
    "file:///srv/madeup repos/my svc.git",
    "https://git.invalid/o/svc.git?token=madeup",
    "https://git.invalid/o/svc.git?token=madeup@main",
    "https://git.invalid/o/svc.git#madeup",
    "https://git.invalid/t/madeup/o/svc.git",
    "https://madeup/o/svc@git.invalid/o/svc.git",
    "https://someuser:12/madeup/svc@git.invalid/o/svc.git",
    "https://someuser:made up@git.invalid/o/svc.git",
    "https://git.invalid/o/svc.git\nmadeup",
]


@pytest.mark.parametrize("spec, name", ORDINARY)
def test_every_message_names_an_ordinary_repo_without_its_credentials(spec, name, base, monkeypatch, caplog):
    said = drive(spec, FakeGit(monkeypatch), base, caplog)
    for secret in ("someuser", "madeup", "made%40up", "made@up", "madetoken"):
        assert secret not in said
    assert service_repo.HIDDEN_ADDRESS not in said
    for line in (
        f"git not found on PATH; cannot fetch service repo {name}",
        f"failed to clone service repo {name}: ",
        f"cloned service repo {name}",
        f"could not update service repo {name}, using existing copy: ",
        f"could not force-refresh service repo {name}, using existing copy: ",
        f"could not stage service repo {name}, validating the existing copy: ",
        f"could not update service repo {name}: it has local changes",
        f"EXAMPLE: using {name}/EXAMPLE/__init__.py, ignoring duplicate {name}/EXAMPLE/__init__.py",
        f"'spec': '{name}'",
        f"Service repo has local changes, not refreshing:\n  - {name}",
    ):
        assert line in said


@pytest.mark.parametrize("spec", UNUSUAL)
def test_no_message_repeats_any_part_of_an_unusual_address(spec, base, monkeypatch, caplog):
    said = drive(spec, FakeGit(monkeypatch), base, caplog)
    for part in ("madeup", "someuser", "git.invalid", "svc"):
        assert part not in said
    assert f"cloned service repo {service_repo.HIDDEN_ADDRESS}" in said
    assert service_repo.HIDDEN_ERROR in said


def test_no_message_repeats_a_secret_from_generated_addresses(base, monkeypatch, caplog):
    """Odd characters in odd places. The seed is fixed, so a failure always comes back."""
    rng = random.Random(601)
    git = FakeGit(monkeypatch)
    words = ("madeup", "madepass", "madetoken")
    odd = [*"@:/?#;&=%\"'\\ <>[]{}|^`~!$*(),+._-", "//", "://", "@@", "%40", "%2f", "%3F", "é", "\t", "\n", ".git", "0"]

    def secret() -> str:
        glue = [rng.choice(odd) if rng.random() < 0.4 else "" for _ in range(4)]
        picked = [rng.choice(words) for _ in range(3)]
        return glue[0] + picked[0] + glue[1] + picked[1] + glue[2] + picked[2] + glue[3]

    shapes: list[Callable[[], str]] = [
        lambda: f"https://{secret()}@git.example.com/owner/repo",
        lambda: f"http://{rng.choice(('git', secret()))}:{secret()}@git.example.com:8443/owner/repo.git",
        lambda: f"https://u:{rng.randrange(99)}/{secret()}@git.example.com/owner/repo.git",
        lambda: f"ssh://{secret()}@git.example.com/owner/repo.git",
        lambda: f"https://git.example.com/owner/repo.git{rng.choice('?;#&')}token={secret()}",
        lambda: f"https://u:p@git.example.com/owner/repo?a=b{rng.choice('&;')}{secret()}",
        lambda: f"https://git.example.com/{secret()}/owner/repo.git",
        lambda: f"file:///srv/{secret()}/repo.git",
    ]
    named = 0
    for _ in range(300):
        spec = rng.choice(shapes)() + rng.choice(("", "@main", "@feature/one"))
        if not service_repo.is_repo_spec(spec):
            continue
        said = drive(spec, git, base, caplog)
        assert not [word for word in words if word in unquote(said)], repr(spec)
        named += "cloned service repo git.example.com/owner/repo" in said
    assert 15 < named < 285  # both kinds were tried


def real_clone(base: Path, tmp_path: Path, url: str) -> Path:
    """A clone made by the real Git whose own config then names ``url``, which no setting or argument does."""
    git = str(service_repo.binaries.Git)
    upstream, dest = tmp_path / "upstream", base / service_repo.parse_spec(url)[2]
    for args in (
        ["init", "-q", "-b", "main", str(upstream)],
        ["-C", str(upstream), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
        ["clone", "-q", str(upstream), str(dest)],
        ["-C", str(dest), "remote", "set-url", "origin", url],
    ):
        subprocess.run([git, *args], check=True, capture_output=True)
    return dest


@pytest.mark.skipif(not service_repo.binaries.Git, reason="git not found")
@pytest.mark.parametrize(
    "url, name",
    [
        ("https://someuser:madeup@127.0.0.1:9/x/repo.git", "127.0.0.1/x/repo"),
        ("https://madetoken@127.0.0.1:9/x/repo.git", "127.0.0.1/x/repo"),
        ("https://127.0.0.1:9/x/repo.git?token=madeup", "(address hidden)"),
    ],
)
def test_real_git_failures(url, name, base, tmp_path, caplog):
    """A failed clone, staging, pull and forced refresh say why for a known address, and only that they failed if not."""
    address, branch, folder = service_repo.parse_spec(url)
    assert service_repo.clone(address, branch, base / folder, base / "stamp") is None
    assert service_repo.stage_service_repo(url, base, base / ".staging-x") is None
    dest = real_clone(base, tmp_path, url)
    service_repo.pull(dest, base / "stamp")
    service_repo.force_sync(dest, base / "stamp")
    lines = [record.getMessage() for record in caplog.records if record.name == "services"]
    assert len(lines) == 4
    for line in lines:
        assert f"service repo {name}" in line
        assert ("127.0.0.1 port 9" in line) == (name != "(address hidden)")
    for secret in ("someuser", "madeup", "madetoken"):
        assert secret not in caplog.text


def test_git_text_is_hidden_when_another_remote_or_the_folder_is_unusual(base, monkeypatch, caplog):
    """The clone's config decides: a changed address leaves the old folder name, and a pull can use another remote."""
    git = FakeGit(monkeypatch, "https://example.com/x/repo.git")
    git.fails = {"pull"}
    service_repo.pull(base / "example.com__x__repo.git?token=madeup", base / "stamp")
    assert "service repo example.com/x/repo, using existing copy: Git's message is hidden" in caplog.text

    git.remote = "https://example.com/x/repo.git (fetch)\nother\thttps://example.com/x/repo.git?token=madeup"
    service_repo.pull(base / FOLDER, base / "stamp")
    assert caplog.text.count(service_repo.HIDDEN_ERROR) == 2
    assert "madeup" not in caplog.text


def test_a_token_too_long_for_a_folder_name_stays_out_of_the_error(base, monkeypatch, caplog):
    """The operating system's own error repeats the folder it can't look up."""
    git = FakeGit(monkeypatch)
    git.fails = {"clone"}
    spec = "https://example.com/x/repo.git?token=" + "madeup" * 60
    config.directories.services = [spec]
    assert services.discover_services() == ([], [])
    assert services.discover_candidate_service_paths([spec]) == []
    assert services.refresh_and_reload()[0]["updated"] is False
    staging = service_repo.StagedServiceRepos()
    staging.stage([spec], data_dir=base.parent)
    staging.cleanup()
    assert "failed to clone service repo (address hidden)" in caplog.text
    assert "madeup" not in caplog.text


def test_a_failed_move_does_not_name_the_folder(base, monkeypatch):
    git = FakeGit(monkeypatch)
    staging = service_repo.StagedServiceRepos()
    staging.stage(["https://example.com/x/repo.git?token=madeup@main"], data_dir=base.parent)
    [staged] = staging.repos
    staged.path.rmdir()
    with pytest.raises(service_repo.PromotionError) as refused:
        staging.promote()
    assert str(refused.value) == "could not update service repo (address hidden): No such file or directory"
    assert git.calls


@pytest.mark.parametrize(
    "spec, name",
    [
        ("https://someuser:madeup@example.com/x/repo.git@main", "example.com/x/repo"),
        ("https://example.com/x/repo.git?token=madeup@main", "(address hidden)"),
    ],
)
def test_commands_print_the_name_only(spec, name, base, monkeypatch, caplog):
    from downstream.downloader.commands import env, util

    git = FakeGit(monkeypatch)
    config.directories.services = [spec]
    for fails, line in (
        ({"clone"}, f"Failed to update {name} (see log)."),
        (set(), f"Updated {name} cloned (new)"),
        (set(), f"Up to date: {name}"),
    ):
        git.fails = fails
        assert CliRunner().invoke(util.refresh_services).exit_code == 0
        assert line in caplog.messages
    printed: list[str] = []
    monkeypatch.setattr(env, "print_wide", lambda table: printed.extend(c for col in table.columns for c in col.cells))
    assert CliRunner().invoke(env.info).exit_code == 0
    assert name in printed
    for secret in ("someuser", "madeup"):
        assert secret not in caplog.text + "".join(printed)


def test_a_repo_services_config_warning_does_not_name_the_folder(base, monkeypatch, caplog):
    from downstream.downloader.core.launch import load_service_config

    spec = "https://example.com/x/repo.git?token=madeup@main"
    config.directories.services = [spec]
    service = base / service_repo.parse_spec(spec)[2] / "EXAMPLE"
    service.mkdir(parents=True)
    (service / "config.yaml").write_text("a: 1\na: 2\n")
    monkeypatch.setattr(services, "SERVICES", [service / "__init__.py"])
    assert load_service_config("EXAMPLE")["a"] == 2
    assert "(address hidden)/EXAMPLE/config.yaml: duplicate key on lines 1 and 2." in caplog.text
    assert "madeup" not in caplog.text


def test_an_import_error_keeps_its_text_for_an_ordinary_repo(base):
    """The text is only hidden where it would name a folder that can hold a password."""
    for spec, shown in (("owner/repo", True), ("https://example.com/x/repo.git?token=madeup", False)):
        config.directories.services = [spec]
        service = base / service_repo.parse_spec(spec)[2] / "EXAMPLE"
        service.mkdir(parents=True)
        init = service / "__init__.py"
        for raised, kept in (("f'cannot import name x ({__file__})'", shown), ("'No module named absent'", True)):
            init.write_text(f"raise ImportError({raised})\n")
            with pytest.raises(RuntimeError, match="EXAMPLE: failed to import - ImportError") as error:
                services.load_service(init)
            assert ("cannot import name x" in str(error.value) or "No module named" in str(error.value)) is kept
            assert "madeup" not in str(error.value)


def test_a_timeout_says_so_whatever_the_address(base, monkeypatch, caplog):
    monkeypatch.setattr(service_repo.binaries, "Git", "git")

    def slow(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 120.0)

    monkeypatch.setattr(service_repo.subprocess, "run", slow)
    url = "https://example.com/x/repo.git?token=madeup"
    service_repo.clone(url, None, base / "x", base / "stamp")
    service_repo.force_sync(base / service_repo.parse_spec(url)[2], base / "stamp")
    service_repo.local_dirty_services(base / service_repo.parse_spec(url)[2])
    with pytest.raises(service_repo.DirtyServiceRepo):
        service_repo.pull(base / service_repo.parse_spec(url)[2], base / "stamp")
    assert caplog.text.count("timed out after 120.0s") == 2
    assert "madeup" not in caplog.text
