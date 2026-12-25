"""Delete-guard coverage for project, temp, and canonical agent task scratch paths."""

from __future__ import annotations

import importlib.util
import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / ".agents" / "hooks" / "guard-delete-outside.py"
PROJECT = "/opt/downstream-test-project"


def _load_guard():
    spec = importlib.util.spec_from_file_location("guard_delete_outside", HOOK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load_guard()


@pytest.fixture
def isolated_home() -> Iterator[Path]:
    """A home directory outside the project and the guard's temp roots."""
    path = Path(tempfile.mkdtemp(prefix="guard-delete-", dir="/var/tmp"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _env(home: Path, scratch_root: str | None = None) -> dict[str, str]:
    env = {"HOME": str(home)}
    if scratch_root is not None:
        env["AGENT_SCRATCH_ROOT"] = scratch_root
    return env


def _scratch(home: Path) -> Path:
    return home / "Metisary" / "Enviroment" / "scratch"


def _allowed(path: str | Path, env: dict[str, str]) -> None:
    assert guard.verdict(str(path), PROJECT, env) is None


def _denied(path: str | Path, env: dict[str, str]) -> None:
    assert guard.verdict(str(path), PROJECT, env) is not None


def test_allows_nested_task_scratch_file_and_dir(isolated_home: Path) -> None:
    env = _env(isolated_home)
    entry = _scratch(isolated_home) / "cursor" / "task-909"
    nested = entry / "notes" / "out.txt"
    nested.parent.mkdir(parents=True)
    nested.write_text("scratch", encoding="utf-8")

    _allowed(entry, env)
    _allowed(nested, env)
    _allowed(nested.parent, env)


def test_check_allows_tilde_and_home_scratch_entries(isolated_home: Path) -> None:
    env = _env(isolated_home)
    cwd = PROJECT
    tilde = "rm -rf ~/Metisary/Enviroment/scratch/cursor/task-909"
    home = "rm -rf $HOME/Metisary/Enviroment/scratch/t3/task-909/file.txt"
    braced = "unlink ${HOME}/Metisary/Enviroment/scratch/claude/task-909"

    assert guard.check(tilde, cwd, PROJECT, env) is None
    assert guard.check(home, cwd, PROJECT, env) is None
    assert guard.check(braced, cwd, PROJECT, env) is None


def test_allows_agent_scratch_root_entries(isolated_home: Path) -> None:
    custom = isolated_home / "alt" / "scratch"
    env = _env(isolated_home, str(custom))
    entry = custom / "codex" / "task-909" / "work"
    entry.mkdir(parents=True)

    _allowed(entry, env)
    _allowed(custom / "codex" / "task-909", env)
    _denied(custom, env)
    _denied(custom / "codex", env)


def test_allows_symlinked_tool_scratch_entry(isolated_home: Path) -> None:
    env = _env(isolated_home)
    canonical = _scratch(isolated_home) / "t3" / "task-909"
    canonical.mkdir(parents=True)
    (canonical / "note.txt").write_text("ok", encoding="utf-8")
    alias_root = isolated_home / ".t3"
    alias_root.mkdir()
    (alias_root / "scratch").symlink_to(_scratch(isolated_home) / "t3")

    alias_entry = alias_root / "scratch" / "task-909"
    _allowed(alias_entry, env)
    _allowed(alias_entry / "note.txt", env)
    assert guard.check(f"rm -rf {alias_entry}", PROJECT, PROJECT, env) is None


def test_denies_scratch_and_tool_bucket_roots(isolated_home: Path) -> None:
    env = _env(isolated_home)
    scratch = _scratch(isolated_home)
    tool = scratch / "t3"
    tool.mkdir(parents=True)
    alias_root = isolated_home / ".t3"
    alias_root.mkdir()
    (alias_root / "scratch").symlink_to(tool)

    _denied(scratch, env)
    _denied(tool, env)
    _denied(alias_root / "scratch", env)
    reason = guard.check(f"rm -rf {scratch}", PROJECT, PROJECT, env)
    assert reason is not None
    assert "task scratch" in reason


def test_denies_dotdot_traversal_out_of_scratch(isolated_home: Path) -> None:
    env = _env(isolated_home)
    env["TMPDIR"] = str(isolated_home / "tmpdir")
    outside = Path(env["TMPDIR"]) / "secret.txt"
    outside.parent.mkdir()
    outside.write_text("nope", encoding="utf-8")
    traversal = _scratch(isolated_home) / "t3" / "task-909" / ".." / ".." / ".." / ".." / ".." / "tmpdir" / "secret.txt"

    reason = guard.verdict(str(traversal), PROJECT, env)
    assert reason is not None and "escapes task scratch" in reason
    assert guard.check(f"rm -rf {traversal}", PROJECT, PROJECT, env) is not None


def test_denies_symlink_escaping_tool_bucket(isolated_home: Path) -> None:
    env = _env(isolated_home)
    env["TMPDIR"] = str(isolated_home / "tmpdir")
    secret = Path(env["TMPDIR"]) / "secret.txt"
    secret.parent.mkdir()
    secret.write_text("nope", encoding="utf-8")
    entry = _scratch(isolated_home) / "t3" / "escape"
    entry.parent.mkdir(parents=True)
    entry.symlink_to(secret)

    reason = guard.verdict(str(entry), PROJECT, env)
    assert reason is not None and "escapes task scratch" in reason
    assert guard.check(f"rm -f {entry}", PROJECT, PROJECT, env) is not None


def test_denies_home_root_and_outside_paths(isolated_home: Path) -> None:
    env = _env(isolated_home)
    _denied(isolated_home, env)
    _denied("/", env)
    _denied(isolated_home / "Documents" / "notes.txt", env)
    _denied("/etc/passwd", env)
    reason = guard.check("rm -rf /etc/passwd", PROJECT, PROJECT, env)
    assert reason is not None
    assert "canonical task scratch" in reason


def test_still_allows_project_and_temp_targets(isolated_home: Path) -> None:
    env = _env(isolated_home)
    env["TMPDIR"] = str(isolated_home / "tmpdir")
    Path(env["TMPDIR"]).mkdir()

    _allowed(Path(PROJECT) / "README.md", env)
    _allowed("/tmp/guard-delete-outside-entry", env)
    _allowed(Path(env["TMPDIR"]) / "scratch-file", env)
    _denied("/tmp", env)
    _denied(env["TMPDIR"], env)


def test_rejects_broad_agent_scratch_root(isolated_home: Path) -> None:
    docs = isolated_home / "Documents" / "secret.txt"
    docs.parent.mkdir()
    docs.write_text("nope", encoding="utf-8")

    for root in ("/", str(isolated_home), "/etc", "/tmp"):
        env = _env(isolated_home, root)
        _denied("/etc/passwd", env)
        _denied(docs, env)
        assert guard.check("rm -f /etc/passwd", PROJECT, PROJECT, env) is not None

    env = _env(isolated_home, str(isolated_home / "Documents"))
    _denied(isolated_home / "Documents" / "tool" / "entry", env)
    env = _env(isolated_home, "/x/scratch")
    _denied("/x/scratch/tool/entry", env)
    nested_home = isolated_home / "nest" / "scratch" / "home"
    nested_home.mkdir(parents=True)
    env = _env(nested_home, str(isolated_home / "nest" / "scratch"))
    _denied(isolated_home / "nest" / "scratch" / "tool" / "entry", env)


def test_denies_symlink_dotdot_escape(isolated_home: Path) -> None:
    env = _env(isolated_home)
    outside = isolated_home / "outside"
    nested = outside / "nested"
    nested.mkdir(parents=True)
    secret = outside / "secret"
    secret.write_text("nope", encoding="utf-8")
    tool = _scratch(isolated_home) / "t3"
    tool.mkdir(parents=True)
    (tool / "link").symlink_to(nested)
    raw = f"{tool}/link/../secret"

    assert os.path.realpath(raw) == os.path.realpath(str(secret))
    assert guard.check(f"rm -f {raw}", PROJECT, PROJECT, env) is not None


def test_denies_scratch_glob_and_brace_operands(isolated_home: Path) -> None:
    env = _env(isolated_home)
    scratch = _scratch(isolated_home)
    (scratch / "cursor" / "task-909").mkdir(parents=True)

    nested = guard.check(f"rm -rf {scratch}/cursor/{{../{{a}},../..}}", PROJECT, PROJECT, env)
    sequence = guard.check(f"rm -rf {scratch}/cursor/{{1..3}}", PROJECT, PROJECT, env)
    comma = guard.check(f"rm -rf {scratch}/cursor/{{task-909,../..}}", PROJECT, PROJECT, env)
    assert nested is not None and "brace" in nested
    assert sequence is not None and "brace" in sequence
    assert comma is not None and "brace" in comma
    assert guard.check(f"rm -rf {scratch}/cursor/{{task-909,{{a,../..}}}}", PROJECT, PROJECT, env) is not None
    assert guard.check(f"rm -f {scratch}/cursor/*/secret", PROJECT, PROJECT, env) is not None
    literal = scratch / "cursor" / "task-909" / "{notes}"
    literal.mkdir()
    assert guard.check(f"rm -rf {literal}", PROJECT, PROJECT, env) is None
    later = guard.check(f"rm -rf {literal}/{{a,b}}", PROJECT, PROJECT, env)
    assert later is not None and "brace" in later
    braced_root = isolated_home / "{a,b}" / "scratch"
    (braced_root / "cursor" / "task-909").mkdir(parents=True)
    assert (
        guard.check(
            "rm -rf $AGENT_SCRATCH_ROOT/cursor/task-909",
            PROJECT,
            PROJECT,
            _env(isolated_home, str(braced_root)),
        )
        is None
    )


def test_denies_scratch_root_even_inside_project(isolated_home: Path) -> None:
    env = _env(isolated_home)
    scratch = _scratch(isolated_home)
    tool = scratch / "t3"
    tool.mkdir(parents=True)

    assert guard.verdict(str(scratch), str(isolated_home), env) is not None
    assert guard.verdict(str(tool), str(isolated_home), env) is not None
    assert guard.verdict(str(tool / "task-909"), str(isolated_home), env) is None


def test_denies_find_exec_and_follow_escapes(isolated_home: Path) -> None:
    env = _env(isolated_home)
    entry = _scratch(isolated_home) / "t3" / "task-909"
    entry.mkdir(parents=True)
    (entry / "link").symlink_to(isolated_home)

    assert guard.check(f"find {entry} -type f -delete", PROJECT, PROJECT, env) is None
    assert guard.check(f"find {entry} -exec rm -rf /etc/passwd \\;", PROJECT, PROJECT, env) is not None
    assert guard.check(f"find {entry} -execdir rm -rf /etc/passwd \\;", PROJECT, PROJECT, env) is not None
    assert guard.check(f"find {entry} -ok rm -rf /etc/passwd \\;", PROJECT, PROJECT, env) is not None
    assert guard.check(f"find {entry} -okdir rm -rf /etc/passwd \\;", PROJECT, PROJECT, env) is not None
    assert guard.check(f"find {entry} -follow -type f -delete", PROJECT, PROJECT, env) is not None
    assert guard.check(f"find -L {entry} -type f -delete", PROJECT, PROJECT, env) is not None
    assert guard.check(f"find {entry} -exec rm {{}} \\;", PROJECT, PROJECT, env) is None


def test_denies_cross_tool_symlink(isolated_home: Path) -> None:
    env = _env(isolated_home)
    scratch = _scratch(isolated_home)
    secret = scratch / "cursor" / "task" / "secret"
    secret.parent.mkdir(parents=True)
    secret.write_text("other-tool", encoding="utf-8")
    alias = scratch / "t3" / "alias"
    alias.parent.mkdir(parents=True)
    alias.symlink_to(secret.parent)

    _denied(alias / "secret", env)
    assert guard.check(f"rm -f {alias / 'secret'}", PROJECT, PROJECT, env) is not None
