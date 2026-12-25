import os
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

from tools.ci import release
from tools.ci.release import Change

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("titles", "expected"),
    [
        (["docs: explain releases", "ci: cache uv", "chore(release): v1.6.0", "Update the README"], None),
        (["fix(web): keep the queue"], "1.6.1"),
        (["perf(sync): list tracks once"], "1.6.1"),
        (['Revert "feat(web): add a page (#1)"'], "1.6.1"),
        (["fix(web): keep the queue", "feat(web): add a page"], "1.7.0"),
        (["feat(web): add a page", "fix(web)!: use one Sonarr"], "2.0.0"),
        (["refactor!: drop the old API"], "2.0.0"),
    ],
)
def test_the_largest_change_picks_the_version(titles, expected):
    assert release.next_version("1.6.0", [Change(title) for title in titles]) == expected


@pytest.mark.parametrize("none", ["None", "none.", "N/A", "- None", "None (tests only)", "None — internal"])
def test_a_pull_request_without_user_visible_changes_releases_nothing(none):
    change = Change("fix(benchmark): wait for titles", f"## Release Notes\r\n\r\n{none}\r\n\r\n## ELI5\r\nText", 7)
    assert change.level == release.NONE
    assert change.notes() == {}


def test_a_breaking_change_is_always_released_and_told():
    change = Change("fix(web)!: use one Sonarr", "## Release Notes\nNone", 521)
    assert change.level == release.MAJOR
    assert change.notes() == {"Fixed": ["- **Breaking:** Use one Sonarr (#521)"]}


@pytest.mark.parametrize(
    ("title", "body", "expected"),
    [
        ("feat(web): add a page", "", {"Added": ["- Add a page (#7)"]}),
        ("fix(security): mask keys", "", {"Security": ["- Mask keys (#7)"]}),
        ("docs: explain releases", "", {}),
        (
            "fix: a",
            "## Release note\nNone of the pages flicker.\n\n## ELI5\nNo",
            {"Fixed": ["- None of the pages flicker. (#7)"]},
        ),
        ("perf: a", "Release note: Pages open faster.", {"Changed": ["- Pages open faster. (#7)"]}),
        (
            "feat: a",
            "## Release Notes\n<!-- ### Removed\n- sample -->\n### Added\n\n- **Page.** It\n  wraps.\n- Other. (#7)\n"
            "### fixed\n- Bug.\n### Nonsense\n- Odd.\n## Validation\n- [x] Ran",
            {"Added": ["- **Page.** It\n  wraps. (#7)", "- Other. (#7)", "- Odd. (#7)"], "Fixed": ["- Bug. (#7)"]},
        ),
    ],
)
def test_notes_come_from_the_pull_request(title, body, expected):
    assert Change(title, body, 7).notes() == expected


def test_the_new_section_joins_hand_written_entries_and_notes():
    changelog = "# Changelog\n\n## [Unreleased]\n\n### Fixed\n\n- By hand. (#1)\n\n## [1.6.0] - 2026-11-25\n\n### Added\n\n- Old.\n"
    changes = [
        Change("fix: by hand", "## Release Notes\nBy hand.", 1, in_changelog=True),
        Change("fix: b", "## Release Notes\nFrom a PR.", 2),
        Change("feat: c", "## Release Notes\nNew.", 3),
    ]
    result = release.add_version(changelog, "1.7.0", "2026-12-19", changes)
    assert result == (
        "# Changelog\n\n## [Unreleased]\n\n## [1.7.0] - 2026-12-19\n\n### Added\n\n- New. (#3)\n\n"
        "### Fixed\n\n- By hand. (#1)\n- From a PR. (#2)\n\n## [1.6.0] - 2026-11-25\n\n### Added\n\n- Old.\n"
    )
    assert release.version_notes(result, "1.7.0").startswith("### Added\n\n- New. (#3)")
    assert "Old" not in release.version_notes(result, "1.7.0")


