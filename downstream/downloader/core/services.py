from __future__ import annotations

import ast
import errno
import importlib.util
import inspect
import logging
import os
import platform
import re
import stat
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path, PureWindowsPath
from typing import Any

import click
from click.core import ParameterSource

from downstream.downloader.core import binaries
from downstream.downloader.core.config import config
from downstream.downloader.core.constants import DEFAULT_SAMPLE
from downstream.downloader.core.service import Service
from downstream.downloader.core.service_repo import (
    STAGING_PREFIX,
    DirtyServiceRepo,
    ServiceRefreshState,
    StagedServiceRepo,
    clear_folder_error,
    clone_stat,
    configured_address,
    has_pending_folder_errors,
    head,
    is_repo_spec,
    log_folder_error,
    log_folder_error_once,
    may_name_folder,
    parse_spec,
    pending_folder_error,
    refresh_repo,
    repos_base,
    resolve_service_repo,
    resolve_staged_repo_local,
    service_tags,
    shown_address,
    surviving_untracked_services,
    unnamed_folder,
)
from downstream.downloader.core.utilities import import_module_by_path
from downstream.downloader.core.utils.collections import ci_get
from downstream.downloader.core.utils.redact import no_credentials, redact_path, redact_text

log = logging.getLogger("services")

DIRTY_REPOS: list[str] = []
SHADOWED: list[str] = []
FOLDER_ERROR_RETRIES: set[tuple[str, str | None]] = set()
DEFERRED_ACCOUNTS: tuple[dict[str, Any], set[str]] | None = None
_STARTUP_DISCOVERY = False


def _clone_spec(source: Path) -> str | None:
    """The address of the live or staged clone at ``source``, "" if none is configured, or None for a plain folder."""
    base = source.parent.parent if source.parent.name.startswith(STAGING_PREFIX) else source.parent
    return configured_address(source) if base.name.endswith("_repos") else None


def shown_path(path: Path) -> str:
    """A file right inside a service's folder, for a message. A clone shows as its repo's name, not its folder."""
    service = path.parent
    spec = _clone_spec(service.parent)
    return redact_path(str(path)) if spec is None else f"{shown_address(spec)}/{service.name}/{path.name}"


@dataclass(frozen=True)
class ResolvedServiceEntries:
    """Service-repo resolution snapshot captured before taking ``RELOAD_LOCK``."""

    raw_entries: tuple[Path | str, ...]
    normalized: tuple[Path | str, ...]
    repos_root: Path
    force: bool
    resolved: dict[str, Path | None]
    dirty: frozenset[str]
    errors: dict[str, OSError]


def _configured_service_entries() -> tuple[Path | str, ...]:
    raw = config.directories.services
    return tuple(raw if isinstance(raw, (list, tuple)) else [raw])


def resolve_service_entries(*, operation: ServiceRefreshState | None = None) -> ResolvedServiceEntries:
    """Resolve configured repo specs outside ``RELOAD_LOCK`` so clone locks never nest under it."""
    raw_entries = _configured_service_entries()
    repos_root = repos_base()
    force = bool(config.services_repo_force)
    protected = operation.folder_errors if operation is not None else {}
    normalized: list[Path | str] = []
    resolved: dict[str, Path | None] = {}
    dirty: set[str] = set()
    errors: dict[str, OSError] = {}
    for entry in raw_entries:
        if isinstance(entry, str) and is_repo_spec(entry):
            normalized.append(entry)
            if entry in protected or entry in resolved or entry in errors:
                continue
            try:
                resolved[entry] = resolve_service_repo(entry, force=force)
            except DirtyServiceRepo:
                resolved[entry] = None
                dirty.add(entry)
            except OSError as exc:
                errors[entry] = exc
        else:
            normalized.append(Path(entry))
    return ResolvedServiceEntries(
        raw_entries=raw_entries,
        normalized=tuple(normalized),
        repos_root=repos_root,
        force=force,
        resolved=resolved,
        dirty=frozenset(dirty),
        errors=errors,
    )


def resolve_staged_service_entries(staged_repos: Iterable[StagedServiceRepo]) -> ResolvedServiceEntries:
    """Build a local-only resolution snapshot from already-staged repos without taking clone locks."""
    raw_entries = _configured_service_entries()
    repos_root = repos_base()
    force = bool(config.services_repo_force)
    staged_by_dest = {repo.dest: repo for repo in staged_repos}
    normalized: list[Path | str] = []
    resolved: dict[str, Path | None] = {}
    dirty: set[str] = set()
    errors: dict[str, OSError] = {}
    for entry in raw_entries:
        if isinstance(entry, str) and is_repo_spec(entry):
            normalized.append(entry)
            if entry in resolved or entry in errors:
                continue
            dest = repos_root / parse_spec(entry)[2]
            try:
                resolved[entry] = resolve_staged_repo_local(entry, dest, staged_by_dest.get(dest))
            except DirtyServiceRepo:
                resolved[entry] = None
                dirty.add(entry)
            except OSError as exc:
                errors[entry] = exc
        else:
            normalized.append(Path(entry))
    return ResolvedServiceEntries(
        raw_entries=raw_entries,
        normalized=tuple(normalized),
        repos_root=repos_root,
        force=force,
        resolved=resolved,
        dirty=frozenset(dirty),
        errors=errors,
    )


_ACTIVE_RESOLVED_ENTRIES = threading.local()


@contextmanager
def use_resolved_service_entries(prepared: ResolvedServiceEntries) -> Iterator[None]:
    """Bind a pre-resolved service-entry snapshot for the current thread's discovery and reload."""
    previous = getattr(_ACTIVE_RESOLVED_ENTRIES, "current", None)
    _ACTIVE_RESOLVED_ENTRIES.current = prepared
    try:
        yield
    finally:
        _ACTIVE_RESOLVED_ENTRIES.current = previous


def matches_resolved_entries(prepared: ResolvedServiceEntries) -> bool:
    """True when ``prepared`` still matches the active ``config.directories.services`` snapshot."""
    return (
        _configured_service_entries() == prepared.raw_entries
        and repos_base() == prepared.repos_root
        and bool(config.services_repo_force) == prepared.force
    )


def _service_files(
    entry: Path | str,
    extra: Mapping[Path, list[Path]] | None,
    preserved: Mapping[Path, list[Path]] | None = None,
    resolved_repos: ResolvedServiceEntries | None = None,
) -> list[Path] | None:
    if isinstance(entry, str):
        folder = (resolved_repos.repos_root if resolved_repos is not None else repos_base()) / parse_spec(entry)[2]
        if preserved and folder in preserved:
            return preserved[folder]
        if resolved_repos is not None:
            if entry in resolved_repos.errors:
                raise resolved_repos.errors[entry]
            if entry in resolved_repos.dirty:
                if (dirty := shown_address(entry)) not in DIRTY_REPOS:
                    DIRTY_REPOS.append(dirty)
                return None
            resolved = resolved_repos.resolved.get(entry)
        else:
            try:
                resolved = resolve_service_repo(entry, force=config.services_repo_force)
            except DirtyServiceRepo:
                if (dirty := shown_address(entry)) not in DIRTY_REPOS:
                    DIRTY_REPOS.append(dirty)
                return None
        if resolved is None:
            return None
        service_dir = resolved
        spec: str | None = entry
    else:
        service_dir = entry
        spec = _clone_spec(entry)
        if preserved and service_dir in preserved:
            return preserved[service_dir]
    with unnamed_folder(spec):
        try:
            if not stat.S_ISDIR(service_dir.stat().st_mode):
                return None
        except (FileNotFoundError, NotADirectoryError):
            return None
        found = [child / "__init__.py" for child in service_dir.iterdir() if child.is_dir()]
        found.extend((extra or {}).get(service_dir, ()))
        return [path for path in found if path.is_file()]


