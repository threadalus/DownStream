"""Download shutdown when the jobs belong to another event loop, which has stopped, closed or stalled.

Every loop here is real and runs on its own thread, and every worker is a real child process. Each call that could
hang runs under ``within``, so a hang fails its test and the run goes on.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import select
import signal
import sys
import threading
import weakref
from asyncio import unix_events
from collections.abc import Callable, Coroutine, Iterator
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from downstream.downloader.core.api import api_proxy, download_manager, job_channel
from downstream.downloader.core.api.download_manager import DownloadJob, DownloadQueueManager, JobStatus
from downstream.downloader.core.api.events import bus, put_latest
from downstream.downloader.core.api.job_channel import WorkerProcess

pytestmark = pytest.mark.unit

LIMIT = 10.0
"""Far longer than any step here takes, so only a hang reaches it."""
ENDS = {status.value for status in download_manager.TERMINAL_STATUSES}

WORKER = """
import os, signal, sys
signal.alarm(60)  # a broken test leaves no worker behind
if sys.argv[2] == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
os.write(int(sys.argv[1]), b"r")
while True:
    signal.pause()
"""


def within(call: Callable[[], Any], limit: float = LIMIT) -> Any:
    """Return what ``call`` returns or raises; fail when it takes longer than ``limit`` seconds."""
    outcome: list[Any] = []

    def run() -> None:
        try:
            outcome.append((call(), None))
        except BaseException as error:  # noqa: BLE001 - raised again in the test's thread
            outcome.append((None, error))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(limit)
    if not outcome:
        pytest.fail(f"still running after {limit:g} seconds")
    value, error = outcome[0]
    if error is not None:
        raise error
    return value


def shut_down(manager: DownloadQueueManager) -> None:
    """Shut the manager down on a loop of its own, as a later ``asyncio.run`` does."""
    within(lambda: asyncio.run(manager.shutdown()))


class WatchedLoop(asyncio.SelectorEventLoop):
    """A real loop that runs ``on_check`` right after another thread has seen it run for the nth time."""

    checks_left = 0
    on_check: Callable[[], None] | None = None

    def is_running(self) -> bool:
        running = super().is_running()
        if running and self.on_check is not None and asyncio._get_running_loop() is not self:
            self.checks_left -= 1
            if self.checks_left <= 0:
                action, self.on_check = self.on_check, None
                action()
        return running  # what the caller saw, however the loop has changed since


class Owner:
    """The loop that a manager's jobs belong to, on its own thread."""

    def __init__(self) -> None:
        self.loop = WatchedLoop()
        self.stalled = threading.Event()
        self.resume = threading.Event()
        self.run()

    def run(self) -> None:
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def call(self, work: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run_coroutine_threadsafe(work, self.loop).result(LIMIT)

    def stall(self) -> None:
        """Block the loop inside one callback: it still runs, but gets nothing done until ``resume`` is set."""

        def block() -> None:
            self.stalled.set()
            self.resume.wait()

        self.loop.call_soon_threadsafe(block)
        assert self.stalled.wait(LIMIT)

    def leave(self, how: str) -> None:
        """Stop the loop with its tasks still pending, and close it too when ``how`` is ``closed``."""
        self.resume.set()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.left(how)

    def left(self, how: str) -> None:
        self.thread.join(LIMIT)
        assert not self.thread.is_alive()
        if how == "closed":
            self.loop.close()

    def finish(self) -> None:
        """Run a loop that has not closed until each of its tasks has ended."""

        async def end_tasks() -> None:
            others = asyncio.all_tasks() - {asyncio.current_task()}
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)

        self.resume.set()
        if self.loop.is_closed():
            return
        if not self.thread.is_alive():
            self.run()
        self.call(end_tasks())
        self.leave("closed")


