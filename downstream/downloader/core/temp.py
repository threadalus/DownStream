from __future__ import annotations

import contextlib
import functools
import itertools
import logging
import math
import os
import shutil
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import ParamSpec, TypeVar

from filelock import FileLock, Timeout
from rich import filesize

from downstream.downloader.core.config import config

TASK_PREFIX = "task_"
LOCK_NAME = ".lock"
STALE_GRACE = 60.0
RESUME_STASH = "resume"
STASH_MAX_AGE = 7 * 24 * 3600
SLOTS_DIR = "slots"
SLOT_POLL = 0.1
CLAIM_POLL = 0.002  # the claim lock is held for one claim, and every decryption takes it
UNLIMITED = "unlimited"
STAGE_PREFIX = ".downstream-stage-"
STAGED_NOTE = ".staged"

log = logging.getLogger("temp")

P = ParamSpec("P")
R = TypeVar("R")


def is_stale(task_dir: Path) -> bool:
    """A task dir is stale when nothing holds its lock and it is past the setup grace."""
    try:
        if time.time() - task_dir.stat().st_mtime < STALE_GRACE:
            return False
    except OSError:
        return False
    return lock_free(task_dir)


def lock_free(task_dir: Path) -> bool:
    """Whether nothing holds the lock of a task dir."""
    with claim(task_dir) as free:
        return free


@contextmanager
def claim(task_dir: Path) -> Iterator[bool]:
    """Hold the lock of a task dir for the block when nothing else holds it; yield whether it did.

    A plain lock call, not FileLock: FileLock deletes the lock file on release, and where the file system has no
    lock call it falls back to a lock that it removes even when a live run holds it. A missing lock file counts as
    free, any other OS error as held.
    """
    try:
        fd = os.open(task_dir / LOCK_NAME, os.O_RDWR)
    except FileNotFoundError:
        yield True
        return
    except OSError:
        yield False
        return
    try:
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def sweep_task_dirs(root: Path) -> None:
    """Remove task dirs left by processes that died without cleaning up, and resume stash entries past their age.

    Each task dir that nothing holds the lock of first gives the stash the segment directories it keeps for resume,
    also inside the setup grace: a task dir still in setup keeps none. The sweep holds that lock meanwhile, so a
    concurrent sweep leaves the task dir alone.
    """
    # the segment store imports this module
    from downstream.downloader.core.tracks.segment_store import stash_kept

    if not root.is_dir():
        return
    stash = root / RESUME_STASH
    for entry in root.iterdir():
        if not entry.is_dir() or entry.is_symlink() or not entry.name.startswith(TASK_PREFIX):
            continue
        try:
            young = time.time() - entry.stat().st_mtime < STALE_GRACE
        except OSError:
            continue
        with claim(entry) as free:
            if free:
                stash_kept(entry, stash)
                remove_staged(entry)
                if not young:
                    shutil.rmtree(entry, ignore_errors=True)
        if free and not young:
            # Windows keeps the lock file that the claim held open
            shutil.rmtree(entry, ignore_errors=True)

    if stash.is_dir():
        cutoff = time.time() - STASH_MAX_AGE
        for entry in stash.iterdir():
            try:
                if entry.stat().st_mtime > cutoff:
                    continue
            except OSError:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)


def note_staged(path: Path) -> None:
    """Note in this run's task dir a file it stages outside it, so a sweep removes it when the run dies mid-copy.

    A killed run runs no cleanup, and the file sits beside an output, where no sweep looks.
    """
    task_dir = config.directories.temp
    if task_dir.name.startswith(TASK_PREFIX):
        (task_dir / f"{path.name}{STAGED_NOTE}").write_text(str(path), encoding="utf-8")


def remove_staged(task_dir: Path) -> None:
    """Remove each staged file that the notes of a dead task dir name; a note names only a staging file."""
    for note in task_dir.glob(f"*{STAGED_NOTE}"):
        with contextlib.suppress(OSError, ValueError):
            staged = Path(note.read_text(encoding="utf-8"))
            if staged.name.startswith(STAGE_PREFIX) and f"{staged.name}{STAGED_NOTE}" == note.name:
                staged.unlink(missing_ok=True)


