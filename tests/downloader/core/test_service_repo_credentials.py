"""No part of a service repo address that could be a password reaches a log line, an exception or the API.

Every credential here is made up. A fake Git repeats the address it was given, as the real one can; the tests
that start the real Git only ever connect to a closed port on this machine.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import random
import re
import shutil
import string
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, unquote

import click
import pytest
from click.testing import CliRunner

from downstream.downloader.core import service_repo, services
from downstream.downloader.core.config import config

HOST = "example.com/x/repo"
FOLDER = "example.com__x__repo"
LOOPBACK_PORT_9 = re.compile(r"127\.0\.0\.1(?::| port )9\b")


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
    """Stands in for Git. A command in ``fails`` exits 128 and repeats the address, whole, decoded and in pieces.

    One in ``slow`` times out. The clone a reload stages is at another commit than the live one.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, remote: str = "") -> None:
        self.remote = remote
        self.fails: set[str] = set()
        self.slow: set[str] = set()
        self.dirty = False
        self.calls: list[list[str]] = []
        monkeypatch.setattr(service_repo.binaries, "Git", "git")
        monkeypatch.setattr(service_repo.subprocess, "run", self.run)

    def run(self, args: list[str], **kwargs) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(args)
        command = args[1] if args[1] == "clone" else args[3]
        url, folder = (args[-2], args[-1]) if command == "clone" else (self.remote, args[2])
        if command in self.slow:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if command == "checkout" and "checkout-conflict" in self.fails:
            error = (
                b"error: The following untracked working tree files would be overwritten by checkout:\n"
                b"\thttps://someuser:madeup@example.com/EXAMPLE/local.py?ref=private-ref\nAborting\n"
            )
            raise subprocess.CalledProcessError(1, args, stderr=error)
        if command in self.fails:
            encoded = quote(unquote(url), safe="").lower()
            error = "\n".join(
                f"fatal: unable to access '{text}' in '{folder}/.git': no such host"
                for text in (url, unquote(url), encoded, *url.replace("?", "@").split("@"))
            )
            raise subprocess.CalledProcessError(128, args, stderr=error.encode())
        out = b""
        if command == "clone":
            (Path(folder) / ".git").mkdir()
            (Path(folder) / "service.py").touch()
        elif command == "remote":
            out = f"origin\t{url} (fetch)\norigin\t{url} (push)\n".encode()
        elif command == "status" and self.dirty:
            out = b" M EXAMPLE/__init__.py\n"
        elif command == "rev-parse":
            out = b"4567def\n" if Path(folder).parent.name.startswith(service_repo.STAGING_PREFIX) else b"0123abc\n"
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
    monkeypatch.setattr(services, "FOLDER_ERROR_RETRIES", set())
    monkeypatch.setattr(service_repo, "_FOLDER_ERROR_LOGS", {})
    return tmp_path / "services_repos"


@pytest.mark.parametrize("spec", ["https://@", "git@"])
def test_address_without_a_folder_never_starts_git(spec, base, monkeypatch, caplog):
    assert not service_repo.parse_spec(spec)[2]
    drive(spec, FakeGit(monkeypatch), base, caplog)


