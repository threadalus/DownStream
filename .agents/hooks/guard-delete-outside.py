#!/usr/bin/env python3
"""PreToolUse(Bash) guard: never delete files outside the project, temp, or task scratch.

Denies `rm`, `rmdir`, `unlink`, `find ... -delete` / `find ... -exec rm`, and `git clean`
when a target resolves outside $CLAUDE_PROJECT_DIR, and always when it is `/` or the home
directory itself. Paths are resolved against the hook's `cwd`, honouring `cd X &&`; `~`,
`$HOME` and other set variables are expanded the way the shell would. A word whose value
cannot be known before it runs (a `$(...)`, or a variable assigned earlier in the same
command) is allowed: the guard catches the literal mistakes, not every possible one.

Temp roots stay deletable inside (not the roots themselves): /tmp, /private/tmp,
/var/folders and $TMPDIR. Canonical agent task scratch stays deletable for entries
strictly inside a tool bucket (`$HOME/Metisary/Enviroment/scratch/<tool>/<entry>`, or
`$AGENT_SCRATCH_ROOT/<tool>/<entry>` when set and the configured root is a dedicated
`scratch` directory). The scratch root and each `<tool>` bucket stay blocked.
Scratch deletes also reject glob/brace operands, `find` symlink-following, and
`find -exec rm` targets outside that entry. `git clean` is denied only when it
would run in a directory outside the project.

Its own errors never block a tool call: anything unexpected exits 0 with no output.
"""
import json
import os
import re
import sys

RM_CMDS = {"rm", "rmdir", "unlink", "trash"}
TEMP_ROOTS = ["/tmp", "/private/tmp", "/var/folders", "/private/var/folders"]
SCRATCH_HOME_PARTS = ("Metisary", "Enviroment", "scratch")
FIND_FOLLOW_FLAGS = {"-L", "-H", "-follow"}
GLOB_META = re.compile(r"[*?\[]")
PARAM_EXPANSION = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")


def segments(command):
    """Split a shell command into simple-command token lists. Quotes are honoured; nothing runs."""
    out, tokens, cur, has, quote = [], [], "", False, None
    i = 0

    def push_token():
        nonlocal cur, has
        if has:
            tokens.append(cur)
        cur, has = "", False

    while i < len(command):
        c = command[i]
        if quote:
            if c == quote:
                quote = None
            elif c == "\\" and quote == '"' and i + 1 < len(command):
                i += 1
                cur += command[i]
            else:
                if c == "$" and quote == "'":
                    cur += "\0"  # single-quoted $ is literal; mark it so expand() leaves it
                else:
                    cur += c
        elif c in "'\"":
            quote, has = c, True
        elif c == "\\" and i + 1 < len(command):
            i += 1
            cur += command[i]
            has = True
        elif c in " \t":
            push_token()
        elif c in ";\n|&()":
            push_token()
            if tokens:
                out.append(tokens)
            tokens = []
        else:
            cur += c
            has = True
        i += 1
    push_token()
    if tokens:
        out.append(tokens)
    return out