class Downloads:
    """A manager whose jobs run on an ``Owner``; each job downloads until something cancels it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, history: Path) -> None:
        self.monkeypatch = monkeypatch
        self.history = history
        self.seq = bus.seq
        self.owner = Owner()
        self.manager = DownloadQueueManager(max_concurrent_downloads=1)
        self.processes: list[WorkerProcess] = []

    def start(self, count: int = 1) -> list[DownloadJob]:
        """Start ``count`` jobs on the owner and return once each one is downloading."""
        started = threading.Semaphore(0)

        async def download(job: DownloadJob) -> None:
            started.release()
            await asyncio.Event().wait()

        self.monkeypatch.setattr(self.manager, "execute_download", download)
        jobs = self._run_jobs(count)
        for _ in jobs:
            assert started.acquire(timeout=LIMIT)
        return jobs

    def start_processes(self, count: int = 1, kind: str = "obedient") -> list[DownloadJob]:
        """Start ``count`` jobs on the owner, each with a real child process that is ready for its signals."""
        ready, tell = os.pipe()
        spawned = threading.Semaphore(0)
        spawn = asyncio.create_subprocess_exec

        async def spawn_worker(*_args: str, pass_fds: tuple[int, ...] = (), **kwargs: Any) -> Any:
            process = await spawn(sys.executable, "-c", WORKER, str(tell), kind, pass_fds=(*pass_fds, tell), **kwargs)
            spawned.release()
            return process

        self.monkeypatch.setattr(api_proxy, "recheck", lambda *_args, **_kwargs: None)
        self.monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_worker)
        try:
            jobs = self._run_jobs(count)
            for _ in jobs:
                assert spawned.acquire(timeout=LIMIT)
                assert select.select([ready], [], [], LIMIT)[0], "the worker process never started"
                os.read(ready, 1)
        finally:
            os.close(ready)
            os.close(tell)
        self.owner.call(asyncio.sleep(0))  # the manager registers a process in the step that spawned it
        self.processes += [self.manager._workers[job.job_id] for job in jobs]
        return jobs

    def _run_jobs(self, count: int) -> list[DownloadJob]:
        self.manager.max_concurrent_downloads = count
        jobs = [self.manager.create_job("EXAMPLE", f"title-{number}") for number in range(count)]
        self.owner.call(self.manager.start_workers())
        return jobs

    def records(self, job: DownloadJob) -> list[dict[str, Any]]:
        lines = self.history.read_text(encoding="utf-8").splitlines() if self.history.exists() else []
        return [record for record in map(json.loads, lines) if record["job_id"] == job.job_id]

    def ends(self, job: DownloadJob) -> list[str]:
        """The terminal events published for ``job``."""
        events = [item["data"] for item in bus.since(self.seq) if item["event"] == "job"]
        return [data["event"] for data in events if data["job_id"] == job.job_id and data["event"] in ENDS]

    def assert_recorded_once(self, job: DownloadJob, status: JobStatus = JobStatus.CANCELLED) -> None:
        assert job.status is status
        assert job.completed_time is not None
        records = [(record["status"], record["completed_time"]) for record in self.records(job)]
        assert records == [(status.value, job.completed_time.isoformat())]
        assert self.ends(job) == [status.value]


@pytest.fixture
def downloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Downloads]:
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    monkeypatch.setattr(job_channel, "job_temp_root", lambda: jobs)
    made = Downloads(monkeypatch, tmp_path / "api_history.jsonl")
    yield made
    for worker in made.processes:
        if worker.returncode is not None:
            continue
        # The child watcher can have reaped the process without the stopped loop ever seeing its exit.
        pid = worker.process.pid
        with suppress(ChildProcessError):
            if not os.waitpid(pid, os.WNOHANG)[0]:
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
    made.owner.finish()


@pytest.fixture(params=["pidfd", "thread"])
def child_watcher(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """How the owner learns of a child's exit: Linux's pidfd, or the waiting thread used everywhere else."""
    if request.param == "thread":
        monkeypatch.setattr(unix_events, "can_use_pidfd", lambda: False)
        if sys.version_info < (3, 14):  # the policy keeps one watcher for every loop
            monkeypatch.setattr(asyncio.get_event_loop_policy(), "_watcher", None, raising=False)
    elif not unix_events.can_use_pidfd():
        pytest.skip("this kernel has no pidfd")
    return str(request.param)


def assert_gone(pid: int) -> None:
    """No process and no zombie has ``pid``."""
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


LEAVES = pytest.mark.parametrize("how", ["stopped", "closed"])


@LEAVES
def test_a_job_on_a_stranded_loop_is_recorded_once(downloads: Downloads, how: str) -> None:
    [job] = downloads.start()
    downloads.owner.leave(how)

    shut_down(downloads.manager)
    downloads.assert_recorded_once(job)

    downloads.owner.finish()  # the job's own worker also ends it, when its loop runs again
    downloads.assert_recorded_once(job)


@pytest.mark.parametrize("how", ["stopped", "closed", "restarted"])
@pytest.mark.parametrize("outcome", [JobStatus.COMPLETED, JobStatus.FAILED])
def test_a_download_that_ended_as_its_loop_stopped_is_recorded_once(
    downloads: Downloads, how: str, outcome: JobStatus
) -> None:
    """The download has ended, but its worker never ran again to record it and set its finalizer event."""
    owner = downloads.owner
    notified: list[str] = []
    downloads.monkeypatch.setattr(
        download_manager, "notify_outcome", lambda service, *a, **kw: notified.append(service)
    )

    async def complete_and_stop(job: DownloadJob) -> None:
        job.status = outcome
        owner.loop.stop()
        if outcome is JobStatus.FAILED:
            job.error_message = "download failed"
            raise RuntimeError(job.error_message)

    downloads.monkeypatch.setattr(downloads.manager, "execute_download", complete_and_stop)
    job = downloads.manager.create_job("EXAMPLE", "title")
    owner.loop.call_soon_threadsafe(lambda: owner.loop.create_task(downloads.manager.start_workers()))
    owner.left(how)
    assert downloads.manager._active_downloads[job.job_id].done()
    [worker] = downloads.manager._worker_tasks

    shut_down(downloads.manager)
    downloads.assert_recorded_once(job, outcome)

    if how == "restarted":

        async def wait_for_worker() -> None:
            await asyncio.gather(worker, return_exceptions=True)

        owner.run()
        owner.call(wait_for_worker())
        downloads.assert_recorded_once(job, outcome)

    owner.finish()
    downloads.assert_recorded_once(job, outcome)
    assert notified == [job.service]


@pytest.mark.parametrize("pause", ["clock", "publish"])
def test_shutdown_finishes_a_job_while_its_owner_is_finishing_it(downloads: Downloads, pause: str) -> None:
    manager, owner = downloads.manager, downloads.owner
    [job] = downloads.start()
    stream = manager.subscribe(job.job_id)
    paused, release = threading.Event(), threading.Event()
    publish = manager.publish

    def pause_owner() -> None:
        if threading.current_thread() is owner.thread:
            paused.set()
            release.wait(LIMIT)

    class Clock:
        @staticmethod
        def now() -> datetime:
            pause_owner()
            return datetime(2026, 12, 19, 12, 0, int(threading.current_thread() is owner.thread))

    def slow_publish(job: DownloadJob, event: str) -> Any:
        pause_owner()
        return publish(job, event)

    downloads.monkeypatch.setattr(download_manager, "OTHER_LOOP_LIMIT", 0.1)
    if pause == "clock":
        downloads.monkeypatch.setattr(download_manager, "datetime", Clock)
    else:
        downloads.monkeypatch.setattr(manager, "publish", slow_publish)
    try:
        assert manager.cancel_job(job.job_id)
        assert paused.wait(LIMIT)
        within(lambda: asyncio.run(manager.shutdown()), limit=2)  # before the paused owner can release itself
        downloads.assert_recorded_once(job)
        terminal = stream.get_nowait()
        assert terminal["event"] == "cancelled"
        assert terminal["data"]["completed_time"] == downloads.records(job)[0]["completed_time"]
        assert stream.get_nowait() is None
    finally:
        release.set()
        owner.finish()
    downloads.assert_recorded_once(job)
    assert stream.empty()


@LEAVES
@pytest.mark.parametrize("check", [1, 2, 3])
def test_shutdown_outlives_a_loop_that_leaves_right_after_a_check(downloads: Downloads, check: int, how: str) -> None:
    """Wherever shutdown sees the loop run, the loop can be gone before shutdown uses it."""
    owner = downloads.owner
    [job] = downloads.start()
    owner.stall()  # so nothing that shutdown asks of the loop happens before it leaves
    owner.loop.checks_left, owner.loop.on_check = check, lambda: owner.leave(how)

    shut_down(downloads.manager)
    assert owner.loop.on_check is None, "shutdown never looked at the loop"
    downloads.assert_recorded_once(job)

    owner.finish()
    downloads.assert_recorded_once(job)


@LEAVES
def test_cancel_job_outlives_a_loop_that_leaves_right_after_the_check(downloads: Downloads, how: str) -> None:
    owner = downloads.owner
    [job] = downloads.start()
    owner.stall()
    owner.loop.checks_left, owner.loop.on_check = 1, lambda: owner.leave(how)

    assert within(lambda: downloads.manager.cancel_job(job.job_id)) is True
    assert owner.loop.on_check is None, "cancel_job never looked at the loop"
    assert job.status is JobStatus.CANCELLED
    downloads.manager.clear_finished_jobs()  # a listing without the job must not cost it its record

    shut_down(downloads.manager)
    downloads.assert_recorded_once(job)


@LEAVES
def test_cancel_job_accepts_a_job_whose_loop_has_left(downloads: Downloads, how: str) -> None:
    [job] = downloads.start()
    downloads.owner.leave(how)

    assert within(lambda: downloads.manager.cancel_job(job.job_id)) is True
    assert job.status is JobStatus.CANCELLED


@LEAVES
def test_listeners_left_on_a_stranded_loop_do_not_block_shutdown(downloads: Downloads, how: str) -> None:
    """The streams of a stranded job usually wait on the same loop as the job."""
    [job] = downloads.start()
    stream = downloads.manager.subscribe(job.job_id)

    async def listen() -> asyncio.Queue:
        dashboard = bus.subscribe()
        for queue in (stream, dashboard):
            downloads.owner.loop.create_task(queue.get())
        await asyncio.sleep(0)
        return dashboard

    dashboard = downloads.owner.call(listen())
    try:
        downloads.owner.leave(how)
        shut_down(downloads.manager)
    finally:
        bus.unsubscribe(dashboard)
        # A closed loop never ran the dashboard callback. Release its pending queue getter before GC.
        if downloads.owner.loop.is_closed():
            put_latest(dashboard, None)
    downloads.assert_recorded_once(job)
    assert [stream.get_nowait()["event"], stream.get_nowait()] == ["cancelled", None]


def test_a_stalled_loop_holds_shutdown_only_until_the_limit(downloads: Downloads) -> None:
    downloads.monkeypatch.setattr(download_manager, "OTHER_LOOP_LIMIT", 0.2, raising=False)
    [job] = downloads.start()
    downloads.owner.stall()

    shut_down(downloads.manager)
    downloads.assert_recorded_once(job)

    downloads.owner.finish()  # the stalled worker ends the job too, after shutdown has recorded it
    downloads.assert_recorded_once(job)


def test_a_job_that_finishes_on_another_running_loop_is_left_to_it(downloads: Downloads) -> None:
    """Shutdown waits while the job's own worker records it, however often it has to look."""
    owner = downloads.owner
    recording, release = threading.Event(), threading.Event()
    record, publish = download_manager.record_job_history, downloads.manager.publish_terminal
    publishers: list[threading.Thread] = []

    def slow_record(job: DownloadJob) -> None:
        recording.set()
        release.wait(LIMIT)
        record(job)

    def spy_publish(job: DownloadJob) -> Any:
        publishers.append(threading.current_thread())
        return publish(job)

    downloads.monkeypatch.setattr(download_manager, "record_job_history", slow_record)
    downloads.monkeypatch.setattr(downloads.manager, "publish_terminal", spy_publish)
    [job] = downloads.start()
    assert downloads.manager.cancel_job(job.job_id)
    assert recording.wait(LIMIT)
    owner.loop.checks_left, owner.loop.on_check = 20, release.set

    shut_down(downloads.manager)
    assert publishers == [owner.thread]
    downloads.assert_recorded_once(job)