def drive(spec: str, git: FakeGit, base: Path, caplog) -> str:
    """Take ``spec`` through every message a service repo has, and return all the text a person could read."""
    caplog.clear()
    shutil.rmtree(base, ignore_errors=True)  # an earlier address can have the same folder name
    said: list[object] = []
    config.directories.services = [spec]
    url, branch, folder = service_repo.parse_spec(spec)
    git.remote, git.fails, git.dirty = url, set(), False
    if not folder:  # an address ending in @ can name the whole repos directory
        git.calls.clear()
        assert service_repo.resolve_service_repo(spec) is None
        assert service_repo.refresh_repo(spec) == (None, [])
        assert service_repo.stage_service_repo(spec, base, base / ".staging-x") is None
        assert not git.calls and not base.exists()
        assert "Invalid service repo (address hidden)" in caplog.text
        return caplog.text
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
    staged_dest = base / ".staging-x" / folder  # where a reload keeps the clone until it goes live
    inits = [clone / "EXAMPLE" / "__init__.py" for clone in (dest, staged_dest)]
    service_repo.surviving_untracked_services(dest, base / ".staging-x")
    stamp.unlink()
    service_repo.stage_service_repo(spec, base, base / ".staging-x")

    for init in inits:
        init.parent.mkdir(parents=True, exist_ok=True)
        for raised in ("f'cannot import name x ({__file__})'", "__file__.split('/')[-3]", "repr(__file__)"):
            init.write_text(f"raise ImportError({raised})\n")
            with pytest.raises(RuntimeError) as broken:
                services.load_service(init)
            said.append(broken.value)
        said.append(services.shown_path(init.parent / "config.yaml"))
    said.append(services._scan_service_dirs([dest, staged_dest])[1])

    staging = service_repo.StagedServiceRepos()
    staged = service_repo.StagedServiceRepo(spec=spec, dest=dest, path=staged_dest, sha="1", live_head="0123abc")
    for fails in ({"fetch"}, {"branch"}, {"checkout"}, {"checkout-conflict"}, {"reset"}, {"update-ref"}, set()):
        git.fails, git.dirty = fails, not fails
        staging.repos = [replace(staged, force="reset" in fails)]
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
    ("owner/repo@v1.2.3", "github.com/owner/repo"),
    ("https://someuser:madeup@example.com/x/repo.git@v1.2.3", "example.com/x/repo"),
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
    for secret in ("someuser", "madeup", "made%40up", "made@up", "madetoken", "private-ref"):
        assert secret not in said
    assert service_repo.HIDDEN_ADDRESS not in said
    for line in (
        f"git not found on PATH; cannot fetch service repo {name}",
        f"failed to clone service repo {name}: ",
        f"cloned service repo {name}",
        f"could not update service repo {name}, using existing copy: ",
        f"DownStream could not force-refresh service repo {name}, using existing copy: ",
        f"could not stage service repo {name}, validating the existing copy: ",
        f"could not update service repo {name}: DownStream would overwrite ",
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


KEPT = "using existing copy"
HISTORY_WARNINGS = [
    f"did not update %s, {KEPT}: upstream commit 4567def does not descend from the one in use"
    " (set services_repo_force to move to it and discard local changes)",
    f"could not check the history of %s, {KEPT} until the next refresh: git could not read it",
    f"could not check the history of %s, {KEPT} until the next refresh: timed out after 120.0s",
]


def history_warnings(spec: str, git: FakeGit, base: Path, caplog, folders: Iterable[str]) -> list[str]:
    """What a reload logs when it keeps the live clone of ``spec``: upstream was rewritten, then Git fails, then hangs."""
    caplog.clear()
    shutil.rmtree(base, ignore_errors=True)
    dest = base / service_repo.parse_spec(spec)[2]
    (dest / ".git").mkdir(parents=True)
    for folder in folders:
        (dest / folder).mkdir(parents=True)
        (dest / folder / "__init__.py").touch()
    for fails, slow in ((set(), set()), ({"fetch"}, set()), (set(), {"fetch"})):
        git.fails, git.slow = fails, slow
        staged = service_repo.stage_service_repo(spec, base, base / ".staging-x")
        assert staged and staged.path == dest
    return list(caplog.messages)


def test_the_history_warnings_hold_no_part_of_the_address(base, monkeypatch, caplog):
    """#244: they are the same for every address, so no way to split or clean one can show a secret."""
    rng = random.Random(244)
    git = FakeGit(monkeypatch)
    own_folder = Path(service_repo.__file__).parents[3]

    def secret() -> str:
        text = "madeup" + rng.choice(string.punctuation + " \t\né") + rng.choice(("madeup", "x", "0"))
        return quote(text, safe="") if rng.random() < 0.3 else text

    shapes: list[Callable[[], str]] = [
        lambda: f"https://{secret()}@git.invalid/o/svc.git",
        lambda: f"https://{secret()}:{secret()}@git.invalid/o/svc.git",
        lambda: f"ssh://{secret()}@git.invalid/o/svc.git",
        lambda: f"git@git.invalid:{secret()}/svc.git",
        lambda: f"https://git.invalid/{secret()}/svc.git",
        lambda: f"https://git.invalid/o/svc.git{rng.choice('?#;')}{rng.choice(('k=', ''))}{secret()}",
        lambda: f"https://git.invalid/o/svc.git?mail=u@{secret()}&k={secret()}",
        lambda: "https://git.invalid/o/svc.git?k=" + rng.choice("\"'<") + secret(),
        lambda: f"o/svc@{secret()}",
        lambda: f"file:///srv/my {secret()}/my svc.git",
        lambda: f"{rng.choice((own_folder, '/srv'))}/my {secret()}/svc.git",
    ]
    parked = [
        'https://git.invalid/o/svc.git?k=a"b@madeup@main',
        "https://git.invalid/o/svc.git;jsessionid=madeup@main",
        "ssh://madeup?tail@git.invalid/o/svc.git",
        f"{own_folder}/svc.git",
        "file:///srv/my repos/my svc.git",
    ]
    generated = [rng.choice(shapes)() + rng.choice(("", "@main", "@feature/one")) for _ in range(400)]
    specs = [spec for spec in (*parked, *generated) if service_repo.is_repo_spec(spec)]
    assert len(specs) > 350
    said = [line for spec in specs for line in history_warnings(spec, git, base, caplog, ("EXAMPLE", "NF"))]
    leaked = [line for line in said if "madeup" in line]
    assert not leaked, f"{len(leaked)} of {len(said)} warnings hold the secret"
    assert said == [line % "the service repo with EXAMPLE, NF (at 0123abc)" for line in HISTORY_WARNINGS] * len(specs)


@pytest.mark.parametrize(
    "folders, name",
    [
        (("shared/lib", "_internal"), "the service repo at 0123abc"),
        (("NF", "_internal", "EXAMPLE"), "the service repo with EXAMPLE, NF (at 0123abc)"),
        ([f"S{n}" for n in range(7)], "the service repo with S0, S1, S2, S3, S4 and 2 more (at 0123abc)"),
        (
            ("A\nB\r\x1b[31m\x9b\u202e", "Z" * 200),
            rf"the service repo with A\nB\r\x1b[31m\x9b\u202e, {'Z' * 40} (at 0123abc)",
        ),
    ],
    ids=["none", "some", "many", "unprintable"],
)
def test_the_history_warnings_name_the_services_of_the_kept_copy(folders, name, base, monkeypatch, caplog):
    """The folder names come from the repo, so they are capped and can't write control characters to the log."""
    said = history_warnings("owner/repo", FakeGit(monkeypatch), base, caplog, folders)
    assert said == [line % name for line in HISTORY_WARNINGS]


def test_the_history_warnings_come_out_when_the_disk_cannot_list_the_services(base, monkeypatch, caplog):
    def fail(dest):
        raise OSError(errno.EIO, os.strerror(errno.EIO), str(dest))

    monkeypatch.setattr(service_repo, "service_tags", fail)
    said = history_warnings(HIDDEN_SPEC, FakeGit(monkeypatch), base, caplog, ("EXAMPLE",))
    assert said == [line % "the service repo at 0123abc" for line in HISTORY_WARNINGS]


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
        assert bool(LOOPBACK_PORT_9.search(line)) == (name != "(address hidden)")
    for secret in ("someuser", "madeup", "madetoken"):
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "line, found",
    [
        ("Failed to connect to 127.0.0.1 port 9: Connection refused", True),
        ("Failed to connect to 127.0.0.1:9 after 0 ms: Could not connect to server", True),
        ("Failed to connect to 127.0.0.1:90 after 0 ms: Could not connect to server", False),
        ("failed to clone service repo (address hidden)", False),
    ],
)
def test_loopback_port_matches_old_and_new_curl(line, found):
    """Older curl says "127.0.0.1 port 9" and newer curl "127.0.0.1:9"; both name the address."""
    assert bool(LOOPBACK_PORT_9.search(line)) == found


