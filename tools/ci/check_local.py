"""Lint changed files before a push, or pick and run the browser tests a PR changes. CI runs every suite on release tags."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

try:
    from tools.ci.constants import CI_PYTHON
except ModuleNotFoundError:
    from constants import CI_PYTHON  # type: ignore[import-not-found,no-redef]

ROOT = Path(__file__).resolve().parents[2]
OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
PRE_PUSH_COPY_MARKERS = (
    "Push blocked.",
    "tools/ci/check_local.py",
    "require_clean_head",
)
PRE_PUSH_INSTALL = """\
hook=$(git rev-parse --git-path hooks/pre-push) &&
  mkdir -p "$(dirname "$hook")" &&
  cp -n tools/ci/pre-push "$hook" &&
  chmod +x "$hook\""""
PRE_PUSH_REFRESH = """\
hook=$(git rev-parse --git-path hooks/pre-push) &&
  cp tools/ci/pre-push "$hook" &&
  chmod +x "$hook\""""
LOW_RAM_BYTES = 10 * 1024**3
MYPY_PACKAGES: tuple[tuple[str, str], ...] = (
    ("downstream/downloader/", "downstream/downloader"),
    ("downstream/web/", "downstream/web"),
    ("downstream/services/", "downstream/services"),
)
BETA = "tests/web/beta/"
NAVIGATION = BETA + "test_beta_navigation.py"
NARROW_SEARCH = NAVIGATION + "::test_global_search_keeps_controls_inside_narrow_dialog"
BUILD = {
    "pyproject.toml",
    "uv.lock",
    "hatch_build.py",
    "Dockerfile",
    ".dockerignore",
    "docker-compose.yml",
    ".github/workflows/ci.yml",
    ".github/actions/setup/action.yml",
}
BACKEND_SHARED_UI = {
    "downstream/web/web.py",
    "frontend/index.html",
    "hatch_build.py",
}
FEATURE_ROUTE_FILTERS: dict[str, str | None] = {
    "detail": "series/900001",
    "tracks": "downloads",
    "profile-preview": "profiles",
    "availability": "settings/availability",
    "automation": "settings/automation",
    "connections": "settings/connections",
    "maintenance": "settings/maintenance",
    "account": "settings/account",
    "forms": None,
    "drag": None,
    "setup": None,
}
PACKAGED = {"CHANGELOG.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "README.md"}
WHEEL_CHECKS = {"tools/ci/check_wheel_manifest.py", "tools/ci/verify_wheel_runtime.py", "tools/ci/constants.py"}
SCREENS = {
    "audio": "audio_languages",
    "languages": "audio_languages",
    "availability": "where_to_watch",
    "backups": "downloader_backups",
    "downloader": "downloader_backups",
    "catchup": "catchup_stats parity_and_layout",
    "stats": "catchup_stats",
    "detail": "series bulk_episodes parity_and_layout keyboard_motion stream_profiles",
    "movies": "movies stream_profiles mobile_library",
    "drag": "sheet_drag",
    "forms": "services_settings downloader_backups audio_languages quality_upgrades core_paths series",
    "inbox": "navigation",
    "options": "audio_languages quality_upgrades",
    "quality": "quality_upgrades stream_profiles",
    "profiles": "stream_profiles",
    "profile-preview": "stream_profiles movies bulk_episodes schedule catchup_stats parity_and_layout",
    "upgrades": "quality_upgrades series_upgrades stream_profiles",
    "series": "series series_holds series_upgrades bulk_episodes poster_press mobile_library",
    "services": "services_settings",
    "settings": "services_settings workers keyboard_motion recheck stream_profiles",
    "setup": "core_paths",
    "tracks": "downloads",
}
SHARED = "shared navigation core_paths screen_styles parity_and_layout sidebar display_preferences keyboard_motion mobile_library"


def git(*args: str) -> str:
    return os.fsdecode(subprocess.check_output(["git", *args], cwd=ROOT))


def branch_base(new_branch: bool) -> str:
    # Installed copies of the original hook call this script without arguments.
    branch = git("branch", "--show-current").strip()
    refs = git("for-each-ref", "--format=%(refname)", "refs/remotes/origin").splitlines()
    if not new_branch and branch and f"refs/remotes/origin/{branch}" in refs:
        return f"refs/remotes/origin/{branch}"
    bases = [
        ref
        for ref in refs
        if ref in {"refs/remotes/origin/main", "refs/remotes/origin/HEAD"}
        or ref.startswith("refs/remotes/origin/integration/")
    ]
    if not bases:
        raise SystemExit("Fetch origin/main or specify --base before running changed tests.")
    return git("merge-base", "HEAD", *bases).strip()


def explicit_base_start(base: str) -> str:
    # pre-push passes the previous remote tip as a full object ID; keep that two-tip comparison.
    if OBJECT_ID.fullmatch(base):
        return base
    try:
        return git("merge-base", "--end-of-options", base, "HEAD").strip() or base
    except subprocess.CalledProcessError:
        # Shallow clones can lack a common ancestor; keep the two-tip comparison.
        return base


def changed_files(bases: list[str], *, new_branch: bool = False) -> set[str]:
    paths = set()
    starts = [explicit_base_start(base) for base in bases]
    if new_branch or not bases:
        starts.append(branch_base(new_branch))
    for start in starts:
        diff = git("diff", "--name-only", "-z", "--no-renames", "--end-of-options", start, "HEAD", "--")
        paths.update(filter(None, diff.split("\0")))
    return paths


def frontend_feature_stem(path: str) -> str | None:
    parts = Path(path).parts
    if len(parts) >= 4 and parts[:3] == ("frontend", "src", "features"):
        return parts[3]
    return None


def is_shared_ui(path: str) -> bool:
    """A change to the app shell or shared frontend code reaches every screen."""
    if path in BACKEND_SHARED_UI:
        return True
    return (
        path.startswith("frontend/")
        and not path.endswith((".md", ".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx"))
        and frontend_feature_stem(path) is None
    )


def group(names: str) -> set[str]:
    return {f"{BETA}test_beta_{name}.py" for name in names.split()}


def screen_tests(stem: str) -> set[str]:
    return group(SCREENS.get(stem, stem if (ROOT / BETA / f"test_beta_{stem}.py").is_file() else SHARED))


def leaf_route_filters(changes: set[str]) -> list[str]:
    routes: set[str] = set()
    for p in changes:
        stem = frontend_feature_stem(p)
        if not stem:
            continue
        if stem in FEATURE_ROUTE_FILTERS:
            route = FEATURE_ROUTE_FILTERS[stem]
            if route:
                routes.add(route)
        elif stem in SCREENS or (ROOT / BETA / f"test_beta_{stem}.py").is_file():
            routes.add(stem)
    return sorted(routes)


def select_tests(changes: set[str]) -> set[str]:
    """Browser tests for the screens a change reaches. The unit tests have their own rule in write_github_plan."""
    selected: set[str] = set()
    for path in changes:
        file = Path(path)
        if path.endswith(".md"):
            continue
        if path.startswith(BETA):
            # A changed browser test runs itself; a harness or fixture change runs the shared screens.
            selected |= {path} if file.match("test_*.py") and (ROOT / file).is_file() else group(SHARED)
        elif path in {"conftest.py", "tests/conftest.py"}:
            selected |= group(SHARED)
        elif is_shared_ui(path):
            selected |= group(SHARED)
        elif path.startswith("frontend/"):
            stem = frontend_feature_stem(path)
            if stem:
                selected |= screen_tests(stem)
        elif path.startswith("downstream/web/static/"):
            selected |= screen_tests(file.stem)
        elif path.startswith("downstream/web/") and (
            file.stem in SCREENS or (ROOT / BETA / f"test_beta_{file.stem}.py").is_file()
        ):
            selected |= screen_tests(file.stem)
        if path.startswith(("frontend/", "downstream/web/static/")):
            selected |= group("config_and_budget csp_and_xss")
    return selected


def command_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment for a check command, pinned to CI's Python minor."""
    env = dict(os.environ if base is None else base)
    env["TZ"] = "Australia/Melbourne"
    env["UV_PYTHON"] = CI_PYTHON
    # These override ~/.config/uv. Removing them leaves only-system or downloads=never in force.
    env["UV_PYTHON_PREFERENCE"] = "managed"
    env["UV_PYTHON_DOWNLOADS"] = "automatic"
    env.pop("UV_NO_MANAGED_PYTHON", None)
    return env


def uv_command(command: tuple[str, ...]) -> tuple[str, ...]:
    """Request the CI interpreter on uv runs. `--python` wins over a leaked UV_PYTHON."""
    if command[:2] == ("uv", "run"):
        return (*command[:2], "--python", CI_PYTHON, *command[2:])
    return command


def run(*command: str) -> None:
    command = uv_command(command)
    print(shlex.join(command), flush=True)
    subprocess.run(command, cwd=ROOT, check=True, env=command_env())


def lint(changes: set[str]) -> None:
    python = sorted(p for p in changes if (p.endswith(".py") or p == "tools/ci/pre-push") and (ROOT / p).is_file())
    if python:
        run("uv", "run", "ruff", "check", "--", *python)
        run("uv", "run", "ruff", "format", "--check", "--", *python)
    source = [p for p in python if p.startswith(("downstream/", "tools/")) or p in {"conftest.py", "hatch_build.py"}]
    if source:
        run(
            "uv",
            "run",
            "bandit",
            "-q",
            "-c",
            "pyproject.toml",
            "--severity-level",
            "medium",
            "--confidence-level",
            "medium",
            *source,
        )
    mypy_targets = [target for prefix, target in MYPY_PACKAGES if any(p.startswith(prefix) for p in changes)]
    if mypy_targets:
        run("uv", "run", "mypy", *mypy_targets)
    if any(p.startswith("frontend/") for p in changes) and (ROOT / "frontend" / "package.json").is_file():
        if not (ROOT / "frontend" / "node_modules").is_dir():
            run("pnpm", "--dir", "frontend", "install", "--frozen-lockfile")
        run("pnpm", "--dir", "frontend", "run", "typecheck")
        run("pnpm", "--dir", "frontend", "run", "lint")
        run("pnpm", "--dir", "frontend", "run", "test")
    if changes:
        run("uv", "run", "python", "tools/ci/check_zero_residue.py")


CGROUP_V2_MEMORY_MAX = Path("/sys/fs/cgroup/memory.max")
CGROUP_V1_MEMORY_LIMIT = Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
_CGROUP_V1_UNLIMITED_THRESHOLD = 1 << 60


def _cgroup_memory_limit_bytes() -> int | None:
    for path, unlimited_threshold in (
        (CGROUP_V2_MEMORY_MAX, None),
        (CGROUP_V1_MEMORY_LIMIT, _CGROUP_V1_UNLIMITED_THRESHOLD),
    ):
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not raw or raw == "max":
            continue
        try:
            limit = int(raw)
        except ValueError:
            continue
        if limit <= 0:
            continue
        if unlimited_threshold is not None and limit >= unlimited_threshold:
            continue
        return limit
    return None


def _total_memory_bytes() -> int | None:
    host_mem: int | None = None
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        phys_pages = os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, OSError, ValueError):
        pass
    else:
        if page_size > 0 and phys_pages > 0:
            host_mem = page_size * phys_pages
    cgroup_mem = _cgroup_memory_limit_bytes()
    if host_mem is None:
        return cgroup_mem
    if cgroup_mem is None:
        return host_mem
    return min(host_mem, cgroup_mem)


