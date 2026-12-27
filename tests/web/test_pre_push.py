import importlib.machinery
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.ci.constants import CI_PYTHON

HOOK = Path(__file__).resolve().parents[2] / "tools/ci/pre-push"
ROOT = HOOK.parents[2]


def load_hook():
    loader = importlib.machinery.SourceFileLoader("downstream_pre_push", str(HOOK))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


hook = load_hook()


def prepare_repo(tmp_path, check_script=""):
    work = tmp_path / "work"
    work.mkdir()
    # These tests also run inside a push. Keep Git away from the outer checkout and its hooks.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*args, check=True):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
            cwd=work,
            env=env,
            check=check,
            capture_output=True,
            text=True,
        )

    git("init", "--template=", "-b", "main")
    git("init", "--template=", "--bare", "../remote.git")
    git("remote", "add", "origin", "../remote.git")
    (work / "tools/ci").mkdir(parents=True)
    (work / "tools/ci/check_local.py").write_text(f"""\
from pathlib import Path
with Path('../runs').open('a') as log:
    log.write('checked\\n')
{check_script}
""")
    (work / ".gitignore").write_text("ignored\n")
    git("add", ".")
    git("commit", "-m", "Install check stub")
    (work / ".git/hooks").mkdir()
    shutil.copy(HOOK, work / ".git/hooks/pre-push")
    git.work = work
    git.env = env
    return git


def run_hook(git):
    oid = git("rev-parse", "HEAD").stdout.strip()
    payload = f"refs/heads/main {oid} refs/heads/main {'0' * len(oid)}\n"
    return subprocess.run(
        [str(git.work / ".git/hooks/pre-push"), "origin", str(git.work.parent / "remote.git")],
        cwd=git.work,
        env=git.env,
        input=payload,
        text=True,
        capture_output=True,
        check=False,
    )


def test_checks_once_per_push_including_annotated_tags_and_skips_deletions(tmp_path):
    git = prepare_repo(tmp_path)
    (tmp_path / "work/ignored").touch()
    git("tag", "-a", "v1", "-m", "release")
    git("push", "origin", "main", "v1")
    assert (tmp_path / "runs").read_text() == "checked\n"
    assert "refs/tags/v1" in git("ls-remote", "origin").stdout
    git("push", "origin", ":refs/tags/v1", "HEAD:refs/heads/other")
    assert (tmp_path / "runs").read_text() == "checked\nchecked\n"
    (tmp_path / "work/untracked").touch()
    git("push", "origin", "--delete", "other")
    assert "refs/heads/other" not in git("ls-remote", "origin").stdout
    assert (tmp_path / "runs").read_text() == "checked\nchecked\n"


def test_hook_passes_previous_remote_tip_even_without_an_upstream(tmp_path):
    git = prepare_repo(
        tmp_path,
        """import sys
Path('../args').write_text(' '.join(sys.argv[1:]))
""",
    )
    git("push", "origin", "HEAD:refs/heads/topic")
    assert (tmp_path / "args").read_text() == "--new-branch"
    first = git("rev-parse", "HEAD").stdout.strip()
    git("commit", "--allow-empty", "-m", "one")
    git("commit", "--allow-empty", "-m", "two")
    git("push", "origin", "HEAD:refs/heads/topic")
    assert (tmp_path / "args").read_text() == f"--base {first}"
    second = git("rev-parse", "HEAD").stdout.strip()
    git("commit", "--allow-empty", "-m", "three")
    git("push", "origin", "HEAD:refs/heads/topic", "HEAD:refs/heads/other")
    assert (tmp_path / "args").read_text() == f"--base {second} --new-branch"


def test_missing_remote_tip_requires_fetch_even_when_other_bases_are_known(tmp_path):
    git = prepare_repo(tmp_path)
    base = git("rev-parse", "HEAD").stdout.strip()
    git("commit", "--allow-empty", "-m", "next")
    tip = git("rev-parse", "HEAD").stdout.strip()
    (tmp_path / "refs").write_text(f"HEAD {tip} refs/heads/main {base}\nHEAD {tip} refs/heads/topic {'a' * len(tip)}\n")
    result = git("hook", "run", "--to-stdin=../refs", "pre-push", check=False)
    assert result.returncode != 0
    assert "git fetch" in result.stderr and "refs/heads/topic" in result.stderr
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("state", ["unstaged", "staged", "untracked", "other-tip", "non-commit"])
def test_rejects_unchecked_content_before_running_checks(tmp_path, state):
    git = prepare_repo(tmp_path)
    refs = ["main"]
    if state == "other-tip":
        git("tag", "-a", "old", "-m", "previous")
        git("commit", "--allow-empty", "-m", "new head")
        refs.append("refs/tags/old")
    elif state == "non-commit":
        git("tag", "tree", "HEAD^{tree}")
        refs.append("refs/tags/tree")
    elif state == "untracked":
        (tmp_path / "work/untracked").touch()
    else:
        (tmp_path / "work/.gitignore").write_text("changed\n")
        if state == "staged":
            git("add", ".gitignore")

    assert git("push", "origin", *refs, check=False).returncode != 0
    assert not (tmp_path / "runs").exists()
    assert git("ls-remote", "origin").stdout == ""