def test_git_text_is_hidden_when_another_remote_or_the_folder_is_unusual(base, monkeypatch, caplog):
    """The clone's config decides: a changed address leaves the old folder name, and a pull can use another remote."""
    git = FakeGit(monkeypatch, "https://example.com/x/repo.git")
    git.fails = {"pull"}
    unusual = base / "example.com__x__repo.git?token=madeup"
    (unusual / ".git").mkdir(parents=True)
    (base / FOLDER / ".git").mkdir(parents=True)
    service_repo.pull(unusual, base / "stamp")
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
    shutil.rmtree(staged.path)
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
        (
            {"clone"},
            f"DownStream could not update {name}. Check your connection and the repository address, "
            "branch or tag in directories.services, then try again.",
        ),
        (set(), f"Updated {name} cloned (new)"),
        (set(), f"Up to date: {name}"),
    ):
        git.fails = fails
        assert CliRunner().invoke(util.refresh_services).exit_code == 0
        assert line in caplog.messages
        assert str(base) not in caplog.text
    printed: list[str] = []
    monkeypatch.setattr(env, "print_wide", lambda table: printed.extend(c for col in table.columns for c in col.cells))
    assert CliRunner().invoke(env.info).exit_code == 0
    assert name in printed
    for secret in ("someuser", "madeup"):
        assert secret not in caplog.text + "".join(printed)


def test_failed_branch_refresh_hides_git_paths_and_credentials(base, monkeypatch, caplog):
    from downstream.downloader.commands import util

    url = f"https://someuser:madeup@{HOST}.git"
    git = FakeGit(monkeypatch, url)
    spec = f"{url}@main"
    config.directories.services = [spec]
    assert service_repo.resolve_service_repo(spec) == base / FOLDER

    caplog.clear()
    git.fails = {"fetch"}
    assert CliRunner().invoke(util.refresh_services).exit_code == 0
    assert f"DownStream could not update {HOST}" in caplog.text
    assert "Up to date" not in caplog.text
    for private in ("someuser", "madeup", str(base), FOLDER, "fatal:"):
        assert private not in caplog.text


def failed_branch_warning(dest, detail, monkeypatch, caplog):
    git = FakeGit(monkeypatch, f"https://{HOST}.git")
    (dest / ".git").mkdir(parents=True)

    def fail_fetch(args, **kwargs):
        if args[3] == "fetch":
            raise subprocess.CalledProcessError(128, args, stderr=detail.encode())
        return git.run(args, **kwargs)

    monkeypatch.setattr(service_repo.subprocess, "run", fail_fetch)
    assert not service_repo.force_sync(dest, service_repo.stamp_for(dest), "main")
    [warning] = caplog.messages
    return warning


def test_branch_refresh_strips_credentials_and_query_from_another_url(base, monkeypatch, caplog):
    detail = "cannot reach https://someuser:madeup@other.invalid/x/repo?token=madetoken"
    warning = failed_branch_warning(base / FOLDER, detail, monkeypatch, caplog)
    assert "other.invalid" in warning
    for private in ("someuser", "madeup", "madetoken", "?token="):
        assert private not in warning


@pytest.mark.parametrize(
    "location",
    [
        pytest.param(lambda dest: quote(str(dest), safe=""), id="quoted-path"),
        pytest.param(lambda dest: quote(str(dest), safe="").replace("_", "%5F"), id="quoted-path-and-name"),
        pytest.param(lambda dest: dest.name, id="folder-name"),
    ],
)
def test_branch_refresh_replaces_git_details_that_name_the_clone(base, monkeypatch, caplog, location):
    dest = base / FOLDER
    detail = location(dest)
    warning = failed_branch_warning(dest, detail, monkeypatch, caplog)
    assert warning.endswith("Check access to the repository and its local copy, then try again.")
    assert detail not in warning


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