def browser_worker_count(mem_bytes: int | None = None, env: Mapping[str, str] | None = None) -> int:
    environ = os.environ if env is None else env
    override = environ.get("DOWNSTREAM_PLAYWRIGHT_WORKERS", "").strip()
    if override:
        try:
            workers = int(override)
        except ValueError:
            workers = 0
        if workers > 0:
            return workers
    if environ.get("GITHUB_ACTIONS"):
        return 2
    total_mem = _total_memory_bytes() if mem_bytes is None else mem_bytes
    if total_mem is not None and total_mem < LOW_RAM_BYTES:
        return 1
    return 2


def run_browser_tests(tests: set[str], changes: set[str]) -> None:
    if not tests:
        return
    pytest = ("uv", "run", "--group", "test", "pytest", "-c", "pyproject.toml", "-q")
    browser = ("-p", "no:asyncio", "-p", "no:aiohttp", "-o", "pythonpath=. tests/web/beta")
    engines = ("chromium", "webkit") if NAVIGATION in tests else ("chromium",)
    run("uv", "run", "--group", "test", "playwright", "install", "--with-deps", *engines)
    run(
        *pytest, *browser, "--browser=chromium", "-n", str(browser_worker_count()), "--dist", "loadfile", *sorted(tests)
    )
    if NAVIGATION in tests:
        run(*pytest, *browser, "--browser=webkit", NARROW_SEARCH)
    late_answers = BETA + "test_beta_late_answers.py"
    routes = leaf_route_filters(changes)
    if routes and late_answers not in tests:
        run(*pytest, *browser, "-k", " or ".join(routes), late_answers)