def _scan_service_dirs(
    service_dirs: Iterable[Path | str],
    extra: Mapping[Path, list[Path]] | None = None,
    *,
    on_error: Callable[[Path | str, OSError], list[Path]] | None = None,
    preserved: Mapping[Path, list[Path]] | None = None,
    skipped: set[Path | str] | None = None,
    local_only: bool = False,
    resolved_repos: ResolvedServiceEntries | None = None,
) -> tuple[list[Path], list[str]]:
    seen: dict[str, Path] = {}
    shadowed: list[str] = []
    for entry in service_dirs:
        try:
            source = repos_base() / parse_spec(entry)[2] if local_only and isinstance(entry, str) else entry
            paths = _service_files(source, extra, preserved, resolved_repos)
        except OSError as exc:
            if on_error is None:
                raise
            paths = on_error(entry, exc)
        if paths is None:
            if skipped is not None:
                skipped.add(entry)
            continue
        for path in paths:
            tag = path.parent.stem
            if tag.startswith("_"):
                continue
            if tag in seen:
                shadowed.append(f"{tag}: using {shown_path(seen[tag])}, ignoring duplicate {shown_path(path)}")
            else:
                seen[tag] = path
    return sorted(seen.values(), key=lambda x: x.parent.stem), shadowed


def discover_candidate_service_paths(
    service_entries: Any, *, data_dir: Path | None = None, staged: Mapping[str, Path] | None = None
) -> list[Path]:
    """Discover candidate ``TAG/__init__.py`` paths without cloning repos or mutating live globals.

    ``staged`` maps a clone dir name to a staged clone (``StagedServiceRepos.overrides``), which
    stands in for the live clone of that repo, plus the live clone's untracked services that promotion keeps.
    """
    raw = list(service_entries) if isinstance(service_entries, (list, tuple)) else [service_entries]
    service_dirs: list[Path] = []
    untracked: dict[Path, list[Path]] = {}
    base: Path | None = None
    live_base: Path | None = None
    for entry in raw:
        if not entry:
            continue
        if isinstance(entry, str) and is_repo_spec(entry):
            if base is None:
                base = repos_base(raw, data_dir=data_dir)
            _, _, dest_name = parse_spec(entry)
            if staged and dest_name in staged:
                service_dirs.append(staged[dest_name])
                with unnamed_folder(entry):
                    untracked[staged[dest_name]] = surviving_untracked_services(base / dest_name, staged[dest_name])
                continue
            dest = base / dest_name
            if (found := clone_stat(dest, entry)) and stat.S_ISDIR(found.st_mode):
                service_dirs.append(dest)
            else:
                if live_base is None:
                    live_base = repos_base()
                fallback_dest = live_base / dest_name
                if fallback_dest != dest and (found := clone_stat(fallback_dest, entry)):
                    if stat.S_ISDIR(found.st_mode):
                        service_dirs.append(fallback_dest)
        else:
            service_dirs.append(Path(entry).expanduser())
    paths, _ = _scan_service_dirs(service_dirs, untracked)
    return paths


def _eval_static_str(node: ast.AST, env: Mapping[str, Any]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        val = env.get(node.id)
        return val if isinstance(val, str) else None
    return None


def _eval_static_strings(node: ast.AST, env: Mapping[str, Any]) -> tuple[str, ...] | None:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        out: list[str] = []
        for elt in node.elts:
            if isinstance(elt, ast.Starred):
                unpacked = _eval_static_strings(elt.value, env)
                if unpacked is None:
                    return None
                out.extend(unpacked)
            else:
                item = _eval_static_str(elt, env)
                if item is None:
                    return None
                out.append(item)
        return tuple(out)
    if isinstance(node, ast.Name):
        val = env.get(node.id)
        return val if isinstance(val, tuple) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_static_strings(node.left, env)
        right = _eval_static_strings(node.right, env)
        if left is None or right is None:
            return None
        return left + right
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"tuple", "list", "set", "frozenset"}
        and not node.keywords
    ):
        if not node.args:
            return ()
        if len(node.args) == 1:
            return _eval_static_strings(node.args[0], env)
    return None


_UNSET = object()


def _resolve_relative_module_file(source_file: Path, package_root: Path, level: int, module: str | None) -> Path | None:
    if level <= 0:
        return None
    base = source_file.parent
    for _ in range(level - 1):
        base = base.parent
    rel_parts = module.split(".") if module else []
    target = base.joinpath(*rel_parts)
    candidates = [target / "__init__.py", target.with_suffix(".py")] if rel_parts else [target / "__init__.py"]
    try:
        root_resolved = package_root.resolve()
    except (OSError, RuntimeError):
        return None
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved.is_relative_to(root_resolved) and resolved.is_file():
            return resolved
    return None


def _collect_binding(stmt: ast.stmt, env: dict[str, Any]) -> None:
    """Record the strings ``stmt`` assigns in ``env``, and forget every other name it may change."""
    targets: list[ast.expr] = []
    value: ast.expr | None = None
    if isinstance(stmt, ast.Assign):
        targets = stmt.targets
        value = stmt.value
    elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
        targets = [stmt.target]
        value = stmt.value
    evaluated: Any = None
    if value is not None:
        evaluated = _eval_static_strings(value, env)
        if evaluated is None:
            evaluated = _eval_static_str(value, env)
    for name in _assigned_names_in_stmt(stmt):
        env.pop(name, None)
    if evaluated is not None:
        env.update((target.id, evaluated) for target in targets if isinstance(target, ast.Name))


def _bound_target_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    if isinstance(node, ast.Name):
        names.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            names.update(_bound_target_names(elt))
    elif isinstance(node, ast.Starred):
        names.update(_bound_target_names(node.value))
    return names


# The methods that change a list or a set.
_IN_PLACE = frozenset(
    "add append clear difference_update discard extend insert intersection_update pop remove reverse sort"
    " symmetric_difference_update update".split()
)


def _assigned_names_in_stmt(stmt: ast.stmt) -> set[str]:
    """Collect names ``stmt`` binds, deletes or changes in place, outside nested scopes."""
    names: set[str] = set()
    stack: list[ast.AST] = [stmt]
    while stack:
        node = stack.pop()
        match node:
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
                names.add(name)
                continue
            case ast.AnnAssign(target=ast.Name(), value=None):  # binds nothing, but Python can run the type
                stack.append(node.annotation)
                continue
            case (
                ast.Name(id=name, ctx=ast.Store() | ast.Del())
                | ast.Subscript(value=ast.Name(id=name), ctx=ast.Store() | ast.Del())
                | ast.ExceptHandler(name=str(name))
                | ast.MatchAs(name=str(name))
                | ast.MatchStar(name=str(name))
                | ast.MatchMapping(rest=str(name))
            ):
                names.add(name)
            case ast.Attribute(value=ast.Name(id=name), attr=method) if method in _IN_PLACE:
                names.add(name)
            case ast.alias(name=module, asname=asname):
                names.add(asname or module.split(".", 1)[0])
        stack.extend(ast.iter_child_nodes(node))
    return names


def _may_change_aliases(node: ast.AST) -> bool:
    """Whether code under ``node`` may set, delete or change ``ALIASES`` on an object, not counting a class body's own."""
    reads: set[ast.AST] = set()
    for child in ast.walk(node):
        match child:
            case ast.Attribute(attr="ALIASES", ctx=ast.Store() | ast.Del()):
                return True
            case ast.Subscript(value=ast.Attribute(attr="ALIASES"), ctx=ast.Store() | ast.Del()):
                return True
            case ast.Attribute(value=ast.Attribute(attr="ALIASES"), attr=method) if method in _IN_PLACE:
                return True
            case ast.Attribute(
                value=ast.Call(func=ast.Name(id="getattr"), args=[_, ast.Constant(value="ALIASES"), *_]), attr=method
            ) if method in _IN_PLACE:
                return True
            case ast.Call(func=ast.Name(id="getattr" | "hasattr"), args=args):
                reads.update(args)
            # the name as text, for setattr(), delattr() or a namespace dict
            case ast.Constant(value="ALIASES") | ast.keyword(arg="ALIASES") if child not in reads:
                return True
    return False