PRIVATE_IMPORT_MESSAGES = [
    "cannot read /srv/private data/example.json now",
    r"C:\Users\First Last\AppData\Roaming\downstream\site.json",
    "/Users/x/Library/Application Support/downstream/keys/site.json",
    "cannot read '~/vault dir/keys/config.yaml'",
    "failed reading /var/lib/downstream/secret.json during init",
    "failed reading '/var/lib/downstream/secret.json' during init",
    'failed reading "/srv/my secret dir/config.yaml" after reload',
    "cannot open (/opt/team vault/keys/cert.pem) for TLS",
    "missing /home/alice/my keys/token.json and retry later",
    "ValueError: bad /srv/private data/config.json: invalid JSON",
    "cannot read /srv/private data/config.json (expected JSON / YAML)",
    "cannot read /srv/private/config.json (content-type application/json not supported)",
    "cannot read /srv/private/config.json, got HTTP/1.1 502",
    "cannot read /srv/private/config.json after 3/3 retries",
    "cannot read /srv/private data/config.json; see status 401/403",
    "cannot read /srv/private data/secret dir/ because it is a directory",
    r"missing C:\Users\alice\AppData\Local\downstream\keys.db during load",
    r'missing "C:\Users\First Last\My Secrets\keys.db" during load',
    r"missing 'D:\Team Files\private\key.pem' on startup",
    r"cannot read C:\Users\First Last\AppData\Roaming\downstream\site.json for service",
    r"failed to load C:\Users\alice\my config\site.json: permission denied",
    r"cannot access \\fileserver\private\alice\keys.json on startup",
    r"cannot access \\fileserver\private share\alice dir\keys.json on startup",
    r"cannot access '\\fileserver\private share\alice dir\keys.json' on startup",
    r'cannot access "\\fileserver\private\alice\keys.json" right now',
    "missing ~/.config/downstream/creds.json on init",
    "missing ~/My Vault/private keys/creds.json during init",
    'missing "~/My Vault/private keys/creds.json" during init',
    r"missing ~\AppData\Roaming\downstream\creds.json on init",
    "cannot copy '/srv/private data/a.json' to '/srv/other dir/b.json'",
    "cannot copy /srv/private/a.json to /srv/other/b.json",
    "cannot copy /srv/private data/a.json to /srv/other dir/b.json",
    r"cannot read \\corp-nas\secrets share\team\a.json from \\backup-nas\other\b.json",
    r"cannot link C:\Users\alice\a.json to D:\Users\bob\b.json",
    r"cannot copy /srv/private/a.json to 'C:\Users\bob\secret\b.json'",
    "PATH=/srv/private/bin:/var/secret/bin",
    "cannot read /srv/private data/file.json from https://user:secretpass@example.com/api?token=tok123",
    "cannot read /srv/private data/file.json using Bearer tok_secret_999",
    "cannot read /srv/private data/file.json with token=supersecret123",
    "cannot read /srv/private/file.json with token=abc/def/SECRET_TAIL",
    "cannot read /srv/private/file.json using Bearer abc/def/SECRET_TAIL",
    "cannot read /srv/private/file.json with password=p@ss/word123",
    "cannot read /srv/private data/file.json from //user:secretpass@example.com/v1/items",
    "a/b ratio",
    "line 1: cannot read /srv/private data/a.json\nline 2: fallback /var/secret dir/b.json failed",
    "failed loading /Users/alice/My Docs/a.json\ncaused by: https://bob:pass123@example.com/repo?token=xyz",
    "cannot read C:\\Users\\First Last\\AppData\\site.json\r\nnext line /opt/private dir/other.json",
    "cannot read /srv/private/a.json and /srv/other/b.json\nexpected JSON / YAML",
    "cannot read ~alice/private/creds.json now",
    "cannot read file:///Users/alice/private dir/site.json now",
    "config:/srv/backup 12:30/secret.json",
    "services_repos/github.com__owner__repo/EXAMPLE/config.yaml",
    r"_repos\github.com__owner__repo\EXAMPLE\config.yaml",
    "cannot read /srv/a b.json or /etc/c d.json",
    "cannot read /srv/a.json as configured in /etc/x.conf",
    "configuration /srv/private/config.json does not match /srv/private/schema.json",
    "cannot read /srv/private data/file.json from https://user:madeup@example.com",
    "https://user:madeup@example.com/file?token=hiddenvalue",
    "token=abc/def/SECRET_TAIL",
    "password=p@ss/word123",
    "custom_key=madeup",
    "Bearer tok_secret_999",
    "missing C:relative.json",
    "source file:settings.json",
    "missing ~alice",
]


@pytest.mark.parametrize(
    "code, expected",
    [
        *((f"raise ValueError({message!r})", "ValueError") for message in PRIVATE_IMPORT_MESSAGES),
        (
            "from pathlib import Path\nPath(__file__).with_name('absent.json').read_text()",
            "FileNotFoundError: absent.json",
        ),
        (
            r"raise OSError(5, 'cannot copy', b'/srv/private/first.json', None, r'D:\Users\bob\last.json')",
            "OSError: first.json, last.json",
        ),
        (
            "raise RuntimeError('Bad configuration') from FileNotFoundError(2, 'missing', '/srv/private/inner.json')",
            "RuntimeError: inner.json. Bad configuration",
        ),
        ("raise OSError(5, 'cannot open', '/srv/token=abc/def/SECRET_TAIL')", "OSError"),
        (
            "raise OSError(5, 'cannot open', '/srv/token=abc/def/SECRET_TAIL') "
            "from FileNotFoundError(2, 'missing', '/srv/private/inner.json')",
            "OSError: inner.json",
        ),
        ("raise ImportError(r'cannot import helper (C:\\private\\example.py)')", "ImportError"),
        ("raise ValueError('Expected JSON / YAML configuration')", "ValueError: Expected JSON / YAML configuration"),
        (
            """raise ValueError("cannot import name 'X' from 'pathlib'")""",
            "ValueError: cannot import name 'X' from 'pathlib'",
        ),
        ("from pathlib import MissingBetaHelper", "ImportError: cannot import name 'MissingBetaHelper' from 'pathlib'"),
        ("""raise ValueError("expected '/'")""", "ValueError: expected '/'"),
        ("""raise TypeError("for /: 'str' and 'int'")""", "TypeError: for /: 'str' and 'int'"),
    ],
)
def test_service_load_errors_hide_server_paths_and_credentials(base, code, expected):
    config.directories.services = ["owner/repo"]
    init = base / "github.com__owner__repo" / "EXAMPLE" / "__init__.py"
    init.parent.mkdir(parents=True)
    init.write_text(code + "\n")
    services.SERVICES.append(init)
    assert services.ensure_loaded("EXAMPLE") is None

    with pytest.raises(click.ClickException) as failure:
        services.check_load_errors("EXAMPLE")
    assert failure.value.message == (
        f"Failed to load 1 service(s):\n  - EXAMPLE: failed to import - {expected}. Check the service files and try again."
    )


def test_service_import_log_keeps_paths_but_masks_credentials(base, caplog):
    init = base / "EXAMPLE" / "__init__.py"
    init.parent.mkdir(parents=True)
    init.write_text("raise ValueError('cannot read /srv/private/file.json with token=abc/def/SECRET_TAIL')\n")
    services.SERVICES.append(init)
    assert services.ensure_loaded("EXAMPLE") is None
    assert "/srv/private/file.json" in caplog.text
    assert "SECRET_TAIL" not in caplog.text