def installed_pre_push_path() -> Path | None:
    try:
        raw = git("rev-parse", "--git-path", "hooks/pre-push").strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_absolute() else ROOT / path


def warn_if_pre_push_drifted() -> None:
    source = ROOT / "tools/ci/pre-push"
    installed = installed_pre_push_path()
    if installed is None or not source.is_file():
        return
    if not installed.is_file():
        print(
            "No pre-push hook is installed, so pushes will not run local lint checks before reaching CI. "
            "Install the DownStream hook from the repository root:\n"
            f"{PRE_PUSH_INSTALL}",
            file=sys.stderr,
            flush=True,
        )
        return
    try:
        current = source.read_bytes()
        copy = installed.read_bytes()
    except OSError:
        return
    if current == copy:
        return
    try:
        text = copy.decode()
    except UnicodeDecodeError:
        return
    if not all(marker in text for marker in PRE_PUSH_COPY_MARKERS):
        return
    print(
        "The installed pre-push hook differs from tools/ci/pre-push, "
        "so pushes can skip comparing with the previous remote tip. "
        "Compare the files, then refresh a DownStream copy from the repository root. "
        "Leave a customized hook in place.\n"
        f"{PRE_PUSH_REFRESH}",
        file=sys.stderr,
        flush=True,
    )


