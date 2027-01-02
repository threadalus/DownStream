import os
import re
import subprocess
import sys
from importlib.metadata import version as package_version
from pathlib import Path

import pytest
import yaml

from tools.ci import check_local

ROOT = Path(__file__).resolve().parents[2]
BETA = "tests/web/beta/"
NARROW_SEARCH = BETA + "test_beta_navigation.py::test_global_search_keeps_controls_inside_narrow_dialog"
SHARED = {
    BETA + f"test_beta_{name}.py"
    for name in (
        "shared",
        "navigation",
        "core_paths",
        "screen_styles",
        "parity_and_layout",
        "sidebar",
        "display_preferences",
        "keyboard_motion",
        "mobile_library",
    )
}
GUARDS = {BETA + "test_beta_config_and_budget.py", BETA + "test_beta_csp_and_xss.py"}


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ("docs/setup.md", set()),
        ("downstream/downloader/core/utils/collections.py", set()),
        ("downstream/services/TEN/__init__.py", set()),
        (
            "frontend/src/features/movies/MoviesScreen.tsx",
            {
                BETA + "test_beta_movies.py",
                BETA + "test_beta_stream_profiles.py",
                BETA + "test_beta_mobile_library.py",
                *GUARDS,
            },
        ),
        ("frontend/src/features/inbox/InboxPage.tsx", {BETA + "test_beta_navigation.py", *GUARDS}),
        ("frontend/src/App.tsx", SHARED | GUARDS),
        ("frontend/src/features/library/useLibraryController.ts", SHARED | GUARDS),
        ("frontend/src/styles/library.css", SHARED | GUARDS),
        ("downstream/web/web.py", SHARED),
        (BETA + "test_beta_movies.py", {BETA + "test_beta_movies.py"}),
        (BETA + "beta_harness.py", SHARED),
        ("conftest.py", SHARED),
    ],
)
def test_browser_test_selection(changed, expected):
    selected = check_local.select_tests({changed})
    assert selected == expected
    assert all((ROOT / path).is_file() for path in selected)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"frontend/src/App.tsx"}, "false"),
        ({BETA + "test_beta_movies.py"}, "false"),
        ({"frontend/src/App.tsx", BETA + "test_beta_movies.py"}, "false"),
        ({"frontend/src/App.tsx", "downstream/web/web.py"}, "true"),
        ({"docs/downloader/hooks/download_fields.py"}, "true"),
        ({"conftest.py"}, "true"),
        ({".github/workflows/ci.yml"}, "true"),
        (set(), "true"),
    ],
)
def test_only_frontend_and_web_test_changes_skip_the_downloader_tests(changes, expected, tmp_path):
    output = tmp_path / "output"
    check_local.write_github_plan(changes, str(output))
    assert f"downloader={expected}\n" in output.read_text()


def test_every_downloader_shard_step_after_the_plan_obeys_it():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["test-unit"]["steps"]
    plan = next(i for i, step in enumerate(steps) if step.get("id") == "affected")
    assert "github.event_name == 'pull_request'" in steps[plan]["if"]
    assert "matrix.suite == 'downloader'" in steps[plan]["if"]
    assert steps[plan]["run"].splitlines() == [
        "if git rev-parse --verify --quiet HEAD^2 >/dev/null; then",
        "  python3 tools/ci/check_local.py --github-plan --base HEAD^1",
        "fi",
    ]
    never_on_a_downloader_shard = (
        "node == 'true'",
        "extra == 'auth'",
        "'web-runtime'",
        "'packaging'",
    )
    for step in steps[plan + 1 :]:
        if step == {"name": "Wait for FFmpeg", "wait": "ffmpeg"}:  # GitHub allows no condition on a wait
            continue
        condition = step.get("if", "")
        if not any(text in condition for text in never_on_a_downloader_shard):
            assert "steps.affected.outputs.downloader != 'false'" in condition, step.get("name")


def test_series_screen_selects_mobile_library():
    assert BETA + "test_beta_mobile_library.py" in check_local.select_tests(
        {"frontend/src/features/series/SeriesScreen.tsx"}
    )


