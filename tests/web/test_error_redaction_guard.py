from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = ROOT / "downstream" / "web"

SENSITIVE_EXCEPTIONS = frozenset(
    {
        "Exception",
        "BaseException",
        "OSError",
        "IOError",
        "RuntimeError",
        "TimeoutError",
        "EngineError",
        "SonarrError",
        "RadarrError",
        "RequestException",
        "HTTPError",
        "ConnectionError",
        "ClientError",
        "CalledProcessError",
        "SubprocessError",
        "DownloadError",
        "JobFailed",
    }
)

REDACTION_HELPERS = frozenset(
    {
        "no_credentials",
        "mask_credentials",
        "mask_diagnostic",
        "sonarr_failure",
        "radarr_failure",
    }
)


def _call_name(call: ast.Call) -> str:
    fn = call.func
    if isinstance(fn, ast.Attribute):
        return fn.attr
    if isinstance(fn, ast.Name):
        return fn.id
    return ""


def _is_http_sink(call: ast.Call) -> bool:
    name = _call_name(call)
    return name in {"json_response", "Response"} or name.startswith("HTTP")


def _is_redactor(call: ast.Call) -> bool:
    name = _call_name(call)
    return name in REDACTION_HELPERS or name.startswith("redact")


def _catches_sensitive_exception(exc_type: ast.expr | None) -> bool:
    if exc_type is None:
        return True
    for node in ast.walk(exc_type):
        if isinstance(node, ast.Name) and node.id in SENSITIVE_EXCEPTIONS:
            return True
        if isinstance(node, ast.Attribute) and node.attr in SENSITIVE_EXCEPTIONS:
            return True
    return False


def _has_unredacted_ref(expr: ast.AST, tainted: set[str]) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id in tainted
    if isinstance(expr, ast.Call):
        if _is_redactor(expr):
            return False
        if _has_unredacted_ref(expr.func, tainted):
            return True
        return any(_has_unredacted_ref(arg, tainted) for arg in expr.args) or any(
            _has_unredacted_ref(kw.value, tainted) for kw in expr.keywords
        )
    if isinstance(expr, ast.IfExp):
        value_branches = (expr.body, expr.orelse)
        return any(_has_unredacted_ref(branch, tainted) for branch in value_branches)
    if isinstance(expr, ast.Lambda):
        return False
    return any(_has_unredacted_ref(child, tainted) for child in ast.iter_child_nodes(expr))


def _update_named_exprs(node: ast.AST, tainted: set[str]) -> None:
    for sub in ast.walk(node):
        if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
            if _has_unredacted_ref(sub.value, tainted):
                tainted.add(sub.target.id)
            else:
                tainted.discard(sub.target.id)


def _check_expr_for_sinks(expr: ast.AST, tainted: set[str], filename: str, violations: list[str]) -> None:
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Call) and _is_http_sink(sub):
            bad = any(_has_unredacted_ref(arg, tainted) for arg in sub.args) or any(
                _has_unredacted_ref(kw.value, tainted) for kw in sub.keywords
            )
            if bad:
                violations.append(f"{filename}:{sub.lineno} `{ast.unparse(sub)}`")


def _scan_statements(stmts: list[ast.stmt], tainted: set[str], filename: str, violations: list[str]) -> set[str]:
    current = set(tainted)
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _walk_scopes(stmt.body, filename, violations)
            continue
        if isinstance(stmt, ast.Assign):
            _check_expr_for_sinks(stmt.value, current, filename, violations)
            is_bad = _has_unredacted_ref(stmt.value, current)
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    if is_bad:
                        current.add(target.id)
                    else:
                        current.discard(target.id)
            continue
        if isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                _check_expr_for_sinks(stmt.value, current, filename, violations)
                if isinstance(stmt.target, ast.Name):
                    if _has_unredacted_ref(stmt.value, current):
                        current.add(stmt.target.id)
                    else:
                        current.discard(stmt.target.id)
            continue
        if isinstance(stmt, ast.AugAssign):
            _check_expr_for_sinks(stmt.value, current, filename, violations)
            if isinstance(stmt.target, ast.Name) and _has_unredacted_ref(stmt.value, current):
                current.add(stmt.target.id)
            continue
        if isinstance(stmt, ast.If):
            _update_named_exprs(stmt.test, current)
            _check_expr_for_sinks(stmt.test, current, filename, violations)
            body_tainted = _scan_statements(stmt.body, current, filename, violations)
            else_tainted = _scan_statements(stmt.orelse, current, filename, violations)
            current = body_tainted | else_tainted
            continue
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            body_tainted = _scan_statements(stmt.body, current, filename, violations)
            else_tainted = _scan_statements(stmt.orelse, current, filename, violations)
            current = body_tainted | else_tainted
            continue
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            current = _scan_statements(stmt.body, current, filename, violations)
            continue
        if isinstance(stmt, ast.Try):
            body_tainted = _scan_statements(stmt.body, current, filename, violations)
            handler_tainted: set[str] = set()
            for handler in stmt.handlers:
                next_tainted = set(current)
                if handler.name and _catches_sensitive_exception(handler.type):
                    next_tainted.add(handler.name)
                elif handler.name:
                    next_tainted.discard(handler.name)
                handler_tainted |= _scan_statements(handler.body, next_tainted, filename, violations)
            else_tainted = _scan_statements(stmt.orelse, body_tainted, filename, violations)
            current = _scan_statements(
                stmt.finalbody, body_tainted | handler_tainted | else_tainted, filename, violations
            )
            continue
        _check_expr_for_sinks(stmt, current, filename, violations)
    return current