_TEST_FUNC_RE = re.compile(r"(?m)^\s*def test_")
FULL_BROWSER_SHARDS = 6


def browser_shard_count(tests: set[str], *, full_suite: bool = False) -> int:
    """Choose a balanced Playwright shard count from the selected test files."""
    if full_suite:
        return FULL_BROWSER_SHARDS
    if not tests:
        return 0
    total_funcs = 0
    for rel in tests:
        path = ROOT / rel
        if path.is_file():
            try:
                total_funcs += len(_TEST_FUNC_RE.findall(path.read_text(encoding="utf-8")))
            except OSError:
                total_funcs += 1
        else:
            total_funcs += 1
    if total_funcs <= 15:
        return 1
    if total_funcs <= 45:
        return 2
    if total_funcs <= 90:
        return 3
    return 4


def is_image_affected(changes: set[str]) -> bool:
    return bool(changes & (BUILD | PACKAGED)) or any(
        p.startswith(("downstream/", "frontend/", "tools/ci/verify_container")) for p in changes
    )


def _write_github_output(output: TextIO, name: str, value: str) -> None:
    """Write a GITHUB_OUTPUT entry, using a collision-safe heredoc delimiter for multiline values."""
    if "\n" not in value and "\r" not in value:
        print(f"{name}={value}", file=output)
        return
    delimiter = f"EOF_{uuid.uuid4().hex}"
    while delimiter in value:
        delimiter = f"EOF_{uuid.uuid4().hex}"
    print(f"{name}<<{delimiter}", file=output)
    print(value, file=output)
    print(delimiter, file=output)


def write_github_plan(changes: set[str], output_path: str, *, all_browser: bool = False) -> None:
    """Write affected job outputs for GitHub Actions without running browser tests inline."""
    image = is_image_affected(changes)
    wheel = image or bool(changes & WHEEL_CHECKS)
    # No downloader test reads the frontend or the web tests. An empty diff proves nothing, so it runs them.
    downloader = not changes or any(not p.startswith(("frontend/", "tests/web/")) for p in changes)
    if all_browser:
        browser_targets = [BETA.rstrip("/")]
        late_routes = ""
        shards = FULL_BROWSER_SHARDS
    else:
        tests = select_tests(changes)
        browser_targets = sorted(tests)
        late_answers = BETA + "test_beta_late_answers.py"
        routes = leaf_route_filters(changes)
        late_routes = " or ".join(routes) if routes and late_answers not in tests else ""
        shards = browser_shard_count(tests)
    run_browser = shards > 0
    # Always emit a non-empty JSON matrix array so GitHub Actions never rejects fromJson() on skipped runs.
    matrix_shards = list(range(1, shards + 1)) if run_browser else [1]
    with open(output_path, "a", encoding="utf-8") as output:
        _write_github_output(output, "image", str(image).lower())
        _write_github_output(output, "wheel", str(wheel).lower())
        _write_github_output(output, "downloader", str(downloader).lower())
        _write_github_output(output, "browser_tests", " ".join(browser_targets))
        _write_github_output(
            output, "webkit_test", NARROW_SEARCH if all_browser or NAVIGATION in browser_targets else ""
        )
        _write_github_output(output, "late_routes", late_routes)
        _write_github_output(output, "run_browser", str(run_browser).lower())
        _write_github_output(output, "browser_shards", json.dumps(matrix_shards))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", action="append", default=[], help="compare HEAD with this revision")
    parser.add_argument("--new-branch", action="store_true", help="include changes since the branch point")
    parser.add_argument("--list", action="store_true", help="print the browser tests a PR with these changes runs")
    parser.add_argument(
        "--github-plan",
        action="store_true",
        help="write workflow outputs (including sharded Playwright matrix) without running browser tests inline",
    )
    parser.add_argument(
        "--all-browser",
        action="store_true",
        help="with --github-plan, schedule the full tests/web/beta suite across all browser shards",
    )
    args = parser.parse_args()
    if not args.github_plan:
        warn_if_pre_push_drifted()
    if args.github_plan and args.all_browser and not args.base and not args.new_branch:
        changes: set[str] = set()
    else:
        changes = changed_files(args.base, new_branch=args.new_branch)
    if args.github_plan:
        write_github_plan(changes, os.environ["GITHUB_OUTPUT"], all_browser=args.all_browser)
        return
    if args.list:
        tests = select_tests(changes)
        print(*sorted(tests), sep="\n")
        if NAVIGATION in tests:
            print("WebKit", NARROW_SEARCH)
        return
    lint(changes)


if __name__ == "__main__":
    main()