def test_changed_files_cover_the_whole_branch_and_both_sides_of_renames(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args], cwd=tmp_path, text=True
        ).strip()

    git("init", "--template=", "-b", "main")
    (tmp_path / "old name").touch()
    git("add", ".")
    git("commit", "-m", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("switch", "-c", "topic")
    git("mv", "old name", "new name")
    git("commit", "-m", "rename")
    first = git("rev-parse", "HEAD")
    (tmp_path / "second").touch()
    git("add", ".")
    git("commit", "-m", "second")
    monkeypatch.setattr(check_local, "ROOT", tmp_path)
    assert check_local.changed_files([]) == {"old name", "new name", "second"}
    assert check_local.changed_files([first]) == {"second"}
    assert check_local.changed_files([first, "origin/main"]) == {"old name", "new name", "second"}
    git("update-ref", "refs/remotes/origin/topic", first)
    assert check_local.changed_files([]) == {"second"}
    assert check_local.changed_files([first], new_branch=True) == {"old name", "new name", "second"}
    assert check_local.changed_files(["HEAD"]) == set()


def _isolated_git_repo(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args], cwd=tmp_path, text=True
        ).strip()

    git("init", "--template=", "-b", "main")
    monkeypatch.setattr(check_local, "ROOT", tmp_path)
    return git


def test_explicit_base_ignores_files_changed_only_on_the_diverged_ref(tmp_path, monkeypatch, capsys):
    git = _isolated_git_repo(tmp_path, monkeypatch)
    (tmp_path / "shared").touch()
    git("add", ".")
    git("commit", "-m", "base")
    git("switch", "-c", "topic")
    (tmp_path / "branch-file").touch()
    git("add", ".")
    git("commit", "-m", "branch")
    git("switch", "main")
    frontend = tmp_path / "frontend" / "src"
    frontend.mkdir(parents=True)
    (frontend / "App.tsx").write_text("export {}\n")
    git("add", ".")
    git("commit", "-m", "main only")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("switch", "topic")

    assert check_local.changed_files(["origin/main"]) == {"branch-file"}
    assert check_local.changed_files([]) == {"branch-file"}
    assert check_local.changed_files([], new_branch=True) == {"branch-file"}

    monkeypatch.setattr(sys, "argv", ["check_local.py", "--list", "--base", "origin/main"])
    check_local.main()
    listed = capsys.readouterr().out
    assert BETA + "test_beta_shared.py" not in listed
    assert listed.strip() == ""


def test_changed_files_falls_back_when_merge_base_is_missing(tmp_path, monkeypatch):
    git = _isolated_git_repo(tmp_path, monkeypatch)
    (tmp_path / "shared").touch()
    git("add", ".")
    git("commit", "-m", "base")
    git("switch", "-c", "topic")
    (tmp_path / "branch-file").touch()
    git("add", ".")
    git("commit", "-m", "branch")
    git("switch", "--orphan", "unrelated")
    (tmp_path / "other-file").touch()
    git("add", "other-file")
    git("commit", "-m", "unrelated")
    git("switch", "topic")

    with pytest.raises(subprocess.CalledProcessError):
        check_local.git("merge-base", "--end-of-options", "unrelated", "HEAD")
    assert "other-file" in check_local.changed_files(["unrelated"])


def test_previous_remote_tip_sha_keeps_the_two_tip_comparison_after_a_rewind(tmp_path, monkeypatch):
    git = _isolated_git_repo(tmp_path, monkeypatch)
    (tmp_path / "shared").touch()
    git("add", ".")
    git("commit", "-m", "base")
    ancestor = git("rev-parse", "HEAD")
    git("switch", "-c", "topic")
    (tmp_path / "branch-file").write_text("pushed\n")
    git("add", ".")
    git("commit", "-m", "branch")
    previous = git("rev-parse", "HEAD")
    git("reset", "--hard", ancestor)

    assert check_local.changed_files([previous]) == {"branch-file"}


def test_auto_upstream_tip_keeps_the_two_tip_comparison_after_a_rewind(tmp_path, monkeypatch):
    git = _isolated_git_repo(tmp_path, monkeypatch)
    (tmp_path / "shared").touch()
    git("add", ".")
    git("commit", "-m", "base")
    ancestor = git("rev-parse", "HEAD")
    git("switch", "-c", "topic")
    (tmp_path / "branch-file").write_text("pushed\n")
    git("add", ".")
    git("commit", "-m", "branch")
    git("update-ref", "refs/remotes/origin/topic", "HEAD")
    git("reset", "--hard", ancestor)

    assert check_local.changed_files([]) == {"branch-file"}