def _shell_brace_expansion(word):
    """True when word still contains a brace form Bash would expand."""
    if not word:
        return False
    s = PARAM_EXPANSION.sub("", word)
    i, n = 0, len(s)
    while i < n:
        if s[i] != "{":
            i += 1
            continue
        depth, j, expandable = 1, i + 1, False
        while j < n and depth:
            if s[j] == "{":
                depth += 1
            elif s[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            elif depth == 1 and (s[j] == "," or s.startswith("..", j)):
                expandable = True
            j += 1
        if depth or expandable:
            return True
        i = j + 1
    return False


def expand(word, env, local):
    """Expand ~ and $VAR like the shell. None when the value cannot be known before it runs."""
    if "$(" in word or "`" in word:
        return None
    s = re.sub(r"^~(?=/|$)", lambda m: env.get("HOME", "~"), word)
    unknowable = []

    def var(m):
        name = m.group(1) or m.group(2)
        if name in local:
            unknowable.append(name)
        return env.get(name, "")

    s = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", var, s)
    if unknowable:
        return None
    return s.replace("\0", "$")


def under(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _dedicated_scratch_root(root, env):
    """True when root is a dedicated scratch directory, not /, $HOME, or another broad path."""
    home = os.path.normpath(env["HOME"]) if env.get("HOME") else None
    forms = {os.path.normpath(root), os.path.realpath(root)}
    for form in forms:
        trimmed = form.rstrip(os.sep) or os.sep
        if trimmed == os.sep or (home and trimmed == home):
            return False
        if home and under(home, trimmed):
            return False
        if trimmed in {os.path.normpath(t) for t in TEMP_ROOTS}:
            return False
        if os.path.basename(trimmed) != "scratch":
            return False
        if len([part for part in trimmed.split(os.sep) if part]) < 3:
            return False
    return True


def scratch_roots(env):
    """Canonical task-scratch roots: $HOME/.../scratch, plus AGENT_SCRATCH_ROOT when set."""
    roots = []
    home = env.get("HOME")
    if home:
        roots.append(os.path.normpath(os.path.join(home, *SCRATCH_HOME_PARTS)))
    extra = env.get("AGENT_SCRATCH_ROOT")
    if extra:
        extra = os.path.normpath(extra)
        if extra not in roots and _dedicated_scratch_root(extra, env):
            roots.append(extra)
    return roots


def _root_forms(root):
    return {os.path.normpath(root), os.path.realpath(root)}


def _rel_under(path, root):
    """Path parts under root, () when path is root, or None when path is outside root."""
    for candidate in _root_forms(root):
        if path == candidate:
            return ()
        if under(path, candidate):
            rel = os.path.relpath(path, candidate)
            parts = tuple(part for part in rel.split(os.sep) if part not in ("", "."))
            if parts and parts[0] != "..":
                return parts
    return None


def _path_forms(path):
    raw = path
    lexical = os.path.normpath(path)
    physical = os.path.realpath(path)
    parent = os.path.dirname(path) or os.sep
    return {
        raw,
        lexical,
        physical,
        os.path.join(os.path.realpath(parent), os.path.basename(path.rstrip(os.sep) or path)),
    }


def _lexical_tool(path, root):
    """Tool bucket named by a path that sits under root before symlink resolution."""
    for candidate in _root_forms(root):
        prefix = candidate.rstrip(os.sep) + os.sep
        if path == candidate:
            return ""
        if path.startswith(prefix):
            tool = path[len(prefix):].split(os.sep, 1)[0]
            if tool and tool not in (".", ".."):
                return tool
    return None


def scratch_status(path, env):
    """'allow' for a task-scratch entry, 'deny' for the scratch/tool roots or an escape, else None."""
    forms = _path_forms(path)
    physical = os.path.realpath(path)
    saw_scratch = False
    lexical_tools = set()
    lexical_forms = {path, os.path.normpath(path)}
    for form in forms:
        for root in scratch_roots(env):
            if form in lexical_forms:
                tool = _lexical_tool(form, root)
                if tool:
                    lexical_tools.add(os.path.realpath(os.path.join(root, tool)))
            parts = _rel_under(form, root)
            if parts is None:
                if any(form == candidate or form.startswith(candidate.rstrip(os.sep) + os.sep) for candidate in _root_forms(root)):
                    saw_scratch = True
                continue
            saw_scratch = True
            if len(parts) < 2:
                return "deny"
    if not saw_scratch:
        return None
    resolved_ok = False
    resolved_tools = set()
    for root in scratch_roots(env):
        parts = _rel_under(physical, root)
        if parts is not None and len(parts) >= 2:
            resolved_ok = True
            resolved_tools.add(os.path.realpath(os.path.join(root, parts[0])))
    if not resolved_ok:
        return "deny"
    if lexical_tools and resolved_tools and not lexical_tools & resolved_tools:
        return "deny"
    return "allow"


def verdict(path, project, env):
    """None when the deletion target is fine, else why it is not."""
    home = os.path.normpath(env.get("HOME", "")) if env.get("HOME") else None
    lexical = os.path.normpath(path)
    physical = os.path.realpath(path)
    forms = {
        path,
        lexical,
        physical,
        os.path.join(os.path.realpath(os.path.dirname(path) or os.sep), os.path.basename(path.rstrip(os.sep) or path)),
    }
    if any(p == os.sep for p in forms) or (home and any(os.path.normpath(p) == home or p == home for p in forms)):
        return "is the filesystem root or your home directory"
    scratch = scratch_status(path, env)
    if scratch == "deny":
        return "is a task scratch root, tool bucket, or a path that escapes task scratch"
    roots = {project, os.path.realpath(project)}
    if any(under(p, r) for p in (lexical, physical) for r in roots):
        return None
    if scratch == "allow":
        return None
    temps = TEMP_ROOTS + ([os.path.normpath(env["TMPDIR"])] if env.get("TMPDIR") else [])
    if any(under(p, t) and p.rstrip(os.sep) != t.rstrip(os.sep) for p in (lexical, physical) for t in temps):
        return None
    return "is outside the project (%s)" % project


def targets(command, cwd, env):
    """[(command_name, raw_word, resolved_or_None)] for every deletion target."""
    found, d, local = [], cwd, set()
    for tokens in segments(command):
        while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
            local.add(tokens[0].split("=", 1)[0])
            tokens = tokens[1:]
        while tokens and tokens[0] in ("sudo", "command", "nice", "time", "xargs"):
            tokens = tokens[1:]
        if tokens and tokens[0] in ("export", "local", "read", "for"):
            local.update(re.sub(r"=.*", "", t) for t in tokens[1:] if re.match(r"^[A-Za-z_]", t))
            continue
        if not tokens:
            continue
        cmd, args = os.path.basename(tokens[0]), tokens[1:]
        if cmd == "cd":
            target = expand(args[0], env, local) if args else env.get("HOME")
            d = os.path.normpath(os.path.join(d, target)) if target else d
            continue

        def resolve(word, base=None):
            ex = expand(word, env, local)
            if ex is None or ex == "":
                return None
            return os.path.join(base or d, ex)

        if cmd in RM_CMDS:
            words, end = [], False
            for a in args:
                if not end and a == "--":
                    end = True
                elif end or not a.startswith("-") or a == "-":
                    words.append(a)
            for w in words:
                found.append((cmd, w, resolve(w)))
        elif cmd == "find":
            deleting = "-delete" in args or any(
                a in ("-exec", "-execdir", "-ok", "-okdir")
                and i + 1 < len(args)
                and os.path.basename(args[i + 1]) in RM_CMDS
                for i, a in enumerate(args)
            )
            if deleting:
                i = 0
                while i < len(args) and (args[i] in FIND_FOLLOW_FLAGS or args[i] in ("-P",)):
                    i += 1
                while i < len(args):
                    w = args[i]
                    if w.startswith("-") or w in ("!", "(", ")"):
                        break
                    found.append(("find", w, resolve(w)))
                    i += 1
                j = 0
                while j < len(args):
                    if args[j] in ("-exec", "-execdir", "-ok", "-okdir") and j + 1 < len(args):
                        if os.path.basename(args[j + 1]) in RM_CMDS:
                            k = j + 2
                            while k < len(args) and args[k] not in (";", "+"):
                                target = args[k]
                                if target != "{}" and (target == "-" or not target.startswith("-")):
                                    found.append(("find", target, resolve(target)))
                                k += 1
                            j = k
                    j += 1
        elif cmd == "git":
            git_dir, i = d, 0
            while i < len(args) and args[i].startswith("-"):
                if args[i] == "-C" and i + 1 < len(args):
                    git_dir = resolve(args[i + 1]) or git_dir
                    i += 2
                elif args[i] in ("-c", "--git-dir", "--work-tree"):
                    i += 2
                else:
                    i += 1
            if i < len(args) and args[i] == "clean":
                found.append(("git clean", git_dir, git_dir))
    return found


def check(command, cwd, project, env):
    """None when allowed, else the deny reason."""
    if not re.search(r"\b(rm|rmdir|unlink|trash|find|clean)\b", command):
        return None
    follow_find = bool(re.search(r"\bfind\b", command) and re.search(r"(^|[\s])(-L|-H|-follow)([\s]|$)", command))
    for cmd, raw, resolved in targets(command, cwd, env):
        if resolved is None:
            continue
        why = None
        scratch = scratch_status(resolved, env)
        if scratch in ("allow", "deny") and (
            (raw and GLOB_META.search(raw)) or _shell_brace_expansion(raw)
        ):
            why = "uses an unexpanded glob or brace in a task scratch path"
        elif follow_find and cmd == "find" and scratch == "allow":
            why = "follows symlinks while deleting from task scratch"
        else:
            why = verdict(resolved, project, env)
        if why:
            shown = os.path.normpath(resolved)
            return (
                'Blocked: %s target "%s" resolves to %s, which %s.\n'
                "Deleting outside the project is never part of a task here. Delete inside the repo, "
                "a temp dir under /tmp or $TMPDIR, or a canonical task scratch entry under "
                "~/Metisary/Enviroment/scratch/<tool>/ (or $AGENT_SCRATCH_ROOT/<tool>/), "
                "or ask the user to run it themselves."
                % (cmd, raw, shown, why)
            )
    return None


def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        command = (payload.get("tool_input") or {}).get("command")
        if not isinstance(command, str):
            return
        cwd = payload.get("cwd") or os.getcwd()
        project = os.path.normpath(os.environ.get("CLAUDE_PROJECT_DIR") or cwd)
        reason = check(command, cwd, project, dict(os.environ))
        if reason:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                     "permissionDecision": "deny",
                                                     "permissionDecisionReason": reason}}))
    except Exception:
        pass  # a broken guard must never block unrelated work


if __name__ == "__main__":
    main()