def _extract_aliases_from_source(
    path: Path,
    class_name: str,
    *,
    package_root: Path | None = None,
    _seen_files: frozenset[Path] = frozenset(),
    _allow_unset: bool = False,
) -> tuple[str, ...] | None | object:
    """Statically extract ``ALIASES`` from a Service source file without executing it.

    Returns a ``tuple[str, ...]`` when statically proven, ``()`` when the class declares no aliases
    (or ``_UNSET`` when ``_allow_unset=True``), and ``None`` when the source is unreadable or broken or
    ``ALIASES`` or the class definition is dynamic/compiled/unprovable.

    After the class, only a module-level ``Class.ALIASES = ...`` is read. Any other code in the file that may change
    ``ALIASES`` gives ``None``. A change made by another file, by ``exec()`` or through a second name for the same
    list isn't seen.
    """
    pkg_root = path.parent if package_root is None else package_root
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved in _seen_files:
        return None
    seen_files = _seen_files | {resolved}

    try:
        source = resolved.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        tree = ast.parse(source, filename=str(resolved))
    except (SyntaxError, ValueError):
        return None

    classes: dict[
        str,
        tuple[
            ast.ClassDef,
            dict[str, Any],
            dict[str, tuple[int, str | None, str]],
            dict[str, Any],
            frozenset[str],
            frozenset[str],
        ],
    ] = {}
    module_env: dict[str, Any] = {}
    reexports: dict[str, tuple[int, str | None, str]] = {}
    no_aliases_bases: set[str] = {"object"}
    empty_aliases_bases: set[str] = set()
    reassigned: dict[ast.ClassDef, tuple[str, ...] | None] = {}

    def _invalidate_module_name(name: str) -> None:
        classes.pop(name, None)
        module_env.pop(name, None)
        reexports.pop(name, None)
        no_aliases_bases.discard(name)
        empty_aliases_bases.discard(name)

    for stmt in tree.body:
        if _may_change_aliases(stmt):
            match stmt:
                case (
                    ast.Assign(targets=[ast.Attribute(value=ast.Name(id=owner), attr="ALIASES")], value=value)
                    | ast.AnnAssign(target=ast.Attribute(value=ast.Name(id=owner), attr="ALIASES"), value=value)
                ) if owner in classes and value is not None and not _may_change_aliases(value):
                    reassigned[classes[owner][0]] = _eval_static_strings(value, module_env)
                    continue
            return None
        if isinstance(stmt, ast.ClassDef):
            classes[stmt.name] = (
                stmt,
                dict(module_env),
                dict(reexports),
                dict(classes),
                frozenset(no_aliases_bases),
                frozenset(empty_aliases_bases),
            )
            module_env.pop(stmt.name, None)
            reexports.pop(stmt.name, None)
            no_aliases_bases.discard(stmt.name)
            empty_aliases_bases.discard(stmt.name)
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.level > 0:
                for alias in stmt.names:
                    if alias.name != "*":
                        bound = alias.asname or alias.name
                        _invalidate_module_name(bound)
                        reexports[bound] = (stmt.level, stmt.module, alias.name)
            elif stmt.module == "downstream.downloader.core.service":
                for alias in stmt.names:
                    if alias.name == "Service":
                        bound = alias.asname or alias.name
                        _invalidate_module_name(bound)
                        empty_aliases_bases.add(bound)
                    elif alias.name != "*":
                        _invalidate_module_name(alias.asname or alias.name)
            else:
                for alias in stmt.names:
                    if alias.name != "*":
                        _invalidate_module_name(alias.asname or alias.name)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                _invalidate_module_name(alias.asname or alias.name.split(".", 1)[0])
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    for bound in _bound_target_names(target):
                        classes.pop(bound, None)
                        reexports.pop(bound, None)
                        no_aliases_bases.discard(bound)
                        empty_aliases_bases.discard(bound)
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                for bound in _bound_target_names(stmt.target):
                    classes.pop(bound, None)
                    reexports.pop(bound, None)
                    no_aliases_bases.discard(bound)
                    empty_aliases_bases.discard(bound)
            elif isinstance(stmt, ast.AugAssign):
                for bound in _bound_target_names(stmt.target):
                    classes.pop(bound, None)
                    reexports.pop(bound, None)
                    no_aliases_bases.discard(bound)
                    empty_aliases_bases.discard(bound)
            _collect_binding(stmt, module_env)
        elif isinstance(stmt, ast.Delete):
            for target in stmt.targets:
                for bound in _bound_target_names(target):
                    _invalidate_module_name(bound)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _invalidate_module_name(stmt.name)
        else:
            for bound in _assigned_names_in_stmt(stmt):
                _invalidate_module_name(bound)

    def _from_class(
        entry: tuple[
            ast.ClassDef,
            dict[str, Any],
            dict[str, tuple[int, str | None, str]],
            dict[str, Any],
            frozenset[str],
            frozenset[str],
        ],
        visited: frozenset[int],
    ) -> tuple[str, ...] | None | object:
        cls_node, env_at_def, reexports_at_def, classes_at_def, no_aliases_at_def, empty_aliases_at_def = entry
        if cls_node in reassigned:
            return reassigned[cls_node]
        node_id = id(cls_node)
        if node_id in visited:
            return None
        next_visited = visited | {node_id}
        class_env = dict(env_at_def)
        assigned = False
        result: tuple[str, ...] | None = None
        for stmt in cls_node.body:
            if isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == "ALIASES":
                rhs = _eval_static_strings(stmt.value, class_env) if isinstance(stmt.op, ast.Add) else None
                result = result + rhs if assigned and result is not None and rhs is not None else None
                assigned = True
                if result is None:
                    class_env.pop("ALIASES", None)
                else:
                    class_env["ALIASES"] = result
                continue
            if isinstance(stmt, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "ALIASES" for t in stmt.targets
            ):
                assigned = True
                result = _eval_static_strings(stmt.value, class_env)
            elif (
                isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
                and stmt.target.id == "ALIASES"
                and stmt.value is not None
            ):
                assigned = True
                result = _eval_static_strings(stmt.value, class_env)
            elif "ALIASES" in _assigned_names_in_stmt(stmt):
                assigned = True
                result = None
            _collect_binding(stmt, class_env)
        if assigned:
            return result
        explicit_bases = [b for b in cls_node.bases if not (isinstance(b, ast.Name) and b.id in no_aliases_at_def)]
        if len(explicit_bases) > 1:
            # Guard against diamond MRO divergence: only traverse flat multi-base mixins where no base has
            # non-object ancestors of its own; otherwise treat inherited ALIASES as unproven (None).
            for base in explicit_bases:
                if not isinstance(base, ast.Name):
                    return None
                if base.id in empty_aliases_at_def:
                    continue
                if base.id not in classes_at_def:
                    return None
                base_node, _, _, _, base_no_aliases, _ = classes_at_def[base.id]
                if any(not (isinstance(gb, ast.Name) and gb.id in base_no_aliases) for gb in base_node.bases):
                    return None
        for base in explicit_bases:
            if not isinstance(base, ast.Name):
                return None
            if base.id in empty_aliases_at_def:
                return ()
            if base.id in classes_at_def:
                inherited = _from_class(classes_at_def[base.id], next_visited)
                if inherited is not _UNSET:
                    return inherited
            elif base.id in reexports_at_def:
                level, mod, orig = reexports_at_def[base.id]
                target = _resolve_relative_module_file(resolved, pkg_root, level, mod)
                if target is None:
                    return None
                inherited = _extract_aliases_from_source(
                    target, orig, package_root=pkg_root, _seen_files=seen_files, _allow_unset=True
                )
                if inherited is not _UNSET:
                    return inherited
            else:
                return None
        return _UNSET

    if class_name in classes:
        resolved_aliases = _from_class(classes[class_name], frozenset())
        if resolved_aliases is _UNSET and not _allow_unset:
            return ()
        return resolved_aliases
    if class_name in reexports:
        level, mod, orig = reexports[class_name]
        target_path = _resolve_relative_module_file(resolved, pkg_root, level, mod)
        if target_path is None:
            return None
        return _extract_aliases_from_source(
            target_path, orig, package_root=pkg_root, _seen_files=seen_files, _allow_unset=_allow_unset
        )
    return None


def _live_aliases(tag: str, path: Path) -> tuple[tuple[str, ...], str | None] | None:
    """Return live ``ALIASES[tag]`` and the commit it was loaded at, when ``tag`` is loaded from ``path``."""
    with RELOAD_LOCK:
        if tag not in MODULES or tag not in ALIASES:
            return None
        # Match EmbeddedSystem.reload()'s path-equality check (old_paths[t] != new_paths[t]):
        # switching to a symlink path triggers a reimport, so only exact Path equality keeps the live state.
        live_match = next((live_path for live_path in SERVICES if live_path.parent.stem == tag), None)
        if live_match != path:
            return None
        return tuple(ALIASES[tag]), LOADED_COMMITS.get(tag)


