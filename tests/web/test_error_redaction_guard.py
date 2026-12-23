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
        "FileNotFoundError",
        "PermissionError",
        "RuntimeError",
        "TimeoutError",
        "Timeout",
        "TimeoutExpired",
        "ConnectionError",
        "ConnectionResetError",
        "InvalidHeader",
        "EngineError",
        "SonarrError",
        "SonarrProtocolError",
        "SonarrKeyError",
        "SONARR_ERRORS",
        "RadarrError",
        "RadarrProtocolError",
        "RadarrKeyError",
        "REVIEW_ERRORS",
        "RequestException",
        "HTTPError",
        "ClientError",
        "CalledProcessError",
        "SubprocessError",
        "DownloadError",
        "JobFailed",
        "JobError",
        "JobStoreError",
        "StateDBError",
        "WebPushException",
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

CONTAINER_MUTATORS = frozenset({"append", "extend", "insert", "add", "update", "setdefault"})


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
    return _call_name(call) in REDACTION_HELPERS


def _catches_sensitive_exception(exc_type: ast.expr | None) -> bool:
    if exc_type is None:
        return True
    for node in ast.walk(exc_type):
        if isinstance(node, ast.Name) and node.id in SENSITIVE_EXCEPTIONS:
            return True
        if isinstance(node, ast.Attribute):
            if node.attr in SENSITIVE_EXCEPTIONS:
                return True
            if isinstance(node.value, ast.Name) and node.value.id == "sqlite3" and node.attr == "Error":
                return True
    return False


def _param_names(args: ast.arguments) -> set[str]:
    names = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names


def _tainted_param_defaults(
    args: ast.arguments,
    tainted: set[str],
    filename: str | None = None,
    violations: list[str] | None = None,
) -> set[str]:
    positional = [*args.posonlyargs, *args.args]
    tainted_params: set[str] = set()
    for arg, default in zip(positional[len(positional) - len(args.defaults) :], args.defaults, strict=True):
        if filename is not None and violations is not None:
            _check_expr_for_sinks(default, tainted, filename, violations)
        if _has_unredacted_ref(default, tainted):
            tainted_params.add(arg.arg)
    for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        if default is None:
            continue
        if filename is not None and violations is not None:
            _check_expr_for_sinks(default, tainted, filename, violations)
        if _has_unredacted_ref(default, tainted):
            tainted_params.add(arg.arg)
    return tainted_params