def temp_root() -> Path:
    """The configured temp dir, also when config.directories.temp points at a task dir inside it."""
    temp = config.directories.temp
    return temp.parent if temp.name.startswith(TASK_PREFIX) else temp


LOW_FREE_SPACE = 1024**3
"""Free bytes on the temp volume below which a failure line names them."""


def low_free_space(e: BaseException) -> str:
    """``", 38.0 MB free on <temp>"`` when the temp volume is nearly full at ``e``'s first reading, else empty.

    Code that deletes temp files on a failure reads it first. The reading is kept on ``e``, so a later report,
    also one after the task temp dir is gone, gives the first reading.
    """
    if (cached := getattr(e, "free_space", None)) is not None:
        return str(cached)
    temp = temp_root()
    try:
        free = shutil.disk_usage(temp).free
    except OSError:
        free = LOW_FREE_SPACE
    note = f", {filesize.decimal(free)} free on {temp}" if free < LOW_FREE_SPACE else ""
    e.free_space = note  # type: ignore[attr-defined]
    return note


def resume_stash() -> Path | None:
    """The dir beside the task dirs that keeps a failed track's segments for the next run.

    None outside a task dir: there config.directories.temp itself outlives the run.
    """
    root = temp_root()
    return None if root == config.directories.temp else root / RESUME_STASH


@contextmanager
def task_temp_dir(task_id: str | None = None) -> Iterator[Path]:
    """Point config.directories.temp at a private dir for this task. Remove it on any exit."""
    root = config.directories.temp
    root.mkdir(parents=True, exist_ok=True)
    sweep_task_dirs(root)

    task_dir = root / f"{TASK_PREFIX}{task_id or uuid.uuid4().hex[:12]}"
    task_dir.mkdir(parents=True, exist_ok=True)
    lock = FileLock(task_dir / LOCK_NAME)
    lock.acquire()
    config.directories.temp = task_dir
    try:
        yield task_dir
    finally:
        config.directories.temp = root
        # empty it under the lock, so the sweep of another run never takes from a half-deleted task dir
        with contextlib.suppress(OSError):
            for child in task_dir.iterdir():
                if child.name == LOCK_NAME:
                    continue
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    with contextlib.suppress(OSError):
                        child.unlink()
        lock.release()
        shutil.rmtree(task_dir, ignore_errors=True)


def _slot_held(path: str) -> bool:
    """Return True if another holder currently locks the slot file at `path`.

    Uses direct non-blocking flock on POSIX to avoid constructing a FileLock per file during
    every slot scan; falls back to FileLock on Windows.
    """
    if sys.platform != "win32":
        import fcntl

        try:
            fd = os.open(path, os.O_RDWR)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        finally:
            os.close(fd)
        return False
    probe = FileLock(path)
    try:
        probe.acquire(timeout=0)
    except Timeout:
        return True
    else:
        probe.release()
        return False


class _SlotHandle:
    """Held slot lock backed by direct flock on POSIX or FileLock on Windows."""

    __slots__ = ("_fd", "_lock")

    def __init__(self, *, fd: int | None = None, lock: FileLock | None = None) -> None:
        self._fd = fd
        self._lock = lock

    def release(self) -> None:
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)
        elif self._lock is not None:
            lock, self._lock = self._lock, None
            lock.release()


def _try_acquire_slot(path: str) -> _SlotHandle | None:
    if sys.platform != "win32":
        import fcntl

        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return None
        return _SlotHandle(fd=fd)
    lock = FileLock(path)
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return None
    return _SlotHandle(lock=lock)


@contextmanager
def _claim_lock(path: str) -> Iterator[None]:
    """Serialize slot admission across threads and processes sharing one temp root."""
    if sys.platform != "win32":
        import fcntl

        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)
        return
    with FileLock(path, poll_interval=CLAIM_POLL):
        yield