def _live_aliases_if_unchanged_reload(tag: str, path: Path, promoted: Path) -> tuple[str, ...] | None:
    """Return live ``ALIASES[tag]`` when ``tag`` is loaded from ``path`` at the HEAD of ``promoted``.

    ``promoted`` is the clone whose commit the repo of ``path`` will be at after the reload: usually that repo itself.
    """
    live = _live_aliases(tag, path)
    if live is None:
        return None
    live_aliases, loaded_commit = live
    if loaded_commit:
        if (path.parent.parent / ".git").exists():
            cur_head = head(promoted)
            if cur_head and cur_head != loaded_commit:
                return None
    return live_aliases


def _candidate_service_aliases(path: Path, staged: Mapping[Path, Path]) -> tuple[str, ...]:
    tag, source = path.parent.stem, path.parent.parent
    promoted = staged.get(source, source)
    live = _live_aliases_if_unchanged_reload(tag, path, promoted)
    if live is not None and not _edited_in_place({tag: path}):
        return live
    extracted = _extract_aliases_from_source(path, tag)
    if isinstance(extracted, tuple):
        return extracted
    # Source that proves no aliases (dynamic, compiled or broken) may fail to re-import and keep the old module live.
    if promoted != source and (running := _live_aliases(tag, path)):
        return running[0]
    return live or ()


class CandidateServiceMetadata:
    """Read-only Service tag/alias view discovered from candidate ``directories.services`` paths.

    ``staged`` maps a live clone dir to the staged clone whose commit that clone moves to.
    """

    def __init__(self, paths: Iterable[Path], *, staged: Mapping[Path, Path] | None = None) -> None:
        self._paths: tuple[Path, ...] = tuple(paths)
        self._staged = staged or {}
        self._aliases_cache: dict[str, tuple[str, ...]] = {}

    @classmethod
    def from_directories(
        cls, directories: Any, *, staged: Mapping[str, Path] | None = None
    ) -> CandidateServiceMetadata:
        service_entries = getattr(directories, "services", None)
        if service_entries is None:
            return cls(())
        data_dir = getattr(directories, "data", None)
        paths = discover_candidate_service_paths(service_entries, data_dir=data_dir, staged=staged)
        if not staged:
            return cls(paths)
        base = repos_base(service_entries, data_dir=data_dir)
        return cls(paths, staged={base / name: clone for name, clone in staged.items()})

    @classmethod
    def for_server_accounts(
        cls, directories: Any, *serves: Any, staged: Mapping[str, Path] | None = None
    ) -> CandidateServiceMetadata | None:
        """Discover and pre-resolve aliases for ``serve.server_accounts`` off the event loop."""
        if getattr(directories, "services", None) is None:
            return None
        tags_to_resolve: list[str] = []
        for serve in serves:
            if not isinstance(serve, Mapping):
                continue
            accounts = serve.get("server_accounts")
            if not isinstance(accounts, Mapping):
                continue
            tags_to_resolve.extend(
                str(tag) for tag, spec in accounts.items() if spec is True or (isinstance(spec, dict) and spec)
            )
        if not tags_to_resolve:
            return None
        metadata = cls.from_directories(directories, staged=staged)
        for tag in dict.fromkeys(tags_to_resolve):
            metadata.get_tag(tag)
        return metadata

    def get_tags(self) -> list[str]:
        return [path.parent.stem for path in self._paths]

    def get_tag(self, value: str) -> str:
        value_lower = value.lower()
        for path in self._paths:
            tag = path.parent.stem
            if value_lower == tag.lower():
                return tag

        failed = failed_tags(LOAD_ERRORS)
        # A failed plugin is retried on reload and may claim its aliases, but an unchanged one fails again: it never
        # takes an alias a working service also claims.
        for path in sorted(self._paths, key=lambda p: p.parent.stem in failed):
            tag = path.parent.stem
            aliases = self._aliases_cache.get(tag)
            if aliases is None:
                aliases = _candidate_service_aliases(path, self._staged)
                self._aliases_cache[tag] = aliases
            if any(value_lower == alias.lower() for alias in aliases):
                return tag

        return value


def has_account_service(canonical_tag: str, candidate: CandidateServiceMetadata | None = None) -> bool:
    if candidate is not None:
        return canonical_tag in candidate.get_tags()
    broken = failed_tags(LOAD_ERRORS) - set(MODULES)
    declared = CandidateServiceMetadata(path for path in SERVICES if path.parent.stem in broken)
    return declared.get_tag(canonical_tag) in Services.get_tags()


def defer_account(accounts: dict[str, Any], tag: str) -> bool:
    """Whether to accept ``tag`` for now. Each deferral is recorded at once, as non-strict startup can keep accounts
    after a later error."""
    global DEFERRED_ACCOUNTS
    with RELOAD_LOCK:
        if has_pending_folder_errors(config.directories.services):
            if DEFERRED_ACCOUNTS is None or DEFERRED_ACCOUNTS[0] is not accounts:
                DEFERRED_ACCOUNTS = accounts, set()
            DEFERRED_ACCOUNTS[1].add(tag)
            return True
    return has_account_service(Services.get_tag(str(tag)))  # the folder can recover just before this check


def _recheck_deferred_accounts(paths: list[Path]) -> None:
    global DEFERRED_ACCOUNTS
    if DEFERRED_ACCOUNTS is None:
        return
    accounts, deferred = DEFERRED_ACCOUNTS
    DEFERRED_ACCOUNTS = None
    if accounts is not (config.serve or {}).get("server_accounts"):
        return
    known = set(Services.get_tags())
    SERVICES.extend(path for path in paths if path.parent.stem not in known)
    recovered = CandidateServiceMetadata(paths)  # a fallback can still run without the recovered copy's aliases
    for tag in deferred:
        if (
            accounts.get(tag) is True
            and not has_account_service(Services.get_tag(str(tag)))
            and not has_account_service(recovered.get_tag(str(tag)), recovered)
        ):
            del accounts[tag]
            log.error(
                "DownStream disabled serve.server_accounts.%s because no service has this tag or alias. "
                "Check the service folder name and reload the configuration.",
                no_credentials(tag),
            )


def discover_services(
    *,
    unavailable: dict[str, str] | None = None,
    operation: ServiceRefreshState | None = None,
    skipped_folders: set[Path | str] | None = None,
    local_only: bool = False,
) -> tuple[list[Path], list[str]]:
    """Resolve folders in priority order. On reload, keep the previous paths of unreadable folders in that order."""

    resolved_snapshot: ResolvedServiceEntries | None = (
        None if local_only else getattr(_ACTIVE_RESOLVED_ENTRIES, "current", None)
    )
    failed_folders: dict[Path, str] = {}
    preserved: dict[Path, list[Path]] = {}
    entries = (
        list(resolved_snapshot.raw_entries) if resolved_snapshot is not None else list(_configured_service_entries())
    )
    repos_root = resolved_snapshot.repos_root if resolved_snapshot is not None else None
    protected_entries = operation.folder_errors if operation is not None else {}
    for entry in entries:
        if entry in protected_entries:
            folder = (
                (repos_root if repos_root is not None else repos_base()) / parse_spec(entry)[2]
                if isinstance(entry, str)
                else Path(entry)
            )
            failed_folders[folder] = protected_entries[entry]
            preserved[folder] = [path for path in SERVICES if path.parent.parent == folder]

    def on_error(entry: Path | str, exc: OSError) -> list[Path]:
        if isinstance(entry, str) and (_STARTUP_DISCOVERY or operation is not None):
            FOLDER_ERROR_RETRIES.add((entry, None))
        if operation is not None:
            message = operation.record_folder_error(entry, exc)
        else:
            message = log_folder_error_once(entry, exc) if _STARTUP_DISCOVERY else log_folder_error(entry, exc)
        folder = (
            (repos_root if repos_root is not None else repos_base()) / parse_spec(entry)[2]
            if isinstance(entry, str)
            else entry
        )
        failed_folders[folder] = message
        if unavailable is None:
            return []
        return [path for path in SERVICES if path.parent.parent == folder]

    skipped = skipped_folders if skipped_folders is not None else set()
    scan_dirs: Iterable[Path | str] = (
        resolved_snapshot.normalized
        if resolved_snapshot is not None
        else (e if is_repo_spec(e) else Path(e) for e in entries)
    )
    paths, shadowed = _scan_service_dirs(
        scan_dirs,
        on_error=on_error,
        preserved=preserved,
        skipped=skipped,
        local_only=local_only,
        resolved_repos=resolved_snapshot,
    )
    skipped.update(failed_folders)
    for entry in entries:
        folder = (
            (repos_root if repos_root is not None else repos_base()) / parse_spec(entry)[2]
            if isinstance(entry, str) and is_repo_spec(entry)
            else Path(entry)
        )
        if entry not in skipped and folder not in skipped:
            clear_folder_error(entry)
    if skipped_folders is None and not skipped and DEFERRED_ACCOUNTS is not None:
        with RELOAD_LOCK:
            _recheck_deferred_accounts(paths)
    if unavailable is not None:
        for path in paths:
            if message := failed_folders.get(path.parent.parent):
                unavailable[path.parent.stem] = message
    return paths, shadowed


