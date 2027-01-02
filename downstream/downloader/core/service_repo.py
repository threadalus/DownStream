from __future__ import annotations

import configparser
import ctypes
import errno
import hashlib
import logging
import os
import re
import shutil
import stat
import struct
import subprocess  # nosec B404 - git/lsof are resolved via binaries/which, args are composed locally
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from downstream.downloader.core import binaries
from downstream.downloader.core.utils.atomic_io import exclusive_file_lock, in_process_file_lock, lock_fd
from downstream.downloader.core.utils.redact import no_credentials, redact_text

log = logging.getLogger("services")


class DirtyServiceRepo(Exception):
    """A clone has uncommitted or unpushed local changes. downstream refuses to refresh it, to protect them."""

    def __init__(self, path: Path, name: str) -> None:
        self.path = path  # never print it: the folder is named after the address, which can hold a password
        super().__init__(f"service repo {name} has local changes")


class _RefreshLockError(OSError):
    def __str__(self) -> str:
        return (
            "DownStream could not lock the service repo for refresh. "
            "Check write access to the services folder and try again."
        )


DEFAULT_TTL = 24 * 60 * 60  # refresh at most once a day (mirrors UpdateChecker)
STAMP_SUFFIX = ".fetch"  # last-fetch unix time, kept beside (not inside) the clone
GIT_LOCAL_TIMEOUT = 30.0
GIT_NETWORK_TIMEOUT = 120.0
STAGING_PREFIX = ".staging-"
RECOVERY_PREFIX = ".recovered-"
PUBLISH_LOCK = ".service-clones.lock"


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "DIR",
        "WORK_TREE",
        "COMMON_DIR",
        "INDEX_FILE",
        "OBJECT_DIRECTORY",
        "SHALLOW_FILE",
        "NAMESPACE",
        "QUARANTINE_PATH",
        "ALTERNATE_OBJECT_DIRECTORIES",
    ):
        env.pop(f"GIT_{key}", None)
    # A parent Git command exports its -c settings to subprocesses, including core.worktree.
    for key in tuple(env):
        if key in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS") or key.startswith(
            ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
        ):
            del env[key]
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git_ceiling(dest: Path) -> str | None:
    """Only allow a local .git directory. An explicit GIT_DIR would bypass Git's ownership check."""
    metadata = dest / ".git"
    if dest.is_symlink() or metadata.is_symlink() or not metadata.is_dir() or (metadata / "commondir").exists():
        return None
    if sys.platform != "darwin":
        return str(dest.resolve().parent)
    # Git compares the ceiling byte for byte with getcwd(). APFS preserves the caller's spelling in resolve().
    import fcntl

    fd = os.open(dest, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        path = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
        return os.path.dirname(os.fsdecode(path.partition(b"\0")[0]))
    finally:
        os.close(fd)


def _run_git(
    args: list[str],
    *,
    timeout: float = GIT_LOCAL_TIMEOUT,
    check: bool = False,
    input: bytes | None = None,
    workspace_fd: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    env = _git_env()
    if "--no-overwrite-ignore" in args or args[3:4] == ["reset"]:
        env["LC_ALL"] = "C"  # promotion reads Git's checkout and reset diagnostics
    if "-C" in args[1:3]:
        dest = Path(args[args.index("-C", 1) + 1])
        try:
            ceiling = _git_ceiling(dest)
        except OSError:
            ceiling = None
        if not ceiling:
            refused = subprocess.CompletedProcess(args, 128, b"", b"Git cannot isolate this service repo")
            if check:
                refused.check_returncode()
            return refused
        # If .git is incomplete, Git can otherwise use a bare repo at dest with its own commondir.
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.bareRepository", GIT_CONFIG_VALUE_0="explicit")
        env["GIT_CEILING_DIRECTORIES"] = ceiling
        env["GIT_WORK_TREE"] = "."
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "timeout": timeout,
        "env": env,
    }
    if workspace_fd is not None and os.name == "posix":
        # If only DownStream dies, Git still owns its workspace until the clone exits.
        kwargs["pass_fds"] = (workspace_fd,)
    if check:
        kwargs["check"] = True
    if input is not None:
        kwargs["input"] = input
    with ExitStack() as cleanup:
        ceiling = env.get("GIT_CEILING_DIRECTORIES", "")
        if "-C" in args[1:3] and os.pathsep in ceiling:
            # Git resolves symlinks after splitting the path list, so a colon stays inside one path.
            alias = Path(cleanup.enter_context(tempfile.TemporaryDirectory())) / "parent"
            if os.pathsep in str(alias):
                raise OSError(errno.EINVAL, "Cannot isolate service repo")
            alias.symlink_to(ceiling, target_is_directory=True)
            env["GIT_CEILING_DIRECTORIES"] = str(alias)
        if workspace_fd is not None and sys.platform == "win32":
            import msvcrt

            # The marker cannot be deleted while Git holds this duplicate, even after its parent dies.
            inherited = os.dup(workspace_fd)
            cleanup.callback(os.close, inherited)
            os.set_inheritable(inherited, True)
            startup = subprocess.STARTUPINFO()
            startup.lpAttributeList = {"handle_list": [msvcrt.get_osfhandle(inherited)]}
            kwargs["startupinfo"] = startup
        return subprocess.run(args, **kwargs)  # nosec B603


def stamp_for(dest: Path) -> Path:
    """Fetch-timestamp file path, kept OUTSIDE the clone so it never shows up in `git status`."""
    return dest.parent / f"{dest.name}{STAMP_SUFFIX}"


SHORTHAND_RE = re.compile(r"^[\w.-]+/[\w.-]+$")

# What stands between `://` and an `@` that ends the credentials of an address, so never starts a branch: no path,
# or a `user:password` whose password holds a / ? or #, which can't be a host and its port.
CREDENTIALS_RE = re.compile(r"[^/?#]*|[^/?#@\[]*:\d*[^\d/?#@][^/?#@]*[/?#][^@]*")

# The whole of an address whose host, owner and repo can't be part of a password. Git, parse_spec() and the redaction
# each split an odd address in a different place, so don't widen this to print more of them: a branch with a / can be
# the host and path after a password that holds a / or an @. One with a . can only be a host without a path, and Git
# reads the host before the first /, so that address never worked.
KNOWN_ADDRESS_RE = re.compile(
    r"(?:(?:https?|ssh)://(?:(?P<user>[\w.~%+-]+)(?::(?P<password>[\w.~%+-]*))?@)?(?P<host>[\w.-]+)(?::\d+)?/"
    r"|git@(?P<scp_host>[\w.-]+):|)"
    r"(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?(?:@[\w.-]+)?",
    re.ASCII,
)

# Two more addresses whose clone's folder is named after the host, owner and repo only, so its name can be printed, but
# not the address: any password without a / ? # or \, and a shorthand with any branch that can't be a host and a path.
PLAIN_FOLDER_RE = re.compile(
    r"(?:https?|ssh)://[^/?#\\\s]*@[\w.-]+(?::\d+)?/[\w.-]+/[\w.-]+(?:@[\w.-]+)?"
    r"|[\w.-]+/[\w.-]+@(?:[^/:\s]*|[^/.:\s]+/[^/:\s]+(?<!\.git))",
    re.ASCII,
)
HIDDEN_ADDRESS = "(address hidden)"
HIDDEN_ERROR = "Git's message is hidden, because it can repeat a password in the address. Run Git yourself to see it"
FOLDER_PATH_RE = re.compile(r"(?<![\w.:/-])[\\/]|\b[A-Za-z]:[\\/]|_repos[\\/]")  # an absolute path, or one to a clone

JUNK_GLOBS = ("**/__pycache__/**", "**/*.pyc", "**/*.pyo", "**/.DS_Store")
JUNK = tuple(f":(glob){g}" for g in JUNK_GLOBS)
NOT_JUNK = (".", *(f":(exclude,glob){g}" for g in JUNK_GLOBS))


def discard_junk_workdir(dest: Path) -> None:
    """Restore tracked bytecode the import rewrote and delete untracked ``__pycache__`` files, so
    neither can block ``git pull --ff-only``. It never touches compiled ``.so``/``.pyd`` modules."""
    git = str(binaries.Git)
    try:
        _run_git([git, "-C", str(dest), "clean", "-fdqx", "--", JUNK[0]])
        changed = _run_git([git, "-C", str(dest), "diff", "--name-only", "-z", "--", *JUNK])
        if not changed.stdout:
            return
        _run_git(
            [git, "--literal-pathspecs", "-C", str(dest), "checkout", "--pathspec-from-file=-", "--pathspec-file-nul"],
            input=changed.stdout,
        )
    except subprocess.TimeoutExpired:
        log.warning("timed out cleaning bytecode in service repo %s", clone_name(dest))


def is_repo_spec(value: object) -> bool:
    """True if value is a git repo spec (URL or owner/repo shorthand), not a local path."""
    if not isinstance(value, str):
        return False
    if value.startswith(("http://", "https://", "ssh://", "git@")) or value.endswith(".git"):
        return True
    # owner/repo shorthand, but only if there's no local dir by that name (paths win)
    base = value.split("@", 1)[0]
    if not SHORTHAND_RE.match(base):
        return False
    try:
        Path(value).expanduser().stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        from downstream.downloader.core import config as config_module

        current = getattr(config_module, "config", None)
        return current is not None and value in current.directories.services
    return False


def parse_spec(spec: str) -> tuple[str, str | None, str]:
    """Return (clone_url, branch, dest_name). This function honours `@branch` for http/shorthand, not for ssh."""
    is_ssh = spec.startswith(("git@", "ssh://"))
    branch: str | None = None
    url = spec
    if not is_ssh and "@" in spec:
        before, after = spec.rsplit("@", 1)
        scheme, sep, rest = before.partition("://")
        if not sep or scheme == "file" or not CREDENTIALS_RE.fullmatch(rest):
            url, branch = before, after
    if SHORTHAND_RE.match(url) and not url.startswith(("http", "ssh", "git@")):
        url = f"https://github.com/{url}"
    return url, branch, slug(url)


_PIN_CONFLICT = (
    "DownStream found conflicting entries for one service repo. "
    "Keep only one address and branch or tag for that repo in directories.services, then try again."
)
_WRONG_CHECKOUT = (
    "DownStream could not match the service repo to directories.services. "
    "If you switched to a branch, tag or different address, move the clone folder aside "
    "and reload the configuration or restart DownStream. "
    "Keep the old folder until you have saved your work."
)
_UNCHECKED_CHECKOUT = (
    "DownStream could not check the service repo. Using the existing copy. Check Git and folder access."
)


def _repo_address(url: str) -> str:
    return re.sub(r"^(https?://|ssh://)[^/]*@", r"\1", url).removesuffix(".git")


def _default_branch(dest: Path) -> str | None:
    ref = "refs/remotes/origin/HEAD"
    try:
        if binaries.Git:
            result = _run_git([str(binaries.Git), "-C", str(dest), "symbolic-ref", "-q", ref])
            if result.returncode == 1:
                return ""  # Git omitted the default ref for a single named branch
            result.check_returncode()
            target = result.stdout
        else:
            target = (dest / ".git" / ref).read_bytes().removeprefix(b"ref: ")
        return os.fsdecode(target.strip()).removeprefix("refs/remotes/origin/")
    except FileNotFoundError:
        return ""
    except (OSError, subprocess.SubprocessError):
        return None


def _repo_specs(entries: Any, *, data_dir: Path | None = None) -> dict[str, str | None]:
    """Map clone folder to spec. None means two entries disagree about the checkout."""
    specs: dict[str, str | None] = {}
    for entry in entries if isinstance(entries, (list, tuple)) else [entries]:
        if isinstance(entry, str) and is_repo_spec(entry):
            url, pin, name = parse_spec(entry)
            previous = specs.setdefault(name, entry)
            if not previous:
                continue
            prior_url, prior_pin, _ = parse_spec(previous)
            if _repo_address(prior_url) != _repo_address(url):
                specs[name] = None
            elif pin != prior_pin:
                dest = repos_base(entries, data_dir=data_dir) / name
                default = None if pin and prior_pin else _default_branch(dest)
                # Without a recorded default, each entry is checked against the clone on its own.
                if (pin and prior_pin) or (default and default != (pin or prior_pin)):
                    specs[name] = None
    return specs


def _conflicting_pins(name: str) -> bool:
    from downstream.downloader.core.config import config

    if _repo_specs(config.directories.services).get(name, "") is None:
        log.error(_PIN_CONFLICT)
        return True
    return False


def _offline_tags(metadata: Path, current: bytes) -> set[str]:
    """Find local tags at a detached HEAD when Git is unavailable, even after a tag switch."""
    root = metadata / "refs/tags"
    loose = {
        path.relative_to(root).as_posix(): path.read_bytes().strip()
        for path in root.rglob("*")
        if not path.is_symlink() and path.is_file()
    }
    tags = {name for name, revision in loose.items() if revision == current}
    if (metadata / "packed-refs").is_file():
        lines = (metadata / "packed-refs").read_bytes().splitlines()
        for i, line in enumerate(lines):
            revision, _, name = line.partition(b" refs/tags/")
            if name and os.fsdecode(name) not in loose:
                if revision == current or lines[i + 1 : i + 2] == [b"^" + current]:
                    tags.add(os.fsdecode(name))
    return tags


def _matches_checkout(dest: Path, spec: str, *, fetching_tag: bool = False) -> bool | None:
    """True for a match, False for a different checkout, None when Git cannot tell."""
    url, pin, _ = parse_spec(spec)
    metadata = dest / ".git"

    def read(*args: str) -> str:
        result = _run_git([str(binaries.Git), "-C", str(dest), *args], check=True)
        return os.fsdecode(result.stdout.rstrip(b"\n"))

    try:
        if not (metadata / "HEAD").is_file():
            return True  # a plain service folder has no checkout to compare
        if binaries.Git:
            origin = read("config", "--local", "--get-all", "remote.origin.url")
            ref = read("config", "--local", "--get-all", "remote.origin.fetch")
            branch = read("branch", "--show-current")
        else:
            settings = configparser.RawConfigParser()
            settings.read(metadata / "config", encoding="utf-8")
            origin = settings.get('remote "origin"', "url")
            ref = settings.get('remote "origin"', "fetch")
            current = (metadata / "HEAD").read_bytes().strip()
            branch = os.fsdecode(current.removeprefix(b"ref: refs/heads/")) if current.startswith(b"ref:") else ""
        if _repo_address(origin) != _repo_address(url) or "\n" in ref:
            return False
        source = ref.removeprefix("+").partition(":")[0]
        if source.startswith("refs/tags/"):
            if not pin or branch:
                return False
            if fetching_tag:
                return True
            if not binaries.Git:
                return pin in _offline_tags(metadata, current)
            tags = read("tag", "--points-at", "HEAD").splitlines()
            moves = read("log", "-g", "--format=%gs", "HEAD")
            named = _last_named_tag(moves, tags)
            if pin in tags or pin == named:
                return True
            if not named and source == f"refs/tags/{pin}":
                return True if moves or not tags else None  # without a reflog, HEAD may be on another tag
            return False if tags or named else None
        if not pin:
            pin = _default_branch(dest)
            if pin is None:
                return None
        if source not in ("refs/heads/*", f"refs/heads/{pin}"):
            return False
        if not branch:
            return True
        if not binaries.Git:
            section = f'branch "{branch}"'
            return (
                settings.get(section, "remote", fallback="") == "origin"
                and settings.get(section, "merge", fallback="") == f"refs/heads/{pin}"
            )
        if tracked := upstream_ref(dest):
            return tracked == f"refs/remotes/origin/{pin}"
        merge = _run_git([str(binaries.Git), "-C", str(dest), "config", "--local", "--get", f"branch.{branch}.merge"])
        return False if merge.returncode == 1 else None
    except configparser.DuplicateOptionError:
        return False
    except (OSError, configparser.Error, UnicodeError, subprocess.SubprocessError):
        return None


def _last_named_tag(moves: str, tags: list[str]) -> str | None:
    """The tag a refresh last moved HEAD to by name, as an interrupted or refused update can leave that tag elsewhere.
    ``moves`` is HEAD's reflog, newest first, and ``tags`` the ones at HEAD. None means HEAD still follows the tag the
    clone was made with."""
    for move in moves.splitlines():
        by_hand = re.fullmatch(r"(?:checkout: moving from .+ to|reset: moving to) (.+)", move)
        if by_hand and by_hand[1] in tags:
            return by_hand[1]
        if named := re.fullmatch(r"(?:reset: moving to|pull .*) refs/tags/(.+?)(?:: Fast-forward)?", move):
            return named[1]
        if move.startswith("pull") and move.endswith("Fast-forward"):
            return None  # older versions always pulled the tag the clone was made with
    return None


def slug(url: str) -> str:
    """Filesystem-safe clone dir name from a repo URL, host included so same owner/repo on
    different hosts do not collide, e.g. github.com__owner__repo."""
    cleaned = re.sub(r"^[a-z]+://", "", url).split("@")[-1].replace(":", "/")
    cleaned = re.sub(r"\.git$", "", cleaned)
    return "__".join(p for p in cleaned.split("/") if p)


def _valid_clone_name(name: str, spec: str) -> bool:
    if name.casefold() not in ("", ".", "..", ".git") and Path(name).name == name:
        return True
    log.error("Invalid service repo %s. Check its address in directories.services.", shown_address(spec))
    return False


def shown_address(spec: str) -> str:
    """``host/owner/repo`` for a message, or ``HIDDEN_ADDRESS`` for any address that could hold a password elsewhere."""
    known = KNOWN_ADDRESS_RE.fullmatch(spec)
    if not known:
        return HIDDEN_ADDRESS
    return f"{known['host'] or known['scp_host'] or 'github.com'}/{known['owner']}/{known['repo']}"


def configured_address(dest: Path) -> str:
    """The entry of ``directories.services`` that the clone at ``dest`` belongs to, or "" when none does."""
    from downstream.downloader.core.config import config  # lazy: avoid config <-> service_repo import cycle

    entries = config.directories.services
    for entry in entries if isinstance(entries, (list, tuple)) else [entries]:
        if isinstance(entry, str) and is_repo_spec(entry) and parse_spec(entry)[2] == dest.name:
            return entry
    return ""


def clone_addresses(dest: Path) -> list[str]:
    """Every address Git can repeat for the clone at ``dest``: the configured one, then those in the clone's config."""
    try:
        listed = _run_git([str(binaries.Git), "-C", str(dest), "remote", "-v"]).stdout
    except (OSError, subprocess.TimeoutExpired):
        listed = b""
    addresses = {"origin": ""}
    for line in listed.decode(errors="replace").splitlines():
        if not line.endswith(" (push)"):
            # a line this can't read, such as half of an address with a line break, gives an unknown address
            remote, _, address = line.partition("\t")
            addresses[remote] = re.sub(r" \(fetch\)( \[.*\])?$", "", address)
    configured = configured_address(dest)
    return [*([configured] if configured else []), *addresses.values()]


def clone_name(dest: Path) -> str:
    """The name to print for the clone at ``dest``, whose folder name can hold a password."""
    return shown_address(clone_addresses(dest)[0])


def may_name_folder(text: str, dest: Path, address: str) -> bool:
    """True if ``text`` can hold the folder name of the clone at ``dest``, or a part of it that could be a password.

    ``address`` is the one the folder is named after. A whole name, however it is escaped, has every word of the folder
    in it. One long word is enough when the text has a path, or when the name has a character that no plain one has.
    """
    plain = KNOWN_ADDRESS_RE.fullmatch(address) or PLAIN_FOLDER_RE.fullmatch(address)
    if plain and parse_spec(address)[2] == dest.name:
        return False
    name, said = (f"{part} {unquote(part)}".lower() for part in (dest.name, text))
    words = re.findall(r"[a-z0-9]+", name)
    if all(word in said for word in words):
        return True
    likely = re.search(r"[^\w.-]", dest.name, re.ASCII) or "__" in text or FOLDER_PATH_RE.search(text)
    words += re.findall(r"[^\W_]+", name)  # with the letters of other alphabets
    return bool(likely) and any(len(word) > 3 and word in said for word in words)


@contextmanager
def unnamed_folder(spec: str | None) -> Iterator[None]:
    """Keep the path out of a disk error on the clone of ``spec``, or leave the error alone for None, a plain folder."""
    try:
        yield
    except OSError as e:
        if spec is None or e.filename is None:
            raise
        raise OSError(e.errno, f"could not read service repo {shown_address(spec)}: {e.strerror}") from None


def _folder_error_text(repo_or_folder: str | Path, error: OSError) -> str:
    if isinstance(error, _RefreshLockError):
        return str(error)
    source = (
        f"service repo {shown_address(repo_or_folder)}"
        if isinstance(repo_or_folder, str)
        else f"services folder {repo_or_folder}"
    )
    reason = os.strerror(error.errno) if error.errno else "Disk error"
    return f"DownStream could not read {source}: {reason}. Check access to the folder and try again."


def folder_error(entry: str | Path, error: OSError) -> str:
    return no_credentials(_folder_error_text(entry, error))


_FOLDER_ERROR_LOGS: dict[str, str] = {}


def log_folder_error(entry: str | Path, error: OSError) -> str:
    text = _folder_error_text(entry, error)
    log.error("%s", redact_text(text))
    return no_credentials(text)


def log_folder_error_once(entry: str | Path, error: OSError) -> str:
    message = folder_error(entry, error)
    key = str(entry)
    if _FOLDER_ERROR_LOGS.get(key) != message:
        log_folder_error(entry, error)
        _FOLDER_ERROR_LOGS[key] = message
    return message


def pending_folder_error(entry: str | Path) -> str | None:
    return _FOLDER_ERROR_LOGS.get(str(entry))


def has_pending_folder_errors(entries: Any) -> bool:
    entries = entries if isinstance(entries, (list, tuple)) else [entries]
    return any(str(entry) in _FOLDER_ERROR_LOGS for entry in entries)


def clear_folder_error(entry: str | Path) -> None:
    _FOLDER_ERROR_LOGS.pop(str(entry), None)


@dataclass
class ServiceRefreshState:
    """Folder failures and their results for one service refresh operation."""

    folder_errors: dict[str | Path, str] = field(default_factory=dict)
    skipped_tags: set[str] = field(default_factory=set)

    def record_folder_error(self, entry: str | Path, error: OSError | str) -> str:
        if entry not in self.folder_errors:
            self.folder_errors[entry] = error if isinstance(error, str) else log_folder_error(entry, error)
        return self.folder_errors[entry]


def clone_stat(dest: Path, spec: str, *, follow_symlinks: bool = True) -> os.stat_result | None:
    """The clone folder at ``dest``, or None when there is none.

    A folder that can't be checked raises. Taken as missing, it would be cloned over, or its services would vanish.
    """
    with unnamed_folder(spec):
        try:
            return os.stat(dest, follow_symlinks=follow_symlinks)
        except (FileNotFoundError, NotADirectoryError, ValueError):  # ValueError: a null byte in the name
            return None
        except OSError as e:
            if e.errno in (errno.ENAMETOOLONG, errno.EINVAL, errno.ELOOP):  # no folder can be there
                return None
            raise


def _only_empty_dirs(path: Path, *, objects: bool = False) -> bool:
    """Git makes the heads, tags and pack directories before the first fetch."""
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                if not _only_empty_dirs(Path(entry.path), objects=objects):
                    return False
            elif not (objects and entry.name.startswith(("tmp_pack_", "tmp_obj_"))):
                return False
    return True


def _unborn(metadata: Path) -> bool:
    """An interrupted git init or clone. Keep detached HEADs, loose and packed refs and even unreachable commits."""
    with os.scandir(metadata) as files:
        for file in files:
            name = file.name.casefold()
            if name in ("reftable", "commondir", "worktrees") or name.endswith("_head"):
                return False
            if name in ("head", "packed-refs"):
                if not file.is_file(follow_symlinks=False):
                    return False
                contents = Path(file.path).read_bytes()
                if name == "head" and contents and not contents.startswith(b"ref: refs/"):
                    return False
                if name == "packed-refs" and any(line and not line.startswith(b"#") for line in contents.splitlines()):
                    return False
            if name in ("refs", "logs", "objects"):
                if not file.is_dir(follow_symlinks=False) or not _only_empty_dirs(
                    Path(file.path), objects=name == "objects"
                ):
                    return False
    return True


def _clone_state(dest: Path, spec: str) -> Literal["missing", "empty", "unborn", "present"]:
    """Decide from disk alone. A failed Git command says nothing about local changes."""
    found = clone_stat(dest, spec, follow_symlinks=False)
    if found is None:
        return "missing"
    with unnamed_folder(spec):
        if not stat.S_ISDIR(found.st_mode):
            return "present"
        try:
            with os.scandir(dest) as entries:
                entry = next(entries, None)
                if entry is None:
                    return "empty"
                if entry.name != ".git" or not entry.is_dir(follow_symlinks=False) or next(entries, None):
                    return "present"
            return "unborn" if _unborn(Path(entry.path)) else "present"
        except FileNotFoundError:
            # Another publisher can remove the empty destination or move it aside between stat and scan.
            # Publication rechecks under the lock. A failure inside the same directory is still an error.
            current = clone_stat(dest, spec, follow_symlinks=False)
            if current is not None and os.path.samestat(found, current):
                raise
            return "missing"


def repos_base(service_entries: Any = None, *, data_dir: Path | None = None) -> Path:
    """Where clones live: <first configured override services dir>/_repos, else <data>/services_repos."""
    from downstream.downloader.core.config import Config, config  # lazy: avoid config <-> service_repo import cycle

    builtin = Config._Directories.builtin_services.resolve()
    entries = config.directories.services if service_entries is None else service_entries
    if not isinstance(entries, (list, tuple)):
        entries = [entries]
    for entry in entries:
        if not entry:
            continue
        if not (isinstance(entry, str) and is_repo_spec(entry)):
            candidate = Path(entry).expanduser()
            try:
                if candidate.resolve() == builtin:
                    continue
            except (OSError, RuntimeError):
                pass
            return candidate / "_repos"
    resolved_data = Path(config.directories.data if data_dir is None else data_dir).expanduser()
    return resolved_data / "services_repos"


def resolve_service_repo(spec: str, *, ttl: int = DEFAULT_TTL, force: bool = False) -> Path | None:
    """Find the local clone dir of a repo spec.

    First use clones it. Only a TTL-stale clone touches the network. With ``force=True``
    (``services_repo_force``) the refresh hard-resets the clone to upstream and discards local
    changes. Discovery keeps using the existing clone if the refresh fails.
    Without force the refresh fast-forwards, and a dirty clone raises ``DirtyServiceRepo``
    so the automated dl/search path can warn and exit instead of clobbering in-progress edits.
    Manual ``refresh-services`` uses ``refresh_repo`` and ignores the TTL.
    """
    url, branch, dest_name = parse_spec(spec)
    if not _valid_clone_name(dest_name, spec) or _conflicting_pins(dest_name):
        return None
    dest = repos_base() / dest_name
    stamp = stamp_for(dest)

    if _clone_state(dest, spec) != "present":
        return clone(url, branch, dest, stamp)
    stale = is_stale(stamp, ttl)
    if stale and force and force_sync(dest, stamp, branch, stamp_on_failure=True, spec=spec):
        return dest
    matches = _matches_checkout(dest, spec)
    if matches is None:
        log.warning(_UNCHECKED_CHECKOUT)
        return dest
    if not matches:
        log.error(_WRONG_CHECKOUT)
        return None
    if stale and not force:
        pull(dest, stamp, branch)
    return dest


def _clone_address(url: str, branch: str | None) -> str:
    # Only the full address can tell shown_address whether a slash was part of a password.
    return f"{url}@{branch}" if branch is not None else url


def clone(url: str, branch: str | None, dest: Path, stamp: Path) -> Path | None:
    address = _clone_address(url, branch)
    name = shown_address(address)
    if not binaries.Git:
        log.error("git not found on PATH; cannot fetch service repo %s", name)
        return None
    try:
        shallow_clone(url, branch, dest)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        log.error("failed to clone service repo %s: %s", name, stderr_text(e, dest, address))
        return None
    write_stamp(stamp)
    log.info("cloned service repo %s", name)
    return dest


def _sweep_workspaces(base: Path) -> None:
    """Only reap our private staging dirs whose owner and Git process have both exited."""
    for marker in base.iterdir():
        if not marker.name.startswith(f".lock{STAGING_PREFIX}") or marker.is_symlink() or not marker.is_file():
            continue
        root = base / marker.name.removeprefix(".lock")
        with suppress(OSError):
            with marker.open("r+b") as lock:
                if not lock_fd(lock.fileno(), blocking=False, posix_backend="flock"):
                    continue
                # The name alone cannot identify a directory someone replaced after a crash.
                identity = lock.read(128)
                if not identity.isdigit():
                    continue
                try:
                    found = root.lstat()
                except FileNotFoundError:
                    found = None
                if found is not None and identity != str(found.st_ino).encode():
                    continue
            if found is None:
                marker.unlink()
                continue
            if sys.platform == "win32":
                marker.unlink()  # fails while a surviving Git process holds the handle
            try:
                shutil.rmtree(root)
            except OSError:
                if sys.platform == "win32":
                    with marker.open("xb") as retry:
                        retry.write(identity)
                continue
            marker.unlink(missing_ok=True)


def _forget_workspace(root: Path, marker: Path) -> None:
    """Keep the marker after a partial cleanup so the next download can try again."""
    with suppress(OSError):
        try:
            root.lstat()
        except FileNotFoundError:
            marker.unlink(missing_ok=True)


@contextmanager
def _workspace(base: Path) -> Iterator[tuple[Path, int]]:
    """First downloads and reloads share a staging area on the same filesystem as the live clone."""
    base.mkdir(parents=True, exist_ok=True)
    with ExitStack() as cleanup:
        with exclusive_file_lock(base / PUBLISH_LOCK):
            _sweep_workspaces(base)
            root = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=base))
            marker = base / f".lock{root.name}"
            try:
                lock = marker.open("xb")
            except OSError:
                root.rmdir()
                raise
            cleanup.callback(_forget_workspace, root, marker)
            cleanup.enter_context(lock)
            cleanup.callback(shutil.rmtree, root, ignore_errors=True)
            lock_fd(lock.fileno(), posix_backend="flock")
            lock.write(str(root.stat().st_ino).encode())
            lock.flush()
        yield root, lock.fileno()