@contextmanager
def processing_slot(kind: str, limit: int | None) -> Iterator[None]:
    """Hold one of ``limit`` slots of ``kind`` for the block, waiting for a free one. None is no limit.

    Each slot is a lock file beside the task dirs, so every thread and process on this temp root,
    concurrent serve jobs included, counts against the same limit. The OS frees a killed holder's lock.
    Holders started under different limits, as after a config reload, all wait for the strictest one.
    An unlimited holder takes a slot too, and a waiting capped claimant registers its cap via a waiter
    lock so an unlimited worker cannot admit new work ahead of a stricter pending cap.
    """
    slots = temp_root() / SLOTS_DIR
    if not slots.is_dir():
        slots.mkdir(parents=True, exist_ok=True)
    claim_lock_path = str(slots / f"{kind}.lock")
    waiter: _SlotHandle | None = None
    waiter_path: Path | None = None
    try:
        while True:
            # one claim at a time, so waiter registration and admission are serialized together
            with _claim_lock(claim_lock_path):
                slot = claim_slot(slots, kind, limit)
                if slot:
                    if waiter is not None:
                        waiter.release()
                        if waiter_path is not None:
                            drop_lock_file(waiter_path)
                        waiter = None
                        waiter_path = None
                elif limit is not None and waiter is None:
                    waiter_path = slots / f"{kind}-want-{limit}-{os.getpid()}-{threading.get_ident()}.lock"
                    waiter = _try_acquire_slot(str(waiter_path))
            if slot:
                try:
                    yield
                finally:
                    slot.release()
                return
            time.sleep(SLOT_POLL)
    finally:
        if waiter is not None:
            waiter.release()


def drop_lock_file(path: Path) -> None:
    """Delete a released waiter's lock file. Only under the claim lock, the one place a waiter registers."""
    with contextlib.suppress(OSError):  # filelock on Windows unlinks on release, or refuses while it is open elsewhere
        path.unlink()


def claim_slot(slots: Path, kind: str, limit: int | None) -> _SlotHandle | None:
    """Lock a free ``<kind>-<limit>-<i>.lock`` slot, or None while the holders fill the strictest active or pending limit."""
    held_limits: list[float] = []
    pending_limits: list[float] = []
    prefix = f"{kind}-"
    limit_tag = UNLIMITED if limit is None else str(limit)
    own_prefix = f"{kind}-{limit_tag}-"
    candidate: _SlotHandle | None = None
    try:
        with os.scandir(slots) as entries:
            for entry in entries:
                name = entry.name
                if not (name.startswith(prefix) and name.endswith(".lock")):
                    continue
                stem = name[:-5]
                parts = stem.split("-")
                if len(parts) < 3:
                    continue
                waiting = stem.startswith(f"{kind}-want-") and len(parts) >= 4
                if (
                    candidate is None
                    and not waiting
                    and name.startswith(own_prefix)
                    and parts[-1].isdigit()
                    and (limit is None or int(parts[-1]) < limit)
                ):
                    acquired = _try_acquire_slot(entry.path)
                    if acquired is not None:
                        candidate = acquired
                        continue
                    held_limits.append(math.inf if limit is None else limit)
                    continue
                if _slot_held(entry.path):
                    if waiting:
                        pending_limits.append(int(parts[2]))
                    else:
                        held = parts[-2]
                        held_limits.append(math.inf if held == UNLIMITED else int(held))
                elif waiting:  # its claimant got a slot, gave up or was killed
                    drop_lock_file(Path(entry.path))
        effective = min([math.inf if limit is None else limit, *held_limits, *pending_limits])
        if len(held_limits) >= effective:
            if candidate is not None:
                candidate.release()
                candidate = None
            return None
        if candidate is not None:
            claimed, candidate = candidate, None
            return claimed
        for i in itertools.count() if limit is None else range(limit):
            if (slot := _try_acquire_slot(str(slots / f"{own_prefix}{i}.lock"))) is not None:
                return slot
        return None
    finally:
        if candidate is not None:
            candidate.release()


def with_task_temp(fn: Callable[P, R]) -> Callable[P, R]:
    """Call the wrapped callable inside its own task temp dir."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        with task_temp_dir():
            return fn(*args, **kwargs)

    return wrapper