def test_prepare_releases_what_was_merged_after_the_last_tag(tmp_path, monkeypatch, capsys):
    def git(*args):
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false")
        return subprocess.check_output(["git", *identity, *args], cwd=tmp_path, text=True).strip()

    for name, form in release.STAMPS.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[project]\n" * (name == "pyproject.toml") + form.format("1.6.0") + "\n")
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n## [1.6.0] - 2026-11-25\n\n- Old.\n")
    git("init", "--template=", "-b", "main")
    git("add", ".")
    git("commit", "-m", "base")
    pulls = {}

    def output(*command):
        if command[0] == "gh":
            return pulls.get(command[2].split("/")[-2], "[]")
        return subprocess.check_output(command, cwd=tmp_path, text=True)

    monkeypatch.setattr(release, "ROOT", tmp_path)
    monkeypatch.setattr(release, "output", output)

    assert release.prepare() == "1.6.0"  # no tag yet: this version is the one to release
    assert git("status", "--porcelain") == ""
    changelog = (tmp_path / "CHANGELOG.md").read_text()
    (tmp_path / "CHANGELOG.md").write_text(changelog.replace("[1.6.0]", "[1.60]"))
    with pytest.raises(SystemExit, match="no section for 1.6.0"):
        release.prepare()
    # Correcting an old entry doesn't count as writing a new one, so the notes below must still appear.
    (tmp_path / "CHANGELOG.md").write_text(changelog.replace("- Old.", "- Older."))
    git("tag", "v1.6.0")
    assert release.prepare() is None

    (tmp_path / "page").touch()
    git("add", ".")
    git("commit", "-m", "squash title (#9)")
    pulls[git("rev-parse", "HEAD")] = (
        '[{"number": 9, "title": "feat(web): add a page", "body": null, "merged_at": "2026-12-19T00:00:00Z"}]'
    )
    # One pull request merged as two commits. The first writes its own entry, so its notes must not be added again.
    by_hand = (
        (tmp_path / "CHANGELOG.md")
        .read_text()
        .replace("[Unreleased]\n", "[Unreleased]\n\n### Fixed\n\n- By hand. (#10)\n")
    )
    (tmp_path / "CHANGELOG.md").write_text(by_hand)
    for name in ("first", "second"):
        (tmp_path / name).touch()
        git("add", ".")
        git("commit", "-m", name)
        pulls[git("rev-parse", "HEAD")] = (
            '[{"number": 10, "title": "fix: a", "body": "Release note: Again.", "merged_at": "2026-12-19T00:00:00Z"}]'
        )
    monkeypatch.setattr("sys.argv", ["release.py", "prepare"])
    release.main()
    assert capsys.readouterr().out == "version=1.7.0\n"  # the workflow reads this line as its output
    assert (
        "### Added\n\n- Add a page (#9)\n\n### Fixed\n\n- By hand. (#10)\n\n## [1.6.0]"
        in (tmp_path / "CHANGELOG.md").read_text()
    )
    for name, form in release.STAMPS.items():
        assert (tmp_path / name).read_text().endswith(form.format("1.7.0") + "\n")


def test_the_release_finds_the_version_in_every_file():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert {name: (ROOT / name).read_text().count(form.format(version)) for name, form in release.STAMPS.items()} == {
        "pyproject.toml": 1,
        "uv.lock": 1,
        "downstream/__init__.py": 1,
        "downstream/web/__init__.py": 1,
        "README.md": 1,
    }


def test_the_release_waits_for_the_ci_job_that_publishes():
    """The workflow names a CI job and workflow path in a shell command, so renaming either would stop releases."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    assert "docker-publish" in jobs
    assert jobs["docker-publish"].get("name", "docker-publish") == "docker-publish"
    release_text = (ROOT / ".github/workflows/release.yml").read_text()
    release_workflow = yaml.safe_load(release_text)
    assert release_workflow["jobs"]["tag"]["permissions"]["actions"] == "read"
    assert "actions/workflows/ci.yml/runs" in release_text
    assert "docker-publish success" in release_text


def _workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


def _release_step(step_id):
    return next(step["run"] for step in _workflow("release.yml")["jobs"]["tag"]["steps"] if step.get("id") == step_id)


def _run_step(script, tmp_path, stubs, cwd=None, **env):
    """Run a workflow step the way `shell: bash` does, with stand-ins first on PATH. Returns its outputs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in stubs.items():
        (bin_dir / name).write_text("#!/bin/sh\n" + body + "\n")
        (bin_dir / name).chmod(0o755)
    output = tmp_path / "output"
    output.touch()
    path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", script],
        cwd=cwd or tmp_path,
        env={**os.environ, "PATH": path, "GITHUB_OUTPUT": str(output), "GH_REPO": "o/r", **env},
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result.returncode, output.read_text()