def test_a_stranded_job_leaves_a_healthy_one_its_time(downloads: Downloads) -> None:
    """A job on the shutdown's own loop still ends on its own worker while another job's loop is gone."""
    manager = downloads.manager
    recording, release = threading.Event(), threading.Event()
    record = download_manager.record_job_history
    [stranded] = downloads.start()
    downloads.owner.leave("stopped")
    healthy = manager.create_job("EXAMPLE", "healthy")

    def slow_record(job: DownloadJob) -> None:
        if job is healthy:
            recording.set()
            release.wait(LIMIT)
        record(job)

    downloads.monkeypatch.setattr(download_manager, "record_job_history", slow_record)

    async def shut_down_beside_a_healthy_job() -> None:
        manager._worker_tasks.append(asyncio.create_task(manager.download_worker("healthy")))
        while healthy.job_id not in manager._active_downloads:
            await asyncio.sleep(0)
        shutdown = asyncio.create_task(manager.shutdown())
        try:
            assert await asyncio.to_thread(recording.wait, LIMIT)
            for _ in range(20):  # every step shutdown can take while the healthy job is still being recorded
                await asyncio.sleep(0)
        finally:
            release.set()
        await shutdown

    within(lambda: asyncio.run(shut_down_beside_a_healthy_job()))
    downloads.assert_recorded_once(healthy)
    downloads.assert_recorded_once(stranded)