def test_github_plan_writes_outputs_without_running_browser_tests(monkeypatch, tmp_path):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(sys, "argv", ["check_local.py", "--github-plan", "--base", "base"])
    changes = {"docs/guide.md"}
    monkeypatch.setattr(check_local, "changed_files", lambda bases, new_branch: changes)
    calls = []
    monkeypatch.setattr(check_local, "run", lambda *args: calls.append(args))
    check_local.main()
    assert not calls
    text = output.read_text()
    assert "image=false" in text and "wheel=false" in text and "run_browser=false" in text

    changes.add("tools/ci/check_wheel_manifest.py")
    output.write_text("")
    check_local.main()
    assert not calls
    assert "image=false" in output.read_text() and "wheel=true" in output.read_text()

    for path in (".github/workflows/ci.yml", ".github/actions/setup/action.yml"):
        changes.clear()
        changes.add(path)
        output.write_text("")
        check_local.main()
        assert not calls
        assert "image=true" in output.read_text() and "wheel=true" in output.read_text()

    changes.clear()
    changes.add("frontend/src/features/detail/DetailPage.tsx")
    output.write_text("")
    check_local.main()
    assert not calls
    plan = output.read_text()
    assert "image=true" in plan and "wheel=true" in plan and "run_browser=true" in plan
    assert BETA + "test_beta_series.py" in plan
    assert "series/900001" in plan


def test_run_uses_ci_python_when_the_host_prefers_another_minor(tmp_path, monkeypatch, capsys):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\nname = "probe"\nversion = "0"\nrequires-python = ">=3.11.5,<3.15"\n'
    )
    monkeypatch.setattr(check_local, "ROOT", project)
    monkeypatch.setenv("UV_PYTHON", "3.14")
    monkeypatch.setenv("UV_PYTHON_PREFERENCE", "only-system")
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    monkeypatch.setenv("UV_NO_MANAGED_PYTHON", "1")
    selected = project / "selected.txt"
    script = (
        "import os, sys\n"
        "from pathlib import Path\n"
        f"Path({str(selected)!r}).write_text("
        "'%s.%s\\n%s\\n%s\\n%s\\n%s\\n' % ("
        "sys.version_info[0], sys.version_info[1], os.environ['UV_PYTHON'], "
        "os.environ['UV_PYTHON_PREFERENCE'], os.environ['UV_PYTHON_DOWNLOADS'], "
        "os.environ.get('UV_NO_MANAGED_PYTHON', '')))\n"
    )
    check_local.run("uv", "run", "python", "-c", script)
    assert f"uv run --python {check_local.CI_PYTHON} python -c" in capsys.readouterr().out
    assert selected.read_text().splitlines() == [
        check_local.CI_PYTHON,
        check_local.CI_PYTHON,
        "managed",
        "automatic",
        "",
    ]