def _same_clone(source: Path, dest: Path) -> bool:
    """Only reuse a concurrent download if its source, revision and working tree match."""
    if not (sha := head(source)) or head(dest) != sha:
        return False
    git = str(binaries.Git)
    origin = _run_git([git, "-C", str(dest), "config", "--get", "remote.origin.url"])
    expected = _run_git([git, "-C", str(source), "config", "--get", "remote.origin.url"])
    if origin.returncode or expected.returncode or not origin.stdout or origin.stdout != expected.stdout:
        return False
    changes = _run_git([git, "-C", str(dest), "status", "--porcelain"])
    return changes.returncode == 0 and not changes.stdout


@dataclass(frozen=True)
class _PublishedDir:
    stat: os.stat_result
    birthtime: int | float | None
    exact_ctime: bool


def _publish(source: Path, dest: Path, spec: str) -> _PublishedDir | None:
    """Recheck under the lock in case another download finished or someone added files during validation."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(dest.parent / PUBLISH_LOCK):
        # Git from an interrupted clone may have released its staging lock during this download.
        _sweep_workspaces(dest.parent)
        state = _clone_state(dest, spec)
        if state == "present":
            # Another caller can publish the same checkout during our download. Never undo its work.
            if _same_clone(source, dest) and _matches_checkout(dest, spec) is not False:
                return None
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST))
        source_stat = os.lstat(source)
        source_birthtime = _dir_birthtime(source, source_stat)
        if state == "unborn":
            # Never recursively delete live metadata. Retain the old folder outside the staging
            # sweep, including custom hooks, configuration and writes through open descriptors.
            recovery = Path(tempfile.mkdtemp(prefix=RECOVERY_PREFIX, dir=dest.parent))
            saved = recovery / "original"
            try:
                dest.rename(saved)
                if _clone_state(saved, spec) != "unborn":
                    raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST))
                source.rename(dest)
            except BaseException:
                if saved.exists() and not os.path.lexists(dest):
                    saved.rename(dest)
                with suppress(OSError):
                    recovery.rmdir()
                raise
        else:
            if state == "empty":
                dest.rmdir()  # fails if a file appeared
            source.rename(dest)
        try:
            dest_stat = os.lstat(dest)
        except OSError:
            return _PublishedDir(source_stat, source_birthtime, exact_ctime=False)
        dest_birthtime = _dir_birthtime(dest, dest_stat)
        return _PublishedDir(
            dest_stat,
            dest_birthtime if dest_birthtime is not None else source_birthtime,
            exact_ctime=True,
        )


def shallow_clone(url: str, branch: str | None, dest: Path, workspace_fd: int | None = None) -> None:
    """Download privately. Only a successful clone can appear at the live path."""
    with ExitStack() as cleanup:
        if workspace_fd is None:
            root, workspace_fd = cleanup.enter_context(_workspace(dest.parent))
            target = root / "clone"
        else:
            target = dest  # already inside a reload's private workspace
        target.mkdir()
        args = [str(binaries.Git), "clone", "--depth", "1"]
        if branch:
            args += ["-b", branch]
        args += ["--", url, str(target)]
        _run_git(args, check=True, timeout=GIT_NETWORK_TIMEOUT, workspace_fd=workspace_fd)
        if target != dest:
            _publish(target, dest, _clone_address(url, branch))


def _refresh_lock_path(dest: Path) -> Path:
    return dest.with_name(f".lock-{dest.name}")


@contextmanager
def _refresh_lock(dest: Path) -> Iterator[None]:
    with ExitStack() as stack:
        try:
            stack.enter_context(exclusive_file_lock(_refresh_lock_path(dest)))
        except OSError:
            raise _RefreshLockError from None
        yield


def _require_clean(dest: Path) -> None:
    if is_dirty(dest):
        raise DirtyServiceRepo(dest, clone_name(dest))


def pull(dest: Path, stamp: Path, pin: str | None = None) -> None:
    if not binaries.Git:
        write_stamp(stamp)
        return
    try:
        with _refresh_lock(dest):
            discard_junk_workdir(dest)
            _require_clean(dest)
            _pull_fast_forward(dest, stamp, pin)
    except _RefreshLockError as error:
        _require_clean(dest)
        log.warning("%s DownStream will use the existing copy.", error)


def _pull_fast_forward(dest: Path, stamp: Path, pin: str | None) -> None:
    git = [str(binaries.Git), "-C", str(dest)]
    try:
        live = head(dest)
        tracked = upstream_ref(dest)
        # The clone's own settings name the tag it was made with, not the one configured now.
        cloned = _run_git([*git, "config", "--local", "--get", "remote.origin.fetch"]).stdout
        tag = f"refs/tags/{pin}" if pin and b"refs/tags/" in cloned else None
        source = ["--no-tags", "--refmap=", "origin", tag] if tag else []
        result = _run_git([*git, "pull", "--ff-only", *source], timeout=GIT_NETWORK_TIMEOUT)
        # Git fetch clears FETCH_HEAD before connecting, then records the fetched tip
        # even when pull refuses to move HEAD. An older tracking ref alone is not enough.
        if (
            live
            and tracked
            and tracked.startswith("refs/remotes/")
            and (tip := head_of(dest, tracked))
            and tip != live
            and head(dest) == live
            and head_of(dest, "FETCH_HEAD") == tip
            and _run_git([*git, "merge-base", "--is-ancestor", live, tip]).returncode == 1
        ):
            _run_git([*git, "update-ref", tracked, live, tip], check=True)
            log.warning(
                "DownStream could not update the service repo, using existing copy. "
                "The upstream commit does not descend from the one in use. "
                "To move to it and discard local changes, use Maintenance › Service List › Refresh "
                "or set services_repo_force to true."
            )
        else:
            result.check_returncode()
            if tag and head(dest) == head_of(dest, "FETCH_HEAD^{commit}"):
                _run_git([*git, "update-ref", tag, "FETCH_HEAD"], check=True)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        log.warning(
            "could not update service repo %s, using existing copy: %s",
            clone_name(dest),
            stderr_text(e, dest, *clone_addresses(dest)),
        )
    write_stamp(stamp)  # stamp regardless so a flaky remote can't trigger a fetch every run (force overrides)


def refresh_repo(spec: str) -> tuple[Path | None, list[str]]:
    """Force-sync a repo to upstream and return (clone dir, git-style per-service change lines).

    Used by the manual ``refresh-services`` command. Each line is one service tag with a status
    prefix: ``+TAG`` added, ``~TAG`` modified, ``-TAG`` removed, ``!TAG`` local changes discarded.
    A missing path means refresh failed. An existing path with no changes means the clone is up to date.
    """
    url, branch, dest_name = parse_spec(spec)
    if not _valid_clone_name(dest_name, spec) or _conflicting_pins(dest_name):
        return None, []
    dest = repos_base() / dest_name
    stamp = stamp_for(dest)
    if _clone_state(dest, spec) != "present":
        cloned = clone(url, branch, dest, stamp)
        return (cloned, ["cloned (new)"]) if cloned else (None, [])
    old = head(dest)
    discarded = local_dirty_services(dest) if binaries.Git else []
    if not force_sync(dest, stamp, branch, spec=spec):
        return None, []
    lines = [f"!{tag}" for tag in discarded]  # ! = local changes discarded
    lines += changed_services(dest, old, head(dest))
    return dest, lines


def upstream_ref(dest: Path) -> str | None:
    """The full name of the remote-tracking ref the clone's branch follows, e.g. ``refs/remotes/origin/main``."""
    try:
        r = _run_git([str(binaries.Git), "-C", str(dest), "rev-parse", "--symbolic-full-name", "@{u}"])
    except subprocess.TimeoutExpired:
        return None
    ref = r.stdout.decode(errors="ignore").strip() if r.returncode == 0 else ""
    return ref or None


