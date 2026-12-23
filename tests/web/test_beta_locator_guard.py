"""AST guard: forbid unscoped Page.get_by_text() in beta Playwright tests.

#live holds the screen reader's copy of status/toast announcements (and moves
inside an open <dialog>), so calling page.get_by_text(...) or
screen.get_by_text(...) directly matches hidden announcements or background
screens behind an open dialog (#512, #587, #896, #901).

Use on_screen(page, ...) from tests/web/beta/beta_harness.py instead, or assert
announcements explicitly on page.locator("#live").
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BETA_DIR = ROOT / "tests" / "web" / "beta"
PAGE_PARAM_NAMES = frozenset({"page", "screen", "wide"})
BASE_PAGE_FACTORY_CALLS = frozenset({"new_page", "open_page"})


def _is_page_annotation(annotation: ast.expr | None) -> bool:
    if annotation is None:
        return False
    if isinstance(annotation, ast.Name):
        return annotation.id == "Page"
    if isinstance(annotation, ast.Attribute):
        return annotation.attr == "Page"
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        return annotation.value == "Page" or annotation.value.endswith(".Page")
    return False


def _is_page_expr(expr: ast.expr | None, page_vars: set[str], page_factories: frozenset[str]) -> bool:
    if expr is None:
        return False
    if isinstance(expr, ast.Name):
        return expr.id in page_vars
    if isinstance(expr, ast.Call):
        fn = expr.func
        if isinstance(fn, ast.Name) and fn.id in page_factories:
            return True
        if isinstance(fn, ast.Attribute) and fn.attr in page_factories:
            return True
    return False


def _assigned_names(target: ast.expr) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, ast.Tuple | ast.List):
        names: set[str] = set()
        for elt in target.elts:
            names.update(_assigned_names(elt))
        return names
    if isinstance(target, ast.Starred):
        return _assigned_names(target.value)
    return set()


def _apply_assignment(
    target: ast.expr,
    value: ast.expr,
    current: set[str],
    page_factories: frozenset[str],
) -> None:
    if isinstance(target, ast.Name):
        if _is_page_expr(value, current, page_factories):
            current.add(target.id)
        else:
            current.discard(target.id)
        return
    if (
        isinstance(target, ast.Tuple | ast.List)
        and isinstance(value, ast.Tuple | ast.List)
        and len(target.elts) == len(value.elts)
        and not any(isinstance(elt, ast.Starred) for elt in target.elts)
    ):
        # Evaluate RHS against pre-assignment bindings so swaps like `a, b = b, a` stay accurate.
        before = set(current)
        for sub_target, sub_value in zip(target.elts, value.elts):
            if isinstance(sub_target, ast.Name):
                if _is_page_expr(sub_value, before, page_factories):
                    current.add(sub_target.id)
                else:
                    current.discard(sub_target.id)
            else:
                _apply_assignment(sub_target, sub_value, current, page_factories)
        return
    current.difference_update(_assigned_names(target))


def _check_expr(expr: ast.AST, page_vars: set[str], rel: str, violations: list[str]) -> None:
    for node in ast.walk(expr):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get_by_text"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in page_vars
        ):
            var = node.func.value.id
            violations.append(
                f"{rel}:{node.lineno} `{ast.unparse(node)}`: use `on_screen({var}, ...)` from "
                f"`tests/web/beta/beta_harness.py` instead of `{var}.get_by_text(...)` so hidden `#live` "
                f"announcements and background screens behind open dialogs cannot match "
                f'(assert announcements on `{var}.locator("#live")`).'
            )


def _initial_page_vars(fn: ast.FunctionDef | ast.AsyncFunctionDef, inherited: set[str]) -> set[str]:
    page_vars = set(inherited)
    all_args = (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)
    if fn.args.vararg is not None:
        all_args = (*all_args, fn.args.vararg)
    if fn.args.kwarg is not None:
        all_args = (*all_args, fn.args.kwarg)
    for arg in all_args:
        if arg.arg in PAGE_PARAM_NAMES or _is_page_annotation(arg.annotation):
            page_vars.add(arg.arg)
        else:
            page_vars.discard(arg.arg)
    return page_vars


def _returns_or_yields_page(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    if _is_page_annotation(fn.returns):
        return True
    page_params = _initial_page_vars(fn, set())
    if not page_params:
        return False
    for node in ast.walk(fn):
        if isinstance(node, ast.Return | ast.Yield) and isinstance(node.value, ast.Name):
            if node.value.id in page_params:
                return True
    return False


def _collect_page_factories(tree: ast.AST) -> frozenset[str]:
    factories = set(BASE_PAGE_FACTORY_CALLS)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _returns_or_yields_page(node):
            factories.add(node.name)
    return frozenset(factories)


def _scan_statements(
    stmts: list[ast.stmt],
    page_vars: set[str],
    rel: str,
    violations: list[str],
    page_factories: frozenset[str],
) -> set[str]:
    current = set(page_vars)
    for stmt in stmts:
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
            for dec in stmt.decorator_list:
                _check_expr(dec, current, rel, violations)
            _scan_statements(stmt.body, _initial_page_vars(stmt, current), rel, violations, page_factories)
            continue
        if isinstance(stmt, ast.ClassDef):
            for dec in stmt.decorator_list:
                _check_expr(dec, current, rel, violations)
            _scan_statements(stmt.body, set(), rel, violations, page_factories)
            continue
        if isinstance(stmt, ast.Assign):
            _check_expr(stmt.value, current, rel, violations)
            for target in stmt.targets:
                _apply_assignment(target, stmt.value, current, page_factories)
            continue
        if isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                _check_expr(stmt.value, current, rel, violations)
            if isinstance(stmt.target, ast.Name):
                if _is_page_annotation(stmt.annotation) or _is_page_expr(stmt.value, current, page_factories):
                    current.add(stmt.target.id)
                else:
                    current.discard(stmt.target.id)
            continue
        if isinstance(stmt, ast.With | ast.AsyncWith):
            inner = set(current)
            for item in stmt.items:
                _check_expr(item.context_expr, inner, rel, violations)
                if item.optional_vars is not None:
                    if isinstance(item.optional_vars, ast.Name) and (
                        item.optional_vars.id in PAGE_PARAM_NAMES
                        or _is_page_expr(item.context_expr, inner, page_factories)
                    ):
                        inner.add(item.optional_vars.id)
                    else:
                        inner.difference_update(_assigned_names(item.optional_vars))
            _scan_statements(stmt.body, inner, rel, violations, page_factories)
            continue
        if isinstance(stmt, ast.If):
            _check_expr(stmt.test, current, rel, violations)
            _scan_statements(stmt.body, set(current), rel, violations, page_factories)
            _scan_statements(stmt.orelse, set(current), rel, violations, page_factories)
            continue
        if isinstance(stmt, ast.For | ast.AsyncFor):
            _check_expr(stmt.iter, current, rel, violations)
            loop_vars = set(current)
            loop_vars.difference_update(_assigned_names(stmt.target))
            _scan_statements(stmt.body, loop_vars, rel, violations, page_factories)
            _scan_statements(stmt.orelse, set(current), rel, violations, page_factories)
            continue
        if isinstance(stmt, ast.While):
            _check_expr(stmt.test, current, rel, violations)
            _scan_statements(stmt.body, set(current), rel, violations, page_factories)
            _scan_statements(stmt.orelse, set(current), rel, violations, page_factories)
            continue
        if isinstance(stmt, ast.Try):
            _scan_statements(stmt.body, set(current), rel, violations, page_factories)
            for handler in stmt.handlers:
                handler_vars = set(current)
                if handler.name:
                    handler_vars.discard(handler.name)
                _scan_statements(handler.body, handler_vars, rel, violations, page_factories)
            _scan_statements(stmt.orelse, set(current), rel, violations, page_factories)
            _scan_statements(stmt.finalbody, set(current), rel, violations, page_factories)
            continue
        _check_expr(stmt, current, rel, violations)
    return current


def find_unscoped_page_get_by_text(source: str, rel: str = "<snippet>") -> list[str]:
    tree = ast.parse(source, filename=rel)
    violations: list[str] = []
    page_factories = _collect_page_factories(tree)
    _scan_statements(tree.body, set(), rel, violations, page_factories)
    return violations


def test_beta_tests_use_on_screen_instead_of_page_get_by_text() -> None:
    violations: list[str] = []
    for path in sorted(BETA_DIR.glob("*.py")):
        if path.name == "beta_harness.py":
            continue
        rel = path.relative_to(ROOT).as_posix()
        violations.extend(find_unscoped_page_get_by_text(path.read_text(encoding="utf-8"), rel))
    assert violations == [], "\n".join(violations)


def test_guard_catches_past_pr_901_and_pr_896_mistakes() -> None:
    pr_901_regression = """