@LEAVES
def test_shutdown_reaps_the_worker_of_a_stranded_loop(child_watcher: str, downloads: Downloads, how: str) -> None:
    [job] = downloads.start_processes()
    [worker] = downloads.processes
    downloads.owner.leave(how)

    shut_down(downloads.manager)
    assert_gone(worker.process.pid)
    # the waiting thread takes the exit code with it, and 255 is asyncio's code for an unknown one
    assert worker.returncode in ((-signal.SIGTERM,) if child_watcher == "pidfd" else (-signal.SIGTERM, 255))
    downloads.assert_recorded_once(job)


@pytest.mark.parametrize("how", ["stopped", "closed", "stalled"])
def test_stop_kills_and_reaps_a_worker_that_ignores_sigterm(child_watcher: str, downloads: Downloads, how: str) -> None:
    downloads.start_processes(kind="stubborn")
    [worker] = downloads.processes
    downloads.owner.stall()
    if how != "stalled":
        downloads.owner.leave(how)

    within(lambda: asyncio.run(worker.stop(grace=0.1)))
    assert_gone(worker.process.pid)
    assert worker.returncode in ((-signal.SIGKILL,) if child_watcher == "pidfd" else (-signal.SIGKILL, 255))


def test_a_worker_that_outlives_its_kill_is_reported(downloads: Downloads) -> None:
    """The system can hold a killed process, so the wait for it has a limit."""
    downloads.start_processes(kind="stubborn")
    [worker] = downloads.processes
    downloads.owner.leave("stopped")
    downloads.monkeypatch.setattr(worker, "kill", lambda: None)
    downloads.monkeypatch.setattr(job_channel, "KILL_WAIT", 0.1)

    with pytest.raises(TimeoutError, match="outlived its kill"):
        within(lambda: asyncio.run(worker.stop(grace=0.1)))