@dataclass(frozen=True)
class StagedServiceRepo:
    """A candidate clone fetched beside the live one, pinned to the exact commit a reload validated."""

    spec: str
    dest: Path  # the live clone dir this revision creates or updates
    path: Path  # the staged clone dir, or ``dest`` itself when the live copy is pinned
    sha: str
    force: bool = False
    live_head: str | None = None  # the live clone's HEAD when staged, None for a new clone
    stamp: bool = True
    live_state: str | None = None  # tracked worktree digest when pinned (path == dest)
    dirty: bool = False  # pinned because stale and dirty without force


_CHANGED_DURING_RELOAD = "it changed while the reload ran. Reload the configuration again."


class PromotionError(Exception):
    """A staged revision could not go live, so the reload that validated it must not apply."""


def _worktree_state(dest: Path) -> str | None:
    """Digest of tracked worktree and index changes (excluding bytecode junk), or None if Git cannot read it."""
    git = [str(binaries.Git), "-C", str(dest)]
    try:
        status = _run_git([*git, "status", "--porcelain", "-z", "--untracked-files=no", "--", *NOT_JUNK])
        if status.returncode != 0:
            return None
        diff = _run_git([*git, "diff", "--no-ext-diff", "--binary", "HEAD", "--", *NOT_JUNK])
        if diff.returncode != 0:
            return None
    except subprocess.TimeoutExpired:
        return None
    digest = hashlib.sha256()
    digest.update(f"{len(status.stdout)}:".encode())
    digest.update(status.stdout)
    digest.update(diff.stdout)
    return digest.hexdigest()