_STARTUP_DISCOVERY = True
SERVICES, SHADOWED = discover_services()
_STARTUP_DISCOVERY = False


def compiled_import_hint(missing: str, path: Path) -> str:
    """Say why a compiled service submodule did not import.

    Python loads a compiled service only from a file named for the exact interpreter
    and platform that runs it, so name the build the service does not ship.
    """
    stem = missing.rsplit(".", 1)[-1]
    present = [f.name for f in path.parent.glob(f"{stem}.*") if f.suffix in (".so", ".pyd")]
    if not present or any(f"{stem}{suffix}" in present for suffix in EXTENSION_SUFFIXES):
        return ""
    return (
        f" - this service ships no build for Python {platform.python_version()}"
        f" on {platform.system()}, which needs {stem}{EXTENSION_SUFFIXES[0]}"
    )


def _import_filenames(error: BaseException, source: Path, spec: str | None) -> str:
    seen: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, OSError) and cause.filename is not None:
            names = []
            for filename in (cause.filename, cause.filename2):
                if not isinstance(filename, (str, bytes, os.PathLike)):
                    continue
                path = os.fsdecode(filename)
                if re.search(r"[=@?#\r\n]|://", path) or redact_text(path) != path:
                    continue
                if spec is not None and may_name_folder(path, source, spec):
                    continue
                name = PureWindowsPath(path).name
                if name != ".." and re.fullmatch(r"[\w. -]+", name):
                    names.append(name)
            if names:
                return ", ".join(names)
        cause = cause.__cause__
    return ""


def _safe_import_text(message: str) -> str:
    public = no_credentials(message)
    if public != message or re.search(r"[\\~=@\r\n]|(?<!/):", public):
        return ""
    if any("/" in word and word not in {"/", "'/'", "/:"} for word in public.split()):
        return ""
    return public


def _import_detail(error: BaseException, source: Path, spec: str | None, hint: str) -> str:
    message = str(error)
    if isinstance(error, ImportError) and error.path:
        message = message.removesuffix(f" ({error.path})")
    reason = _safe_import_text(message + hint).rstrip(".")
    filenames = _import_filenames(error, source, spec)
    return ". ".join(part for part in (filenames, reason) if part)


class _ServiceImportError(RuntimeError):
    def __init__(self, path: Path, error: BaseException):
        tag = path.parent.stem
        source = path.parent.parent
        spec = _clone_spec(source)
        hint = compiled_import_hint(error.name, path) if isinstance(error, ModuleNotFoundError) and error.name else ""
        reason = f"{type(error).__name__}: {error}"
        if spec is not None and may_name_folder(reason, source, spec):
            reason = f"{type(error).__name__}, with a message that is hidden as it can repeat a password in the repo's address"
            detail = ""
        else:
            detail = _import_detail(error, source, spec, hint)
        super().__init__(f"{tag}: failed to import - {reason}{hint} ({path.name})")
        self.public_message = f"{tag}: failed to import - {type(error).__name__}"
        if detail:
            self.public_message += f": {detail}"
        self.public_message += ". Check the service files and try again."


def load_service(path: Path) -> type[Service]:
    """Load one Service module, returning its tag-named class.

    Raises a concise, single-line error naming the Service and the real cause so
    a broken Service never surfaces as a raw traceback pointing at the loader.
    """
    tag = path.parent.stem
    try:
        module = import_module_by_path(path, service=True)
    except (Exception, SystemExit) as e:
        raise _ServiceImportError(path, e) from e
    try:
        return getattr(module, tag)
    except AttributeError as e:
        raise RuntimeError(
            f"{tag}: no class named '{tag}' found in {path.name} - the class name must match the directory name"
        ) from e


def _public_load_error(tag: str, error: Exception) -> str:
    log.debug("%s", redact_text(str(error)))
    if isinstance(error, _ServiceImportError):
        return error.public_message
    if detail := _safe_import_text(str(error).removeprefix(f"{tag}: ")):
        return f"{tag}: {detail}"
    return f"{tag}: failed to import - {type(error).__name__}. Check the service files and try again."


def register_service_binaries(modules: dict[str, type[Service]]) -> None:
    """Register custom binary dependencies declared by services via get_binaries()."""

    for tag, service_cls in modules.items():
        get_binaries_fn = getattr(service_cls, "get_binaries", None)
        if callable(get_binaries_fn):
            try:
                for dep in get_binaries_fn():
                    name = dep.get("name")
                    if not name:
                        continue
                    candidates = dep.get("candidates") or (name.lower(),)
                    desc = dep.get("desc", f"{tag} dependency")
                    binaries.register(name, *candidates, desc=desc)
            except Exception as e:
                log.warning(f"Failed to register custom binaries for service {tag}: {e}")


MODULES: dict[str, type[Service]] = {}
LOAD_ERRORS: list[str] = []
ALIASES: dict[str, tuple[str, ...]] = {}

PENDING: set[str] = set()
PENDING_SINCE: dict[str, float] = {}
LOADED_COMMITS: dict[str, str] = {}
RELOAD_LOCK = threading.RLock()


def ensure_loaded(tag: str) -> type[Service] | None:
    """Import one discovered service on first use; None when the tag is unknown or its import failed.

    Startup imports no service: a command that runs one service pays only for that one.
    A failed import is kept in ``LOAD_ERRORS`` and is not tried again until a reload.
    """
    service = MODULES.get(tag)
    if service is not None or tag in failed_tags(LOAD_ERRORS):
        return service
    with RELOAD_LOCK:
        if tag in MODULES or tag in failed_tags(LOAD_ERRORS):
            return MODULES.get(tag)
        path = next((path for path in SERVICES if path.parent.stem == tag), None)
        if path is None:
            return None
        try:
            service = load_service(path)
        except Exception as e:
            LOAD_ERRORS.append(_public_load_error(tag, e))
            return None
        MODULES[tag] = service
        ALIASES[tag] = getattr(service, "ALIASES", ())
        register_service_binaries({tag: service})
        return service


def load_all() -> None:
    """Import every discovered service, for the callers that need all of them (help, serve, env)."""
    for tag in Services.get_tags():
        ensure_loaded(tag)


def record_loaded_commits(tags: Iterable[str] | None = None) -> None:
    """Stamp the repo HEAD each tag was imported from, so a staged update is visibly different.

    ``refresh_and_reload`` pulls before it defers a reload, so the working tree already holds
    the new commit while the import is still the old one; without this the two are the same
    hash and the staged state cannot be told apart.
    """
    wanted = set(tags) if tags is not None else None
    by_dir: dict[Path, str | None] = {}
    for path in SERVICES:
        tag = path.parent.stem
        if wanted is not None and tag not in wanted:
            continue
        source = path.parent.parent
        if source not in by_dir:
            by_dir[source] = head(source) if (source / ".git").exists() else None
        commit = by_dir[source]
        if commit:
            LOADED_COMMITS[tag] = commit
        else:
            LOADED_COMMITS.pop(tag, None)