def test_series_eye_button(screen):
    expect(screen.get_by_text("Not Monitored in Sonarr")).to_have_count(0)
"""
    pr_896_regression = """
def test_downloads_error(page):
    error = "DownStream couldn't read the inbox."
    expect(page.get_by_text(error)).to_be_visible()
"""
    hits_901 = find_unscoped_page_get_by_text(pr_901_regression, "test_beta_series.py")
    assert len(hits_901) == 1
    assert "on_screen(screen, ...)" in hits_901[0]

    hits_896 = find_unscoped_page_get_by_text(pr_896_regression, "test_beta_downloads.py")
    assert len(hits_896) == 1
    assert "on_screen(page, ...)" in hits_896[0]


def test_guard_catches_aliased_typed_unpacked_and_helper_pages() -> None:
    snippet = """
def wide(page: Page) -> Page:
    return page

def test_wide_fixture(wide):
    wide.get_by_text("Queue").wait_for()

def helper(browser_tab: Page, open_page):
    alias, _label = browser_tab, "desktop"
    alias.get_by_text("Saved")
    resized = wide(browser_tab)
    resized.get_by_text("Wide")
    with open_page("desktop") as tab:
        tab.get_by_text("Caught Up").wait_for()
    with catch_up("desktop") as page:
        page.get_by_text("Caught Up").wait_for()
"""
    hits = find_unscoped_page_get_by_text(snippet, "test_beta_example.py")
    assert len(hits) == 5
    assert "on_screen(wide, ...)" in hits[0]
    assert "on_screen(alias, ...)" in hits[1]
    assert "on_screen(resized, ...)" in hits[2]
    assert "on_screen(tab, ...)" in hits[3]
    assert "on_screen(page, ...)" in hits[4]


def test_guard_allows_on_screen_scoped_locators_and_live_region() -> None:
    snippet = """
def test_ok(page, screen):
    expect(on_screen(page, "Saved")).to_be_visible()
    expect(on_screen(screen.locator(".scroll"), "Error")).to_be_visible()
    sheet = page.locator("dialog[open]")
    sheet.get_by_text("Naming", exact=True).click()
    expect(page.locator("#live")).to_contain_text("Saved")
    page = page.locator("main")
    page.get_by_text("Main only").click()
"""
    assert find_unscoped_page_get_by_text(snippet, "test_beta_ok.py") == []
