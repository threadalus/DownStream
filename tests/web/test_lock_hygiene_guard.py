"""AST guard enforcing shared lock hygiene in downstream/web and downstream/services.

Past regressions (#321, #327, #331, #709), the historical CRAVE_LOCK requests.get
calls, and the CONFIG_LOCK await incident noted in downstream/web/web.py occurred
when code held a shared lock across an `await` or across blocking network/subprocess
calls, stalling every other caller waiting on that lock (see
docs/web/module-map.md#shared-lock-and-cache-boundaries).

This guard checks every Python module under `downstream/web/` and
`downstream/services/` (excluding `_repos/`):
1. No `await`, `async for`, or `async with` inside a synchronous `with <lock>:`.
2. No direct blocking HTTP or subprocess calls inside any `with <lock>:` or
   `async with <lock>:` block (including local HTTP-session aliases and nested
   helpers invoked before releasing the lock).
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
HTTP_SESSION_CONSTRUCTORS = frozenset({"Session", "Client"})
SUBPROCESS_FUNCS = frozenset({"run", "Popen", "call", "check_call", "check_output"})
PROVIDER_HTTP_FUNCS = frozenset(
    {"request", "poll_request", "provider_request", "load_manifest", "load_manifest_tracks"}
)
LOCK_CONSTRUCTORS = frozenset({"Lock", "RLock", "Condition"})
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


def _is_lock_name(name: str, extra_lock_names: frozenset[str] = frozenset()) -> bool:
    if name in extra_lock_names:
        return True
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


def _is_lock_constructor_call(
    expr: ast.AST,
    module_aliases: dict[str, str],
    symbol_imports: dict[str, tuple[str, str]],
) -> bool:
    if not isinstance(expr, ast.Call):
        return False
    func = expr.func
    if isinstance(func, ast.Name):
        if func.id in LOCK_CONSTRUCTORS:
            imported = symbol_imports.get(func.id)
            return imported is None or imported[0] in {"threading", "asyncio", "multiprocessing"}
        return False
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        mod = module_aliases.get(func.value.id, func.value.id)
        return mod in {"threading", "asyncio", "multiprocessing"} and func.attr in LOCK_CONSTRUCTORS
    return False


def _collect_declared_lock_names(
    tree: ast.AST,
    module_aliases: dict[str, str],
    symbol_imports: dict[str, tuple[str, str]],
) -> tuple[set[str], set[str]]:
    """Return (local_or_module_lock_names, attribute_lock_names) assigned Lock/RLock/Condition."""
    local_names: set[str] = set()
    attr_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _is_lock_constructor_call(node.value, module_aliases, symbol_imports):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    local_names.add(target.id)
                elif isinstance(target, ast.Attribute):
                    attr_names.add(target.attr)
        elif (
            isinstance(node, ast.AnnAssign)
            and node.value is not None
            and _is_lock_constructor_call(node.value, module_aliases, symbol_imports)
        ):
            if isinstance(node.target, ast.Name):
                local_names.add(node.target.id)
            elif isinstance(node.target, ast.Attribute):
                attr_names.add(node.target.attr)
    return local_names, attr_names


def _lock_label(
    ctx_expr: ast.AST,
    *,
    local_lock_names: frozenset[str] = frozenset(),
    attr_lock_names: frozenset[str] = frozenset(),
) -> str | None:
    if isinstance(ctx_expr, ast.Name) and ctx_expr.id in local_lock_names:
        return ctx_expr.id
    if isinstance(ctx_expr, ast.Attribute) and ctx_expr.attr in attr_lock_names:
        return ast.unparse(ctx_expr)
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


def _is_http_session_expr(
    node: ast.AST | None,
    http_vars: set[str],
    module_aliases: dict[str, str],
    symbol_imports: dict[str, tuple[str, str]],
) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Name):
        return node.id in http_vars
    if _is_self_http_receiver(node):
        return True
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            mod = module_aliases.get(func.value.id, func.value.id)
            if mod in HTTP_MODULES and func.attr in HTTP_SESSION_CONSTRUCTORS:
                return True
        if isinstance(func, ast.Name):
            imported = symbol_imports.get(func.id)
            if imported is not None and imported[0] in HTTP_MODULES and imported[1] in HTTP_SESSION_CONSTRUCTORS:
                return True
    return False


def _blocking_call_label(
    call: ast.Call,
    module_aliases: dict[str, str],
    symbol_imports: dict[str, tuple[str, str]],
    http_vars: frozenset[str] = frozenset(),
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
            if base in http_vars and attr in HTTP_VERBS:
                return f"{base}.{attr}()"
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


def find_lock_hygiene_violations(
    source: str,
    filename: str,
    *,
    shared_attr_locks: frozenset[str] = frozenset(),
) -> list[str]:
    tree = ast.parse(source, filename=filename)
    module_aliases, symbol_imports = _collect_imports(tree)
    declared_locals, declared_attrs = _collect_declared_lock_names(tree, module_aliases, symbol_imports)
    local_lock_names = frozenset(declared_locals)
    attr_lock_names = frozenset(declared_attrs) | shared_attr_locks
    violations: list[str] = []

    class _LockBodyScanner(ast.NodeVisitor):
        def __init__(
            self,
            lock_expr: str,
            *,
            is_async_lock: bool,
            http_vars: set[str],
            enclosing_defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] | None = None,
        ) -> None:
            self.lock_expr = lock_expr
            self.is_async_lock = is_async_lock
            self.http_vars = set(http_vars)
            self.nested_defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = dict(enclosing_defs or {})
            self.scanned_nested: set[str] = set()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.nested_defs[node.name] = node

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self.nested_defs[node.name] = node

        def visit_ClassDef(self, _node: ast.ClassDef) -> None:
            return

        def visit_Lambda(self, _node: ast.Lambda) -> None:
            return

        def visit_Assign(self, node: ast.Assign) -> None:
            self.visit(node.value)
            is_http = _is_http_session_expr(node.value, self.http_vars, module_aliases, symbol_imports)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if is_http:
                        self.http_vars.add(target.id)
                    else:
                        self.http_vars.discard(target.id)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if node.value is not None:
                self.visit(node.value)
            if isinstance(node.target, ast.Name):
                if _is_http_session_expr(node.value, self.http_vars, module_aliases, symbol_imports):
                    self.http_vars.add(node.target.id)
                else:
                    self.http_vars.discard(node.target.id)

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
            label = _blocking_call_label(node, module_aliases, symbol_imports, frozenset(self.http_vars))
            if label is not None:
                violations.append(
                    f"{filename}:{node.lineno}: blocking I/O `{label}` while holding lock `{self.lock_expr}` — "
                    "snapshot needed state under the lock and perform network/subprocess calls after releasing it"
                )
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in self.nested_defs
                and node.func.id not in self.scanned_nested
            ):
                nested_name = node.func.id
                self.scanned_nested.add(nested_name)
                nested_fn = self.nested_defs[nested_name]
                saved_http = set(self.http_vars)
                for stmt in nested_fn.body:
                    self.visit(stmt)
                self.http_vars = saved_http
            self.generic_visit(node)

    def _scan_block(
        stmts: list[ast.stmt],
        http_vars: set[str],
        enclosing_defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] | None = None,
        *,
        in_function: bool = False,
    ) -> None:
        current_http = set(http_vars)
        current_defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = dict(enclosing_defs or {})
        for stmt in stmts:
            if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
                if in_function:
                    current_defs[stmt.name] = stmt
                fn_http = set(current_http)
                for arg in (*stmt.args.posonlyargs, *stmt.args.args, *stmt.args.kwonlyargs):
                    fn_http.discard(arg.arg)
                _scan_block(stmt.body, fn_http, current_defs if in_function else {}, in_function=True)
            elif isinstance(stmt, ast.ClassDef):
                _scan_block(stmt.body, set(), {}, in_function=False)
            elif isinstance(stmt, ast.Assign):
                is_http = _is_http_session_expr(stmt.value, current_http, module_aliases, symbol_imports)
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        if is_http:
                            current_http.add(target.id)
                        else:
                            current_http.discard(target.id)
            elif isinstance(stmt, ast.AnnAssign):
                if isinstance(stmt.target, ast.Name):
                    if _is_http_session_expr(stmt.value, current_http, module_aliases, symbol_imports):
                        current_http.add(stmt.target.id)
                    else:
                        current_http.discard(stmt.target.id)
            elif isinstance(stmt, ast.With | ast.AsyncWith):
                is_async = isinstance(stmt, ast.AsyncWith)
                inner_http = set(current_http)
                locks: list[str] = []
                for item in stmt.items:
                    if label := _lock_label(
                        item.context_expr,
                        local_lock_names=local_lock_names,
                        attr_lock_names=attr_lock_names,
                    ):
                        locks.append(label)
                    if isinstance(item.optional_vars, ast.Name):
                        if _is_http_session_expr(item.context_expr, inner_http, module_aliases, symbol_imports):
                            inner_http.add(item.optional_vars.id)
                        else:
                            inner_http.discard(item.optional_vars.id)
                for lock_expr in locks:
                    scanner = _LockBodyScanner(
                        lock_expr,
                        is_async_lock=is_async,
                        http_vars=inner_http,
                        enclosing_defs=current_defs,
                    )
                    for body_stmt in stmt.body:
                        scanner.visit(body_stmt)
                _scan_block(stmt.body, inner_http, current_defs, in_function=in_function)
            elif isinstance(stmt, ast.If | ast.While):
                _scan_block(stmt.body, set(current_http), current_defs, in_function=in_function)
                _scan_block(stmt.orelse, set(current_http), current_defs, in_function=in_function)
            elif isinstance(stmt, ast.For | ast.AsyncFor):
                _scan_block(stmt.body, set(current_http), current_defs, in_function=in_function)
                _scan_block(stmt.orelse, set(current_http), current_defs, in_function=in_function)
            elif isinstance(stmt, ast.Try | ast.TryStar):
                _scan_block(stmt.body, set(current_http), current_defs, in_function=in_function)
                for handler in stmt.handlers:
                    _scan_block(handler.body, set(current_http), current_defs, in_function=in_function)
                _scan_block(stmt.orelse, set(current_http), current_defs, in_function=in_function)
                _scan_block(stmt.finalbody, set(current_http), current_defs, in_function=in_function)
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    _scan_block(case.body, set(current_http), current_defs, in_function=in_function)

    _scan_block(tree.body, set(), {}, in_function=False)
    return violations


def _discover_shared_attr_locks(files: list[Path]) -> frozenset[str]:
    attrs: set[str] = set()
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        mod_aliases, sym_imports = _collect_imports(tree)
        _, declared_attrs = _collect_declared_lock_names(tree, mod_aliases, sym_imports)
        attrs.update(declared_attrs)
    return frozenset(attrs)


def test_no_await_or_blocking_io_while_holding_shared_locks() -> None:
    files = _source_files()
    assert files, "Expected Python modules under downstream/web and downstream/services"
    shared_attr_locks = _discover_shared_attr_locks(files)
    assert "slots" in shared_attr_locks, "Expected coordinator Condition `self.slots` to be discovered"
    violations: list[str] = []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        violations.extend(
            find_lock_hygiene_violations(
                path.read_text(encoding="utf-8"),
                rel,
                shared_attr_locks=shared_attr_locks,
            )
        )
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
        sess = self.session
        with self.lock:
            self.session.get("https://example.invalid/token")
            sess.post("https://example.invalid/aliased")
            provider_http.request("GET", "https://example.invalid/check")
            requests.post("https://example.invalid/login")
            subprocess.run(["echo", "hi"], check=False)
"""
    hits = find_lock_hygiene_violations(sample, "downstream/services/EXAMPLE/auth.py")
    assert len(hits) == 5
    assert any("self.session.get()" in h for h in hits)
    assert any("sess.post()" in h for h in hits)
    assert any("provider_http.request()" in h for h in hits)
    assert any("requests.post()" in h for h in hits)
    assert any("subprocess.run()" in h for h in hits)