def service_source_dir(tag: str) -> Path | None:
    """The directory a tag was discovered in: its repo clone, or a local services dir."""
    for path in SERVICES:
        if path.parent.stem == tag:
            return path.parent.parent
    return None


def _drop_bytecode(init: Path) -> None:
    """Delete the bytecode Python would reuse for the service at ``init``, wherever ``sys.pycache_prefix`` keeps it.

    It deletes file by file, because a relocated cache can hold other services' bytecode or lie beside the source.
    A folder linked into the service's isn't its own, and other services may use it, so its bytecode stays. The same
    goes for a linked bytecode folder, or a linked one it lies in below ``sys.pycache_prefix``.
    """
    source = init.resolve()  # the path import_module_by_path() imports, and so names the bytecode after
    root = Path(source.anchor if sys.pycache_prefix is None else sys.pycache_prefix)
    for path in source.parent.rglob("*.py") if source.name == "__init__.py" else (source,):
        with suppress(OSError, NotImplementedError):  # NotImplementedError: this Python keeps no bytecode
            compiled = Path(importlib.util.cache_from_source(path))
            if compiled.parent.resolve() == root.resolve() / compiled.parent.relative_to(root):
                compiled.unlink()


def reload_services(
    tags: Iterable[str],
    *,
    operation: ServiceRefreshState | None = None,
) -> list[str]:
    """Re-import the given service tags after a repo refresh; returns load errors.

    Mutates every module global in place so importers that bound ``SERVICES``,
    ``MODULES`` or ``ALIASES`` by name see the swap. Drops a tag that discovery no
    longer finds instead of reloading it.
    """
    wanted = {tag for tag in tags if tag and not tag.startswith("_")}
    if not wanted:
        return []
    active_resolved: ResolvedServiceEntries | None = getattr(_ACTIVE_RESOLVED_ENTRIES, "current", None)
    prepared = active_resolved
    while True:
        if prepared is None:
            prepared = resolve_service_entries(operation=operation)
        with RELOAD_LOCK:
            if active_resolved is None and not matches_resolved_entries(prepared):
                prepared = None
                continue
            import downstream.services as services_pkg

            unavailable: dict[str, str] = {}
            skipped_folders: set[Path | str] = set()
            with use_resolved_service_entries(prepared):
                paths, shadowed = discover_services(
                    unavailable=unavailable,
                    operation=operation,
                    skipped_folders=skipped_folders,
                )
            skipped = wanted & unavailable.keys()
            if operation is not None:
                operation.skipped_tags.update(skipped)
            wanted.difference_update(skipped)
            for tag in wanted:
                prefixes = (tag, f"downstream.services.{tag}")
                for name in [
                    n for n in sys.modules if n in prefixes or any(n.startswith(f"{prefix}.") for prefix in prefixes)
                ]:
                    del sys.modules[name]
                if hasattr(services_pkg, tag):
                    delattr(services_pkg, tag)
                LOAD_ERRORS[:] = [err for err in LOAD_ERRORS if not err.startswith(f"{tag}: ")]
            importlib.invalidate_caches()

            SERVICES[:] = paths
            SHADOWED[:] = shadowed

            errors: list[str] = []
            imported: list[str] = []
            found = {path.parent.stem: path for path in paths}
            for tag in wanted:
                if tag not in found:
                    MODULES.pop(tag, None)
                    ALIASES.pop(tag, None)
                    continue
                if found[tag].parent.parent != getattr(config.directories, "builtin_services", None):
                    _drop_bytecode(found[tag])
                try:
                    MODULES[tag] = load_service(found[tag])
                    ALIASES[tag] = getattr(MODULES[tag], "ALIASES", ())
                    imported.append(tag)
                except Exception as e:
                    cause = e.__cause__
                    source = found[tag].parent.parent
                    if (
                        operation is not None
                        and isinstance(cause, OSError)
                        and cause.errno in (errno.EACCES, errno.EPERM, errno.EIO)
                        and cause.filename is not None
                        and Path(os.path.abspath(os.fsdecode(cause.filename))).is_relative_to(source.absolute())
                        and (spec := _clone_spec(source))
                    ):
                        operation.record_folder_error(spec, cause)
                        operation.skipped_tags.add(tag)
                        continue
                    errors.append(_public_load_error(tag, e))
            LOAD_ERRORS.extend(errors)
            register_service_binaries(MODULES)
            completed = wanted - operation.skipped_tags if operation is not None else wanted
            FOLDER_ERROR_RETRIES.difference_update({pair for pair in FOLDER_ERROR_RETRIES if pair[1] in completed})
            PENDING.difference_update(completed)
            for tag in completed:
                PENDING_SINCE.pop(tag, None)
            # Only the tags that imported: a failed re-import keeps the old module running, so
            # stamping it with the new HEAD would name code that is not running.
            record_loaded_commits(imported)
            if not skipped_folders and not (operation and operation.folder_errors):
                _recheck_deferred_accounts(paths)
            if operation is None:
                return [f"{tag}: {unavailable[tag]}" for tag in sorted(skipped)] + errors
            return errors


def repo_specs() -> list[str]:
    """The git repo specs configured under ``directories.services``."""
    raw = config.directories.services
    entries: list[Any] = raw if isinstance(raw, list) else [raw]
    return [e for e in entries if isinstance(e, str) and is_repo_spec(e)]


def refresh_and_reload(busy: set[str] | None = None) -> list[dict[str, Any]]:
    """Force-sync every configured service repo and re-import the services that changed.

    Tags in ``busy`` (services with a download job that has not finished) go to ``PENDING``
    instead and appear as ``deferred``; ``apply_pending`` swaps them in later.
    Blocking (git subprocess): callers wrap it in ``asyncio.to_thread``.
    """
    busy = busy or set()
    repos: list[dict[str, Any]] = []
    operation = ServiceRefreshState()
    specs = repo_specs()
    for spec in specs:
        dest: Path | None = None
        changes: list[str] = []
        failure = pending_folder_error(spec)
        if failure and not _can_refresh_repo(spec):
            operation.record_folder_error(spec, failure)
        if spec not in operation.folder_errors:
            try:
                dest, changes = refresh_repo(spec)
            except OSError as exc:
                operation.record_folder_error(spec, exc)
        tags = {line[1:] for line in changes if line[:1] in "+~-!" and not line[1:].startswith("_")}
        operation.skipped_tags.clear()
        retry_listing = False
        if dest:
            with RELOAD_LOCK:
                retry_listing = (spec, None) in FOLDER_ERROR_RETRIES
                tags.update(tag for repo, tag in FOLDER_ERROR_RETRIES if repo == spec and tag is not None)
            try:
                repo_tags = set(service_tags(dest))
            except OSError as exc:
                operation.record_folder_error(spec, exc)
                operation.skipped_tags.update(tags)
                if changes:
                    with RELOAD_LOCK:
                        FOLDER_ERROR_RETRIES.add((spec, None))
                dest = None
            else:
                clear_folder_error(spec)
                if failure or retry_listing or "cloned (new)" in changes:
                    tags.update(repo_tags)
                else:
                    tags.update(repo_tags - set(Services.get_tags()) - failed_tags(LOAD_ERRORS))
        deferred = sorted((tags - operation.skipped_tags) & busy)
        PENDING.update(deferred)
        now = time.time()
        for tag in deferred:
            PENDING_SINCE.setdefault(tag, now)
        errors = reload_services(tags - busy - operation.skipped_tags, operation=operation)
        skipped = sorted(operation.skipped_tags)
        with RELOAD_LOCK:
            if dest and retry_listing and spec not in operation.folder_errors:
                FOLDER_ERROR_RETRIES.discard((spec, None))
            FOLDER_ERROR_RETRIES.update((spec, tag) for tag in skipped)
        repos.append(
            {
                "spec": shown_address(spec),
                "updated": dest is not None,
                "changes": list(changes),
                "deferred": deferred,
                "load_errors": errors,
                **({"folder_error_tags": skipped} if skipped else {}),
            }
        )
    if DEFERRED_ACCOUNTS is not None and not operation.folder_errors and all(repo["updated"] for repo in repos):
        discover_services(operation=operation, local_only=True)
    for spec, result in zip(specs, repos, strict=True):
        message = operation.folder_errors.get(spec)
        result["folder_errors"] = [message] if message else []
    return repos