def _pin_live_repo(
    spec: str,
    dest: Path,
    live_head: str,
    *,
    force: bool = False,
    stamp: bool = True,
    dirty: bool = False,
) -> StagedServiceRepo:
    return StagedServiceRepo(
        spec=spec,
        dest=dest,
        path=dest,
        sha=live_head,
        force=force,
        live_head=live_head,
        stamp=stamp,
        live_state=_worktree_state(dest),
        dirty=dirty,
    )


def stage_service_repo(
    spec: str, base: Path, root: Path, *, force: bool = False, ttl: int = DEFAULT_TTL, workspace_fd: int | None = None
) -> StagedServiceRepo | None:
    """Clone ``spec`` under ``root`` when its live clone under ``base`` is missing or TTL-stale.

    It never writes to the live clone. An existing clone validated in place (fresh, dirty without
    ``force``, unreachable, or rewritten upstream without ``force``) is pinned to its live HEAD
    (``path == dest``) so promotion refuses if that folder moved before the reload applied. Fresh
    and dirty clones keep ``stamp=False`` so committing does not reset their fetch timestamp.
    Returns None when git is missing, the clone name is invalid, the live folder has no HEAD, or
    a new clone fails.
    """
    if not binaries.Git:
        return None
    url, branch, dest_name = parse_spec(spec)
    if not _valid_clone_name(dest_name, spec):
        return None
    dest = base / dest_name
    live_head = None
    if _clone_state(dest, spec) == "present":
        matches = _matches_checkout(dest, spec)
        if matches is False:
            raise PromotionError(_WRONG_CHECKOUT)
        if matches is None or not (live_head := head(dest)):
            return None
        stale = is_stale(stamp_for(dest), ttl)
        if not stale:
            return _pin_live_repo(spec, dest, live_head, force=force, stamp=False)
        if not force and is_dirty(dest):
            return _pin_live_repo(spec, dest, live_head, force=force, stamp=False, dirty=True)
        # an existing clone refreshes the branch it tracks, as `pull` does
        tracked = upstream_ref(dest)
        if tracked and tracked.startswith("refs/remotes/origin/"):
            branch = tracked.removeprefix("refs/remotes/origin/")
    staged = root / dest_name
    try:
        shallow_clone(url, branch, staged, workspace_fd)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        log.warning(
            "could not stage service repo %s, validating the existing copy: %s",
            shown_address(spec),
            stderr_text(e, staged, spec),
        )
        if live_head is None:
            return None
        return _pin_live_repo(spec, dest, live_head, force=force)
    sha = head(staged)
    if not sha:
        shutil.rmtree(staged, ignore_errors=True)
        if live_head is None:
            return None
        return _pin_live_repo(spec, dest, live_head, force=force)
    if (
        live_head
        and not force
        and sha != live_head
        and not _fast_forwards(url, branch, staged, sha, dest, live_head, workspace_fd)
    ):
        shutil.rmtree(staged, ignore_errors=True)
        return _pin_live_repo(spec, dest, live_head)
    return StagedServiceRepo(spec=spec, dest=dest, path=staged, sha=sha, force=force, live_head=live_head)