def test_guard_catches_condition_locks_and_invoked_nested_helpers() -> None:
    """Prove threading.Condition locks without `lock` in their name and invoked nested helpers are checked."""
    sample = """
import threading
import requests

class Coordinator:
    def __init__(self):
        self.slots = threading.Condition()

    async def bad_wait(self):
        with self.slots:
            def fetch_now():
                return requests.get("https://example.invalid/status")
            fetch_now()
            await something()
"""
    hits = find_lock_hygiene_violations(sample, "downstream/web/example.py")
    assert len(hits) == 2
    assert any("requests.get()" in h and "self.slots" in h for h in hits)
    assert any("`await`" in h and "self.slots" in h for h in hits)


def test_guard_catches_blocking_io_under_async_lock() -> None:
    """Prove `async with` locks still catch blocking I/O while allowing `await`."""
    sample = """
import asyncio
import requests

class Shelf:
    async def refresh(self):
        async with self.lock:
            await asyncio.sleep(0)
            requests.get("https://example.invalid/token")
"""
    hits = find_lock_hygiene_violations(sample, "downstream/web/example.py")
    assert len(hits) == 1
    assert "requests.get()" in hits[0]
    assert "self.lock" in hits[0]


def test_guard_catches_shared_attr_lock_declared_in_another_file() -> None:
    """Prove cross-file shared attribute locks (like coord.slots) are enforced outside coordinator.py."""
    sample = """
import requests

def refresh(coord):
    with coord.slots:
        requests.get("https://example.invalid/status")
"""
    hits = find_lock_hygiene_violations(
        sample,
        "downstream/web/example.py",
        shared_attr_locks=frozenset({"slots"}),
    )
    assert len(hits) == 1
    assert "requests.get()" in hits[0]
    assert "coord.slots" in hits[0]


def test_guard_allows_dict_get_deferred_nested_defs_and_non_lock_names() -> None:
    """Ensure benign patterns like dict.get(), uninvoked closures, and `clock` names are not flagged."""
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


def test_guard_catches_locks_in_match_trystar_and_predefined_helpers() -> None:
    """Prove match/case, try/except*, and helpers defined before `with` are scanned."""
    sample = """
import asyncio
import requests

async def outer(mode):
    def helper():
        return requests.get("https://example.invalid/from-helper")

    match mode:
        case "a":
            with CONFIG_LOCK:
                await asyncio.sleep(0)
        case "b":
            try:
                with CONFIG_LOCK:
                    helper()
            except* ValueError:
                with CONFIG_LOCK:
                    requests.post("https://example.invalid/in-trystar")
"""
    hits = find_lock_hygiene_violations(sample, "downstream/web/example.py")
    assert len(hits) == 3
    assert any("`await`" in h for h in hits)
    assert any("requests.get()" in h for h in hits)
    assert any("requests.post()" in h for h in hits)
