"""AST guard enforcing shared lock hygiene in downstream/web and downstream/services.

Past regressions (#321, #327, #331, #709) and the CONFIG_LOCK incident noted in
downstream/web/web.py occurred when code held a shared lock across an `await` or
across blocking network/subprocess calls, stalling every other caller waiting on
that lock (see docs/web/module-map.md#shared-lock-and-cache-boundaries).

This guard checks every Python module under `downstream/web/` and
`downstream/services/` (excluding `_repos/`):
1. No `await`, `async for`, or `async with` inside a synchronous `with <lock>:`.
2. No direct blocking HTTP or subprocess calls inside any `with <lock>:` or
   `async with <lock>:` block.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = (
    ROOT / "downstream" / "web",
    ROOT / "downstream" / "services",
)

HTTP_VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "request"})
HTTP_MODULES = frozenset({"requests", "httpx", "rnet"})
SUBPROCESS_FUNCS = frozenset({"run", "Popen", "call", "check_call", "check_output"})
PROVIDER_HTTP_FUNCS = frozenset(
    {"request", "poll_request", "provider_request", "load_manifest", "load_manifest_tracks"}
)
LOCK_TOKENS = frozenset({"lock", "locks", "rlock"})
TOKEN_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+")


def _source_files() -> list[Path]:
    files: list[Path] = []
    for base in SCAN_DIRS:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if "_repos" in path.parts or "__pycache__" in path.parts:
                continue
            files.append(path)
    return files


def _is_lock_name(name: str) -> bool:
    tokens = [tok.lower() for part in name.split("_") for tok in TOKEN_SPLIT_RE.findall(part)]
    return any(tok in LOCK_TOKENS for tok in tokens)


def _terminal_name(expr: ast.AST) -> str | None:
    if isinstance(expr, ast.Call):
        return _terminal_name(expr.func)
    if isinstance(expr, ast.Subscript):
        return _terminal_name(expr.value)
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


def _lock_label(ctx_expr: ast.AST) -> str | None:
    name = _terminal_name(ctx_expr)
    if name and _is_lock_name(name):
        return ast.unparse(ctx_expr)
    return None


def _collect_imports(tree: ast.AST) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Return (module_aliases, symbol_imports) for a module."""
    module_aliases: dict[str, str] = {}
    symbol_imports: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                module_aliases[bound] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                symbol_imports[bound] = (node.module, alias.name)
    return module_aliases, symbol_imports