def test_check_local_script_imports_ci_python_without_the_package():
    """pre-push and GitHub Actions run this file as a script, so tools.ci is not on sys.path."""
    # -S skips the installed project, so this is the script path pre-push uses.
    listed = subprocess.run(
        [sys.executable, "-S", "tools/ci/check_local.py", "--list", "--base", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert listed.returncode == 0, listed.stderr
    probe = (
        "import check_local\n"
        "try:\n"
        "    import tools.ci.constants\n"
        "except ModuleNotFoundError:\n"
        "    print(check_local.CI_PYTHON)\n"
        "else:\n"
        "    raise SystemExit('package import succeeded')\n"
    )
    script_mode = subprocess.run(
        [sys.executable, "-S", "-c", probe],
        cwd=ROOT / "tools" / "ci",
        capture_output=True,
        text=True,
    )
    assert script_mode.returncode == 0, script_mode.stderr
    assert script_mode.stdout.strip() == check_local.CI_PYTHON


def test_a_push_only_lints_the_changed_files(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["check_local.py"])
    monkeypatch.setattr(
        check_local, "changed_files", lambda bases, new_branch: {"downstream/web/web.py", "docs/guide.md"}
    )
    calls = []
    monkeypatch.setattr(check_local, "run", lambda *args: calls.append(args))
    check_local.main()
    assert calls[:2] == [
        ("uv", "run", "ruff", "check", "--", "downstream/web/web.py"),
        ("uv", "run", "ruff", "format", "--check", "--", "downstream/web/web.py"),
    ]
    assert not any("pytest" in call or "playwright" in call for call in calls)


@pytest.mark.parametrize(
    ("mem_bytes", "env", "expected"),
    [
        (8 * 1024**3, {}, 1),
        (10 * 1024**3 - 1, {}, 1),
        (10 * 1024**3, {}, 2),
        (16 * 1024**3, {}, 2),
        (8 * 1024**3, {"GITHUB_ACTIONS": "true"}, 2),
        (8 * 1024**3, {"DOWNSTREAM_PLAYWRIGHT_WORKERS": "3"}, 3),
        (16 * 1024**3, {"DOWNSTREAM_PLAYWRIGHT_WORKERS": "1"}, 1),
        (8 * 1024**3, {"GITHUB_ACTIONS": "true", "DOWNSTREAM_PLAYWRIGHT_WORKERS": "4"}, 4),
        (8 * 1024**3, {"DOWNSTREAM_PLAYWRIGHT_WORKERS": "0"}, 1),
        (8 * 1024**3, {"DOWNSTREAM_PLAYWRIGHT_WORKERS": "-2"}, 1),
        (8 * 1024**3, {"DOWNSTREAM_PLAYWRIGHT_WORKERS": "invalid"}, 1),
    ],
)
def test_browser_worker_count(mem_bytes, env, expected):
    assert check_local.browser_worker_count(mem_bytes=mem_bytes, env=env) == expected


def test_browser_worker_count_falls_back_to_two_when_sysconf_unavailable(monkeypatch):
    def missing_sysconf(_name):
        raise AttributeError("sysconf unavailable")

    monkeypatch.setattr(check_local.os, "sysconf", missing_sysconf, raising=False)
    monkeypatch.setattr(check_local, "_cgroup_memory_limit_bytes", lambda: None)
    assert check_local.browser_worker_count(env={}) == 2


def test_browser_worker_count_respects_cgroup_v2_and_v1_limits(tmp_path, monkeypatch):
    v2 = tmp_path / "memory.max"
    v1 = tmp_path / "memory.limit_in_bytes"
    monkeypatch.setattr(check_local, "CGROUP_V2_MEMORY_MAX", v2)
    monkeypatch.setattr(check_local, "CGROUP_V1_MEMORY_LIMIT", v1)
    monkeypatch.setattr(
        check_local.os,
        "sysconf",
        lambda name: 4096 if name == "SC_PAGE_SIZE" else (32 * 1024**3) // 4096,
        raising=False,
    )

    v2.write_text(f"{4 * 1024**3}\n")
    assert check_local.browser_worker_count(env={}) == 1

    v2.write_text("max\n")
    v1.write_text(f"{4 * 1024**3}\n")
    assert check_local.browser_worker_count(env={}) == 1

    v1.write_text(f"{1 << 62}\n")
    assert check_local.browser_worker_count(env={}) == 2


def test_browser_worker_count_ignores_missing_cgroup_files(tmp_path, monkeypatch):
    monkeypatch.setattr(check_local, "CGROUP_V2_MEMORY_MAX", tmp_path / "missing-memory.max")
    monkeypatch.setattr(check_local, "CGROUP_V1_MEMORY_LIMIT", tmp_path / "missing-memory.limit_in_bytes")
    monkeypatch.setattr(
        check_local.os,
        "sysconf",
        lambda name: 4096 if name == "SC_PAGE_SIZE" else (4 * 1024**3) // 4096,
        raising=False,
    )
    assert check_local.browser_worker_count(env={}) == 1


def test_narrow_search_runs_on_both_browsers_when_navigation_is_selected(monkeypatch):
    calls = []
    monkeypatch.setattr(check_local, "run", lambda *args: calls.append(args))
    changes = {"frontend/src/app/GlobalSearchModal.tsx"}
    check_local.run_browser_tests(check_local.select_tests(changes), changes)
    install, chromium, webkit = calls
    assert install[-3:] == ("--with-deps", "chromium", "webkit")
    assert "--browser=chromium" in chromium and BETA + "test_beta_navigation.py" in chromium
    assert webkit[-2:] == ("--browser=webkit", NARROW_SEARCH)


def test_workflow_runs_narrow_search_in_webkit_once():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["test-playwright"]["steps"]
    webkit = next(step for step in steps if "--browser=webkit" in step.get("run", ""))
    setup = next(step for step in steps if step.get("uses") == "./.github/actions/setup")
    build = next(step for step in steps if "pnpm --dir frontend run build" in step.get("run", ""))
    condition = webkit["if"]
    assert "!cancelled()" in condition and "success()" not in condition
    for prerequisite in (setup, build):
        assert f"steps.{prerequisite['id']}.outcome == 'success'" in condition
    assert "matrix.shard == 1" in condition and "needs.changes.outputs.webkit_test != ''" in condition
    assert "playwright install --with-deps webkit" in webkit["run"]
    assert webkit["env"]["WEBKIT_TEST"] == "${{ needs.changes.outputs.webkit_test }}"
    assert '"$WEBKIT_TEST"' in webkit["run"]
    assert any("--browser=chromium" in step.get("run", "") for step in steps)


def test_run_browser_tests_uses_browser_worker_count(monkeypatch):
    calls = []
    monkeypatch.setattr(check_local, "browser_worker_count", lambda: 1)
    monkeypatch.setattr(check_local, "run", lambda *args: calls.append(args))
    check_local.run_browser_tests({BETA + "test_beta_movies.py"}, set())
    _, browser = calls
    assert "webkit" not in calls[0]
    idx = browser.index("-n")
    assert browser[idx + 1] == "1"


def test_ensure_frontend_dist_auto_build_guards(request, tmp_path, monkeypatch):
    from types import SimpleNamespace

    conftest_path = (ROOT / "tests/web/conftest.py").resolve()
    web_conftest = next(
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None) and Path(plugin.__file__).resolve() == conftest_path
    )
    runs = []
    monkeypatch.delenv("DOWNSTREAM_SKIP_FRONTEND_AUTO_BUILD", raising=False)
    monkeypatch.setattr(web_conftest, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(web_conftest.shutil, "which", lambda cmd: "/usr/bin/pnpm" if cmd == "pnpm" else None)
    monkeypatch.setattr(web_conftest.subprocess, "run", lambda cmd, **kw: runs.append((cmd, kw)))

    web_conftest.pytest_configure(SimpleNamespace())
    assert runs == []

    (tmp_path / "frontend" / "node_modules").mkdir(parents=True)
    (tmp_path / "frontend" / "package.json").write_text("{}\n")
    (tmp_path / "frontend" / "node_modules" / ".modules.yaml").write_text("storeDir: /tmp\n")
    web_conftest.pytest_configure(SimpleNamespace())
    assert runs == [(["/usr/bin/pnpm", "--dir", "frontend", "run", "build"], {"cwd": tmp_path, "check": True})]

    runs.clear()
    web_conftest.pytest_configure(SimpleNamespace(workerinput={"workerid": "gw0"}))
    assert runs == []

    monkeypatch.setenv("DOWNSTREAM_SKIP_FRONTEND_AUTO_BUILD", "1")
    web_conftest.pytest_configure(SimpleNamespace())
    assert runs == []
    monkeypatch.delenv("DOWNSTREAM_SKIP_FRONTEND_AUTO_BUILD")

    monkeypatch.setattr(web_conftest.shutil, "which", lambda _cmd: None)
    web_conftest.pytest_configure(SimpleNamespace())
    assert runs == []

    monkeypatch.setattr(web_conftest.shutil, "which", lambda cmd: "/usr/bin/pnpm" if cmd == "pnpm" else None)
    (tmp_path / "downstream" / "web" / "dist").mkdir(parents=True)
    (tmp_path / "downstream" / "web" / "dist" / "index.html").write_text("<!doctype html>\n")
    web_conftest.pytest_configure(SimpleNamespace())
    assert runs == [(["/usr/bin/pnpm", "--dir", "frontend", "run", "build"], {"cwd": tmp_path, "check": True})]

    runs.clear()

    class PopulateDuringLock:
        def __init__(self, _path: str) -> None:
            pass

        def __enter__(self):
            (tmp_path / "downstream" / "web" / "dist" / "manifest.json").write_text("{}\n")
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(web_conftest, "FileLock", PopulateDuringLock)
    web_conftest.pytest_configure(SimpleNamespace())
    assert runs == []


@pytest.mark.parametrize(
    ("changes", "expected_mypy"),
    [
        ({"downstream/downloader/core/config.py"}, ("uv", "run", "mypy", "downstream/downloader")),
        ({"downstream/web/profiles.py"}, ("uv", "run", "mypy", "downstream/web")),
        ({"downstream/services/AMZN/pairing.py"}, ("uv", "run", "mypy", "downstream/services")),
        (
            {
                "downstream/downloader/core/config.py",
                "downstream/web/profiles.py",
                "downstream/services/AMZN/pairing.py",
            },
            ("uv", "run", "mypy", "downstream/downloader", "downstream/web", "downstream/services"),
        ),
        ({"docs/guide.md"}, None),
    ],
)
def test_lint_selects_matching_mypy_packages(monkeypatch, changes, expected_mypy):
    calls = []
    monkeypatch.setattr(check_local, "run", lambda *args: calls.append(args))
    check_local.lint(changes)
    mypy_calls = [call for call in calls if call[:3] == ("uv", "run", "mypy")]
    if expected_mypy is None:
        assert mypy_calls == []
    else:
        assert mypy_calls == [expected_mypy]


def test_lint_runs_frontend_typecheck_lint_and_test(tmp_path, monkeypatch):
    (tmp_path / "frontend" / "node_modules").mkdir(parents=True)
    (tmp_path / "frontend" / "package.json").write_text("{}\n")
    monkeypatch.setattr(check_local, "ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(check_local, "run", lambda *args: calls.append(args))
    check_local.lint({"frontend/src/App.tsx"})
    assert ("pnpm", "--dir", "frontend", "run", "typecheck") in calls
    assert ("pnpm", "--dir", "frontend", "run", "lint") in calls
    assert ("pnpm", "--dir", "frontend", "run", "test") in calls


def test_github_plan_writes_sharded_playwright_matrix_without_running_tests(monkeypatch, tmp_path):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    calls = []
    monkeypatch.setattr(check_local, "run", lambda *args: calls.append(args))

    # Docs-only change: no image, no wheel, browser skipped with safe non-empty matrix fallback.
    monkeypatch.setattr(sys, "argv", ["check_local.py", "--github-plan", "--base", "base"])
    monkeypatch.setattr(check_local, "changed_files", lambda bases, new_branch: {"docs/guide.md"})
    check_local.main()
    assert not calls
    parsed = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert parsed == {
        "image": "false",
        "wheel": "false",
        "downloader": "true",
        "browser_tests": "",
        "webkit_test": "",
        "late_routes": "",
        "run_browser": "false",
        "browser_shards": "[1]",
    }

    # Shared UI change: fans out across 4 Playwright shards with the full shared + guard set.
    output.write_text("")
    monkeypatch.setattr(check_local, "changed_files", lambda bases, new_branch: {"frontend/src/App.tsx"})
    check_local.main()
    parsed = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert parsed["image"] == "true"
    assert parsed["wheel"] == "true"
    assert parsed["run_browser"] == "true"
    assert parsed["browser_shards"] == "[1, 2, 3, 4]"
    assert set(parsed["browser_tests"].split()) == SHARED | GUARDS
    assert parsed["webkit_test"] == NARROW_SEARCH
    assert parsed["late_routes"] == ""

    # Leaf detail screen change: selects the exact detail + guard tests and late-answers filter.
    output.write_text("")
    monkeypatch.setattr(
        check_local, "changed_files", lambda bases, new_branch: {"frontend/src/features/detail/DetailPage.tsx"}
    )
    check_local.main()
    parsed = dict(line.split("=", 1) for line in output.read_text().splitlines())
    expected_detail = {
        BETA + f"test_beta_{name}.py"
        for name in ("series", "bulk_episodes", "parity_and_layout", "keyboard_motion", "stream_profiles")
    } | GUARDS
    assert parsed["run_browser"] == "true"
    assert parsed["late_routes"] == "series/900001"
    assert set(parsed["browser_tests"].split()) == expected_detail
    assert parsed["webkit_test"] == ""

    # Full suite (--all-browser) without --base (release tags): 6 shards without inspecting git diff.
    output.write_text("")
    monkeypatch.setattr(sys, "argv", ["check_local.py", "--github-plan", "--all-browser"])
    monkeypatch.setattr(
        check_local,
        "changed_files",
        lambda *_args, **_kw: (_ for _ in ()).throw(AssertionError("should not diff")),
    )
    check_local.main()
    parsed = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert parsed["image"] == "false"
    assert parsed["run_browser"] == "true"
    assert parsed["browser_tests"] == "tests/web/beta"
    assert parsed["webkit_test"] == NARROW_SEARCH
    assert parsed["browser_shards"] == "[1, 2, 3, 4, 5, 6]"
    assert parsed["late_routes"] == ""

    # Full suite (--all-browser) WITH --base (manual workflow_dispatch): still computes image/wheel impact.
    output.write_text("")
    monkeypatch.setattr(sys, "argv", ["check_local.py", "--github-plan", "--all-browser", "--base", "origin/main"])
    monkeypatch.setattr(check_local, "changed_files", lambda bases, new_branch: {"Dockerfile"})
    check_local.main()
    parsed = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert parsed["image"] == "true"
    assert parsed["wheel"] == "true"
    assert parsed["run_browser"] == "true"
    assert parsed["browser_tests"] == "tests/web/beta"
    assert parsed["browser_shards"] == "[1, 2, 3, 4, 5, 6]"
    assert not calls


def _parse_github_output(text: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    lines = text.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if "<<" in line and ("=" not in line or line.index("<<") < line.index("=")):
            name, delimiter = line.split("<<", 1)
            idx += 1
            body: list[str] = []
            while idx < len(lines) and lines[idx] != delimiter:
                body.append(lines[idx])
                idx += 1
            parsed[name] = "\n".join(body)
        elif "=" in line:
            name, value = line.split("=", 1)
            parsed[name] = value
        idx += 1
    return parsed


def test_write_github_plan_blocks_newline_injection_into_github_output(tmp_path, monkeypatch):
    output = tmp_path / "output"
    malicious_test = BETA + "test_beta_evil\nimage=false\nwheel=false.py"
    target = tmp_path / malicious_test
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("def test_x():\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(check_local, "ROOT", tmp_path)

    check_local.write_github_plan({"Dockerfile", malicious_test}, str(output))
    raw = output.read_text(encoding="utf-8")
    assert "browser_tests<<EOF_" in raw
    parsed = _parse_github_output(raw)
    assert parsed["image"] == "true"
    assert parsed["wheel"] == "true"
    assert malicious_test in parsed["browser_tests"]


def _playwright_version_script() -> str:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    return next(step["run"] for step in workflow["jobs"]["test-playwright"]["steps"] if step.get("id") == "pw-version")


def _run_playwright_version_step(
    tmp_path: Path, *, path: str | None = None
) -> tuple[subprocess.CompletedProcess[str], str]:
    output = tmp_path / "github_output"
    output.touch()
    env = {**os.environ, "GITHUB_OUTPUT": str(output), "UV_NO_SYNC": "1"}
    if path is not None:
        env["PATH"] = path
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", _playwright_version_script()],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result, output.read_text()


def test_playwright_version_step_writes_the_installed_version(tmp_path):
    result, written = _run_playwright_version_step(tmp_path)
    assert result.returncode == 0, result.stderr
    assert written == f"version={package_version('playwright')}\n"


@pytest.mark.parametrize("stub", ["exit 1", "exit 0"])
def test_playwright_version_step_fails_before_writing_an_empty_version(tmp_path, stub):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(f"#!/bin/sh\n{stub}\n")
    uv.chmod(0o755)
    result, written = _run_playwright_version_step(tmp_path, path=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert result.returncode != 0
    assert written == ""


def test_ci_workflows_lint_and_format_scripts():
    ci_workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    lint_steps = ci_workflow["jobs"]["lint-and-security"]["steps"]
    parallel_steps = next(step["parallel"] for step in lint_steps if "parallel" in step)
    ruff_run = next(step["run"] for step in parallel_steps if "ruff check" in step.get("run", ""))
    factory_text = (ROOT / ".source/workflows/factory.ts").read_text(encoding="utf-8")

    expected_check = "uv run ruff check conftest.py hatch_build.py downstream scripts tests tools"
    expected_format = (
        'uv run ruff format --check --exclude "*.md" conftest.py hatch_build.py downstream scripts tests tools'
    )
    for source_name, text in ((".github/workflows/ci.yml", ruff_run), (".source/workflows/factory.ts", factory_text)):
        assert expected_check in text, f"{source_name} must include `scripts` in ruff check"
        assert expected_format in text, f"{source_name} must include `scripts` in ruff format --check"


def test_ci_and_source_install_the_same_checked_ffmpeg():
    pinned = r'(https://github\.com/BtbN/FFmpeg-Builds/\S+)\n *echo "([0-9a-f]{64})  \S+" \| sha256sum -c -\n'
    ci, source = (
        re.findall(pinned, (ROOT / path).read_text(encoding="utf-8"))
        for path in (".github/workflows/ci.yml", ".source/workflows/factory.ts")
    )
    assert len(ci) == 1
    assert ci == source