def _fast_forwards(
    url: str, branch: str | None, staged: Path, sha: str, dest: Path, live_head: str, workspace_fd: int | None
) -> bool:
    """Whether ``sha`` descends from ``live_head``. Logs why not, without Git's own text: it can hold the URL's secrets."""
    # named by the live copy's services, as any part of the URL, or of the folder named after it, can be a secret
    try:
        tags = service_tags(dest)
    except OSError:
        tags = []  # validation reads the same files next, and raises
    # the repo chose these names, so repr() escapes a line break or a terminal code in them
    listed = ", ".join(repr(tag)[1:-1][:40] for tag in tags[:5])
    more = f" and {len(tags) - 5} more" if len(tags) > 5 else ""
    commit = live_head[:12]
    name = f"the service repo with {listed}{more} (at {commit})" if tags else f"the service repo at {commit}"
    try:
        if _descends(url, branch, staged, sha, dest, live_head, workspace_fd):
            return True
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        log.warning(
            "could not check the history of %s, using existing copy until the next refresh: %s",
            name,
            stderr_text(e, dest) if isinstance(e, subprocess.TimeoutExpired) else "git could not read it",
        )
        return False
    log.warning(
        "did not update %s, using existing copy: upstream commit %s does not descend from the one in use"
        " (set services_repo_force to move to it and discard local changes)",
        name,
        sha[:12],
    )
    return False


def _descends(
    url: str, branch: str | None, staged: Path, sha: str, dest: Path, live_head: str, workspace_fd: int | None
) -> bool:
    """Look for ``live_head`` in the history of ``sha``, and raise when that history can't be read to its end.

    Both clones hold one commit, so a throwaway copy of the live one fetches the history. The server sends it only
    down to ``live_head``. It sends all of it when ``live_head`` isn't there, or when a merge brought in a branch
    from before it. A partial clone (``--filter``) would make that cheaper, but there each commit the server lacks
    starts a nested fetch, without end.
    """
    git = str(binaries.Git)
    named = _run_git(
        [git, "-C", str(staged), "rev-parse", "--symbolic-full-name", "HEAD"], check=True, workspace_fd=workspace_fd
    )
    ref = os.fsdecode(named.stdout).strip()  # by name: a server can refuse to send a commit by its hash
    if ref == "HEAD" and branch:  # detached, so ``branch`` is a tag
        ref = f"refs/tags/{branch}"
    with tempfile.TemporaryDirectory(prefix=".history-", dir=staged.parent, ignore_cleanup_errors=True) as tmp:
        _run_git(
            [git, "clone", "-q", "--bare", "--no-local", "--depth", "1", "--", str(dest), tmp],
            check=True,
            workspace_fd=workspace_fd,
        )
        history = [git, "--git-dir", tmp]
        _run_git(
            [*history, "fetch", "-q", "--no-tags", f"--negotiation-tip={live_head}", "--", url, ref],
            check=True,
            timeout=GIT_NETWORK_TIMEOUT,
            workspace_fd=workspace_fd,
        )
        # rev-list fails on a missing commit, so a history cut short never passes for a rewritten one
        commits = _run_git([*history, "rev-list", sha], check=True, workspace_fd=workspace_fd).stdout.decode().split()
    return live_head in commits


_XATTR_UNSUPPORTED = frozenset({errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP), errno.ENOSYS})
_DARWIN_LIBC: ctypes.CDLL | None = None
_DARWIN_XATTR_NOFOLLOW = 0x0001


def _darwin_libc() -> ctypes.CDLL:
    global _DARWIN_LIBC
    if _DARWIN_LIBC is None:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.listxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
        libc.listxattr.restype = ctypes.c_ssize_t
        libc.getxattr.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        libc.getxattr.restype = ctypes.c_ssize_t
        _DARWIN_LIBC = libc
    return _DARWIN_LIBC


def _xattrs(path: Path | str) -> tuple[tuple[bytes, bytes], ...]:
    listxattr = getattr(os, "listxattr", None)
    getxattr = getattr(os, "getxattr", None)
    if listxattr is not None and getxattr is not None:
        try:
            names = sorted(listxattr(path, follow_symlinks=False))
            return tuple((os.fsencode(name), bytes(getxattr(path, name, follow_symlinks=False))) for name in names)
        except OSError as error:
            if error.errno in _XATTR_UNSUPPORTED:
                return ()
            raise
    if sys.platform != "darwin":
        return ()
    libc = _darwin_libc()
    raw_path = os.fsencode(path)
    size = libc.listxattr(raw_path, None, 0, _DARWIN_XATTR_NOFOLLOW)
    if size < 0:
        err = ctypes.get_errno()
        if err in _XATTR_UNSUPPORTED:
            return ()
        raise OSError(err, os.strerror(err), str(path))
    if size == 0:
        return ()
    buf = ctypes.create_string_buffer(size)
    read_size = libc.listxattr(raw_path, buf, size, _DARWIN_XATTR_NOFOLLOW)
    if read_size < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(path))
    attrs: list[tuple[bytes, bytes]] = []
    for name in sorted(part for part in buf.raw[:read_size].split(b"\x00") if part):
        val_size = libc.getxattr(raw_path, name, None, 0, 0, _DARWIN_XATTR_NOFOLLOW)
        if val_size < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), str(path))
        if val_size == 0:
            attrs.append((name, b""))
            continue
        val_buf = ctypes.create_string_buffer(val_size)
        got = libc.getxattr(raw_path, name, val_buf, val_size, 0, _DARWIN_XATTR_NOFOLLOW)
        if got < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), str(path))
        attrs.append((name, val_buf.raw[:got]))
    return tuple(attrs)


def _root_meta_from(st: os.stat_result, xattrs: tuple[tuple[bytes, bytes], ...]) -> tuple[Any, ...]:
    return (st.st_mode, st.st_uid, st.st_gid, st.st_mtime_ns, st.st_ctime_ns, xattrs)


def _root_meta_without_ctime(path: Path, st: os.stat_result) -> tuple[Any, ...]:
    return (st.st_mode, st.st_uid, st.st_gid, st.st_mtime_ns, _xattrs(path))


def _file_digest(path: Path, expected_stat: os.stat_result) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not os.path.samestat(st, expected_stat):
            raise OSError(errno.EINVAL, "changed while reading")
        digest = hashlib.sha256()
        while chunk := os.read(fd, 65536):
            digest.update(chunk)
        return digest.digest()
    finally:
        os.close(fd)


def _snapshot_tree(root: Path) -> dict[str, tuple[Any, ...]]:
    """Record every entry under ``root``, including ignored files and ``.git`` metadata."""
    entries: dict[str, tuple[Any, ...]] = {}
    stack = [(root, "")]
    while stack:
        current, prefix = stack.pop()
        with os.scandir(current) as scanned:
            for entry in scanned:
                rel = f"{prefix}/{entry.name}" if prefix else entry.name
                st = entry.stat(follow_symlinks=False)
                xattrs = _xattrs(entry.path)
                if stat.S_ISLNK(st.st_mode):
                    entries[rel] = (
                        "link",
                        st.st_mode,
                        st.st_dev,
                        st.st_ino,
                        st.st_uid,
                        st.st_gid,
                        st.st_mtime_ns,
                        st.st_ctime_ns,
                        os.readlink(entry.path),
                        xattrs,
                    )
                elif stat.S_ISDIR(st.st_mode):
                    entries[rel] = (
                        "dir",
                        st.st_mode,
                        st.st_dev,
                        st.st_ino,
                        st.st_uid,
                        st.st_gid,
                        st.st_mtime_ns,
                        st.st_ctime_ns,
                        xattrs,
                    )
                    stack.append((Path(entry.path), rel))
                elif stat.S_ISREG(st.st_mode):
                    entries[rel] = (
                        "file",
                        st.st_mode,
                        st.st_dev,
                        st.st_ino,
                        st.st_uid,
                        st.st_gid,
                        st.st_size,
                        st.st_mtime_ns,
                        st.st_ctime_ns,
                        xattrs,
                        _file_digest(Path(entry.path), st),
                    )
                else:
                    entries[rel] = (
                        "other",
                        st.st_mode,
                        st.st_dev,
                        st.st_ino,
                        st.st_uid,
                        st.st_gid,
                        st.st_mtime_ns,
                        st.st_ctime_ns,
                        xattrs,
                    )
    return entries


