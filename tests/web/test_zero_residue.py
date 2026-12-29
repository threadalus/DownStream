"""Residue scanner must catch legacy identifiers in markdown agents copy from."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNER = REPO_ROOT / "tools" / "ci" / "check_zero_residue.py"


def _load_scanner():
    spec = importlib.util.spec_from_file_location("check_zero_residue", SCANNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_residue_scanner_includes_markdown_and_cname() -> None:
    scanner = _load_scanner()
    assert ".md" in scanner.SCAN_EXTENSIONS
    assert "CNAME" in scanner.SCAN_BASENAMES


def test_tracked_files_includes_markdown_and_cname(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scanner = _load_scanner()
    monkeypatch.setattr(scanner, "ROOT", tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "guide.md").write_text("guide\n", encoding="utf-8")
    (tmp_path / "CNAME").write_text("example.dev\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("note\n", encoding="utf-8")
    (tmp_path / "draft.md").write_text("draft\n", encoding="utf-8")
    subprocess.run(["git", "add", "guide.md", "CNAME", "notes.txt"], cwd=tmp_path, check=True)
    found = {path.relative_to(tmp_path).as_posix() for path in scanner.tracked_files()}
    assert {"guide.md", "CNAME", "draft.md"} <= found
    assert "notes.txt" not in found


def test_scan_skips_allowlisted_deployment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scanner = _load_scanner()
    legacy = "un" + "shackle"
    deployment = tmp_path / "docs" / "DEPLOYMENT.md"
    deployment.parent.mkdir()
    deployment.write_text(f"{legacy.upper()}_EXAMPLE=1\n", encoding="utf-8")
    monkeypatch.setattr(scanner, "ROOT", tmp_path)
    monkeypatch.setattr(scanner, "tracked_files", lambda: [deployment])
    assert scanner.scan() == []


def test_scan_flags_legacy_cname(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scanner = _load_scanner()
    legacy = "un" + "shackle"
    cname = tmp_path / "docs" / "downloader" / "CNAME"
    cname.parent.mkdir(parents=True)
    cname.write_text(f"docs.{legacy}.dev\n", encoding="utf-8")
    monkeypatch.setattr(scanner, "ROOT", tmp_path)
    monkeypatch.setattr(scanner, "tracked_files", lambda: [cname])
    hits = scanner.scan()
    assert hits
    assert hits[0][0] == "docs/downloader/CNAME"


def test_residue_pattern_matches_past_remote_readme_mistake() -> None:
    """Probe strings built without embedding the banned token in this file."""
    scanner = _load_scanner()
    legacy = "un" + "shackle"
    past_readme_line = f"Test suite for the {legacy} remote-services subsystem:"
    past_serve_line = f"uv run {legacy} serve --host 127.0.0.1"
    assert scanner.RESIDUE_PATTERN.search(past_readme_line)
    assert scanner.RESIDUE_PATTERN.search(past_serve_line)
    assert not scanner.RESIDUE_PATTERN.search("uv run downstream-dl serve --host 127.0.0.1")


def test_remote_readme_has_no_legacy_residue() -> None:
    scanner = _load_scanner()
    readme = (REPO_ROOT / "tests" / "downloader" / "remote" / "README.md").read_text(encoding="utf-8")
    for lineno, line in enumerate(readme.splitlines(), start=1):
        assert not scanner.RESIDUE_PATTERN.search(line), f"tests/downloader/remote/README.md:{lineno}: {line.strip()}"