def _has_unredacted_ref(expr: ast.AST, tainted: set[str]) -> bool:
    if not tainted:
        return False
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
        params = _param_names(expr.args)
        tainted_defaults = _tainted_param_defaults(expr.args, tainted)
        lambda_tainted = (tainted - params) | tainted_defaults
        return _has_unredacted_ref(expr.body, lambda_tainted)
    if isinstance(expr, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
        comp_tainted = set(tainted)
        for gen in expr.generators:
            iter_bad = _has_unredacted_ref(gen.iter, comp_tainted)
            _apply_target_taint(gen.target, iter_bad, comp_tainted)
            if any(_has_unredacted_ref(cond, comp_tainted) for cond in gen.ifs):
                return True
        if isinstance(expr, ast.DictComp):
            return _has_unredacted_ref(expr.key, comp_tainted) or _has_unredacted_ref(expr.value, comp_tainted)
        return _has_unredacted_ref(expr.elt, comp_tainted)
    return any(_has_unredacted_ref(child, tainted) for child in ast.iter_child_nodes(expr))


def _update_named_exprs(node: ast.AST, tainted: set[str]) -> None:
    for sub in ast.walk(node):
        if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
            if _has_unredacted_ref(sub.value, tainted):
                tainted.add(sub.target.id)
            else:
                tainted.discard(sub.target.id)


def _target_root_names(target: ast.expr) -> tuple[set[str], set[str]]:
    if isinstance(target, ast.Name):
        return ({target.id}, set())
    if isinstance(target, (ast.Attribute, ast.Subscript)):
        cur: ast.expr = target
        while isinstance(cur, (ast.Attribute, ast.Subscript)):
            cur = cur.value
        if isinstance(cur, ast.Name):
            return (set(), {cur.id})
        return (set(), set())
    if isinstance(target, (ast.Tuple, ast.List)):
        direct: set[str] = set()
        containers: set[str] = set()
        for elt in target.elts:
            d, c = _target_root_names(elt)
            direct |= d
            containers |= c
        return (direct, containers)
    if isinstance(target, ast.Starred):
        return _target_root_names(target.value)
    return (set(), set())


def _apply_target_taint(target: ast.expr, is_bad: bool, tainted: set[str], *, replace: bool = True) -> None:
    direct, containers = _target_root_names(target)
    if is_bad:
        tainted.update(direct)
        tainted.update(containers)
    elif replace:
        tainted.difference_update(direct)


def _pattern_capture_names(pattern: ast.pattern) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(pattern):
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
    return names


def _is_wildcard_case(case: ast.match_case) -> bool:
    return case.guard is None and isinstance(case.pattern, ast.MatchAs) and case.pattern.pattern is None


def _always_exits(stmts: list[ast.stmt]) -> bool:
    for stmt in stmts:
        if isinstance(stmt, (ast.Return, ast.Raise)):
            return True
        if isinstance(stmt, ast.If):
            if _always_exits(stmt.body) and _always_exits(stmt.orelse):
                return True
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            if _always_exits(stmt.body):
                return True
        elif isinstance(stmt, ast.Match):
            if any(_is_wildcard_case(case) for case in stmt.cases) and all(
                _always_exits(case.body) for case in stmt.cases
            ):
                return True
        elif isinstance(stmt, (ast.Try, ast.TryStar)):
            if _always_exits(stmt.finalbody):
                return True
            normal_exits = _always_exits(stmt.body) or _always_exits(stmt.orelse)
            if normal_exits and all(_always_exits(handler.body) for handler in stmt.handlers):
                return True
    return False


def _propagate_mutator_calls(node: ast.AST, tainted: set[str]) -> None:
    if not tainted:
        return
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr in CONTAINER_MUTATORS
            and (
                any(_has_unredacted_ref(arg, tainted) for arg in sub.args)
                or any(_has_unredacted_ref(kw.value, tainted) for kw in sub.keywords)
            )
        ):
            _, containers = _target_root_names(sub.func)
            tainted.update(containers)


def _check_expr_for_sinks(expr: ast.AST, tainted: set[str], filename: str, violations: list[str]) -> None:
    if not tainted:
        return
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Call) and _is_http_sink(sub):
            bad = any(_has_unredacted_ref(arg, tainted) for arg in sub.args) or any(
                _has_unredacted_ref(kw.value, tainted) for kw in sub.keywords
            )
            if bad:
                violations.append(f"{filename}:{sub.lineno} `{ast.unparse(sub)}`")