@pytest.mark.parametrize(
    "script",
    [
        "raise SystemExit(1)",
        "Path('untracked').touch()",
        "Path('.git/index').write_bytes(b'corrupt')",
    ],
    ids=["suite-failed", "became-dirty", "status-failed"],
)
def test_rejects_failed_or_stale_checks(tmp_path, script):
    git = prepare_repo(tmp_path, script)
    assert git("push", "origin", "main", check=False).returncode != 0
    assert (tmp_path / "runs").read_text() == "checked\n"
    assert git("ls-remote", "origin").stdout == ""


def test_ci_python_pin_matches_workflow_and_the_hook():
    hook_text = HOOK.read_text()
    assert "from tools.ci.constants import CI_PYTHON" in hook_text
    probe = (
        "try:\n"
        "    from tools.ci.constants import CI_PYTHON\n"
        "except ModuleNotFoundError:\n"
        "    from constants import CI_PYTHON\n"
        "print(CI_PYTHON)\n"
    )
    script_mode = subprocess.run(
        [sys.executable, "-S", "-c", probe],
        cwd=ROOT / "tools" / "ci",
        capture_output=True,
        text=True,
    )
    assert script_mode.returncode == 0, script_mode.stderr
    assert script_mode.stdout.strip() == CI_PYTHON
    setup_action = (ROOT / ".github/actions/setup/action.yml").read_text()
    setup_pins = re.findall(r'(?m)^(?!\s*#).*python-version:\s*"([^"]+)"', setup_action)
    sync_pins = re.findall(r"(?m)^(?!\s*#).*uv sync --locked --python (\S+)", setup_action)
    assert setup_pins == [CI_PYTHON]
    assert sync_pins == [CI_PYTHON]


def test_hook_selects_ci_python_without_leaking_the_host_interpreter(tmp_path, monkeypatch):
    monkeypatch.setenv("UV_PYTHON", "3.14")
    monkeypatch.setenv("UV_PYTHON_PREFERENCE", "only-system")
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    monkeypatch.setenv("UV_NO_MANAGED_PYTHON", "1")
    monkeypatch.setenv("TEST_PRIVATE_VALUE", "canary")
    expected = f"{CI_PYTHON}\n{CI_PYTHON}\n"
    git = prepare_repo(
        tmp_path,
        f"""import os
import subprocess
assert os.environ["UV_PYTHON"] == {CI_PYTHON!r}
assert os.environ["UV_PYTHON_PREFERENCE"] == "managed"
assert os.environ["UV_PYTHON_DOWNLOADS"] == "automatic"
assert "UV_NO_MANAGED_PYTHON" not in os.environ
assert "TEST_PRIVATE_VALUE" not in os.environ
version = subprocess.check_output(
    [
        "uv",
        "run",
        "--no-project",
        "python",
        "-c",
        "import os, sys\\nprint('%s.%s' % sys.version_info[:2])\\nprint(os.environ['UV_PYTHON'])\\n",
    ],
    text=True,
)
assert version == {expected!r}, version
""",
    )
    git("push", "origin", "main")
    assert (tmp_path / "runs").read_text() == "checked\n"


def test_suite_does_not_inherit_the_pushing_repository_or_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_PRIVATE_VALUE", "canary")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/test/agent")
    monkeypatch.setenv("PNPM_HOME", "/test/pnpm-home")
    monkeypatch.setenv("PNPM_STORE_DIR", "/test/pnpm-store")
    monkeypatch.setenv("XDG_DATA_HOME", "/test/xdg-data")
    monkeypatch.setenv("COREPACK_HOME", "/test/corepack")
    monkeypatch.setenv("NVM_DIR", "/test/nvm")
    git = prepare_repo(
        tmp_path,
        """import os
import subprocess
local = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True).splitlines()
assert not set(local).intersection(os.environ)
assert "TEST_PRIVATE_VALUE" not in os.environ
assert "SSH_AUTH_SOCK" not in os.environ
assert os.environ.get("PNPM_HOME") == "/test/pnpm-home"
assert os.environ.get("PNPM_STORE_DIR") == "/test/pnpm-store"
assert os.environ.get("XDG_DATA_HOME") == "/test/xdg-data"
assert os.environ.get("COREPACK_HOME") == "/test/corepack"
assert os.environ.get("NVM_DIR") == "/test/nvm"
""",
    )
    git("--git-dir", str(tmp_path / "work/.git"), "--work-tree", str(tmp_path / "work"), "push", "origin", "main")
    assert (tmp_path / "runs").read_text() == "checked\n"