def test_the_release_starts_when_ci_finishes_instead_of_waiting_for_it():
    workflow = _workflow("release.yml")
    triggers = workflow[True]  # YAML 1.1 reads the key `on` as a boolean
    assert set(triggers) == {"workflow_run", "workflow_dispatch"}
    assert triggers["workflow_run"] == {
        "workflows": [_workflow("ci.yml")["name"]],
        "types": ["completed"],
        "branches": ["main", "v*"],
    }
    steps = workflow["jobs"]["tag"]["steps"]
    assert [step["if"] for step in steps if "if" in step] == [
        "steps.next.outputs.version",
        "steps.ci.outputs.ready == 'true'",
    ]
    assert "git push --atomic" in steps[-1]["run"]
    assert steps[-1]["if"] == "steps.ci.outputs.ready == 'true'"
    # Without this a newer run replaces one still waiting to publish.
    assert workflow["concurrency"]["queue"] == "max"
    for job in workflow["jobs"].values():
        for clause in (
            "workflow_run.event == 'push'",
            "workflow_run.conclusion == 'success'",
            "workflow_run.head_repository.full_name == github.repository",
        ):
            assert clause in job["if"]
    assert "workflow_run.head_branch == 'main'" in workflow["jobs"]["tag"]["if"]
    assert "startsWith(github.event.workflow_run.head_branch, 'v')" in workflow["jobs"]["publish"]["if"]


@pytest.mark.parametrize(
    ("run_id", "found", "jobs", "code", "ready"),
    [
        ("7", "", "docker-publish success", 0, True),
        ("7", "", "docker-publish skipped", 1, False),
        ("7", "", "api down", 1, False),
        ("", "7 completed success", "docker-publish success", 0, True),
        ("", "7 completed success", "docker-publish failure", 1, False),
        ("", "7 completed failure", "docker-publish success", 1, False),
        ("", "7 completed cancelled", "docker-publish success", 1, False),
        ("", "7 in_progress ", "docker-publish success", 0, False),
        ("", "", "docker-publish success", 0, False),  # CI has not started
    ],
)
def test_the_release_only_tags_a_commit_whose_ci_passed(tmp_path, run_id, found, jobs, code, ready):
    # Any other request fails, so the step must ask about this commit and this run.
    gh = """case "$2" in
*/ci.yml/runs?*head_sha=abc*) echo "$FOUND";;
*/actions/runs/7/jobs?*) [ "$JOBS" = "api down" ] && exit 1; echo "$JOBS";;
*) exit 1;;
esac"""
    returncode, output = _run_step(
        _release_step("ci"),
        tmp_path,
        {"gh": gh, "sleep": ":"},
        RUN_ID=run_id,
        SHA="abc",
        FOUND=found,
        JOBS=jobs,
    )
    assert (returncode, output) == (code, "ready=true\n" if ready else "")


@pytest.mark.parametrize("behind", [False, True])
def test_the_release_skips_a_commit_main_has_moved_past(tmp_path, behind):
    def git(*args):
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false")
        return subprocess.check_output(["git", *identity, *args], cwd=repo, text=True).strip()

    repo = tmp_path / "repo"
    repo.mkdir()
    git("init", "--template=", "-b", "main")
    git("commit", "--allow-empty", "-m", "first")
    first = git("rev-parse", "HEAD")
    if behind:
        git("commit", "--allow-empty", "-m", "second")
    git("remote", "add", "origin", str(repo))
    returncode, output = _run_step(
        _release_step("next"), tmp_path, {"python3": "echo version=9.9.9"}, cwd=repo, SHA=first
    )
    assert (returncode, output) == (0, "" if behind else "version=9.9.9\n")