def _scan_statements(
    stmts: list[ast.stmt],
    tainted: set[str],
    filename: str,
    violations: list[str],
    *,
    return_tainted: list[bool] | None = None,
) -> set[str]:
    current = set(tainted)
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in stmt.decorator_list:
                _check_expr_for_sinks(dec, current, filename, violations)
            params = _param_names(stmt.args)
            tainted_defaults = _tainted_param_defaults(stmt.args, current, filename, violations)
            inner_tainted = (current - params) | tainted_defaults
            inner_returns_tainted = [False]
            _scan_statements(
                stmt.body,
                inner_tainted,
                filename,
                violations,
                return_tainted=inner_returns_tainted,
            )
            if inner_returns_tainted[0]:
                current.add(stmt.name)
            else:
                current.discard(stmt.name)
            continue
        if isinstance(stmt, ast.ClassDef):
            for dec in stmt.decorator_list:
                _check_expr_for_sinks(dec, current, filename, violations)
            for base in stmt.bases:
                _check_expr_for_sinks(base, current, filename, violations)
            for kw in stmt.keywords:
                _check_expr_for_sinks(kw.value, current, filename, violations)
            _scan_statements(stmt.body, current, filename, violations, return_tainted=None)
            continue
        if isinstance(stmt, ast.Return):
            if stmt.value is not None:
                _update_named_exprs(stmt.value, current)
                _check_expr_for_sinks(stmt.value, current, filename, violations)
                is_direct_http_sink = isinstance(stmt.value, ast.Call) and _is_http_sink(stmt.value)
                if return_tainted is not None and not is_direct_http_sink and _has_unredacted_ref(stmt.value, current):
                    return_tainted[0] = True
            return current
        if isinstance(stmt, ast.Raise):
            _update_named_exprs(stmt, current)
            _check_expr_for_sinks(stmt, current, filename, violations)
            return current
        if isinstance(stmt, ast.Assign):
            _update_named_exprs(stmt.value, current)
            _check_expr_for_sinks(stmt.value, current, filename, violations)
            is_bad = _has_unredacted_ref(stmt.value, current)
            for target in stmt.targets:
                _check_expr_for_sinks(target, current, filename, violations)
                _apply_target_taint(target, is_bad, current)
            continue
        if isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                _update_named_exprs(stmt.value, current)
                _check_expr_for_sinks(stmt.value, current, filename, violations)
                _check_expr_for_sinks(stmt.target, current, filename, violations)
                _apply_target_taint(stmt.target, _has_unredacted_ref(stmt.value, current), current)
            continue
        if isinstance(stmt, ast.AugAssign):
            _update_named_exprs(stmt.value, current)
            _check_expr_for_sinks(stmt.value, current, filename, violations)
            _check_expr_for_sinks(stmt.target, current, filename, violations)
            _apply_target_taint(stmt.target, _has_unredacted_ref(stmt.value, current), current, replace=False)
            continue
        if isinstance(stmt, ast.If):
            _update_named_exprs(stmt.test, current)
            _check_expr_for_sinks(stmt.test, current, filename, violations)
            body_tainted = _scan_statements(stmt.body, current, filename, violations, return_tainted=return_tainted)
            else_tainted = _scan_statements(stmt.orelse, current, filename, violations, return_tainted=return_tainted)
            body_exits = _always_exits(stmt.body)
            else_exits = _always_exits(stmt.orelse)
            if body_exits and else_exits:
                return body_tainted | else_tainted
            next_current: set[str] = set()
            if not body_exits:
                next_current |= body_tainted
            if not else_exits:
                next_current |= else_tainted
            current = next_current
            continue
        if isinstance(stmt, (ast.For, ast.AsyncFor)):
            _update_named_exprs(stmt.iter, current)
            _check_expr_for_sinks(stmt.iter, current, filename, violations)
            loop_tainted = set(current)
            _apply_target_taint(stmt.target, _has_unredacted_ref(stmt.iter, current), loop_tainted)
            body_tainted = _scan_statements(
                stmt.body, loop_tainted, filename, violations, return_tainted=return_tainted
            )
            else_tainted = _scan_statements(
                stmt.orelse, current | body_tainted, filename, violations, return_tainted=return_tainted
            )
            current = body_tainted | else_tainted
            continue
        if isinstance(stmt, ast.While):
            _update_named_exprs(stmt.test, current)
            _check_expr_for_sinks(stmt.test, current, filename, violations)
            body_tainted = _scan_statements(stmt.body, current, filename, violations, return_tainted=return_tainted)
            else_tainted = _scan_statements(
                stmt.orelse, current | body_tainted, filename, violations, return_tainted=return_tainted
            )
            current = body_tainted | else_tainted
            continue
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            with_tainted = set(current)
            for item in stmt.items:
                _update_named_exprs(item.context_expr, with_tainted)
                _check_expr_for_sinks(item.context_expr, with_tainted, filename, violations)
                if item.optional_vars is not None:
                    _apply_target_taint(
                        item.optional_vars,
                        _has_unredacted_ref(item.context_expr, with_tainted),
                        with_tainted,
                    )
            current = _scan_statements(stmt.body, with_tainted, filename, violations, return_tainted=return_tainted)
            continue
        if isinstance(stmt, ast.Match):
            _update_named_exprs(stmt.subject, current)
            _check_expr_for_sinks(stmt.subject, current, filename, violations)
            subject_tainted = _has_unredacted_ref(stmt.subject, current)
            has_wildcard = any(_is_wildcard_case(case) for case in stmt.cases)
            merged: set[str] = set() if has_wildcard else set(current)
            all_exits_tainted: set[str] = set()
            for case in stmt.cases:
                case_tainted = set(current)
                if subject_tainted:
                    case_tainted.update(_pattern_capture_names(case.pattern))
                if case.guard is not None:
                    _update_named_exprs(case.guard, case_tainted)
                    _check_expr_for_sinks(case.guard, case_tainted, filename, violations)
                case_out = _scan_statements(
                    case.body, case_tainted, filename, violations, return_tainted=return_tainted
                )
                all_exits_tainted |= case_out
                if not _always_exits(case.body):
                    merged |= case_out
            if has_wildcard and all(_always_exits(case.body) for case in stmt.cases):
                return all_exits_tainted
            current = merged
            continue
        if isinstance(stmt, (ast.Try, ast.TryStar)):
            body_tainted = _scan_statements(stmt.body, current, filename, violations, return_tainted=return_tainted)
            body_exits = _always_exits(stmt.body)
            handler_base = set(current) | body_tainted
            handler_tainted: set[str] = set()
            final_handler_tainted: set[str] = set()
            for handler in stmt.handlers:
                next_tainted = set(handler_base)
                if handler.name and _catches_sensitive_exception(handler.type):
                    next_tainted.add(handler.name)
                elif handler.name:
                    next_tainted.discard(handler.name)
                h_out = _scan_statements(
                    handler.body, next_tainted, filename, violations, return_tainted=return_tainted
                )
                if handler.name:
                    h_out.discard(handler.name)
                final_handler_tainted |= h_out
                if not _always_exits(handler.body):
                    handler_tainted |= h_out
            if stmt.orelse:
                else_tainted = _scan_statements(
                    stmt.orelse, body_tainted, filename, violations, return_tainted=return_tainted
                )
                normal_fallthrough = set() if (body_exits or _always_exits(stmt.orelse)) else else_tainted
            else:
                else_tainted = set()
                normal_fallthrough = set() if body_exits else body_tainted
            final_in = body_tainted | final_handler_tainted | else_tainted
            final_out = _scan_statements(stmt.finalbody, final_in, filename, violations, return_tainted=return_tainted)
            if _always_exits(stmt.finalbody):
                return final_out
            fallthrough_in = normal_fallthrough | handler_tainted
            if stmt.finalbody:
                current = _scan_statements(
                    stmt.finalbody,
                    fallthrough_in,
                    filename,
                    [],
                    return_tainted=return_tainted,
                )
            else:
                current = fallthrough_in
            continue
        _update_named_exprs(stmt, current)
        _propagate_mutator_calls(stmt, current)
        _check_expr_for_sinks(stmt, current, filename, violations)
    return current


