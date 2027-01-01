"""Enforce parity between `.source/workflows/factory.ts` and GitHub CI / Dockerfile / toolchain pins."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from tools.ci.constants import CI_PYTHON

ROOT = Path(__file__).resolve().parents[2]
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
SETUP_ACTION = ROOT / ".github" / "actions" / "setup" / "action.yml"
SOURCE_WORKFLOW = ROOT / ".source" / "workflows" / "factory.ts"
DOCKERFILE = ROOT / "Dockerfile"
FRONTEND_PACKAGE = ROOT / "frontend" / "package.json"

PYTHON_LINT_PREFIXES = (
    "uv run ruff check ",
    "uv run ruff format --check ",
    "uv run python tools/ci/check_zero_residue.py",
    "uv run mypy ",
    "uv run bandit ",
)


def _extract_single(pattern: str, text: str, label: str, *, expected_count: int = 1) -> str:
    matches = re.findall(pattern, text)
    assert len(matches) == expected_count, f"Expected {expected_count} {label} pin(s), found {matches}"
    assert len(set(matches)) == 1, f"Expected one {label} value, found {sorted(set(matches))}"
    return matches[0]


def _extract_lint_commands(text: str) -> list[str]:
    commands: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("${path}"):
            line = line.removeprefix("${path}").strip()
        if any(line.startswith(prefix) for prefix in PYTHON_LINT_PREFIXES):
            commands.append(line)
    return sorted(commands)


def _factory_run_scripts(factory_text: str) -> str:
    return "\n".join(re.findall(r"run:\s*`([^`]*)`", factory_text, flags=re.DOTALL))


def _ci_python_lint_commands(ci_text: str) -> list[str]:
    workflow = yaml.safe_load(ci_text)
    steps = workflow["jobs"]["lint-and-security"]["steps"]
    parallel = next(step["parallel"] for step in steps if "parallel" in step)
    combined = "\n".join(step.get("run", "") for step in parallel)
    return _extract_lint_commands(combined)


def _factory_toolchain_versions(factory_text: str) -> dict[str, str]:
    return {
        "python": _extract_single(
            r"uv[\"']?\s+sync\s+--locked\s+--python\s+(\d+\.\d+)", factory_text, "factory python"
        ),
        "uv": _extract_single(r"uv-(\d+\.\d+\.\d+)-py3-none-manylinux", factory_text, "factory uv"),
        "node": _extract_single(
            r"setup\.node\(\{\s*version:\s*'(\d+\.\d+\.\d+)'", factory_text, "factory node", expected_count=2
        ),
        "pnpm": _extract_single(r"pnpm@(\d+\.\d+\.\d+)", factory_text, "factory pnpm"),
    }


def _setup_action_toolchain_versions(setup_text: str) -> dict[str, str]:
    action = yaml.safe_load(setup_text)
    steps = action["runs"]["steps"]
    uv_step = next(step for step in steps if str(step.get("uses", "")).startswith("astral-sh/setup-uv@"))
    pnpm_step = next(step for step in steps if str(step.get("uses", "")).startswith("pnpm/action-setup@"))
    node_step = next(step for step in steps if str(step.get("uses", "")).startswith("actions/setup-node@"))
    return {
        "python": str(uv_step["with"]["python-version"]),
        "uv": str(uv_step["with"]["version"]),
        "node": str(node_step["with"]["node-version"]),
        "pnpm": str(pnpm_step["with"]["version"]),
    }


def _dockerfile_toolchain_versions(dockerfile_text: str) -> dict[str, str]:
    return {
        "python": _extract_single(
            r"FROM\s+python:(\d+\.\d+)-slim", dockerfile_text, "Dockerfile python", expected_count=3
        ),
        "uv": _extract_single(r"ghcr\.io/astral-sh/uv:(\d+\.\d+\.\d+)@", dockerfile_text, "Dockerfile uv"),
        "node": _extract_single(r"FROM\s+node:(\d+\.\d+\.\d+)-", dockerfile_text, "Dockerfile node"),
        "pnpm": _extract_single(r"pnpm@(\d+\.\d+\.\d+)", dockerfile_text, "Dockerfile pnpm"),
    }


def test_source_workflow_toolchain_pins_match_github_ci_and_dockerfile() -> None:
    setup_versions = _setup_action_toolchain_versions(SETUP_ACTION.read_text(encoding="utf-8"))
    factory_versions = _factory_toolchain_versions(SOURCE_WORKFLOW.read_text(encoding="utf-8"))
    docker_versions = _dockerfile_toolchain_versions(DOCKERFILE.read_text(encoding="utf-8"))
    pkg = json.loads(FRONTEND_PACKAGE.read_text(encoding="utf-8"))

    assert setup_versions["python"] == CI_PYTHON
    assert factory_versions == setup_versions, (
        f".source/workflows/factory.ts toolchain pins drifted from .github/actions/setup/action.yml: "
        f"{factory_versions} != {setup_versions}"
    )
    assert docker_versions == setup_versions, (
        f"Dockerfile toolchain pins drifted from .github/actions/setup/action.yml: {docker_versions} != {setup_versions}"
    )
    assert pkg["packageManager"] == f"pnpm@{setup_versions['pnpm']}"
    assert f">={setup_versions['node']}" in pkg["engines"]["node"]


def test_source_workflow_lint_and_unit_commands_match_github_ci() -> None:
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
    factory_text = SOURCE_WORKFLOW.read_text(encoding="utf-8")

    ci_lint = _ci_python_lint_commands(ci_text)
    factory_run_scripts = _factory_run_scripts(factory_text)
    factory_lint = _extract_lint_commands(factory_run_scripts)
    assert len(ci_lint) == len(PYTHON_LINT_PREFIXES)
    assert factory_lint == ci_lint, (
        f".source/workflows/factory.ts Python lint commands drifted from .github/workflows/ci.yml:\n"
        f"  factory: {factory_lint}\n"
        f"  ci:      {ci_lint}"
    )

    assert "pnpm --dir frontend run check" in factory_run_scripts
    assert "pnpm --dir frontend run check" in ci_text

    required_test_targets = (
        "tests/web --ignore=tests/web/beta",
        "tests/test_unified_route_auth_matrix.py",
        "tests/test_unified_in_process_runtime.py",
        "tests/test_backup_secret_redaction.py",
        "tests/downloader",
        "tests/services",
        "tests/test_container_packaging.py",
        '-m "process and not slow"',
    )
    for target in required_test_targets:
        assert target in ci_text, f"Expected {target} in .github/workflows/ci.yml"
        assert target in factory_run_scripts, f".source/workflows/factory.ts is missing CI test target: {target}"
    offline_marker = '-m "not live and not slow and not process"'
    assert ci_text.count(offline_marker) == 3
    assert factory_run_scripts.count(offline_marker) == 2


def test_parity_extractors_catch_version_and_lint_command_drift() -> None:
    factory_text = SOURCE_WORKFLOW.read_text(encoding="utf-8")
    setup_versions = _setup_action_toolchain_versions(SETUP_ACTION.read_text(encoding="utf-8"))

    drifted_node = factory_text.replace(f"version: '{setup_versions['node']}'", "version: '24.0.0'")
    assert _factory_toolchain_versions(drifted_node) != setup_versions

    dropped_node_pin = factory_text.replace(f"setup.node({{ version: '{setup_versions['node']}' }}),", "", 1)
    try:
        _factory_toolchain_versions(dropped_node_pin)
    except AssertionError as exc:
        assert "Expected 2 factory node pin(s)" in str(exc)
    else:
        raise AssertionError("Dropping one duplicated factory node pin should fail parity check")

    drifted_lint = factory_text.replace("uv run mypy downstream/downloader downstream/web downstream/services", "")
    assert _extract_lint_commands(_factory_run_scripts(drifted_lint)) != _ci_python_lint_commands(
        CI_WORKFLOW.read_text(encoding="utf-8")
    )