@pytest.mark.parametrize(
    "reason, expected",
    [("the value madeup", "ValueError"), ("Bad configuration", "ValueError: Bad configuration")],
)
def test_public_import_error_respects_hidden_repo_address(base, caplog, reason, expected):
    config.directories.services = [HIDDEN_SPEC]
    init = base / service_repo.parse_spec(HIDDEN_SPEC)[2] / "EXAMPLE" / "__init__.py"
    init.parent.mkdir(parents=True)
    init.write_text(f"raise ValueError({reason!r}) from OSError(5, 'bad file', '/srv/madeup.json')\n")
    services.SERVICES.append(init)
    assert services.ensure_loaded("EXAMPLE") is None
    assert services.LOAD_ERRORS == [f"EXAMPLE: failed to import - {expected}. Check the service files and try again."]
    assert "madeup" not in caplog.text


def test_public_import_error_keeps_the_compiled_build_hint(base):
    init = base / "EXAMPLE" / "__init__.py"
    init.parent.mkdir(parents=True)
    init.write_text("from .example import EXAMPLE\n")
    (init.parent / "example.cp999-win_amd64.pyd").touch()
    services.SERVICES.append(init)

    assert services.ensure_loaded("EXAMPLE") is None
    [message] = services.LOAD_ERRORS
    assert "this service ships no build for Python" in message
    assert f"needs example{services.EXTENSION_SUFFIXES[0]}. Check the service files and try again." in message


def test_a_timeout_says_so_whatever_the_address(base, monkeypatch, caplog):
    monkeypatch.setattr(service_repo.binaries, "Git", "git")

    def slow(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 120.0)

    monkeypatch.setattr(service_repo.subprocess, "run", slow)
    url = "https://example.com/x/repo.git?token=madeup"
    service_repo.clone(url, None, base / "x", base / "stamp")
    (base / service_repo.parse_spec(url)[2] / ".git").mkdir(parents=True)
    service_repo.force_sync(base / service_repo.parse_spec(url)[2], base / "stamp")
    service_repo.local_dirty_services(base / service_repo.parse_spec(url)[2])
    with pytest.raises(service_repo.DirtyServiceRepo):
        service_repo.pull(base / service_repo.parse_spec(url)[2], base / "stamp")
    assert caplog.text.count("timed out after 120.0s") == 2
    assert "madeup" not in caplog.text


HIDDEN_SPEC = "https://example.com/x/repo.git?token=madeup@main"


