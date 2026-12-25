from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE_MAP = REPO_ROOT / "docs" / "web" / "module-map.md"
CITATION_RE = re.compile(
    r"`((?:downstream|tests|tools)/[A-Za-z0-9_./-]+\.py)::([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)`"
)
WEB_PATH = "downstream/web/web.py"
SYNC_PATH = "downstream/web/sync.py"


def parse_citations(text: str) -> list[tuple[str, str]]:
    return CITATION_RE.findall(text)


def _assigned_names(target: ast.expr) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, ast.Tuple):
        names: set[str] = set()
        for element in target.elts:
            names.update(_assigned_names(element))
        return names
    return set()


def top_level_symbols(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names.update(_assigned_names(target))
        elif isinstance(node, ast.AnnAssign):
            names.update(_assigned_names(node.target))
    return names


def class_members(node: ast.ClassDef) -> set[str]:
    names: set[str] = set()
    for child in node.body:
        if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            names.add(child.name)
        elif isinstance(child, ast.Assign):
            for target in child.targets:
                names.update(_assigned_names(target))
        elif isinstance(child, ast.AnnAssign):
            names.update(_assigned_names(child.target))
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and child.name == "__init__":
            for sub in ast.walk(child):
                if (
                    isinstance(sub, ast.Attribute)
                    and isinstance(sub.ctx, ast.Store)
                    and isinstance(sub.value, ast.Name)
                    and sub.value.id == "self"
                ):
                    names.add(sub.attr)
    return names


def _parsed_file_symbols(source: str) -> tuple[set[str], dict[str, set[str]]]:
    tree = ast.parse(source)
    classes: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            classes[node.name] = class_members(node)
    return top_level_symbols(tree), classes


def _symbol_in_index(index: tuple[set[str], dict[str, set[str]]], symbol: str) -> bool:
    top_level, classes = index
    if "." not in symbol:
        return symbol in top_level
    class_name, member = symbol.split(".", 1)
    return member in classes.get(class_name, set())


def symbol_exists(source: str, symbol: str) -> bool:
    return _symbol_in_index(_parsed_file_symbols(source), symbol)


def citation_resolves(repo_root: Path, rel_path: str, symbol: str) -> bool:
    path = repo_root / rel_path
    if not path.is_file():
        return False
    return symbol_exists(path.read_text(encoding="utf-8"), symbol)


def test_module_map_citations_resolve() -> None:
    citations = parse_citations(MODULE_MAP.read_text(encoding="utf-8"))
    assert citations, "docs/web/module-map.md cites no path::symbol symbols"
    parsed_cache: dict[str, tuple[set[str], dict[str, set[str]]] | None] = {}
    failures: list[str] = []
    for rel_path, symbol in citations:
        if rel_path not in parsed_cache:
            path = REPO_ROOT / rel_path
            parsed_cache[rel_path] = _parsed_file_symbols(path.read_text(encoding="utf-8")) if path.is_file() else None
        index = parsed_cache[rel_path]
        if index is None or not _symbol_in_index(index, symbol):
            failures.append(f"{rel_path}::{symbol}")
    assert failures == [], f"module map citations that do not resolve: {failures}"


def test_module_map_covers_both_monoliths() -> None:
    citations = parse_citations(MODULE_MAP.read_text(encoding="utf-8"))
    by_path: dict[str, set[str]] = {}
    for rel_path, symbol in citations:
        by_path.setdefault(rel_path, set()).add(symbol)
    assert {WEB_PATH, SYNC_PATH} <= by_path.keys()
    assert {"build_app", "UI_ROUTES", "V1_ROUTES", "_BACKGROUND_LOOPS"} <= by_path[WEB_PATH]
    assert {"COORDINATOR", "EpisodeRun", "EpisodeRun.active", "sync"} <= by_path[SYNC_PATH]


@pytest.mark.parametrize(
    ("source", "symbol"),
    [
        ("def build_app():\n    pass\n", "build_app"),
        ("async def watch_health():\n    pass\n", "watch_health"),
        ("CONFIG_LOCK = object()\n", "CONFIG_LOCK"),
        ("LIMIT: int = 3\n", "LIMIT"),
        ("class EpisodeRun:\n    async def finish(self):\n        pass\n", "EpisodeRun.finish"),
        ("class EpisodeRun:\n    active = True\n", "EpisodeRun.active"),
        ("class Run:\n    def __init__(self):\n        self.active = True\n", "Run.active"),
    ],
)
def test_symbol_exists_accepts_real_symbols(source: str, symbol: str) -> None:
    assert symbol_exists(source, symbol)


@pytest.mark.parametrize(
    ("source", "symbol"),
    [
        ("def build_app():\n    pass\n", "missing"),
        ("class EpisodeRun:\n    def finish(self):\n        pass\n", "EpisodeRun.missing"),
        ("class EpisodeRun:\n    def finish(self):\n        pass\n", "Missing.finish"),
        ("LIMIT = 3\n", "LIMIT.missing"),
    ],
)
def test_symbol_exists_rejects_missing_symbols(source: str, symbol: str) -> None:
    assert not symbol_exists(source, symbol)


def test_citation_resolves_rejects_missing_file() -> None:
    assert not citation_resolves(REPO_ROOT, "downstream/web/no_such_module.py", "build_app")


def test_parse_citations_reads_class_members() -> None:
    text = "See `downstream/web/sync.py::EpisodeRun.active` and `downstream/web/web.py::build_app`."
    assert parse_citations(text) == [
        ("downstream/web/sync.py", "EpisodeRun.active"),
        ("downstream/web/web.py", "build_app"),
    ]
