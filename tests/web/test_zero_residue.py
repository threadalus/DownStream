"""Residue scanner must catch legacy identifiers in markdown agents copy from."""

from __future__ import annotations

import importlib.util
from pathlib import Path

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