def _is_self_http_receiver(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
        return node.attr in {"session", "_session"}
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if isinstance(node.func.value, ast.Name) and node.func.value.id == "self":
            return node.func.attr in {"_http", "http_session"}
    return False


def _blocking_call_label(
    call: ast.Call,
    module_aliases: dict[str, str],
    symbol_imports: dict[str, tuple[str, str]],
) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        imported = symbol_imports.get(func.id)
        if imported is None:
            return None
        mod, sym = imported
        if mod == "subprocess" and sym in SUBPROCESS_FUNCS:
            return f"subprocess.{sym}()"
        if mod == "os" and sym == "system":
            return "os.system()"
        if mod == "urllib.request" and sym == "urlopen":
            return "urllib.request.urlopen()"
        if mod.endswith("provider_http") and sym in PROVIDER_HTTP_FUNCS:
            return f"provider_http.{sym}()"
        if mod in HTTP_MODULES and sym in HTTP_VERBS:
            return f"{mod}.{sym}()"
        return None

    if isinstance(func, ast.Attribute):
        attr = func.attr
        if _is_self_http_receiver(func.value) and attr in HTTP_VERBS:
            return f"{ast.unparse(func.value)}.{attr}()"

        if isinstance(func.value, ast.Name):
            base = func.value.id
            resolved_mod = module_aliases.get(base, base)
            if resolved_mod == "subprocess" and attr in SUBPROCESS_FUNCS:
                return f"subprocess.{attr}()"
            if resolved_mod == "os" and attr == "system":
                return "os.system()"
            if resolved_mod in HTTP_MODULES and attr in HTTP_VERBS:
                return f"{resolved_mod}.{attr}()"
            if (resolved_mod == "provider_http" or resolved_mod.endswith(".provider_http")) and (
                attr in PROVIDER_HTTP_FUNCS
            ):
                return f"provider_http.{attr}()"
            imported = symbol_imports.get(base)
            if imported is not None:
                mod, sym = imported
                if sym == "provider_http" and attr in PROVIDER_HTTP_FUNCS:
                    return f"provider_http.{attr}()"
                if mod == "urllib" and sym == "request" and attr == "urlopen":
                    return "urllib.request.urlopen()"

        if (
            isinstance(func.value, ast.Attribute)
            and isinstance(func.value.value, ast.Name)
            and module_aliases.get(func.value.value.id, func.value.value.id) == "urllib"
            and func.value.attr == "request"
            and attr == "urlopen"
        ):
            return "urllib.request.urlopen()"

    return None


def find_lock_hygiene_violations(source: str, filename: str) -> list[str]:
    tree = ast.parse(source, filename=filename)
    module_aliases, symbol_imports = _collect_imports(tree)
    violations: list[str] = []

    class _LockBodyScanner(ast.NodeVisitor):
        def __init__(self, lock_expr: str, *, is_async_lock: bool) -> None:
            self.lock_expr = lock_expr
            self.is_async_lock = is_async_lock

        def visit_FunctionDef(self, _node: ast.FunctionDef) -> None:
            return

        def visit_AsyncFunctionDef(self, _node: ast.AsyncFunctionDef) -> None:
            return

        def visit_ClassDef(self, _node: ast.ClassDef) -> None:
            return

        def visit_Lambda(self, _node: ast.Lambda) -> None:
            return

        def visit_Await(self, node: ast.Await) -> None:
            if not self.is_async_lock:
                violations.append(
                    f"{filename}:{node.lineno}: `await` while holding synchronous lock `{self.lock_expr}` — "
                    "release the lock before awaiting to avoid stalling or deadlocking the event loop"
                )
            self.generic_visit(node)

        def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
            if not self.is_async_lock:
                violations.append(
                    f"{filename}:{node.lineno}: `async for` while holding synchronous lock `{self.lock_expr}` — "
                    "release the lock before async iteration"
                )
            self.generic_visit(node)

        def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
            if not self.is_async_lock:
                violations.append(
                    f"{filename}:{node.lineno}: `async with` while holding synchronous lock `{self.lock_expr}` — "
                    "release the lock before entering an async context manager"
                )
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            label = _blocking_call_label(node, module_aliases, symbol_imports)
            if label is not None:
                violations.append(
                    f"{filename}:{node.lineno}: blocking I/O `{label}` while holding lock `{self.lock_expr}` — "
                    "snapshot needed state under the lock and perform network/subprocess calls after releasing it"
                )
            self.generic_visit(node)

    class _OuterVisitor(ast.NodeVisitor):
        def visit_With(self, node: ast.With) -> None:
            locks = [label for item in node.items if (label := _lock_label(item.context_expr))]
            for lock_expr in locks:
                scanner = _LockBodyScanner(lock_expr, is_async_lock=False)
                for stmt in node.body:
                    scanner.visit(stmt)
            self.generic_visit(node)

        def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
            locks = [label for item in node.items if (label := _lock_label(item.context_expr))]
            for lock_expr in locks:
                scanner = _LockBodyScanner(lock_expr, is_async_lock=True)
                for stmt in node.body:
                    scanner.visit(stmt)
            self.generic_visit(node)

    _OuterVisitor().visit(tree)
    return violations


def test_no_await_or_blocking_io_while_holding_shared_locks() -> None:
    files = _source_files()
    assert files, "Expected Python modules under downstream/web and downstream/services"
    violations: list[str] = []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        violations.extend(find_lock_hygiene_violations(path.read_text(encoding="utf-8"), rel))
    assert violations == [], (
        "Lock hygiene violation(s) found (hold locks only around in-memory state, never across await "
        "or blocking network/subprocess calls — see docs/web/module-map.md):\n"
        + "\n".join(f"  - {item}" for item in violations)
    )


def test_guard_catches_await_under_sync_lock() -> None:
    """Prove the guard catches the CONFIG_LOCK await anti-pattern noted in web.py."""
    sample = """
async def update_config():
    with CONFIG_LOCK:
        await asyncio.to_thread(write_config, {})
"""
    hits = find_lock_hygiene_violations(sample, "downstream/web/example.py")
    assert len(hits) == 1
    assert "CONFIG_LOCK" in hits[0]
    assert "release the lock before awaiting" in hits[0]


def test_guard_catches_http_and_subprocess_under_lock() -> None:
    """Prove the guard catches blocking HTTP (e.g. historical CRAVE_LOCK requests.get) and subprocess calls."""
    sample = """
import subprocess
import requests
from downstream.services import provider_http

class Adapter:
    def refresh(self):
        with self.lock:
            self.session.get("https://example.invalid/token")
            provider_http.request("GET", "https://example.invalid/check")
            requests.post("https://example.invalid/login")
            subprocess.run(["echo", "hi"], check=False)
"""
    hits = find_lock_hygiene_violations(sample, "downstream/services/EXAMPLE/auth.py")
    assert len(hits) == 4
    assert any("self.session.get()" in h for h in hits)
    assert any("provider_http.request()" in h for h in hits)
    assert any("requests.post()" in h for h in hits)
    assert any("subprocess.run()" in h for h in hits)


def test_guard_allows_dict_get_nested_defs_and_non_lock_names() -> None:
    """Ensure benign patterns like dict.get(), closures, and `clock`/`block` names are not flagged."""
    sample = """
import requests

async def safe_patterns(session, clock):
    with self.lock:
        value = session.get("token")
        def deferred_fetch():
            return requests.get("https://example.invalid/later")
    with clock:
        await deferred_fetch()
    return value
"""
    assert find_lock_hygiene_violations(sample, "downstream/web/safe.py") == []