def test_tool_bins_include_existing_user_and_homebrew_directories(tmp_path):
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    present = {str(local_bin), "/opt/homebrew/bin"}
    assert hook.HOMEBREW_BIN == "/opt/homebrew/bin"
    assert hook.tool_bin_directories(str(tmp_path), platform="linux", is_dir=present.__contains__) == [str(local_bin)]
    assert hook.tool_bin_directories(str(tmp_path), platform="darwin", is_dir=present.__contains__) == [
        str(local_bin),
        "/opt/homebrew/bin",
    ]
    assert hook.tool_bin_directories(str(tmp_path), platform="darwin", is_dir=lambda path: path == str(local_bin)) == [
        str(local_bin)
    ]
    assert hook.tool_bin_directories(None, platform="linux", is_dir=lambda _path: True) == []
    assert hook.tool_bin_directories("", platform="darwin", is_dir=lambda _path: False) == []


def test_path_with_tool_bins_prepends_missing_directories_without_duplication():
    local_bin = "/home/example/.local/bin"
    homebrew = "/opt/homebrew/bin"
    assert hook.path_with_tool_bins("/usr/bin:/bin", [local_bin]) == f"{local_bin}:/usr/bin:/bin"
    assert hook.path_with_tool_bins(f"{local_bin}:/usr/bin:/bin", [local_bin]) == f"{local_bin}:/usr/bin:/bin"
    assert hook.path_with_tool_bins(f"/usr/bin:{local_bin}:/bin", [local_bin]) == f"/usr/bin:{local_bin}:/bin"
    assert hook.path_with_tool_bins("/usr/bin:/bin", [local_bin, homebrew]) == f"{local_bin}:{homebrew}:/usr/bin:/bin"
    assert hook.path_with_tool_bins("", [local_bin]) == local_bin
    assert hook.path_with_tool_bins("/usr/bin:/bin", []) == "/usr/bin:/bin"


def test_hook_makes_user_bin_available_when_path_is_stripped(tmp_path, monkeypatch):
    local_bin = tmp_path / "home" / ".local" / "bin"
    local_bin.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    git = prepare_repo(
        tmp_path,
        f"""import os
from pathlib import Path
Path('../path').write_text(os.environ['PATH'])
assert {str(local_bin)!r} in os.environ['PATH'].split(os.pathsep)
""",
    )
    result = run_hook(git)
    assert result.returncode == 0, result.stderr
    path = (tmp_path / "path").read_text().split(os.pathsep)
    assert path[0] == str(local_bin)
    assert path[-2:] == ["/usr/bin", "/bin"]
    assert path.count(str(local_bin)) == 1


def test_hook_keeps_an_existing_user_bin_without_duplication(tmp_path, monkeypatch):
    local_bin = tmp_path / "home" / ".local" / "bin"
    local_bin.mkdir(parents=True)
    original = f"/usr/bin:{local_bin}:/bin"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", original)
    git = prepare_repo(
        tmp_path,
        """import os
from pathlib import Path
Path('../path').write_text(os.environ['PATH'])
""",
    )
    result = run_hook(git)
    assert result.returncode == 0, result.stderr
    entries = (tmp_path / "path").read_text().split(os.pathsep)
    assert entries.count(str(local_bin)) == 1
    remaining = iter(entries)
    assert all(item in remaining for item in original.split(":"))


def test_hook_handles_missing_home_without_failing(tmp_path, monkeypatch):
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    git = prepare_repo(
        tmp_path,
        """import os
from pathlib import Path
Path('../path').write_text(os.environ['PATH'])
assert 'HOME' not in os.environ
""",
    )
    result = run_hook(git)
    assert result.returncode == 0, result.stderr
    path = (tmp_path / "path").read_text().split(os.pathsep)
    assert path[-2:] == ["/usr/bin", "/bin"]
    extras = path[:-2]
    expected = ["/opt/homebrew/bin"] if sys.platform == "darwin" and os.path.isdir("/opt/homebrew/bin") else []
    assert extras == expected


def test_rejects_clean_checkout_if_head_moved_during_checks(tmp_path):
    git = prepare_repo(
        tmp_path,
        """import subprocess
subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                "commit", "--allow-empty", "-m", "changed"], check=True)
""",
    )
    before = git("rev-parse", "HEAD").stdout
    assert git("push", "origin", "main", check=False).returncode != 0
    assert git("rev-parse", "HEAD").stdout != before
    assert git("status", "--porcelain").stdout == ""
    assert git("ls-remote", "origin").stdout == ""