def find_unredacted_http_exceptions(source: str, filename: str) -> list[str]:
    tree = ast.parse(source, filename=filename)
    violations: list[str] = []
    _scan_statements(tree.body, set(), filename, violations)
    return violations


def test_downstream_web_http_error_responses_redact_exceptions():
    web_files = sorted(WEB_DIR.rglob("*.py"))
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


def test_guard_allows_verified_redactors_and_flags_arbitrary_redact_prefix():
    allowed = """
def handler(secrets):
    try:
        do_work()
    except OSError as exc:
        if a:
            raise web.HTTPBadGateway(text=mask_credentials(str(exc)))
        if b:
            raise web.HTTPBadGateway(text=mask_diagnostic(str(exc), secrets))
        return web.json_response({"error": sonarr_failure(exc)}, status=502)
"""
    assert find_unredacted_http_exceptions(allowed, "sample.py") == []

    unverified = """
def handler():
    try:
        do_work()
    except OSError as exc:
        return web.json_response({"error": redact_error(exc)}, status=502)
"""
    violations = find_unredacted_http_exceptions(unverified, "sample.py")
    assert len(violations) == 1
    assert "sample.py:6" in violations[0]


def test_guard_allows_local_validation_value_error():
    source = """
def handler():
    try:
        int(raw)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc))
"""
    assert find_unredacted_http_exceptions(source, "sample.py") == []