def _walk_scopes(stmts: list[ast.stmt], filename: str, violations: list[str]) -> None:
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _walk_scopes(stmt.body, filename, violations)
        elif isinstance(stmt, ast.Try):
            _walk_scopes(stmt.body, filename, violations)
            for handler in stmt.handlers:
                if handler.name and _catches_sensitive_exception(handler.type):
                    _scan_statements(handler.body, {handler.name}, filename, violations)
                else:
                    _walk_scopes(handler.body, filename, violations)
            _walk_scopes(stmt.orelse, filename, violations)
            _walk_scopes(stmt.finalbody, filename, violations)
        elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
            _walk_scopes(stmt.body, filename, violations)
            _walk_scopes(stmt.orelse, filename, violations)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            _walk_scopes(stmt.body, filename, violations)


def find_unredacted_http_exceptions(source: str, filename: str) -> list[str]:
    tree = ast.parse(source, filename=filename)
    violations: list[str] = []
    _walk_scopes(tree.body, filename, violations)
    return violations


def test_downstream_web_http_error_responses_redact_exceptions():
    web_files = sorted(WEB_DIR.glob("*.py"))
    assert web_files, f"Expected Python files under {WEB_DIR}"
    violations: list[str] = []
    for path in web_files:
        rel = path.relative_to(ROOT).as_posix()
        violations.extend(find_unredacted_http_exceptions(path.read_text(encoding="utf-8"), rel))
    assert not violations, (
        "HTTP error responses must redact caught exceptions with no_credentials()/mask_credentials()/mask_diagnostic(): "
        + ", ".join(violations)
    )


def test_guard_catches_unredacted_json_response():
    source = """
def handler():
    try:
        do_work()
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)
"""
    violations = find_unredacted_http_exceptions(source, "sample.py")
    assert len(violations) == 1
    assert "sample.py:6" in violations[0]


def test_guard_catches_unredacted_local_var_in_http_exception():
    source = """
def handler():
    try:
        do_work()
    except OSError as exc:
        msg = f"boom: {exc}"
        raise web.HTTPBadGateway(text=msg)
"""
    violations = find_unredacted_http_exceptions(source, "sample.py")
    assert len(violations) == 1
    assert "sample.py:7" in violations[0]


def test_guard_catches_repr_bare_and_method_chained_exception():
    source = """
def handler():
    try:
        do_work()
    except RuntimeError as exc:
        if a:
            return web.Response(text=repr(exc), status=500)
        if b:
            raise web.HTTPInternalServerError(text=exc)
        raise web.HTTPBadGateway(text=str(exc).strip())
"""
    violations = find_unredacted_http_exceptions(source, "sample.py")
    assert len(violations) == 3


def test_guard_allows_redacted_json_response():
    source = """
def handler():
    try:
        do_work()
    except Exception as exc:
        return web.json_response({"error": no_credentials(str(exc))}, status=500)
"""
    assert find_unredacted_http_exceptions(source, "sample.py") == []


def test_guard_allows_redacted_helper_variable():
    source = """
def handler():
    try:
        do_work()
    except Exception as exc:
        msg = no_credentials(str(exc))
        return web.json_response({"error": msg}, status=500)
"""
    assert find_unredacted_http_exceptions(source, "sample.py") == []


def test_guard_allows_other_redactors_and_custom_redact_prefix():
    source = """
def handler(secrets):
    try:
        do_work()
    except OSError as exc:
        if a:
            raise web.HTTPBadGateway(text=mask_credentials(str(exc)))
        if b:
            raise web.HTTPBadGateway(text=mask_diagnostic(str(exc), secrets))
        return web.json_response({"error": redact_error(exc)}, status=502)
"""
    assert find_unredacted_http_exceptions(source, "sample.py") == []


def test_guard_allows_local_validation_value_error():
    source = """
def handler():
    try:
        int(raw)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc))
"""
    assert find_unredacted_http_exceptions(source, "sample.py") == []


def test_guard_catches_nested_handler_without_duplicate():
    source = """
def handler():
    try:
        do_work()
    except Exception as outer:
        try:
            recover()
        except OSError as inner:
            raise web.HTTPBadGateway(text=str(inner))
"""
    violations = find_unredacted_http_exceptions(source, "sample.py")
    assert len(violations) == 1
    assert "sample.py:9" in violations[0]


def test_arr_failure_helpers_redact_credentials():
    from downstream.web import radarr, sonarr

    secret = "https://user:supersecret@example.com/api?apikey=mysecretkey"
    for text in (
        sonarr.sonarr_failure(RuntimeError(secret)),
        sonarr.sonarr_failure(sonarr.SonarrKeyError(secret)),
        radarr.radarr_failure(RuntimeError(secret)),
        radarr.radarr_failure(radarr.RadarrKeyError(secret)),
    ):
        assert "supersecret" not in text
        assert "mysecretkey" not in text