def failed_tags(errors: Iterable[str]) -> set[str]:
    """The tags named by a list of load errors, which are all formatted ``TAG: reason``."""
    return {err.split(":", 1)[0] for err in errors if ":" in err}


def _edited_in_place(paths: Mapping[str, Path]) -> set[str]:
    """Loaded tags of ``paths`` (tag to ``__init__.py``) from a plain ``directories.services`` folder.

    Not a repo spec, whose HEAD tells a change, and not the built-in services: such files may have been edited in place.
    """
    local = _local_service_dirs()
    return {tag for tag, path in paths.items() if tag in MODULES and path.parent.parent in local}


def _local_service_dirs() -> set[Path]:
    """Plain ``directories.services`` folders: not repo specs and not the built-in services."""
    raw = config.directories.services
    entries = raw if isinstance(raw, list) else [raw]
    builtin = getattr(config.directories, "builtin_services", None)
    return {Path(e) for e in entries if not (isinstance(e, str) and is_repo_spec(e))} - {builtin}


def restart_reimports(paths: Mapping[str, Path]) -> set[str]:
    """Tags a drained restart re-imports though their path and repo HEAD are unchanged.

    A failed import is retried, and a loaded local service is read again in case it was edited in place.
    """
    return _edited_in_place(paths) | failed_tags(LOAD_ERRORS)


def staged_max_age() -> float:
    """Seconds a staged tag may wait for its jobs and sessions before it swaps in anyway; 0 waits forever."""
    return float((config.serve or {}).get("services_staged_max_age", 0) or 0)


def apply_pending(busy: set[str] | None = None) -> list[str]:
    """Reload every staged tag whose service is no longer busy; returns the tags now running.

    A tag staged for longer than ``serve.services_staged_max_age`` reloads even while busy:
    its live sessions keep the old class objects they already hold, and a popular tag would
    otherwise never see a quiet moment. A tag whose re-import failed is not counted as
    running: the old module keeps serving, so calling it applied would tell the dashboard
    that code is live when it is not.
    """
    max_age = staged_max_age()
    now = time.time()
    overdue = {tag for tag, since in PENDING_SINCE.items() if max_age and now - since >= max_age}
    ready = sorted((PENDING - (busy or set())) | (PENDING & overdue))
    if not ready:
        return []
    operation = ServiceRefreshState()
    errors = reload_services(ready, operation=operation)
    for err in errors:
        log.error("Service reload failed: %s", err)
    failed = failed_tags(errors)
    return [tag for tag in ready if tag not in failed and tag not in operation.skipped_tags]


def _can_refresh_repo(spec: str) -> bool:
    try:
        folder = repos_base() / parse_spec(spec)[2]
        with os.scandir(folder):
            pass
    except FileNotFoundError:
        clear_folder_error(spec)
    except OSError:
        return False
    return True


SUMMARY_LOGGED = False


def _local_work_warning() -> str:
    repos = "\n".join(f"  - {repo}" for repo in DIRTY_REPOS)
    return (
        f"DownStream skipped service repos that may have local changes:\n{repos}\n"
        "Git may no longer remember a previous upstream commit. In each clone, run git status and "
        "git log '@{u}..HEAD' to inspect edits and commits. Back up any work you want to keep in all service repos. "
        "Run downstream-dl util refresh-services only if you want to discard local changes in all of them."
    )


def log_load_issues() -> None:
    """Log every service load problem without raising - for long-running hosts like serve.

    The loader skips broken services (the rest keep working), so the admin needs the log
    line the CLI would otherwise render as an error box.
    """
    log.info(f"Loaded {len(MODULES)} services" + (f" ({len(SHADOWED)} duplicate(s) ignored)" if SHADOWED else ""))
    for shadow in SHADOWED:
        log.debug("%s", shadow)
    if DIRTY_REPOS:
        log.warning("%s", _local_work_warning())
    for err in LOAD_ERRORS:
        log.error(f"Service skipped: {err}")


def check_load_errors(tag: str | None = None) -> None:
    """Log a one-line load summary (once) and raise a single clean error on failures.

    downstream calls this when it needs the services (listing/resolving), so Click
    renders the message once, without a traceback and without cascading through every
    command that imports this module. This function summarises the duplicate services
    (a tag that an earlier, higher-priority source also gives, and which downstream
    ignores). The full list - naming the path used and the duplicate ignored - is
    debug-only. With *tag*, only that service's load error counts, and the summary names
    only a duplicate of that tag.
    """
    if DIRTY_REPOS:
        raise click.ClickException(_local_work_warning())
    errors = [err for err in LOAD_ERRORS if tag is None or err.startswith(f"{tag}: ")]
    if errors:
        joined = "\n".join(f"  - {err}" for err in errors)
        raise click.ClickException(f"Failed to load {len(errors)} service(s):\n{joined}")
    global SUMMARY_LOGGED
    if SUMMARY_LOGGED:
        return
    SUMMARY_LOGGED = True
    shadows = SHADOWED if tag is None else [shadow for shadow in SHADOWED if shadow.startswith(f"{tag}: ")]
    if tag is None:
        log.info(f"Loaded {len(MODULES)} services" + (f" ({len(SHADOWED)} duplicate(s) ignored)" if SHADOWED else ""))
    elif shadows:
        log.info(f"{tag}: {len(shadows)} duplicate(s) ignored")
    for shadow in shadows:
        log.debug("%s", shadow)


ROUTING_PARAMS = ("remote", "server")