def _has_open_handles(root: Path, known_ids: set[tuple[int, int]]) -> bool:
    """Return True if any process holds an open handle inside ``root``, or if inspection fails."""
    saved_real = os.path.realpath(root)
    saved_prefix = saved_real + os.sep

    def path_inside(target: str) -> bool:
        clean = target.removesuffix(" (deleted)")
        return clean == saved_real or clean.startswith(saved_prefix)

    if Path("/proc/self/fd").is_dir():

        def scan_proc(fd_dir: str, cwd_path: str, *, required: bool) -> bool:
            with suppress(OSError):
                if path_inside(os.readlink(cwd_path)):
                    return True
            with suppress(OSError):
                st = os.stat(cwd_path)
                if (st.st_dev, st.st_ino) in known_ids:
                    return True
            try:
                with os.scandir(fd_dir) as entries:
                    for entry in entries:
                        with suppress(OSError):
                            if path_inside(os.readlink(entry.path)):
                                return True
                        with suppress(OSError):
                            st = os.stat(entry.path)
                            if (st.st_dev, st.st_ino) in known_ids:
                                return True
            except OSError:
                return required
            return False

        if scan_proc("/proc/self/fd", "/proc/self/cwd", required=True):
            return True
        self_pid = str(os.getpid())
        try:
            with os.scandir("/proc") as procs:
                for proc in procs:
                    if proc.name == self_pid or not proc.name.isdigit():
                        continue
                    if scan_proc(f"/proc/{proc.name}/fd", f"/proc/{proc.name}/cwd", required=False):
                        return True
        except OSError:
            return True
        return False

    if sys.platform == "darwin":
        try:
            names = os.listdir("/dev/fd")
        except OSError:
            return True
        f_getpath = getattr(fcntl, "F_GETPATH", None) if fcntl is not None else None
        for name in names:
            if not name.isdigit():
                continue
            fd = int(name)
            with suppress(OSError):
                st = os.fstat(fd)
                if (st.st_dev, st.st_ino) in known_ids:
                    return True
            if f_getpath is not None and fcntl is not None:
                with suppress(OSError):
                    raw = fcntl.fcntl(fd, f_getpath, b"\x00" * 1024)
                    if path_inside(os.fsdecode(raw.split(b"\x00", 1)[0])):
                        return True
        lsof = shutil.which("lsof") or ("/usr/sbin/lsof" if os.path.exists("/usr/sbin/lsof") else None)
        if not lsof:
            return True
        try:
            result = subprocess.run(  # nosec B603
                [lsof, "-nP", "-w", "-F", "pf", "+D", saved_real],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return True
        if result.stdout.strip():
            return True
        return result.returncode not in (0, 1) or bool(result.stderr.strip())

    return False


_LINUX_AT_FDCWD = -100
_LINUX_AT_SYMLINK_NOFOLLOW = 0x100
_LINUX_STATX_BTIME = 0x00000800
_LINUX_LIBC_STATX: Any = None
_LINUX_LIBC_STATX_PROBED = False


def _linux_statx_fn() -> Any:
    global _LINUX_LIBC_STATX, _LINUX_LIBC_STATX_PROBED
    if not _LINUX_LIBC_STATX_PROBED:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            fn = libc.statx
            fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p]
            fn.restype = ctypes.c_int
            _LINUX_LIBC_STATX = fn
        except (AttributeError, OSError):
            _LINUX_LIBC_STATX = None
        _LINUX_LIBC_STATX_PROBED = True
    return _LINUX_LIBC_STATX


def _dir_birthtime(path: Path, st: os.stat_result) -> int | float | None:
    birthtime_ns = getattr(st, "st_birthtime_ns", None)
    if birthtime_ns is not None:
        return int(birthtime_ns)
    birthtime = getattr(st, "st_birthtime", None)
    if birthtime is not None:
        return float(birthtime)
    if not sys.platform.startswith("linux"):
        return None
    statx = _linux_statx_fn()
    if statx is None:
        return None
    buf = ctypes.create_string_buffer(256)
    try:
        if statx(_LINUX_AT_FDCWD, os.fsencode(path), _LINUX_AT_SYMLINK_NOFOLLOW, _LINUX_STATX_BTIME, buf) != 0:
            return None
    except OSError:
        return None
    stx_mask = struct.unpack_from("I", buf, 0)[0]
    if not (stx_mask & _LINUX_STATX_BTIME):
        return None
    tv_sec, tv_nsec = struct.unpack_from("qI", buf, 80)
    return int(tv_sec) * 1_000_000_000 + int(tv_nsec)


def _same_dir_stat(
    a: os.stat_result,
    b: os.stat_result,
    a_birthtime: int | float | None = None,
    b_birthtime: int | float | None = None,
) -> bool:
    if not (stat.S_ISDIR(a.st_mode) and stat.S_ISDIR(b.st_mode) and os.path.samestat(a, b)):
        return False
    if a_birthtime is None:
        a_birthtime = getattr(a, "st_birthtime_ns", None)
        if a_birthtime is None:
            a_birthtime = getattr(a, "st_birthtime", None)
    if b_birthtime is None:
        b_birthtime = getattr(b, "st_birthtime_ns", None)
        if b_birthtime is None:
            b_birthtime = getattr(b, "st_birthtime", None)
    if a_birthtime is not None and b_birthtime is not None:
        return a_birthtime == b_birthtime
    return True


def _is_published_checkout(path: Path, published: _PublishedDir) -> bool:
    try:
        current = os.lstat(path)
    except FileNotFoundError:
        return False
    return _same_dir_stat(current, published.stat, _dir_birthtime(path, current), published.birthtime)


def _retain_modified_checkout(name: str, recovery: Path, saved: Path) -> str:
    relative = f"{recovery.name}/{saved.name}"
    log.warning(
        "DownStream kept modified service repo %s at %s in the service repos folder because the reload failed. "
        "Review your changes there, then move or delete the folder.",
        name,
        relative,
    )
    return relative


def _log_replaced_checkout(name: str) -> None:
    log.warning(
        "DownStream left service repo %s in place after the reload failed "
        "because it was replaced while the reload ran.",
        name,
    )


def _rollback_published_checkout(
    dest: Path,
    staged_path: Path,
    name: str,
    published: _PublishedDir,
    published_root_meta: tuple[Any, ...] | None,
    published_snapshot: dict[str, tuple[Any, ...]] | None,
) -> str | None:
    pre_rename_root_meta: tuple[Any, ...] | None = None
    with exclusive_file_lock(dest.parent / PUBLISH_LOCK):
        try:
            current = os.lstat(dest)
        except FileNotFoundError:
            return None
        if not _same_dir_stat(current, published.stat, _dir_birthtime(dest, current), published.birthtime):
            _log_replaced_checkout(name)
            return None
        with suppress(OSError):
            pre_rename_root_meta = _root_meta_from(current, _xattrs(dest))
        recovery = Path(tempfile.mkdtemp(prefix=RECOVERY_PREFIX, dir=dest.parent))
        saved = recovery / "original"
        try:
            dest.rename(saved)
        except FileNotFoundError:
            with suppress(OSError):
                recovery.rmdir()
            return None
        except BaseException:
            with suppress(OSError):
                recovery.rmdir()
            raise
        if not _is_published_checkout(saved, published):
            if not os.path.lexists(dest):
                with suppress(OSError):
                    saved.rename(dest)
                    with suppress(OSError):
                        recovery.rmdir()
                    _log_replaced_checkout(name)
                    return None
            return _retain_modified_checkout(name, recovery, saved)

    unchanged = False
    if published.exact_ctime and published_root_meta is not None and published_snapshot is not None:
        with suppress(OSError):
            saved_stat = os.lstat(saved)
            post_rename_meta = _root_meta_without_ctime(saved, saved_stat)
            expected_post_meta = (*published_root_meta[:4], published_root_meta[5])
            if pre_rename_root_meta == published_root_meta and post_rename_meta == expected_post_meta:
                published_ids = {(published.stat.st_dev, published.stat.st_ino)} | {
                    (sig[2], sig[3]) for sig in published_snapshot.values()
                }
                if not _has_open_handles(saved, published_ids) and _snapshot_tree(saved) == published_snapshot:
                    unchanged = True
    if unchanged:
        try:
            saved.rename(staged_path)
        except OSError:
            return _retain_modified_checkout(name, recovery, saved)
        with suppress(OSError):
            recovery.rmdir()
        return None
    return _retain_modified_checkout(name, recovery, saved)


def promote_staged_repo(staged: StagedServiceRepo) -> Callable[[], str | None]:
    """Make the staged commit live at ``staged.dest`` and return a callable that puts the live clone back.

    A missing live clone takes the staged clone by rename. An existing clone fetches the exact staged
    commit from the staged clone (no network), checks it out, and moves its upstream ref there.
    Without ``services_repo_force``, promotion refuses to overwrite a local edit or an untracked
    file that the staged commit tracks, even if Git ignores it. A clone that turned
    dirty since staging raises ``DirtyServiceRepo`` unless the reload runs with ``services_repo_force``,
    and one whose HEAD or pinned working tree changed since staging raises ``PromotionError``. The caller stamps the clone
    once the reload commits.
    """
    # a pinned clone is only read, so an unusable lock file must not stop its reload
    pinned = staged.path == staged.dest
    with in_process_file_lock(_refresh_lock_path(staged.dest)) if pinned else _refresh_lock(staged.dest):
        return _promote_locked(staged)


