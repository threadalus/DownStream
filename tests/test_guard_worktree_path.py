"""Worktree-path guard coverage for repo and shared agent worktree roots."""

from __future__ import annotations

import importlib.util
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOKS = (
    ROOT / ".claude" / "hooks" / "guard-worktree-path.py",
    ROOT / ".agents" / "hooks" / "guard-worktree-path.py",
)


def _load_guard(path: Path):
    spec = importlib.util.spec_from_file_location("guard_worktree_path", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=HOOKS, ids=("claude", "agents"))
def guard(request: pytest.FixtureRequest):
    return _load_guard(request.param)


@pytest.fixture
def isolated_home() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="guard-worktree-", dir="/var/tmp"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def repo(isolated_home: Path) -> Path:
    project = isolated_home / "Projects" / "DownStream"
    (project / ".claude" / "worktrees").mkdir(parents=True)
    return project


def _env(home: Path, worktrees_root: str | None = None) -> dict[str, str]:
    env = {"HOME": str(home)}
    if worktrees_root is not None:
        env["AGENT_WORKTREES_ROOT"] = worktrees_root
    return env


def _root_of(repo: Path):
    def root_of(_directory: str) -> str:
        return str(repo)

    return root_of


def _check(guard, command: str, repo: Path, env: dict[str, str]) -> str | None:
    return guard.check(command, str(repo), _root_of(repo), env)


def _agent_root(home: Path) -> Path:
    return home / "Metisary" / "Enviroment" / "worktrees"


def test_hook_copies_stay_identical() -> None:
    claude, agents = HOOKS
    assert claude.read_text(encoding="utf-8") == agents.read_text(encoding="utf-8")


def test_allows_repo_claude_worktrees(guard, repo: Path, isolated_home: Path) -> None:
    env = _env(isolated_home)
    assert _check(guard, "git worktree add .claude/worktrees/feat -b feat", repo, env) is None
    nested = repo / ".claude" / "worktrees" / "issue-1"
    assert _check(guard, f"git worktree add {nested} -b issue-1", repo, env) is None


def test_allows_default_agent_worktrees_root(guard, repo: Path, isolated_home: Path) -> None:
    env = _env(isolated_home)
    target = _agent_root(isolated_home) / "claude" / "feat"
    target.parent.mkdir(parents=True)
    assert _check(guard, f"git worktree add {target} -b feat", repo, env) is None
    assert _check(guard, "git worktree add ~/Metisary/Enviroment/worktrees/t3/feat -b feat", repo, env) is None
    assert _check(guard, "git worktree add $HOME/Metisary/Enviroment/worktrees/cursor/feat -b feat", repo, env) is None


def test_allows_agent_worktrees_root_when_set(guard, repo: Path, isolated_home: Path) -> None:
    custom = isolated_home / "alt" / "worktrees"
    env = _env(isolated_home, str(custom))
    target = custom / "codex" / "feat"
    target.parent.mkdir(parents=True)
    assert _check(guard, f"git worktree add {target} -b feat", repo, env) is None
    default = _agent_root(isolated_home) / "claude" / "feat"
    assert _check(guard, f"git worktree add {default} -b feat", repo, env) is not None


def test_allows_worktree_move_into_allowed_roots(guard, repo: Path, isolated_home: Path) -> None:
    env = _env(isolated_home)
    dest = _agent_root(isolated_home) / "claude" / "moved"
    dest.parent.mkdir(parents=True)
    assert _check(guard, f"git worktree move {repo / 'old'} {dest}", repo, env) is None
    assert _check(guard, "git worktree move old .claude/worktrees/moved", repo, env) is None


def test_denies_sibling_and_arbitrary_paths(guard, repo: Path, isolated_home: Path) -> None:
    env = _env(isolated_home)
    sibling = repo.parent / "proj-feature"
    reason = _check(guard, "git worktree add ../proj-feature -b feat", repo, env)
    assert reason is not None
    assert "../proj-feature" in reason
    assert _check(guard, f"git worktree add {sibling} -b feat", repo, env) is not None
    assert _check(guard, "git worktree add /tmp/proj-feature -b feat", repo, env) is not None
    assert _check(guard, f"git worktree add {isolated_home / 'Documents' / 'wt'} -b feat", repo, env) is not None


def test_denies_allowed_roots_themselves(guard, repo: Path, isolated_home: Path) -> None:
    env = _env(isolated_home)
    assert _check(guard, "git worktree add .claude/worktrees -b feat", repo, env) is not None
    assert _check(guard, f"git worktree add {_agent_root(isolated_home)} -b feat", repo, env) is not None


def test_denies_dotdot_traversal_out_of_allowed_roots(guard, repo: Path, isolated_home: Path) -> None:
    env = _env(isolated_home)
    outside = isolated_home / "outside"
    outside.mkdir()
    repo_escape = repo / ".claude" / "worktrees" / ".." / ".." / "escaped"
    agent_escape = _agent_root(isolated_home) / "claude" / ".." / ".." / ".." / "outside" / "escaped"
    assert _check(guard, f"git worktree add {repo_escape} -b feat", repo, env) is not None
    assert _check(guard, f"git worktree add {agent_escape} -b feat", repo, env) is not None
    prefix = str(repo / ".claude" / "worktrees") + "-evil"
    assert _check(guard, f"git worktree add {prefix} -b feat", repo, env) is not None


def test_denies_symlink_escape_from_allowed_roots(guard, repo: Path, isolated_home: Path) -> None:
    env = _env(isolated_home)
    outside = isolated_home / "outside"
    outside.mkdir()
    repo_link = repo / ".claude" / "worktrees" / "escape"
    repo_link.symlink_to(outside)
    agent_tool = _agent_root(isolated_home) / "claude"
    agent_tool.mkdir(parents=True)
    agent_link = agent_tool / "escape"
    agent_link.symlink_to(outside)
    assert _check(guard, f"git worktree add {repo_link / 'feat'} -b feat", repo, env) is not None
    assert _check(guard, f"git worktree add {agent_link / 'feat'} -b feat", repo, env) is not None


def test_denies_unresolved_worktree_targets(guard, repo: Path, isolated_home: Path) -> None:
    env = _env(isolated_home)
    reason = _check(guard, "git worktree add $UNKNOWN/feat -b feat", repo, env)
    assert reason is not None
    assert "cannot be resolved" in reason


def test_denies_agent_root_without_home(guard, repo: Path, isolated_home: Path) -> None:
    env: dict[str, str] = {}
    target = _agent_root(isolated_home) / "claude" / "feat"
    assert _check(guard, f"git worktree add {target} -b feat", repo, env) is not None
    assert _check(guard, "git worktree add .claude/worktrees/feat -b feat", repo, env) is None