class Services(click.Group):
    """Lazy-loaded command group of project services."""

    def format_help(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        """Name the commands panel ``Services``, because this group's commands are services."""
        config = getattr(formatter, "config", None)
        if config is not None:
            config.commands_panel_title = "Services"
        super().format_help(ctx, formatter)

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        """Preprocess ``--slow`` and ``--sample`` so each can take an optional range value before Click parses."""
        defaults = {"--slow": "60-120", "--sample": "{}-{}".format(*DEFAULT_SAMPLE)}
        processed = []
        i = 0
        while i < len(args):
            if args[i] in defaults:
                if i + 1 < len(args) and re.match(r"^\d+-\d+$", args[i + 1]):
                    processed.append(f"{args[i]}={args[i + 1]}")
                    i += 2
                else:
                    processed.append(f"{args[i]}={defaults[args[i]]}")
                    i += 1
            else:
                processed.append(args[i])
                i += 1
        return super().parse_args(ctx, processed)

    def list_commands(self, ctx: click.Context) -> list[str]:
        """Returns a list of all available Services as command names for Click.

        In remote mode, fetches the service list from the remote server
        so the user sees exactly what's available remotely.
        """
        remote = ctx.params.get("remote") or (ctx.parent and ctx.parent.params.get("remote"))
        if remote:
            remote_services = Services.fetch_remote_services(ctx.params.get("server"))
            if remote_services is not None:
                return [s["tag"] for s in remote_services]
            tags = Services.get_tags()
            for svc_cfg in config.remote_services.values():
                for remote_tag in (svc_cfg.get("services") or {}).keys():
                    if remote_tag not in tags:
                        tags.append(remote_tag)
            return tags
        load_all()
        check_load_errors()
        return Services.get_tags()

    def get_command(self, ctx: click.Context, name: str) -> click.Command:
        """Load the Service and return the Click CLI method."""
        tag = Services.get_tag(name)

        if Services.is_import(ctx):
            return Services.make_import_command(tag, ctx)

        routing = Services.routing(ctx, tag)
        remote = routing.get("remote") or (ctx.parent and ctx.parent.params.get("remote"))
        if remote:
            return Services.make_remote_command(name, routing.get("server"))

        ensure_loaded(tag)
        check_load_errors(tag)
        try:
            service = Services.load(tag)
        except KeyError as e:
            available_services = self.list_commands(ctx)
            if not available_services:
                raise click.ClickException(
                    f"There are no Services added yet, therefore the '{name}' Service could not be found."
                ) from None
            raise click.ClickException(f"{e}, available: {', '.join(available_services)}") from e

        if hasattr(service, "cli"):
            cli = service.cli
            cli.name = tag
            doc = service.__doc__
            if doc and doc.strip() and cli.help in (None, "", doc):
                cli.help = Services.docstring_help(doc)
            return cli

        raise click.ClickException(f"Service '{tag}' has no 'cli' method configured.")

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        """Resolve the service, then store its routing in ``ctx.params`` for the callback.

        ``get_command`` has already computed it, but help and shell completion call ``get_command`` on its own,
        so only this path may store it.
        """
        cmd_name, cmd, rest = super().resolve_command(ctx, args)
        if cmd_name:
            ctx.params.update(Services.routing(ctx, Services.get_tag(cmd_name)))
        return cmd_name, cmd, rest

    @staticmethod
    def is_import(ctx: click.Context) -> bool:
        return bool(ctx.params.get("import_file") or (ctx.parent and ctx.parent.params.get("import_file")))

    @staticmethod
    def routing(ctx: click.Context, tag: str) -> dict[str, Any]:
        """The ``remote`` and ``server`` values for one service: CLI/env, then ``services.<TAG>.dl``, then defaults.

        Built from the parameter sources, never read back from ``ctx.params``: help and shell completion resolve
        every service on one context, so a value stored for one service must not route the next one.
        An import never routes.
        """
        if Services.is_import(ctx):
            return {}
        service_dl = (ci_get(config.services, tag) or {}).get("dl") or {}
        routing: dict[str, Any] = {}
        for param in ctx.command.params:
            name = param.name
            if name not in ROUTING_PARAMS or name not in ctx.params:
                continue
            if ctx.get_parameter_source(name) not in (ParameterSource.DEFAULT, ParameterSource.DEFAULT_MAP):
                routing[name] = ctx.params[name]
                continue
            value = service_dl.get(name)
            try:
                routing[name] = param.type_cast_value(ctx, param.get_default(ctx) if value is None else value)
            except click.BadParameter as e:
                raise click.ClickException(f"services.{tag}.dl.{name}: {e.format_message()}") from e
        return routing

    @staticmethod
    def docstring_help(doc: str) -> str:
        """Format a service docstring for Click help, one \\b per paragraph so Click keeps the layout.

        The first paragraph stays unprefixed: it is the summary line, and a \\b there
        renders as a stray blank line and empties click's derived short help.
        """
        doc = inspect.cleandoc(doc)
        if "\b" in doc:
            return doc
        first, *rest = doc.split("\n\n")
        return "\n\n".join([first] + [f"\b\n{p}" for p in rest])

    @staticmethod
    def fetch_remote_services(server_name: str | None) -> list[dict] | None:
        """Fetch the service list from the remote server (cached); None when it is unreachable."""
        from downstream.downloader.core.remote_service import remote_service_list, resolve_server

        resolve_server(server_name)  # a bad --server raises its ClickException, not "unreachable"
        return remote_service_list(server_name)

    @staticmethod
    def make_remote_command(name: str, server_name: str | None) -> click.Command:
        """Make a Click command for a remote service, with the options the remote server gives."""
        # A failed fetch (None) means the remote server was unreachable, not that the name is
        # invalid - fall through to a bare stub so `-h` keeps working offline.
        services = Services.fetch_remote_services(server_name)
        if services is None:
            svc_info = None
            tag = Services.get_tag(name)
        else:
            # Resolve against the remote server's tags and aliases, not the local tables: the
            # two drift apart as soon as either side's services change. Tags win over aliases,
            # as in local get_tag.
            from downstream.downloader.core.remote_service import find_remote_service

            svc_info = find_remote_service(services, name)
            if svc_info is None:
                if services:
                    available = ", ".join(sorted(svc["tag"] for svc in services))
                    raise click.ClickException(
                        f"The remote server does not offer a service named '{name}', available: {available}"
                    )
                raise click.ClickException("The remote server offers no services to your API key.")
            tag = svc_info["tag"]
        short_help = svc_info.get("url") if svc_info else None
        help_text = svc_info.get("help") if svc_info else None
        if help_text:
            help_text = Services.docstring_help(help_text)
        cli_params = svc_info.get("cli_params") if svc_info else None

        title_arg = next(
            (p for p in cli_params or [] if p.get("kind") == "argument" and p.get("name") == "title"), None
        )

        @click.command(name=tag, short_help=short_help, help=help_text)
        @click.argument("title", type=str, required=bool(title_arg.get("required", True)) if title_arg else True)
        @click.pass_context
        def remote_cli(ctx: click.Context, title: str, **kwargs: object) -> object:
            from downstream.downloader.core.remote_service import make_remote_service

            return make_remote_service(ctx, server_name, tag, title, {"service_params": kwargs})

        if cli_params:
            for param in cli_params:
                if param.get("kind") == "option":
                    opts = param.get("opts", [f"--{param['name']}"])
                    opts = [*opts, *(f" /{s}" for s in param.get("secondary_opts") or [])]
                    kwargs: dict = {}
                    if param.get("is_flag"):
                        kwargs["is_flag"] = True
                        kwargs["default"] = param.get("default", False)
                    else:
                        kwargs["default"] = param.get("default")
                        choices = param.get("choices")
                        kwargs["type"] = click.Choice(choices, case_sensitive=False) if choices else str
                        if param.get("multiple"):
                            kwargs["multiple"] = True
                    if param.get("help"):
                        kwargs["help"] = param["help"]
                    remote_cli = click.option(param["name"], *opts, **kwargs)(remote_cli)

        return remote_cli

    @staticmethod
    def make_import_command(tag: str, ctx: click.Context) -> click.Command:
        """Make a synthetic command that yields an ImportService from an export JSON.

        Mirrors how downstream wires remote services, so dl.py's result() runs unchanged.
        """

        @click.command(name=tag, short_help="Reconstruct a download from an export JSON.")
        @click.argument("title", type=str, required=False, default="")
        @click.pass_context
        def import_cli(ctx: click.Context, title: str, **kwargs: object) -> object:
            from downstream.downloader.core.import_service import ImportService

            import_file = ctx.params.get("import_file") or (
                ctx.parent.params.get("import_file") if ctx.parent else None
            )
            return ImportService(ctx, tag, title, import_file)

        return import_cli

    @staticmethod
    def get_tags() -> list[str]:
        """Returns a list of service tags from all available Services."""
        return [x.parent.stem for x in SERVICES]

    @staticmethod
    def get_path(name: str) -> Path:
        """Get the directory path of a command."""
        tag = Services.get_tag(name)

        for service in SERVICES:
            if service.parent.stem == tag:
                return service.parent
        raise KeyError(f"There is no Service added by the Tag '{name}'")

    @staticmethod
    def get_tag(value: str) -> str:
        """
        Get the Service Tag (the name of the service's directory, not one of its aliases) by an Alias.
        Input value can be of any case-sensitivity, and so can the alias it matches.
        A real tag always wins over an alias: services do declare aliases that collide with another service's tag.
        This method returns the original input value if it does not match a service tag.
        """
        value_lower = value.lower()
        paths = list(SERVICES)
        tags = [path.parent.stem for path in paths]

        for tag in tags:
            if value_lower == tag.lower():
                return tag

        for path, tag in zip(paths, tags, strict=True):
            if tag not in ALIASES:
                aliases = _extract_aliases_from_source(path, tag)
                if isinstance(aliases, tuple) and not any(value_lower == alias.lower() for alias in aliases):
                    continue
                # Confirm a static hit before letting a broken plugin claim an alias.
                ensure_loaded(tag)
            if any(value_lower == alias.lower() for alias in ALIASES.get(tag, ())):
                return tag

        return value

    @staticmethod
    def load(tag: str) -> type[Service]:
        """Load a Service module by Service tag."""
        module = ensure_loaded(tag)
        if module:
            return module

        raise KeyError(f"There is no Service added by the Tag '{tag}'")

    @staticmethod
    def get_vault_tag(name: str) -> str:
        """Find the key-vault namespace tag for a service.

        Returns the service's VAULT_TAG override when set, otherwise its own tag.
        Falls back to the resolved tag for non-local services (remote/import).
        """
        tag = Services.get_tag(name)
        try:
            service = Services.load(tag)
        except KeyError:
            return tag
        return getattr(service, "VAULT_TAG", None) or tag


__all__ = ("CandidateServiceMetadata", "Services")