def test_guard_catches_nested_handler_and_enclosing_taint():
    source = """
def handler():
    try:
        do_work()
    except Exception as outer:
        msg = str(outer)
        try:
            recover()
        except ValueError:
            return web.json_response({"error": msg}, status=500)
        except OSError as inner:
            raise web.HTTPBadGateway(text=str(inner))
"""
    violations = find_unredacted_http_exceptions(source, "sample.py")
    assert len(violations) == 2
    assert "sample.py:10" in violations[0]
    assert "sample.py:12" in violations[1]


def test_guard_catches_match_and_except_star_handlers():
    source = """
def handler(kind):
    match kind:
        case "a":
            try:
                do_work()
            except Exception as exc:
                raise web.HTTPBadGateway(text=str(exc))
        case "b":
            try:
                do_work()
            except* OSError as eg:
                return web.json_response({"error": str(eg)}, status=502)
"""
    violations = find_unredacted_http_exceptions(source, "sample.py")
    assert len(violations) == 2
    assert "sample.py:8" in violations[0]
    assert "sample.py:13" in violations[1]


def test_guard_catches_attribute_subscript_tuple_loop_and_nested_helper_taint():
    source = """
def handler(box):
    try:
        do_work()
    except Exception as exc:
        payload = {}
        payload["error"] = str(exc)
        box.error = str(exc)
        first, _ = str(exc), "ok"
        def format_err():
            return str(exc)
        if a:
            return web.json_response(payload, status=500)
        if b:
            return web.json_response({"error": box.error}, status=500)
        if c:
            return web.json_response({"error": first}, status=500)
        if d:
            for item in [str(exc)]:
                return web.json_response({"error": item}, status=500)
        return web.json_response({"error": format_err()}, status=500)
"""
    violations = find_unredacted_http_exceptions(source, "sample.py")
    assert len(violations) == 5


def test_guard_catches_sonarr_errors_and_store_exceptions():
    source = """
def handler():
    try:
        call_sonarr()
    except sonarr.SONARR_ERRORS as exc:
        raise web.HTTPBadGateway(text=str(exc))
    try:
        save_job()
    except jobs.JobStoreError as exc:
        return web.json_response({"error": str(exc)}, status=500)
    try:
        save_state()
    except sqlite3.Error as exc:
        return web.json_response({"error": str(exc)}, status=500)
    try:
        queue_job()
    except jobs.JobError as exc:
        items = []
        items.append(str(exc))
        payload = {}
        payload.update({"error": str(exc)})
        if a:
            return web.json_response({"items": items}, status=500)
        return web.json_response(payload, status=500)
"""
    violations = find_unredacted_http_exceptions(source, "sample.py")
    assert len(violations) == 5
    assert "sample.py:6" in violations[0]
    assert "sample.py:10" in violations[1]
    assert "sample.py:14" in violations[2]
    assert "sample.py:23" in violations[3]
    assert "sample.py:24" in violations[4]


def test_guard_catches_leak_in_finally_after_return():
    source = """
def handler():
    msg = ""
    try:
        do_work()
    except OSError as exc:
        msg = str(exc)
        return None
    finally:
        raise web.HTTPBadGateway(text=msg)
"""
    violations = find_unredacted_http_exceptions(source, "sample.py")
    assert len(violations) == 1
    assert "sample.py:10" in violations[0]


def test_redaction_helpers_strip_credentials():
    from downstream.web import cdm, files, radarr, sonarr

    secret = "https://user:supersecret@example.com/api?apikey=mysecretkey"
    for text in (
        files.no_credentials(secret),
        files.mask_credentials(secret),
        cdm.mask_diagnostic(secret, {"supersecret", "mysecretkey"}),
        sonarr.sonarr_failure(RuntimeError(secret)),
        sonarr.sonarr_failure(sonarr.SonarrKeyError(secret)),
        radarr.radarr_failure(RuntimeError(secret)),
        radarr.radarr_failure(radarr.RadarrKeyError(secret)),
    ):
        assert "supersecret" not in text
        assert "mysecretkey" not in text