def test_a_startup_sweep_that_never_ends_holds_shutdown_only_until_the_limit(downloads: Downloads) -> None:
    started, finish = threading.Event(), threading.Event()

    def sweep() -> None:
        started.set()
        finish.wait()

    downloads.monkeypatch.setattr(download_manager, "sweep_job_dirs", sweep)
    downloads.monkeypatch.setattr(download_manager, "OTHER_LOOP_LIMIT", 0.2)

    async def make() -> DownloadQueueManager:  # on the owner, so the sweep is the owner's task
        return DownloadQueueManager(max_concurrent_downloads=1)

    try:
        downloads.manager = downloads.owner.call(make())
        assert started.wait(LIMIT)
        [job] = downloads.start()
        downloads.owner.leave("stopped")
        shut_down(downloads.manager)
        downloads.assert_recorded_once(job)
    finally:
        finish.set()


def test_a_worker_that_fails_to_stop_leaves_the_rest_of_shutdown_to_finish(
    downloads: Downloads, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = downloads.start_processes(2)
    broken, healthy = downloads.processes
    downloads.owner.leave("stopped")

    async def fail(grace: float = 5) -> None:
        raise OSError("cannot signal this worker https://cdn.example/v.mpd?token=hunter2")

    downloads.monkeypatch.setattr(broken, "stop", fail)

    shut_down(downloads.manager)
    assert_gone(healthy.process.pid)
    assert "cannot signal this worker https://cdn.example/v.mpd" in caplog.text
    assert "hunter2" not in caplog.text
    downloads.assert_recorded_once(first)
    downloads.assert_recorded_once(second)


@LEAVES
def test_a_second_shutdown_records_and_signals_nothing_more(downloads: Downloads, how: str) -> None:
    [job] = downloads.start_processes()
    [worker] = downloads.processes
    downloads.owner.leave(how)

    async def twice_at_once() -> None:
        await asyncio.gather(downloads.manager.shutdown(), downloads.manager.shutdown())

    within(lambda: asyncio.run(twice_at_once()))
    assert_gone(worker.process.pid)
    downloads.assert_recorded_once(job)

    signals: list[tuple[int, int]] = []
    with downloads.monkeypatch.context() as patched:
        # the system can have given the pid to another program by now
        patched.setattr(os, "killpg", lambda pid, sig: signals.append((pid, sig)))
        within(lambda: asyncio.run(worker.stop()))
        shut_down(downloads.manager)
        downloads.owner.finish()  # the job's own cleanup runs too, when its loop runs again
    assert signals == []
    downloads.assert_recorded_once(job)


def test_concurrent_reapers_kill_the_group_only_once(downloads: Downloads) -> None:
    downloads.start_processes(kind="stubborn")
    [worker] = downloads.processes
    downloads.owner.leave("stopped")
    signals: list[int] = []
    killpg = os.killpg

    def send(pid: int, sig: int) -> None:
        signals.append(sig)
        if len(signals) == 1:
            killpg(pid, sig)

    async def reap_twice() -> None:
        await asyncio.gather(worker.reap(grace=0.1), worker.reap(grace=0.1))

    assert worker.terminate()
    with downloads.monkeypatch.context() as patched:
        patched.setattr(os, "killpg", send)
        within(lambda: asyncio.run(reap_twice()))
        assert_gone(worker.process.pid)
        shut_down(downloads.manager)  # the manager still holds the reaped worker
    assert signals == [signal.SIGKILL]


@pytest.mark.parametrize("start", ["start", "start_processes"])
def test_a_job_collected_with_its_closed_loop_does_nothing_more(downloads: Downloads, start: str) -> None:
    """Python can collect the job's coroutines inside any call, so one that takes a lock or a thread can deadlock."""
    manager, owner = downloads.manager, downloads.owner
    recording, release = threading.Event(), threading.Event()
    record = download_manager.record_job_history

    def slow_record(job: DownloadJob) -> None:
        recording.set()
        release.wait(LIMIT)
        record(job)

    async def cancel(job: DownloadJob) -> None:
        manager.cancel_job(job.job_id)

    gc.disable()
    try:
        [running] = getattr(downloads, start)()
        queued = manager.create_job("EXAMPLE", "queued")
        downloads.monkeypatch.setattr(download_manager, "record_job_history", slow_record)
        owner.call(cancel(queued))
        assert recording.wait(LIMIT)
        owner.leave("stopped")
        release.set()
        assert manager._history_task is not None
        tasks = [weakref.ref(task) for task in (manager._active_downloads[running.job_id], manager._history_task)]
        shut_down(manager)
        owner.loop.close()
        downloads.processes.clear()

        work: list[Any] = []
        downloads.monkeypatch.setattr(os, "killpg", lambda *args: work.append(args))

        async def collect() -> None:
            loop = asyncio.get_running_loop()
            downloads.monkeypatch.setattr(loop, "run_in_executor", lambda *args: work.append(args))
            with manager._history_lock:
                gc.collect()

        within(lambda: asyncio.run(collect()))
    finally:
        release.set()
        gc.enable()
    assert [task() for task in tasks] == [None, None]
    assert work == []
    downloads.assert_recorded_once(running)
    downloads.assert_recorded_once(queued)


def test_shutdown_on_the_jobs_own_loop_records_each_job_once(downloads: Downloads) -> None:
    running, *_ = downloads.start_processes()
    [worker] = downloads.processes
    queued = downloads.manager.create_job("EXAMPLE", "queued")

    downloads.owner.call(downloads.manager.shutdown())
    assert_gone(worker.process.pid)
    assert worker.returncode == -signal.SIGTERM
    downloads.assert_recorded_once(running)
    downloads.assert_recorded_once(queued)


def test_active_job_cannot_publish_a_terminal_event(downloads: Downloads) -> None:
    manager = downloads.manager
    [job] = downloads.start()
    queue = manager.subscribe(job.job_id)
    reloads: list[bool] = []
    downloads.monkeypatch.setattr(manager, "schedule_pending_reload", lambda: reloads.append(True))
    assert manager.publish_terminal(job) is False
    within(lambda: asyncio.run(manager._finalize_job(job)))
    assert not downloads.records(job)
    assert queue.empty()
    assert reloads == []
    assert job.completed_time is None
    shut_down(manager)
    downloads.assert_recorded_once(job)
    assert queue.get_nowait()["event"] == "cancelled"
    assert queue.get_nowait() is None
    assert reloads == [True]


def test_reap_skips_owner_wait_if_exit_collected_during_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    process = Mock(spec=asyncio.subprocess.Process, returncode=None, pid=123)
    worker = WorkerProcess("test", process, {})
    monkeypatch.setattr(os, "waitpid", lambda pid, flags: (pid, 0))
    monkeypatch.setattr(worker, "kill", worker._collect_exit)
    within(lambda: asyncio.run(worker.reap(grace=0)))
    assert worker.returncode == 0
    process.wait.assert_not_awaited()


def test_terminate_is_refused_after_kill_before_exit_collection(downloads: Downloads) -> None:
    downloads.start_processes(kind="stubborn")
    [worker] = downloads.processes
    downloads.owner.leave("stopped")
    worker.kill()
    assert worker.returncode is None
    signals: list[int] = []
    with downloads.monkeypatch.context() as patched:
        patched.setattr(os, "killpg", lambda pid, sig: signals.append(sig))
        assert worker.terminate() is False
        assert signals == []
    within(lambda: asyncio.run(worker.reap(grace=0)))
    assert_gone(worker.process.pid)