def _promote_locked(staged: StagedServiceRepo) -> Callable[[], str | None]:
    dest, name = staged.dest, shown_address(staged.spec)
    if staged.live_head is not None:
        matches = _matches_checkout(dest, staged.spec)
        if matches is False:
            raise PromotionError(_WRONG_CHECKOUT)
        if matches is None and staged.path != dest:
            raise PromotionError(_UNCHECKED_CHECKOUT)
    if staged.path == dest:  # pinned: validation read the live clone as it is
        if head(dest) != staged.live_head or staged.live_state is None or _worktree_state(dest) != staged.live_state:
            raise PromotionError(_CHANGED_DURING_RELOAD)
        return lambda: None
    if staged.live_head is None:
        published_snapshot: dict[str, tuple[Any, ...]] | None = None
        published_root_xattrs: tuple[tuple[bytes, bytes], ...] | None = None
        with suppress(OSError):
            published_root_xattrs = _xattrs(staged.path)
            published_snapshot = _snapshot_tree(staged.path)
        if not (published := _publish(staged.path, dest, staged.spec)):
            return lambda: None
        published_root_meta = (
            _root_meta_from(published.stat, published_root_xattrs)
            if published.exact_ctime and published_root_xattrs is not None
            else None
        )

        def unpublish() -> str | None:
            with _refresh_lock(dest):
                if _is_published_checkout(dest, published) and (current := head(dest)) and current != staged.sha:
                    return None
                return _rollback_published_checkout(
                    dest, staged.path, name, published, published_root_meta, published_snapshot
                )

        return unpublish
    git = [str(binaries.Git), "-C", str(dest)]
    discard_junk_workdir(dest)
    if not staged.force and is_dirty(dest):
        raise DirtyServiceRepo(dest, name)
    if head(dest) != staged.live_head:
        raise PromotionError(_CHANGED_DURING_RELOAD)
    tracked = upstream_ref(dest)
    target_oid = staged.sha
    pin = parse_spec(staged.spec)[1]
    if not tracked and pin and not upstream_ref(staged.path):
        tracked = f"refs/tags/{pin}"
        # An annotated tag names a tag object, not the commit it points to.
        target_oid = os.fsdecode(
            _run_git([str(binaries.Git), "-C", str(staged.path), "rev-parse", "--verify", tracked], check=True).stdout
        ).strip()
    old_upstream = head_of(dest, tracked) if tracked else None
    _run_git(
        [*git, "fetch", "-q", "--no-tags", "--depth", "1", str(staged.path), target_oid],
        check=True,
    )

    if staged.force:
        update = [*git, "reset", "-q", "--hard"]
        restore = [*git, "reset", "-q", "--keep"]
    else:
        branch = os.fsdecode(_run_git([*git, "branch", "--show-current"], check=True).stdout.rstrip(b"\n"))
        target = ["--no-track", "-B", branch] if branch else ["--detach"]
        update = restore = [*git, "checkout", "-q", "--no-overwrite-ignore", *target]

    def restore_head() -> None:
        _run_git([*restore, str(staged.live_head), "--"], check=True)

    def undo() -> None:
        with _refresh_lock(dest):
            if head(dest) != staged.sha or (tracked and head_of(dest, tracked) != target_oid):
                return
            # An interrupted undo must not leave HEAD on a commit that only other tags name.
            tag_first = (tracked or "").startswith("refs/tags/")
            if not tag_first:
                restore_head()
            if tracked and old_upstream:
                _run_git([*git, "update-ref", tracked, old_upstream], check=True)
            if tag_first:
                restore_head()

    try:
        _run_git([*update, staged.sha, "--"], check=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        if not staged.force and isinstance(error, subprocess.CalledProcessError):
            if conflict := _checkout_conflict(error, staged):
                raise PromotionError(conflict) from None
        try:
            restore_head()
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            detail = stderr_text(e, dest, staged.spec, local=True)
            log.error("could not restore service repo %s after a failed update: %s", name, detail)
        raise
    if tracked:
        try:
            _run_git([*git, "update-ref", tracked, target_oid], check=True)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            # the caller never gets this clone's undo, so put its HEAD back here (the ref did not move)
            try:
                restore_head()
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                detail = stderr_text(e, dest, staged.spec, local=True)
                log.error("could not restore service repo %s after a failed promotion: %s", name, detail)
            raise

    return undo


def _checkout_conflict(error: subprocess.CalledProcessError, staged: StagedServiceRepo) -> str | None:
    conflict = re.search(
        r"^error: (?:(?P<untracked>.*untracked .*)|Your local changes to the following files would be "
        r"overwritten by checkout):\n\t(?P<path>.+)",
        (error.stderr or b"").decode(errors="replace"),
        re.MULTILINE,
    )
    if not conflict:
        return None
    path = _safe_git_text(conflict["path"], staged.dest, (staged.spec,), local=True, repo_path=True)
    plain = unquote(path)
    if path == HIDDEN_ERROR or re.match(r"[\\/]|[A-Za-z]:[\\/]", plain) or staged.dest.name in plain:
        return HIDDEN_ERROR
    label = "a local file" if re.search(r"://|@", plain) else repr(no_credentials(path))
    if conflict["untracked"]:
        return f"DownStream would overwrite {label}. Move or rename it and reload the configuration."
    return (
        f"DownStream would overwrite local changes to {label}. "
        "Back up your edits and revert the file, or set services_repo_force to true to discard local "
        "changes. Then reload the configuration."
    )


def surviving_untracked_services(dest: Path, staged: Path) -> list[Path]:
    """The ``TAG/__init__.py`` files only the live clone at ``dest`` has and promoting the clone at ``staged`` keeps.

    In both modes promotion keeps an untracked file, git-ignored or not, unless the staged commit has something
    in its place. Links are skipped, because what they point at can be outside the clone or removed by promotion.
    """
    inits = []
    for init in dest.glob("*/__init__.py"):
        service, replacement = init.parent, staged / init.parent.name
        if service.name.startswith(".") or service.is_symlink() or init.is_symlink() or not init.is_file():
            continue
        if replacement.is_symlink() or replacement.is_file() or os.path.lexists(replacement / init.name):
            continue
        inits.append(init)
    if not inits:
        return []
    # list the tracked files, not the untracked ones: git reports an untracked nested repo without its files
    try:
        listed = _run_git(
            [str(binaries.Git), "-C", str(dest), "ls-files", "-z", "--", ":(glob,icase)*/__init__.py"], check=True
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        log.warning(
            "could not list the untracked services of service repo %s, validating without them: %s",
            clone_name(dest),
            stderr_text(e, dest, *clone_addresses(dest), local=True),
        )
        return []
    # compare files, not names: a disk can ignore letter case or normalise accents, and so name a tracked file its own way
    tracked = {_file_id(dest / name) for name in os.fsdecode(listed.stdout).split("\0") if name}
    return [init for init in inits if (found := _file_id(init)) and found not in tracked]


def _file_id(path: Path) -> tuple[int, ...] | None:
    """Identify a file whatever its name, or None when it is gone or can't be read.

    The folder counts too, as a hard link in another folder is another service.
    """
    try:
        folder, file = path.parent.lstat(), path.lstat()
    except OSError:
        return None
    return folder.st_dev, folder.st_ino, file.st_dev, file.st_ino


def _canonical_lock_key(dest: Path) -> Path:
    lock_path = _refresh_lock_path(dest)
    return lock_path.parent.resolve(strict=False) / lock_path.name


@contextmanager
def _hold_clone_locks(dests: Iterable[Path]) -> Iterator[None]:
    """Acquire per-clone locks in canonical path order before taking ``services.RELOAD_LOCK``."""
    ordered = sorted({_canonical_lock_key(dest): dest for dest in dests}.items())
    with ExitStack() as stack:
        for _, dest in ordered:
            stack.enter_context(in_process_file_lock(_refresh_lock_path(dest)))
        yield


def resolve_staged_repo_local(spec: str, dest: Path, staged: StagedServiceRepo | None) -> Path | None:
    """Resolve ``spec`` against already-staged clones without acquiring clone locks or touching the network."""
    _, _, dest_name = parse_spec(spec)
    if not _valid_clone_name(dest_name, spec):
        return None
    if staged is not None:
        if staged.dirty:
            raise DirtyServiceRepo(dest, shown_address(spec))
        return dest
    if _clone_state(dest, spec) != "present":
        return None
    matches = _matches_checkout(dest, spec)
    if matches is None:
        log.warning(_UNCHECKED_CHECKOUT)
        return dest
    if not matches:
        log.error(_WRONG_CHECKOUT)
        return None
    return dest


class StagedServiceRepos:
    """The candidate clones of one config reload, held in a ``.staging-*`` dir until promotion or cleanup."""

    def __init__(self) -> None:
        self.root: Path | None = None
        self._workspace = ExitStack()
        self.repos: list[StagedServiceRepo] = []
        self._undo: list[tuple[StagedServiceRepo, Callable[[], str | None]]] = []
        self.recovered: list[tuple[str, str]] = []

    def stage(self, service_entries: Any, *, data_dir: Path | None = None, force: bool = False) -> None:
        """Stage every missing or stale repo spec in ``service_entries`` (blocking: git subprocesses)."""
        self.cleanup()
        self.recovered = []
        raw = list(service_entries) if isinstance(service_entries, (list, tuple)) else [service_entries]
        specs = _repo_specs(raw, data_dir=data_dir)
        if None in specs.values():
            raise PromotionError(_PIN_CONFLICT)
        if not specs:
            return
        base = repos_base(raw, data_dir=data_dir)
        if not binaries.Git:
            for name, spec in specs.items():
                if spec and _valid_clone_name(name, spec) and _matches_checkout(base / name, spec) is False:
                    raise PromotionError(_WRONG_CHECKOUT)
            return
        self.root, workspace_fd = self._workspace.enter_context(_workspace(base))
        for spec in specs.values():
            if spec and (staged := stage_service_repo(spec, base, self.root, force=force, workspace_fd=workspace_fd)):
                self.repos.append(staged)
        if not any(staged.stamp for staged in self.repos):
            self._workspace.close()
            self.root = None

    @property
    def overrides(self) -> dict[str, Path]:
        """Clone dir name -> staged clone dir, for candidate discovery.

        A staged commit equal to the live HEAD leaves the live clone in place, so validation reads
        the live clone and services loaded from it keep the aliases they computed at import.
        """
        return {staged.dest.name: staged.path for staged in self.repos if staged.sha != staged.live_head}

    def recovery_notice(self) -> str:
        """Safe relative recovery locations for modified new checkouts retained during rollback."""
        if not self.recovered:
            return ""
        if len(self.recovered) == 1:
            name, location = self.recovered[0]
            return (
                f"DownStream kept modified service repo {name} at {location} in the service repos folder. "
                "Review your changes there, then move or delete the folder."
            )
        kept = ", ".join(f"{name} at {location}" for name, location in self.recovered)
        return (
            f"DownStream kept modified service repos in the service repos folder ({kept}). "
            "Review your changes there, then move or delete them."
        )

    @contextmanager
    def hold_for_import(self) -> Iterator[None]:
        """Keep in-process refreshes out from the final revision check through import."""
        with _hold_clone_locks(repo.dest for repo in self.repos):
            yield

    @contextmanager
    def hold_for_rollback(self) -> Iterator[None]:
        """Acquire clone locks for uncommitted promotions in canonical order before ``RELOAD_LOCK``."""
        with _hold_clone_locks(staged.dest for staged, _ in self._undo):
            yield

    def promote(self) -> None:
        """Make every staged revision live, or none: on a failure, put back those before it and raise ``PromotionError``."""
        for staged in self.repos:
            try:
                self._undo.append((staged, promote_staged_repo(staged)))
            except (
                DirtyServiceRepo,
                PromotionError,
                OSError,
                subprocess.CalledProcessError,
                subprocess.TimeoutExpired,
            ) as e:
                self.rollback()
                if isinstance(e, DirtyServiceRepo):
                    detail = "it has local changes (set services_repo_force to discard them)"
                else:
                    detail = stderr_text(e, staged.dest, staged.spec, local=True).partition("\n")[0]
                message = f"could not update service repo {shown_address(staged.spec)}: {detail}"
                if note := self.recovery_notice():
                    message = f"{message.rstrip('.')}. {note}"
                # from None: the first error holds Git's command line, and so the folder name
                raise PromotionError(message) from None

    def commit(self) -> None:
        """Keep the promoted revisions once their config applied, stamped so discovery does not refetch them."""
        for staged in self.repos:
            if staged.stamp:
                write_stamp(stamp_for(staged.dest))
        self.repos = []
        self._undo = []
        self.recovered = []

    def rollback(self) -> list[tuple[str, str]]:
        """Put back every live clone that was promoted but not committed, newest first."""
        while self._undo:
            staged, undo = self._undo.pop()
            try:
                if recovery := undo():
                    self.recovered.append((shown_address(staged.spec), recovery))
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                log.error(
                    "could not restore service repo %s after the reload failed: %s",
                    shown_address(staged.spec),
                    stderr_text(e, staged.dest, staged.spec, local=True),
                )
        return list(self.recovered)

    def cleanup(self) -> None:
        """Put back uncommitted promotions, then delete the staging dir and whatever was not promoted out of it."""
        self.rollback()
        self._workspace.close()
        self.root = None
        self.repos = []


def head(dest: Path) -> str | None:
    return head_of(dest, "HEAD")


def head_of(dest: Path, ref: str) -> str | None:
    """The commit ``ref`` names in the clone at ``dest``, or None."""
    if not binaries.Git:
        return None
    try:
        r = _run_git([str(binaries.Git), "-C", str(dest), "rev-parse", ref])
    except subprocess.TimeoutExpired:
        return None
    return r.stdout.decode(errors="ignore").strip() if r.returncode == 0 else None


def service_tags(dest: Path) -> list[str]:
    """The tag of every service in the clone at ``dest``."""
    return sorted(
        {child.stem for child in dest.iterdir() if not child.stem.startswith("_") and (child / "__init__.py").is_file()}
    )


def local_dirty_services(dest: Path) -> list[str]:
    """Top-level service dirs with uncommitted edits to tracked files (lost on a force reset)."""
    try:
        r = _run_git([str(binaries.Git), "-C", str(dest), "diff", "--name-only", "HEAD", "--", *NOT_JUNK])
    except subprocess.TimeoutExpired:
        log.warning("timed out listing local dirty services in service repo %s", clone_name(dest))
        return []
    if r.returncode != 0:
        return []
    return sorted({line.split("/")[0] for line in r.stdout.decode(errors="ignore").splitlines() if line})


def changed_services(dest: Path, old: str | None, new: str | None) -> list[str]:
    """Summarise a HEAD old->new diff as one ``+TAG``/``~TAG``/``-TAG`` token per top-level service directory."""
    if not old or not new or old == new:
        return []
    git = str(binaries.Git)
    try:
        name_status = _run_git([git, "-C", str(dest), "diff", "--name-status", f"{old}..{new}"])
    except subprocess.TimeoutExpired:
        return []
    by_dir: dict[str, set[str]] = {}
    if name_status.returncode == 0:
        for raw in name_status.stdout.decode(errors="ignore").splitlines():
            parts = raw.split("\t")
            if len(parts) < 2:
                continue
            by_dir.setdefault(parts[-1].split("/")[0], set()).add(parts[0][0])  # parts[-1]=new path (handles renames)
    sym = {"added": "+", "modified": "~", "removed": "-"}
    lines = []
    for top in sorted(by_dir):
        codes = by_dir[top]
        kind = "added" if codes == {"A"} else "removed" if codes == {"D"} else "modified"
        lines.append(f"{sym[kind]}{top}")
    return lines


def force_sync(
    dest: Path, stamp: Path, ref: str | None = None, *, stamp_on_failure: bool = False, spec: str | None = None
) -> bool:
    """Reset to the tracked branch or configured tag. Throttle failed automatic attempts while offline."""
    if not binaries.Git:
        log.error("DownStream could not refresh the service repo. Install Git and try again.")
        return False
    git = [str(binaries.Git), "-C", str(dest)]
    with _refresh_lock(dest):
        if spec is not None:
            matches = _matches_checkout(dest, spec, fetching_tag=True)
            if matches is False:
                log.error(_WRONG_CHECKOUT)
            if not matches:
                return False
        detached = False
        try:
            fetch = [*git, "fetch", "--depth", "1", "origin"]
            detached = _run_git([*git, "symbolic-ref", "-q", "HEAD"]).returncode == 1
            tag = f"refs/tags/{ref}" if detached and ref else None
            if tag:
                _run_git([*git, "check-ref-format", tag], check=True)
                fetch.append(f"+{tag}:{tag}")
            old_tag = head_of(dest, tag) if tag else None
            _run_git(fetch, check=True, timeout=GIT_NETWORK_TIMEOUT)
            try:
                _run_git([*git, "reset", "--hard", tag or "@{u}"], check=True)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                if tag and old_tag:
                    _run_git([*git, "update-ref", tag, old_tag], check=True)
                raise
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            if detached:
                log.warning(
                    "DownStream could not refresh the service repo. "
                    "Check the tag in directories.services and access to the repo, then try again. "
                    "If you switched to a branch, move the clone folder aside and reload the configuration "
                    "or restart DownStream."
                )
            else:
                addresses = clone_addresses(dest)
                detail = stderr_text(e, dest, *addresses)
                if FOLDER_PATH_RE.search(unquote(detail)) or dest.name in detail:
                    detail = "Check access to the repository and its local copy, then try again."
                log.warning(
                    "DownStream could not force-refresh service repo %s, using existing copy: %s",
                    shown_address(addresses[0]),
                    no_credentials(detail),
                )
            if stamp_on_failure:
                write_stamp(stamp)
            return False
        write_stamp(stamp)
        return True


def is_dirty(dest: Path) -> bool:
    """True if the clone has uncommitted edits to tracked files or commits that were never upstream.

    This function ignores untracked files, tracked bytecode and ``.DS_Store``: importing a service
    rewrites a committed ``.pyc`` whose source modification time changed on checkout.
    """
    git = str(binaries.Git)
    try:
        status = _run_git([git, "-C", str(dest), "status", "--porcelain", "--untracked-files=no", "--", *NOT_JUNK])
        if status.returncode == 0 and status.stdout.strip():
            return True
        ahead = _run_git([git, "-C", str(dest), "rev-list", "-1", "@{u}..HEAD"])
        if ahead.returncode or not ahead.stdout.strip():
            return False
        # A previous pull may have fetched a rewrite. Only an exact former upstream tip is clean.
        fork = _run_git([git, "-C", str(dest), "merge-base", "--fork-point", "@{u}", "HEAD"])
        return fork.returncode != 0 or fork.stdout.strip() != ahead.stdout.strip()
    except subprocess.TimeoutExpired:
        log.warning("timed out checking dirty state of service repo %s; treating as dirty", clone_name(dest))
        return True


def is_stale(stamp: Path, ttl: int) -> bool:
    try:
        return (time.time() - float(stamp.read_text().strip())) >= ttl
    except (OSError, ValueError):
        return True


def write_stamp(stamp: Path) -> None:
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(str(time.time()))
    except OSError:
        pass


def _plain_spelling(text: str) -> str:
    """``text`` without percent-encoding, upper case or a + for a space, to find a secret Git wrote its own way."""
    return unquote(text).replace("+", " ").casefold()


def stderr_text(e: BaseException, dest: Path, *addresses: str, local: bool = False) -> str:
    """Why a Git command on the clone at ``dest`` failed, without credentials.

    ``addresses`` are all the addresses Git had, first the one the folder is named after. Git's own text is kept only
    when each of them has a known shape, as no redaction can find the secret in one that doesn't. A ``local`` command
    has no use for an address, so its text is kept unless it has one anyway or can hold the folder name.
    """
    if isinstance(e, subprocess.TimeoutExpired):
        return f"timed out after {e.timeout}s"
    if isinstance(e, _RefreshLockError):
        return str(e)
    if isinstance(e, OSError):
        return e.strerror or type(e).__name__  # its full text names the folder
    if not isinstance(e, subprocess.CalledProcessError):
        return str(e)
    text = (e.stderr or b"").decode(errors="ignore").strip()
    if local and re.search(r"[\\/]index\.lock': File exists", text):
        return "Git's index is locked. Wait for the other Git operation to finish, then try again."
    clone_dest = str(e.cmd[-1]) if isinstance(e.cmd, list) and e.cmd[1:2] == ["clone"] else None
    return _safe_git_text(text, dest, addresses, local=local, clone_dest=clone_dest)


def _safe_git_text(
    text: str,
    dest: Path,
    addresses: tuple[str, ...],
    *,
    local: bool,
    clone_dest: str | None = None,
    repo_path: bool = False,
) -> str:
    known = [match for address in addresses if (match := KNOWN_ADDRESS_RE.fullmatch(address))]
    unknown = len(known) < len(addresses)
    if (unknown and (not local or re.search("://|@", unquote(text)))) or may_name_folder(text, dest, addresses[0]):
        return HIDDEN_ERROR
    if local and not repo_path:
        text = text.replace(str(dest), "the service repo")
        if FOLDER_PATH_RE.search(unquote(text)) or dest.name in unquote(text):
            return HIDDEN_ERROR
    # `git` is the user name every ssh address has, and masking it would garble the message
    parts = [(part, match[part]) for match in known for part in ("user", "password")]
    secrets = {value for part, value in parts if value and (part, value) != ("user", "git")}
    if clone_dest:
        text = text.replace(clone_dest, "(download)")
    text = redact_text(text, secrets)
    # a user name that is also the owner is printed in the repo's name anyway, but a password never counts as one
    owners = {_plain_spelling(match["owner"]) for match in known}
    passwords = {match["password"] for match in known}
    checked = {_plain_spelling(s) for s in secrets if s in passwords or _plain_spelling(s) not in owners}
    if any(secret in _plain_spelling(text) for secret in checked):
        return HIDDEN_ERROR
    return text
