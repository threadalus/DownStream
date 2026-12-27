"""Living docs must name paths and repos that still exist."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Historical records and human downloader guides use example or runtime paths.
SKIP_PREFIXES = (
    "CHANGELOG",
    "OLD-CHANGELOG",
    "docs/downloader/",
    "eval/",
)
SKIP_FILES = frozenset(
    {
        "CHANGELOG.md",
        "OLD-CHANGELOG-downloader.md",
        "THIRD_PARTY_NOTICES.md",
        "tests/downloader/remote/README.md",
        "tests/web/test_doc_truth.py",
    }
)

REPO_PATH_RE = re.compile(r"`((?:downstream|docs|tests|tools|\.github|\.agents)/[A-Za-z0-9_./-]+)`")
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)\s]+)\)")
SUPER_BOARD_RE = re.compile(r"super[ _-]?board", re.IGNORECASE)
# Retired-instruction scan covers downloader guides. Path checks still skip them for runtime examples.
RETIRED_SKIP_PREFIXES = (
    "CHANGELOG",
    "OLD-CHANGELOG",
    "eval/",
)
# Split so the residue scanner does not treat this guard as leftover product names.
_ARCHIVED_REPOS = "|".join(("un" + "shackle", "un" + "shacklarr", "Mo" + "lt", "DownStream-Lab"))
ARCHIVED_REPO_RE = re.compile(
    rf"github\.com/(?:Artic0din|threadalus)/(?:{_ARCHIVED_REPOS})(?:\.git)?",
    re.IGNORECASE,
)
RETIRED_AGENT_DIR = "docs/web/agents/"
PHANTOM_I18N_EXTRACT = "tools/i18n/extract.py"


def _tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    )
    return [raw.decode("utf-8") for raw in result.stdout.split(b"\0") if raw]


def _living_markdown() -> list[str]:
    living: list[str] = []
    for rel in _tracked_files():
        if not rel.endswith(".md") or rel in SKIP_FILES:
            continue
        if rel.startswith(SKIP_PREFIXES):
            continue
        living.append(rel)
    return living


def _path_exists(rel: str) -> bool:
    return (REPO_ROOT / rel).exists()


def _local_link(doc: str, target: str) -> str | None:
    if target.startswith(("http://", "https://", "mailto:", "#")):
        return None
    path = target.split("#", 1)[0].split("?", 1)[0]
    if not path:
        return None
    parts: list[str] = []
    for part in (Path(doc).parent / path).as_posix().split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/".join(parts)


def test_living_docs_name_existing_repo_paths() -> None:
    missing: list[str] = []
    for rel in _living_markdown():
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for cited in REPO_PATH_RE.findall(text):
            path = cited.rstrip("/")
            if not _path_exists(path):
                missing.append(f"{rel}: `{cited}`")
        for target in MARKDOWN_LINK_RE.findall(text):
            local = _local_link(rel, target)
            if local and not _path_exists(local):
                missing.append(f"{rel}: {target}")
    assert missing == [], "living docs name missing repository paths: " + "; ".join(missing)


def test_living_docs_omit_retired_and_archived_instructions() -> None:
    hits: list[str] = []
    for rel in _tracked_files():
        if rel == "tests/web/test_doc_truth.py" or rel.startswith(RETIRED_SKIP_PREFIXES) or rel == ".gitleaks.toml":
            continue
        path = REPO_ROOT / rel
        if not path.is_file():
            continue
        if path.suffix.lower() not in {".md", ".py", ".toml", ".yml", ".yaml", ".json", ".txt"}:
            continue
        text = path.read_text(encoding="utf-8")
        if SUPER_BOARD_RE.search(text):
            hits.append(f"{rel}: retired agent tooling")
        if ARCHIVED_REPO_RE.search(text):
            hits.append(f"{rel}: archived companion repo")
        if RETIRED_AGENT_DIR in text and not rel.startswith("eval/"):
            hits.append(f"{rel}: {RETIRED_AGENT_DIR}")
        if PHANTOM_I18N_EXTRACT in text:
            hits.append(f"{rel}: {PHANTOM_I18N_EXTRACT}")
    assert hits == [], "living files still name retired tooling, archived repos, or phantom paths: " + "; ".join(hits)


def test_gitleaks_super_board_allowlist_is_the_only_remaining_reference() -> None:
    text = (REPO_ROOT / ".gitleaks.toml").read_text(encoding="utf-8")
    assert r"docs/super-board/runs/issue-906-qa-v1/REPORT\.md" in text
    tracked = "\n".join(rel for rel in _tracked_files() if rel != ".gitleaks.toml")
    assert "super-board" not in tracked
    assert "super_board" not in tracked
    assert not (REPO_ROOT / "docs/super-board").exists()
    assert not (REPO_ROOT / "docs/web/agents").exists()