@pytest.fixture
def edited_clone(base, monkeypatch) -> SimpleNamespace:
    """A live clone with a local edit, whose folder the disk fails to read, and a Git that refuses to clone over it."""
    git = FakeGit(monkeypatch)
    git.fails = {"clone"}
    dest = base / service_repo.parse_spec(HIDDEN_SPEC)[2]
    edit = dest / "EXAMPLE" / "__init__.py"
    edit.parent.mkdir(parents=True)
    edit.write_text("X = 'local'\n")
    config.directories.services = [HIDDEN_SPEC]
    broken = {dest}
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if path in broken:
            raise OSError(errno.EIO, os.strerror(errno.EIO), str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    return SimpleNamespace(git=git, dest=dest, edit=edit, broken=broken)


@pytest.mark.parametrize(
    "read",
    [
        lambda base: service_repo.resolve_service_repo(HIDDEN_SPEC),
        lambda base: service_repo.refresh_repo(HIDDEN_SPEC),
        lambda base: service_repo.stage_service_repo(HIDDEN_SPEC, base, base / ".staging-x"),
        lambda base: services.discover_candidate_service_paths([HIDDEN_SPEC]),
        lambda base: services.discover_candidate_service_paths([HIDDEN_SPEC], data_dir=base / "other"),
    ],
    ids=["resolve", "refresh", "stage", "candidate", "candidate-live-fallback"],
)
def test_a_clone_the_disk_cannot_read_is_never_taken_as_missing(read, base, edited_clone, caplog):
    """A brief disk error must not clone over local edits, delete them or drop the services, nor name the folder."""
    with pytest.raises(OSError) as unreadable:
        read(base)
    strerror = os.strerror(errno.EIO)
    assert str(unreadable.value) == f"[Errno {errno.EIO}] could not read service repo (address hidden): {strerror}"
    assert unreadable.value.__suppress_context__ and unreadable.value.filename is None
    assert edited_clone.edit.read_text() == "X = 'local'\n"
    assert not [call for call in edited_clone.git.calls if "clone" in call]
    assert "madeup" not in caplog.text
    edited_clone.broken.clear()
    assert services.discover_candidate_service_paths([HIDDEN_SPEC]) == [edited_clone.edit]


def test_discovery_skips_an_unreadable_repo(base, edited_clone, caplog):
    builtin = config.directories.builtin_services
    config.directories.services = [HIDDEN_SPEC, "owner/working", builtin]
    other = base / "github.com__owner__working" / "OTHER" / "__init__.py"
    other.parent.mkdir(parents=True)
    other.touch()
    service_repo.write_stamp(service_repo.stamp_for(other.parent.parent))

    paths, _ = services.discover_services()

    assert other in paths
    assert any(path.parent.parent == builtin for path in paths)
    [error] = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
    assert "service repo (address hidden)" in error and os.strerror(errno.EIO) in error
    assert "madeup" not in caplog.text
    assert not edited_clone.git.calls
    assert edited_clone.edit.read_text() == "X = 'local'\n"


@pytest.mark.parametrize("command", [True, False], ids=["cli", "api"])
def test_refresh_skips_an_unreadable_repo(base, edited_clone, caplog, command):
    from downstream.downloader.commands import util

    config.directories.services = [HIDDEN_SPEC, "owner/working"]
    other = base / "github.com__owner__working"
    (other / ".git").mkdir(parents=True)
    (other / "README").touch()
    if command:
        assert CliRunner().invoke(util.refresh_services).exit_code == 0
        assert "Up to date: github.com/owner/working" in caplog.messages
    else:
        failed, updated = services.refresh_and_reload()
        assert failed["updated"] is False and failed["spec"] == "(address hidden)"
        assert failed["folder_errors"] and "Input/output error" in failed["folder_errors"][0]
        assert updated["updated"] is True and updated["spec"] == "github.com/owner/working"
        assert "madeup" not in str(failed)
    assert os.strerror(errno.EIO) in caplog.text and "madeup" not in caplog.text
    assert any("fetch" in call for call in edited_clone.git.calls)
    assert all(str(edited_clone.dest) not in call and "clone" not in call for call in edited_clone.git.calls)
    assert edited_clone.edit.read_text() == "X = 'local'\n"


def test_promotion_leaves_a_clone_the_disk_cannot_read(base, edited_clone):
    staging = service_repo.StagedServiceRepos()
    path = base / ".staging-x" / edited_clone.dest.name
    path.mkdir(parents=True)
    staging.repos = [service_repo.StagedServiceRepo(spec=HIDDEN_SPEC, dest=edited_clone.dest, path=path, sha="1")]
    with pytest.raises(service_repo.PromotionError) as refused:
        staging.promote()
    assert str(refused.value).endswith(os.strerror(errno.EIO)) and "madeup" not in str(refused.value)
    assert path.is_dir() and edited_clone.edit.exists()


def test_disk_error_publishing_a_clone_hides_the_whole_address(base, monkeypatch, caplog):
    FakeGit(monkeypatch)
    spec = "https://madeup/o/svc@git.invalid/o/svc.git"
    url, branch, folder = service_repo.parse_spec(spec)
    dest = base / folder
    original = os.stat

    def unreadable(path, *args, **kwargs):
        if path == dest:
            raise OSError(errno.EIO, os.strerror(errno.EIO), str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", unreadable)
    assert service_repo.clone(url, branch, dest, base / "stamp") is None
    assert "could not read service repo (address hidden)" in caplog.text
    assert os.strerror(errno.EIO) in caplog.text
    assert "madeup" not in caplog.text


@pytest.mark.parametrize("failure", [subprocess.TimeoutExpired("git", 120.0), KeyboardInterrupt(), OSError("no git")])
def test_a_failed_clone_deletes_the_folder_it_made(failure, base, monkeypatch):
    FakeGit(monkeypatch)
    dest = base / "new"

    def half_clone(args, **kwargs):
        (Path(args[-1]) / ".git").mkdir()
        raise failure

    monkeypatch.setattr(service_repo.subprocess, "run", half_clone)
    with pytest.raises(type(failure)):
        service_repo.shallow_clone("https://example.com/x/repo.git", None, dest)
    assert not dest.exists()
    assert not list(base.rglob(".git"))


def test_a_failed_clone_leaves_a_folder_it_did_not_make(base, monkeypatch, caplog):
    """Another refresh published its copy before this one finished. Keep it and hide its name."""
    FakeGit(monkeypatch)
    url, _, folder = service_repo.parse_spec(HIDDEN_SPEC)
    dest = base / folder
    dest.mkdir(parents=True)
    winner = dest / "winner"
    winner.write_text("keep")
    assert service_repo.clone(url, "main", dest, base / "stamp") is None
    assert service_repo.stage_service_repo(HIDDEN_SPEC, base / "other", base) is None
    assert winner.read_text() == "keep"
    exists = os.strerror(errno.EEXIST)
    assert caplog.messages == [
        f"failed to clone service repo (address hidden): {exists}",
        f"could not stage service repo (address hidden), validating the existing copy: {exists}",
    ]


@pytest.mark.parametrize(
    "login, text, hidden",
    [
        ("user:MixedCase9", "fatal: mixedcase9 failed", True),
        ("MadeToken", "fatal: MADETOKEN failed", True),
        ("user:p%20ss", "fatal: p+ss failed", True),
        ("user:p+ss", "fatal: p%20ss failed", True),
        ("user:p%2Bss", "fatal: p+ss failed", True),
        ("Owner:madeup", "fatal: unable to access 'https://host.example/owner/repo/': no such host", False),
        ("Owner:madeup", "fatal: OWNER failed", False),
        ("x:Owner", "fatal: OWNER failed", True),  # only a user name is let through, not a password
        ("Owner:Owner", "fatal: OWNER failed", True),
    ],
)
def test_git_text_is_hidden_when_it_spells_a_secret_its_own_way(login, text, hidden):
    """The owner is printed in the repo's name anyway, so a user name that is the same word hides nothing."""
    error = subprocess.CalledProcessError(128, "git", stderr=text.encode())
    dest = Path("host.example__owner__repo")
    shown = service_repo.stderr_text(error, dest, f"https://{login}@host.example/owner/repo")
    assert shown == (service_repo.HIDDEN_ERROR if hidden else text)


@pytest.mark.parametrize("spec", ["https://github.com/owner/repo@v1.2.3", "owner/repo@v1.2.3"])
def test_a_missing_version_is_named(spec, base, monkeypatch, caplog):
    FakeGit(monkeypatch)
    reason = "fatal: Remote branch v1.2.3 not found in upstream origin"

    def no_such_version(args, **kwargs):
        raise subprocess.CalledProcessError(128, args, stderr=reason.encode())

    monkeypatch.setattr(service_repo.subprocess, "run", no_such_version)
    assert service_repo.resolve_service_repo(spec) is None
    assert caplog.messages == [f"failed to clone service repo github.com/owner/repo: {reason}"]


@pytest.mark.parametrize("unreadable, check_staged", [("stat", False), ("iterdir", True), ("is_file", True)])
def test_a_service_folder_the_disk_stops_reading_is_not_named(
    unreadable, check_staged, base, edited_clone, monkeypatch
):
    def fail(self, *args, **kwargs):
        raise OSError(errno.EIO, os.strerror(errno.EIO), str(self))

    edited_clone.broken.clear()
    monkeypatch.setattr(Path, unreadable, fail)
    with pytest.raises(OSError, match=r"could not read service repo \(address hidden\): ") as error:
        services._scan_service_dirs([edited_clone.dest])
    assert "madeup" not in str(error.value)
    if check_staged:
        staged = {edited_clone.dest.name: base / ".staging-x" / edited_clone.dest.name}
        staged[edited_clone.dest.name].mkdir(parents=True)
        with pytest.raises(OSError, match=r"could not read service repo \(address hidden\): ") as error:
            services.discover_candidate_service_paths([HIDDEN_SPEC], staged=staged)
        assert "madeup" not in str(error.value)


def test_a_disk_error_on_a_plain_service_folder_keeps_its_path(tmp_path, monkeypatch):
    """Only a clone's folder name can hold a password. For a local folder, the path says which one to fix."""
    init = tmp_path / "my-services" / "EXAMPLE" / "__init__.py"
    init.parent.mkdir(parents=True)
    init.touch()
    raised = OSError(errno.EIO, os.strerror(errno.EIO), str(init))

    def fail(self):
        raise raised

    monkeypatch.setattr(Path, "is_file", fail)
    with pytest.raises(OSError) as error:
        services._scan_service_dirs([tmp_path / "my-services"])
    assert error.value is raised
    assert error.value.filename == str(init)


ORDINARY_ERRORS = [
    "width / height must be positive",
    "endpoint '/api/v1/login' not found",
    "No module named 'absent'",
    "cannot open '/etc/ssl/cert.pem'",
]


@pytest.mark.parametrize(
    "spec, safe_folder",
    [
        ("owner/repo@v1.2", True),
        ("owner/repo@feature/foo", True),
        ("https://someuser:made!up@example.com/x/repo.git@main", True),
        ("https://someuser:made@up@example.com/x/repo.git", True),
        ("https://gitlab.com/group/team/repo.git", False),
        ("https://example.com/x/repo.git@v1.2", True),
        ("https://someuser:made!up@example.com/x/repo.git@v1.2", True),
        ("https://example.com/x/repo.git@feature/foo", False),
        ("file:///srv/x/repo.git", False),
        (HIDDEN_SPEC, False),
    ],
)
@pytest.mark.parametrize("staged", [False, True])
def test_an_ordinary_import_error_is_shown_for_any_address(spec, safe_folder, staged, base):
    """Only text that could hold the folder's name is hidden, and only when that name could hold a password."""
    config.directories.services = [spec]
    init = base / (".staging-x" if staged else "") / service_repo.parse_spec(spec)[2] / "EXAMPLE" / "__init__.py"
    init.parent.mkdir(parents=True)
    for message in ORDINARY_ERRORS:
        init.write_text(f"raise ValueError({message!r})\n")
        with pytest.raises(RuntimeError) as error:
            services.load_service(init)
        assert str(error.value) == f"EXAMPLE: failed to import - ValueError: {message} (__init__.py)"
    init.write_text("raise ValueError(__file__)\n")
    with pytest.raises(RuntimeError) as error:
        services.load_service(init)
    assert (str(init) in str(error.value)) is safe_folder


def test_text_that_could_hold_a_secret_folder_name_is_hidden():
    """The name whole, escaped, decoded or in part."""
    for spec in (
        'https://example.com/x/repo.git?token=made%40up"hidden@main',
        "https://example.com/t/madeup/x/repo.git",
        "https://made/up/hidden@example.com/x/repo.git",
        "made/up@example.com/x/repo.git",
    ):
        name = service_repo.parse_spec(spec)[2]
        path = f"/data/services_repos/{name}/EXAMPLE"
        for text in (name, path, repr(path), json.dumps(path), unquote(path), quote(path), path.upper()):
            assert service_repo.may_name_folder(f"cannot read {text}", Path(name), spec), (spec, text)
    spec = "https://example.com/t/madeup/x/repo.git"
    name = service_repo.parse_spec(spec)[2]
    assert service_repo.may_name_folder(f"bad suffix {Path(name).suffix}", Path(name), spec)
    spec = "https://example.com/x/repo.git?token=выдуманный"
    name = service_repo.parse_spec(spec)[2]
    for text in ("the value выдуманный", json.dumps(name)):
        assert service_repo.may_name_folder(text, Path(name), spec), text
    for text in ("the value madeup", "/data/madeup", "bad token"):
        assert service_repo.may_name_folder(text, Path(service_repo.parse_spec(HIDDEN_SPEC)[2]), HIDDEN_SPEC)


@pytest.mark.parametrize(
    "spec, name",
    [("https://someuser:madeup@example.com/x/repo.git", "example.com/x/repo"), (HIDDEN_SPEC, "(address hidden)")],
)
@pytest.mark.parametrize("force", [False, True])
def test_a_failed_restore_does_not_name_the_folder(spec, name, base, monkeypatch, caplog, force):
    """Both last resorts: a promotion that can't put HEAD back, and a reload that can't undo a finished one."""
    git = FakeGit(monkeypatch, service_repo.parse_spec(spec)[0])
    dest = base / service_repo.parse_spec(spec)[2]
    (dest / ".git").mkdir(parents=True)
    staged = service_repo.StagedServiceRepo(
        spec=spec, dest=dest, path=base / ".staging-x" / dest.name, sha="1", live_head="0123abc", force=force
    )
    staging = service_repo.StagedServiceRepos()
    staging.repos = [staged]
    restore = "reset" if force else "checkout"

    def restore_fails_after_update_ref(args, **kwargs):
        if args[3] == "update-ref":
            git.fails = {"update-ref", restore}
        return git.run(args, **kwargs)

    monkeypatch.setattr(service_repo.subprocess, "run", restore_fails_after_update_ref)
    with pytest.raises(service_repo.PromotionError):
        staging.promote()
    [first] = caplog.messages

    caplog.clear()
    monkeypatch.setattr(service_repo.subprocess, "run", git.run)
    git.fails = set()
    staging.promote()
    git.fails = {restore}
    staging.rollback()
    [second] = caplog.messages

    hidden = spec == HIDDEN_SPEC
    for line, when in ((first, "a failed promotion"), (second, "the reload failed")):
        start = f"could not restore service repo {name} after {when}: "
        assert line.startswith(start)
        assert (line == start + service_repo.HIDDEN_ERROR) is hidden
        assert hidden or "no such host" in line
        assert "madeup" not in line and "someuser" not in line


def test_log_folder_error_once_dedups_same_message(base, edited_clone, caplog):
    from downstream.downloader.core.service_repo import log_folder_error_once

    error = OSError(errno.EIO, os.strerror(errno.EIO), str(edited_clone.dest))
    log_folder_error_once(HIDDEN_SPEC, error)
    log_folder_error_once(HIDDEN_SPEC, error)

    assert [record.getMessage() for record in caplog.records].count(
        "DownStream could not read service repo (address hidden): Input/output error. "
        "Check access to the folder and try again."
    ) == 1
    service_repo.clear_folder_error(HIDDEN_SPEC)


def test_refresh_rechecks_a_startup_folder_error_before_skipping(base, edited_clone, monkeypatch):
    service_repo.log_folder_error_once(
        HIDDEN_SPEC, OSError(errno.EACCES, os.strerror(errno.EACCES), str(edited_clone.dest))
    )
    edited_clone.broken.clear()
    calls = []
    monkeypatch.setattr(services, "refresh_repo", lambda spec: calls.append(spec) or (edited_clone.dest, []))

    config.directories.services = [HIDDEN_SPEC]
    result = services.refresh_and_reload()

    assert calls == [HIDDEN_SPEC]
    assert result[0]["updated"] is True


@pytest.mark.parametrize("clone_succeeds", [False, True])
def test_refresh_retries_a_clone_deleted_after_a_startup_error(edited_clone, monkeypatch, clone_succeeds):
    with monkeypatch.context() as patch:
        patch.setattr(services, "_STARTUP_DISCOVERY", True)
        services.discover_services()
    assert service_repo.pending_folder_error(HIDDEN_SPEC)
    edited_clone.broken.clear()
    shutil.rmtree(edited_clone.dest)
    if clone_succeeds:
        edited_clone.git.fails.clear()

    [result] = services.refresh_and_reload()

    assert any("clone" in call for call in edited_clone.git.calls)
    assert result["updated"] is clone_succeeds
    assert result["folder_errors"] == []
    assert service_repo.pending_folder_error(HIDDEN_SPEC) is None


def test_fresh_cli_does_not_refresh_a_repo_rejected_during_startup(tmp_path):
    root = tmp_path / "cli"
    dest = root / "data" / "services_repos" / "github.com__owner__alpha"
    edit = dest / "ALPHA" / "__init__.py"
    edit.parent.mkdir(parents=True)
    edit.write_text("class ALPHA:\n    VERSION = 'local'\n")
    (dest / ".git").mkdir()
    config_dir = root / "config"
    config_dir.mkdir()
    (config_dir / "downstream.yaml").write_text("directories:\n  services:\n    - owner/alpha\n")
    patch_dir = root / "sitecustomize"
    patch_dir.mkdir()
    (patch_dir / "sitecustomize.py").write_text(
        r"""
import os
from pathlib import Path

from downstream.downloader.core import service_repo

root = Path(os.environ["DOWNSTREAM_689_TEST_ROOT"])
dest = root / "data" / "services_repos" / "github.com__owner__alpha"
edit = dest / "ALPHA" / "__init__.py"
marker = root / "refresh-called"
real_clone_stat = service_repo.clone_stat
first = True

def deny_startup(dest, spec, *, follow_symlinks=True):
    global first
    if first and spec == "owner/alpha":
        first = False
        raise OSError(5, "Input/output error", str(dest))
    return real_clone_stat(dest, spec, follow_symlinks=follow_symlinks)

def refresh(spec):
    marker.write_text("called")
    edit.write_text("class ALPHA:\n    VERSION = 'reset'\n")
    return dest, ["!ALPHA"]

service_repo.clone_stat = deny_startup
service_repo.refresh_repo = refresh
"""
    )
    env = {
        **os.environ,
        "DOWNSTREAM_CONFIG_DIR": str(config_dir),
        "DOWNSTREAM_DATA_DIR": str(root / "data"),
        "DOWNSTREAM_689_TEST_ROOT": str(root),
        "PYTHONPATH": os.pathsep.join((str(patch_dir), str(Path.cwd()), os.environ.get("PYTHONPATH", ""))),
    }
    entrypoint = Path(sys.executable).with_name("downstream-dl")
    result = subprocess.run([str(entrypoint), "util", "refresh-services"], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert edit.read_text().splitlines()[-1] == "    VERSION = 'local'"
    assert not (root / "refresh-called").exists()
    assert result.stderr.count("DownStream could not read service repo") == 1


def test_refresh_does_not_sync_a_still_unreadable_startup_repo(base, edited_clone, monkeypatch, caplog):
    service_repo.log_folder_error_once(HIDDEN_SPEC, PermissionError(errno.EACCES, "Permission denied"))
    real_scandir = os.scandir

    def deny(path):
        if path == edited_clone.dest:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", deny)
    monkeypatch.setattr(services, "refresh_repo", lambda spec: pytest.fail("unreadable repo refreshed"))
    [result] = services.refresh_and_reload()
    assert not result["updated"] and result["folder_errors"]
    assert caplog.text.count("DownStream could not read service repo") == 1


def test_folder_error_keeps_the_local_path_only_in_the_log(caplog):
    folder = Path(services.__file__).resolve().parent
    message = service_repo.log_folder_error(folder, PermissionError(errno.EACCES, "Permission denied"))
    assert str(folder) in caplog.text
    assert str(folder) not in message
