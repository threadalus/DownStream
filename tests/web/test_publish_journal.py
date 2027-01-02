"""A kill part way through publishing a multi-file direct download is settled from its journal (#204)."""

from __future__ import annotations

import contextlib
import errno
import importlib
import json
import os
import shutil
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from downstream.web import jobs

FILES = ("movie.mkv", "movie.en.srt", "movie.fr.srt")


class Killed(BaseException):
    """Stands in for SIGKILL: nothing in the publish loop catches it, so the loop just stops."""


@pytest.fixture
def env(tmp_path, monkeypatch):
    downloads = tmp_path / "dl"
    downloads.mkdir()
    (tmp_path / "config.yaml").write_text("defaults: {}\nseries: {}\n", encoding="utf-8")
    monkeypatch.setenv("TZ", "Australia/Melbourne")
    monkeypatch.setenv("SONARR_URL", "http://sonarr")
    monkeypatch.setenv("SONARR_API_KEY", "k")
    monkeypatch.setenv("DOWNSTREAM_DATA", str(tmp_path))
    monkeypatch.setenv("DOWNLOADS", str(downloads))
    import downstream.web.sync as sync

    sync = importlib.reload(sync)
    out = downloads / "target"
    out.mkdir()
    for name in FILES[:2]:
        (out / name).write_bytes(f"old {name}".encode())
    req = jobs.DirectDownloadRequest(
        "RTLP", "m204", (jobs.DirectItemRequest("a", None, "A"),), output_dir=str(out)
    ).to_normalized_request(downloads)
    store = sync.job_store()
    batch = store.admit(req).job_id
    run = sync.EpisodeRun(
        {},
        {"service": "RTLP"},
        "direct",
        batch=batch,
        direct_child=store.get_job(batch).children[0],
        coordinator=sync.COORDINATOR,
    )
    stage = downloads / ".downstream-staging" / run.id  # as _submit_direct names it
    stage.mkdir(parents=True)
    for name in FILES:
        (stage / name).write_bytes(f"new {name}".encode())
    yield sync, run, stage, out
    run.finish("failed", "cleanup")


def _publish(sync, run, stage, out, policy="replace"):
    return sync._publish_staged_direct_outputs(
        run, stage, out, [FILES[0]], str(stage), require_video=True, policy=policy
    )


def _kill_on_move(sync, monkeypatch, nth: int, *, after: bool = False, copy_only: bool = False) -> None:
    real = sync._move_with_exdev_fallback
    calls = 0

    def move(src: Path, dst: Path, on_copy=None) -> None:
        nonlocal calls
        calls += 1
        if calls == nth and copy_only:
            with monkeypatch.context() as m:  # the real cross-device path, killed after the copy lands
                _cross_device(sync, m, kill_at=src)
                real(src, dst, on_copy)
        if calls == nth and not after:
            raise Killed
        real(src, dst, on_copy)
        if calls == nth:
            raise Killed

    monkeypatch.setattr(sync, "_move_with_exdev_fallback", move)


def _cross_device(sync, m, *, kill_at: Path) -> None:
    """Every rename out of ``kill_at``'s folder crosses a filesystem, and removing ``kill_at`` is a kill."""
    real_replace, real_unlink = sync.os.replace, Path.unlink

    def replace(src, dst):
        if Path(src).parent == kill_at.parent:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_replace(src, dst)

    def unlink(self, missing_ok=False):
        if self == kill_at:
            raise Killed
        return real_unlink(self, missing_ok=missing_ok)

    m.setattr(sync.os, "replace", replace)
    m.setattr(Path, "unlink", unlink)


def _contents(folder: Path) -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted(folder.iterdir()) if p.is_file()}


def test_kill_mid_publish_then_cleanup_restores_destination(env, monkeypatch):
    sync, run, stage, out = env
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    # The kill left a partial set: the first file is new, the second original sits in its backup.
    assert journal.is_file()
    assert (out / "movie.mkv").read_text() == "new movie.mkv" and not (out / "movie.en.srt").exists()

    sync._discard_staging(stage, sync.COORDINATOR)

    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}
    assert not stage.exists() and not journal.exists()


def test_kill_mid_publish_then_resume_publishes_every_file(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    _kill_on_move(sync, monkeypatch, 3)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)

    outcome, published = _publish(sync, run, stage, out)

    assert outcome == "downloaded"
    assert sorted(published) == sorted(str(out / name) for name in FILES)
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert not list(out.glob(".downstream-backup-*"))
    assert sync._publish_journal_path(stage, sync.COORDINATOR).exists()
    run.finish(outcome)
    sync._discard_staging(stage, sync.COORDINATOR)
    assert not sync._publish_journal_path(stage, sync.COORDINATOR).exists()


def test_kill_after_last_move_keeps_the_finished_publish(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    _kill_on_move(sync, monkeypatch, len(FILES), after=True)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    assert sync._publish_journal_path(stage, sync.COORDINATOR).is_file()

    # Every file reached its destination, so recovery keeps it and reports it instead of undoing it.
    outcome, published = _publish(sync, run, stage, out)
    assert outcome == "downloaded"
    assert sorted(published) == sorted(str(out / name) for name in FILES)
    sync._discard_staging(stage, sync.COORDINATOR)
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert not stage.exists()


def test_kill_between_cross_device_copy_and_source_removal(env, monkeypatch):
    sync, run, stage, out = env
    _kill_on_move(sync, monkeypatch, 2, copy_only=True)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    assert (out / FILES[1]).read_text() == f"new {FILES[1]}" and (stage / FILES[1]).exists()

    sync._discard_staging(stage, sync.COORDINATOR)

    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}


def test_kill_before_backup_never_takes_the_original(env, monkeypatch):
    sync, run, stage, out = env
    # The staged sidecar has the same size and time as the original it would replace.
    original = out / FILES[1]
    original.write_bytes((stage / FILES[1]).read_bytes().replace(b"new", b"old"))
    shutil.copystat(stage / FILES[1], original)
    # A worker writes staging, so a file it plants there must not pass for the backup of the original.
    (stage / ".backup").mkdir()
    (stage / ".backup" / FILES[1]).write_bytes(b"forged")
    real_replace = sync.os.replace

    def replace(src, dst):
        if Path(src) == original:
            raise Killed
        return real_replace(src, dst)

    monkeypatch.setattr(sync.os, "replace", replace)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync.os, "replace", real_replace)

    sync._discard_staging(stage, sync.COORDINATOR)

    assert original.read_text() == f"old {FILES[1]}"
    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}


def test_journal_naming_paths_outside_downloads_is_refused(env, tmp_path):
    sync, run, stage, out = env
    victim = tmp_path / "elsewhere.txt"
    victim.write_text("keep")
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    journal.parent.mkdir(parents=True, exist_ok=True)
    stamp = victim.stat()
    entry = {
        "src": str(stage.resolve() / "x"),
        "dst": str(victim),
        "had_original": False,
        "backups": [],
        "size": stamp.st_size,
        "mtime": stamp.st_mtime,
    }
    entry["ino"] = stamp.st_ino
    journal.write_text(json.dumps([entry]))

    with pytest.raises(sync.JobFailed, match="interrupted publish"):
        _publish(sync, run, stage, out)
    sync._discard_staging(stage, sync.COORDINATOR)

    assert victim.read_text() == "keep" and stage.exists() and journal.exists()


def _startup(sync, monkeypatch, run, status: str) -> None:
    """Restart the queue with the run's attempt still on record, its worker answering ``status`` for it."""
    import downstream.web.web as web

    web = importlib.reload(web)
    store = sync.job_store()
    store.start_child_attempt(run.card["batch"], run.card["childId"], "attempt-204", backend="")
    run.card["job_id"] = "attempt-204"
    run.save()
    run.coordinator.active_runs.discard(run.id)
    monkeypatch.setattr(web.sonarr_sync, "probe_attempt", lambda *_a, **_k: jobs.AttemptObservation(status))
    monkeypatch.setattr(web, "launch_durable_records", lambda *_a, **_k: 0)
    web.resume_queue()


def test_startup_settles_a_journal_whose_worker_forgot_the_attempt(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)

    _startup(sync, monkeypatch, run, "missing")  # the worker answers 404: no resumed run will publish again

    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}
    assert not sync._publish_journal_path(stage, sync.COORDINATOR).exists() and not stage.exists()


def test_startup_leaves_a_live_attempts_journal_to_its_resumed_run(env, monkeypatch):
    sync, run, stage, out = env
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    journal = sync._publish_journal_path(stage, run.coordinator)
    before = _contents(out), _contents(stage), journal.read_bytes()

    _startup(sync, monkeypatch, run, "downloading")

    assert sync.completed_publish(run.card["batch"], run.durable_child(), run.coordinator) is None
    assert (_contents(out), _contents(stage), journal.read_bytes()) == before


def test_startup_does_not_repeat_a_success_saved_by_another_run_of_the_attempt(env):
    sync, run, stage, out = env
    coord, store = run.coordinator, run.coordinator.job_store()
    batch, child_id = run.card["batch"], run.card["childId"]
    child = store.start_child_attempt(batch, child_id, "first").children[0]
    run.card["job_id"] = "first"
    run.save()
    _, files = _publish(sync, run, stage, out)
    coord.active_runs.discard(run.id)
    resumed = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch=batch, direct_child=child)
    resumed.card.update(job_id="first", output_files=files)
    resumed.finish("downloaded")

    sync.settle_publish_journals(store.load(), coord)

    assert sync.list_run_cards() == [resumed.card]
    assert resumed.card["outcome"] == "downloaded"
    assert not sync._publish_journal_path(stage, coord).exists()


@pytest.fixture
def adopted(env, monkeypatch):
    sync, run, stage, out = env
    coord = run.coordinator
    store = coord.job_store()
    batch, child_id = run.card["batch"], run.card["childId"]
    job = store.start_child_attempt(batch, child_id, "worker-job")
    coord.active_runs.discard(run.id)
    marker = sync._unpublished_marker(coord, job.children[0])
    marker.touch()

    def resume(publisher, batch, child, backend):
        publisher.attempt_generation = child.attempt_generation
        publisher.card.update(job_id=child.attempt_job_id, staging_dir=str(stage), output_files=[FILES[0]])
        publisher.save()
        return "downloaded"

    monkeypatch.setattr(sync, "resume_durable_attempt", resume)
    monkeypatch.setattr(coord.engine.system, "config", lambda: SimpleNamespace(dl={}))
    monkeypatch.setattr(sync, "_resolve_direct_existing_file_policy", lambda *_: "replace")
    return sync, job, stage, out, marker


@pytest.mark.parametrize("saved_attempt", [True, False])
def test_adopted_attempt_has_one_download_in_activity(adopted, saved_attempt):
    import downstream.web.web as web

    sync, job, stage, out, _ = adopted
    child = job.children[0]
    original = sync.read_run_card(stage.name)
    original["staging_dir"] = str(stage)
    if saved_attempt:
        original["job_id"] = child.attempt_job_id
    sync.write_run_card(stage.name, original)

    sync.run_direct_child(job, child)

    page = web._paginated_runs(sync.COORDINATOR, limit=1, offset=0, outcome="all", run_id=None)
    assert page["total"] == page["counts"]["downloaded"] == 1
    assert page["counts"]["stopped"] == 0 and not page["has_more"]
    (download,) = sync.list_run_cards()
    assert page["items"] == [download]
    assert download["outcome"] == "downloaded" and download["job_id"] == child.attempt_job_id
    assert set(download["output_files"]) == {str(out / name) for name in FILES}


def test_separate_retry_keeps_the_previous_attempt_in_activity(adopted):
    sync, job, stage, _, _ = adopted
    store, child = sync.job_store(), job.children[0]
    previous = sync.read_run_card(stage.name)
    previous["job_id"] = child.attempt_job_id
    sync.write_run_card(stage.name, previous)
    store.fail_child(job.id, child.id, jobs.classify_failure())
    store.retry_item(job.id, child.id)
    retry = store.start_child_attempt(job.id, child.id, "new-worker-job")

    sync.run_direct_child(retry, retry.children[0])

    assert sync.read_run_card(stage.name) == previous
    assert [(c["job_id"], c["outcome"]) for c in sync.list_run_cards()] == [
        ("new-worker-job", "downloaded"),
        ("worker-job", None),
    ]


@pytest.mark.parametrize("limit", ["count", "age"])
@pytest.mark.parametrize("legacy", [True, False])
def test_prune_preserves_pending_publish_across_restart(env, adopted, monkeypatch, limit, legacy):
    sync, job, stage, out, _ = adopted
    _, run, _, _ = env
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, 2)
        if legacy:
            _publish(sync, run, stage, out)
        else:
            sync.run_direct_child(job, job.children[0])
    journal = sync._publish_journal_path(stage, run.coordinator)
    entry = json.loads(journal.read_text())[0]
    owner = stage.name if legacy else entry["owner"]["id"]
    assert (owner == stage.name) == legacy
    sync.job_store().fail_child(job.id, job.children[0].id, jobs.classify_failure())
    away = out.rename(out.with_name("disconnected"))

    coord = sync.JobCoordinator(data_dir=sync.DATA, settings_provider=run.coordinator.settings_snapshot)
    sync.settle_publish_journals(coord.job_store().load(), coord)
    assert journal.is_file()
    log = coord.runs_dir() / f"{owner}.log"
    sync.write_run_card("99991231-new", {"id": "99991231-new"}, coordinator=coord)
    sync.write_run_card("20000101-old", {"id": "20000101-old"}, coordinator=coord)
    if limit == "count":
        monkeypatch.setattr(sync, "RUNS_KEEP", 1)
    else:
        later = coord.now() + timedelta(days=sync.RUNS_MAX_DAYS + 1)
        monkeypatch.setattr(sync, "datetime", SimpleNamespace(now=lambda tz: later))
    sync.prune_runs(coord)
    assert sync.run_card_exists(stage.name, coordinator=coord)
    assert sync.run_card_exists(owner, coordinator=coord) and log.is_file()
    assert not sync.run_card_exists("20000101-old", coordinator=coord)

    away.rename(out)
    sync.settle_publish_journals(coord.job_store().load(), coord)
    assert not journal.exists()
    assert _contents(out) == {name: f"old {name}" for name in FILES[:2]}
    sync.prune_runs(coord)
    assert sync.list_run_cards(coordinator=coord) == [{"id": "99991231-new"}]
    assert not log.exists()


@pytest.fixture
def journal_for_pruning(env, monkeypatch):
    sync, run, stage, _ = env
    run.coordinator.active_runs.discard(run.id)
    journal = sync._publish_journal_path(stage, run.coordinator)
    journal.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sync, "RUNS_KEEP", 1)
    for run_id in ("99991231-new", "99991230-old"):
        sync.write_run_card(run_id, {"id": run_id})
    return sync, journal


@pytest.mark.parametrize("content", ["[", "{}", '{"owner":{"id":"../escape"}}', '[{"owner":{"id":"../escape"}}]'])
def test_corrupt_journal_protects_only_its_staging_run(journal_for_pruning, content):
    sync, journal = journal_for_pruning
    journal.write_text(content)

    sync.prune_runs()

    assert {card["id"] for card in sync.list_run_cards()} == {"99991231-new", journal.stem}
    assert journal.read_text() == content


def test_journal_read_error_stops_pruning(journal_for_pruning, monkeypatch):
    sync, journal = journal_for_pruning
    journal.write_text("[]")
    before = sync.list_run_cards()
    read = Path.read_text

    def storage_error(path, *args, **kwargs):
        if path == journal:
            raise OSError(errno.EIO, "Input/output error")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", storage_error)
    sync.prune_runs()

    assert sync.list_run_cards() == before


def test_prune_rechecks_active_runs_after_pending_scan(journal_for_pruning, monkeypatch):
    sync, _journal = journal_for_pruning
    coord = sync.COORDINATOR

    def pending(_runs_dir):
        coord.active_runs.add("99991230-old")
        return set()

    monkeypatch.setattr(sync, "_pending_publish_runs", pending)
    sync.prune_runs(coord)

    assert sync.run_card_exists("99991230-old", coordinator=coord)


def test_count_pruning_preserves_completed_publish_details_on_recovery(adopted, monkeypatch):
    sync, job, stage, _, _ = adopted
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, job.children[0])
    sync.COORDINATOR.active_runs.clear()
    sync.COORDINATOR.active_run_cards.clear()
    store = sync.job_store()
    store.complete_child(job.id, job.children[0].id)
    monkeypatch.setattr(sync, "RUNS_KEEP", 1)
    sync.write_run_card("99991231-new", {"id": "99991231-new"})
    sync.write_run_card("99991230-old", {"id": "99991230-old"})

    sync.prune_runs()
    assert not sync.run_card_exists("99991230-old")
    assert sync.run_card_exists(stage.name)
    sync.settle_publish_journals(store.load())

    (download,) = sync.runs_for_batches([job.id])
    assert download["outcome"] == "downloaded"
    assert (download["service"], download["kind"]) == ("RTLP", "direct")


def test_discard_without_downloaded_card_keeps_interrupted_activity(adopted, monkeypatch):
    sync, job, stage, _out, _marker = adopted
    coord = sync.COORDINATOR
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    before = {card["id"] for card in sync.list_run_cards()}
    assert before

    assert sync._discard_staging(stage, coord)

    assert {card["id"] for card in sync.list_run_cards()} == before
    assert not sync._publish_journal_path(stage, coord).exists()


def test_reconcile_keeps_an_active_interrupted_card(adopted, monkeypatch):
    sync, job, stage, _out, _marker = adopted
    coord = sync.COORDINATOR
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    cards = sync.list_run_cards()
    publisher = next(card for card in cards if card.get("job_id") == "worker-job")
    interrupted = next(card for card in cards if card["id"] != publisher["id"])
    publisher.update(outcome="downloaded", ended=coord.now().isoformat())
    sync.write_run_card(publisher["id"], publisher)
    coord.active_runs.add(interrupted["id"])

    assert sync._discard_staging(stage, coord)

    assert sync.read_run_card(publisher["id"])["outcome"] == "downloaded"
    assert sync.read_run_card(interrupted["id"])["outcome"] is None


def test_reconcile_rechecks_cards_before_delete(adopted, monkeypatch):
    sync, job, stage, _out, _marker = adopted
    coord = sync.COORDINATOR
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    cards = sync.list_run_cards()
    publisher = next(card for card in cards if card.get("job_id") == "worker-job")
    interrupted = next(card for card in cards if card["id"] != publisher["id"])
    publisher.update(outcome="downloaded", ended=coord.now().isoformat())
    sync.write_run_card(publisher["id"], publisher)

    real_runs_for_batches = sync.runs_for_batches
    calls = 0

    def runs_for_batches(batch_ids, *, coordinator=None):
        nonlocal calls
        result = real_runs_for_batches(batch_ids, coordinator=coordinator)
        calls += 1
        if calls == 1:
            coord.active_runs.add(interrupted["id"])
        return result

    monkeypatch.setattr(sync, "runs_for_batches", runs_for_batches)
    assert sync._discard_staging(stage, coord)

    assert calls >= 2
    assert sync.read_run_card(interrupted["id"])["outcome"] is None


@pytest.mark.parametrize("fault", ["read_journal", "stat_destination", "unreadable_journal"])
def test_startup_probe_error_preserves_a_forgotten_attempt(adopted, monkeypatch, fault):
    import downstream.web.web as web

    sync, job, stage, out, marker = adopted
    coord, store = sync.COORDINATOR, sync.job_store()
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    journal = sync._publish_journal_path(stage, coord)
    before = journal.read_bytes()
    read, stat = sync.read_json, Path.stat
    failed = False

    def storage_error(path, *args, **kwargs):
        nonlocal failed
        if path == target and (not failed or fault == "unreadable_journal"):
            failed = True
            raise OSError(errno.EIO, "Input/output error")
        return original(path, *args, **kwargs)

    web = importlib.reload(web)
    monkeypatch.setattr(sync, "probe_attempt", lambda *_: jobs.AttemptObservation("missing"))
    monkeypatch.setattr(web, "launch_durable_records", lambda *a, **kw: 0)
    monkeypatch.setattr(sync, "_submit_direct", lambda *a, **kw: pytest.fail("downloaded twice"))
    monkeypatch.setattr(sync, "resume_durable_attempt", lambda *a: pytest.fail("asked the missing worker again"))
    with monkeypatch.context() as patch:
        if fault == "stat_destination":
            target, original = out / FILES[0], stat
            patch.setattr(Path, "stat", storage_error)
        else:
            target, original = journal, read
            patch.setattr(sync, "read_json", storage_error)
        web.resume_queue()
        assert failed
        resumed = store.get_job(job.id)
        assert resumed.children[0].attempt_job_id == "worker-job"
        assert journal.read_bytes() == before and marker.exists()
        if fault == "unreadable_journal":
            sync.run_direct_child(resumed, resumed.children[0])
            assert store.get_job(job.id).state == "failed"
            assert sync.list_run_cards()[0]["cause"] == (
                "DownStream could not read the saved download. Check the runs folder and try again."
            )
            assert journal.read_bytes() == before and marker.exists()
            resumed = store.retry_item(job.id, job.children[0].id)

    sync.run_direct_child(resumed, resumed.children[0])
    assert store.get_job(job.id).state == "completed"
    assert sum(card["outcome"] == "downloaded" for card in sync.list_run_cards()) == 1
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert not journal.exists() and not marker.exists() and not stage.exists()


@pytest.mark.parametrize("outcome", ["interrupted", "failed"])
def test_publish_recovery_reuses_only_an_unfinished_card(adopted, monkeypatch, outcome):
    sync, job, stage, out, marker = adopted
    coord, store = sync.COORDINATOR, sync.job_store()
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    journal = sync._publish_journal_path(stage, coord)
    owner = json.loads(journal.read_text())[0]["owner"]
    card = sync.read_run_card(owner["id"])
    card.update(outcome=outcome, ended=coord.now().isoformat())
    sync.write_run_card(card["id"], card)

    if outcome == "interrupted":
        store.complete_child(job.id, job.children[0].id)
        sync.settle_publish_journals(store.load(), coord)
    else:
        sync.run_direct_child(job, job.children[0])

    (download,) = [c for c in sync.list_run_cards() if c["outcome"] == "downloaded"]
    if outcome == "interrupted":
        assert download["id"] == card["id"]
    else:
        assert sync.read_run_card(card["id"]) == card
        assert download["id"] != card["id"]
    assert set(download["output_files"]) == {str(out / name) for name in FILES}
    assert store.get_job(job.id).state == "completed"
    assert not journal.exists() and not marker.exists() and not stage.exists()


def test_rolled_back_publish_after_a_probe_error_is_not_downloaded(adopted, monkeypatch):
    sync, job, stage, out, marker = adopted
    coord, child = sync.COORDINATOR, job.children[0]
    originals = _contents(out)
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, 2)
        sync.run_direct_child(job, child)
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    stat = Path.stat

    def fail_once(path, *args, **kwargs):
        if path == out / FILES[0]:
            monkeypatch.setattr(Path, "stat", stat)
            raise OSError(errno.EIO, "Input/output error")
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fail_once)
    sync.run_direct_child(job, child)

    assert sync.job_store().get_job(job.id).state == "failed"
    card = sync.list_run_cards()[0]
    assert card["outcome"] == "failed"
    assert card["cause"] == "DownStream could not recover the download. Check the download folder and try again."
    assert _contents(out) == originals
    assert marker.exists() and not sync._publish_journal_path(stage, coord).exists()


def test_completed_publish_skips_another_childs_unreadable_journal(adopted):
    sync, job, stage, _, _ = adopted
    coord = sync.COORDINATOR
    journal = sync._publish_journal_path(stage.with_name("other-stage"), coord)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_bytes(b"[")
    sync.write_run_card(journal.stem, {"id": journal.stem, "childId": "other-child", "batch": "other"})

    assert sync.completed_publish(job.id, job.children[0], coord) is None
    assert journal.read_bytes() == b"["


def test_completed_publish_rejects_an_invalid_owner(adopted, monkeypatch):
    sync, job, stage, _, _ = adopted
    coord, child = sync.COORDINATOR, job.children[0]
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, child)
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    assert sync.completed_publish(job.id, child, coord)[0] == stage
    journal = sync._publish_journal_path(stage, coord)
    entries = json.loads(journal.read_text())
    entries[0]["owner"]["id"] = "../outside"
    journal.write_text(json.dumps(entries))
    before = journal.read_bytes()

    assert sync.completed_publish(job.id, child, coord) is None
    assert journal.read_bytes() == before


@pytest.mark.parametrize("before_card", [False, True])
def test_an_adopted_publish_recovers_the_publishing_run_from_the_original_stage(adopted, monkeypatch, before_card):
    sync, job, stage, out, marker = adopted
    coord = sync.COORDINATOR
    save = sync.EpisodeRun.save

    def cut(run):
        if run.card.get("outcome") == "downloaded":
            raise Killed
        save(run)

    def kill(*_):
        raise Killed

    with monkeypatch.context() as patch, pytest.raises(Killed):
        if before_card:
            patch.setattr(sync.EpisodeRun, "save", cut)
        else:
            patch.setattr(sync, "_delivered", kill)
        sync.run_direct_child(job, job.children[0])
    publisher = sync.list_run_cards()[0]["id"]
    assert publisher != stage.name and not sync.read_run_card(stage.name).get("job_id")
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    import downstream.web.web as web

    web = importlib.reload(web)
    monkeypatch.setattr(sync, "probe_attempt", lambda *_: jobs.AttemptObservation("missing"))
    monkeypatch.setattr(sync, "resume_durable_attempt", lambda *_: pytest.fail("asked the worker again"))
    monkeypatch.setattr(web, "launch_durable_records", lambda *a, **kw: 0)
    web.resume_queue()
    resumed = sync.job_store().get_job(job.id)
    if not before_card:
        assert resumed.children[0].attempt_job_id == "worker-job"
        sync.run_direct_child(resumed, resumed.children[0])
    assert sync.read_run_card(publisher)["outcome"] == "downloaded"
    assert sync.job_store().get_job(job.id).state == "completed"
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert not marker.exists() and not stage.exists() and not sync._publish_journal_path(stage, coord).exists()


def test_failed_completion_sync_and_failed_pending_write_leave_the_original_safe(adopted, monkeypatch):
    sync, job, stage, out, marker = adopted
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    fsync, write = sync.fsync_directory, sync._write_journal

    def fail_completion(folder):
        if folder == journal.parent and json.loads(journal.read_text())[0].get("done"):
            raise OSError(errno.EIO, "Input/output error")
        fsync(folder)

    def fail_pending(path, entries):
        if path.exists() and not entries[0].get("done"):
            raise OSError(errno.ENOSPC, "No space left")
        write(path, entries)

    with monkeypatch.context() as patch:
        patch.setattr(sync, "fsync_directory", fail_completion)
        patch.setattr(sync, "_write_journal", fail_pending)
        sync.run_direct_child(job, job.children[0])
    assert journal.exists() and stage.exists()
    assert sorted(p.read_text() for p in out.glob(".downstream-backup-*")) == sorted(
        f"old {name}" for name in FILES[:2]
    )
    assert sync.job_store().get_job(job.id).state != "failed"
    sync.settle_publish_journals(sync.job_store().load(), sync.COORDINATOR)
    assert sync.job_store().get_job(job.id).state == "completed"
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert not marker.exists() and not journal.exists()


@pytest.mark.parametrize("restart", [False, True])
def test_complete_set_survives_failure_to_record_completion(adopted, monkeypatch, restart):
    sync, job, stage, out, marker = adopted
    coord = sync.COORDINATOR
    journal = sync._publish_journal_path(stage, coord)
    monkeypatch.setattr(sync, "_resolve_direct_existing_file_policy", lambda *_: "keep_both")
    for path in out.iterdir():
        path.unlink()
    if restart:
        with monkeypatch.context() as patch, pytest.raises(Killed):
            _kill_on_move(sync, patch, len(FILES), after=True)
            sync.run_direct_child(job, job.children[0])
        coord.active_runs.clear()
        coord.active_run_cards.clear()
    fsync, move = sync.fsync_directory, sync._move_with_exdev_fallback

    def fail_once(folder):
        if folder == journal.parent and json.loads(journal.read_text())[0].get("done"):
            monkeypatch.setattr(sync, "fsync_directory", fsync)
            raise OSError(errno.EIO, "Input/output error")
        fsync(folder)

    def cannot_undo(src, dst, on_copy=None):
        if dst.parent == stage:
            raise OSError(errno.ENOSPC, "No space left")
        move(src, dst, on_copy)

    monkeypatch.setattr(sync, "fsync_directory", fail_once)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", cannot_undo)
    sync.run_direct_child(job, job.children[0])

    assert sync.fsync_directory is fsync
    assert sync.job_store().get_job(job.id).state == "completed"
    card = sync.list_run_cards()[0]
    assert card["outcome"] == "downloaded"
    assert set(card["output_files"]) == {str(out / name) for name in FILES}
    sync.settle_publish_journals(sync.job_store().load(), coord)
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert not marker.exists() and not journal.exists() and not stage.exists()


@pytest.mark.parametrize("replay", ["normal", "stat_error", "superseded"])
def test_replaying_a_saved_download_only_completes_the_queue(adopted, monkeypatch, replay):
    sync, job, stage, out, marker = adopted

    def fail_queue(*args, **kwargs):
        raise jobs.JobStoreError("busy")

    with monkeypatch.context() as patch:
        patch.setattr(jobs.JobStore, "complete_child", fail_queue)
        patch.setattr(sync, "_delivered", lambda *_: None)
        sync.run_direct_child(job, job.children[0])
    card = sync.list_run_cards()[0]
    assert card["outcome"] == "downloaded"
    assert marker.exists()
    assert sync.job_store().get_job(job.id).children[0].attempt_job_id
    stat_path = Path.stat

    def fail_once(path, *args, **kwargs):
        if path == out / FILES[0]:
            monkeypatch.setattr(Path, "stat", stat_path)
            raise OSError(errno.EIO, "Input/output error")
        return stat_path(path, *args, **kwargs)

    if replay == "stat_error":
        monkeypatch.setattr(Path, "stat", fail_once)
    if replay == "superseded":
        store = sync.job_store()
        child = job.children[0]
        store.clear_child_attempt(job.id, child.id, child.attempt_job_id)
        store.start_child_attempt(job.id, child.id, "new-job")
        sync.run_direct_child(job, child)
        assert store.get_job(job.id).children[0].attempt_job_id == "new-job"
        assert sync.read_run_card(card["id"]) == card
        assert marker.exists()
        assert stage.exists() and sync._publish_journal_path(stage, sync.COORDINATOR).exists()
        return
    sync.run_direct_child(job, job.children[0])

    assert sync.job_store().get_job(job.id).state == "completed"
    assert sync.read_run_card(card["id"]) == card
    assert not marker.exists()
    assert not stage.exists() and not sync._publish_journal_path(stage, sync.COORDINATOR).exists()


@pytest.mark.parametrize("end_attempt", ["stop_child", "cancel_child"])
def test_startup_recognizes_files_already_delivered_before_the_item_ended(adopted, monkeypatch, end_attempt):
    sync, job, stage, out, marker = adopted
    coord, store = sync.COORDINATOR, sync.job_store()
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    getattr(store, end_attempt)(job.id, job.children[0].id)

    sync.settle_publish_journals(store.load(), coord)

    assert store.get_job(job.id).state == "completed"
    assert sum(c["outcome"] == "downloaded" for c in sync.list_run_cards()) == 1
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert not marker.exists() and not stage.exists() and not sync._publish_journal_path(stage, coord).exists()


@pytest.mark.parametrize("fault", ["saved_success", "saved_failure", "busy_activity", "new_attempt"])
def test_retry_rechecks_publish_ownership_and_saved_outcome(adopted, monkeypatch, fault):
    sync, job, stage, out, marker = adopted
    coord, store = sync.COORDINATOR, sync.job_store()
    child = job.children[0]
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, child)
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    journal = sync._publish_journal_path(stage, coord)
    owner = json.loads(journal.read_text())[0]["owner"]
    card = sync.read_run_card(owner["id"])
    store.fail_child(job.id, child.id, jobs.classify_failure())
    retry = store.retry_item(job.id, child.id)
    if fault in ("saved_success", "saved_failure"):
        card.update(outcome="downloaded" if fault == "saved_success" else "failed", ended=coord.now().isoformat())
        sync.write_run_card(card["id"], card)
    if fault == "new_attempt":
        store.start_child_attempt(job.id, child.id, "another-worker")
    monkeypatch.setattr(sync, "_submit_direct", lambda *a, **kw: pytest.fail("downloaded twice"))

    def busy(*a, **kw):
        raise OSError(errno.EIO, "Activity unavailable")

    with monkeypatch.context() as patch:
        if fault == "busy_activity":
            patch.setattr(sync, "write_run_card", busy)
        sync.run_direct_child(retry, retry.children[0])

    if fault == "new_attempt":
        assert store.get_job(job.id).children[0].attempt_job_id == "another-worker"
        assert sync.read_run_card(card["id"]) == card
        assert marker.exists() and journal.exists() and stage.exists()
        assert len(list(out.glob(".downstream-backup-*"))) == 2
        return
    assert store.get_job(job.id).state == "completed"
    if fault == "busy_activity":
        assert journal.exists() and stage.exists()
        sync.settle_publish_journals(store.load(), coord)
    else:
        assert sync.read_run_card(card["id"]) == card
    assert sum(c["outcome"] == "downloaded" for c in sync.list_run_cards()) == 1
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert not marker.exists() and not journal.exists() and not stage.exists()


@pytest.mark.parametrize("policy", ["replace", "keep_both"])
def test_deleted_subtitle_after_queue_completion_releases_the_names(adopted, monkeypatch, policy):
    sync, job, stage, out, _ = adopted
    coord = sync.COORDINATOR
    save = sync.EpisodeRun.save

    def cut(run):
        if run.card.get("outcome") == "downloaded":
            raise Killed
        save(run)

    with monkeypatch.context() as patch, pytest.raises(Killed):
        patch.setattr(sync.EpisodeRun, "save", cut)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    assert sync.job_store().get_job(job.id).state == "completed"
    (out / FILES[1]).unlink()
    sync.settle_publish_journals(sync.job_store().load(), coord)
    assert not sync._publish_journal_path(stage, coord).exists() and not stage.exists()
    assert all(card.get("outcome") != "downloaded" for card in sync.list_run_cards())
    other = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="other", direct_child=job.children[0])
    fresh = stage.with_name(other.id)
    fresh.mkdir()
    (fresh / FILES[0]).write_text("other")
    try:
        expected = out / ("movie.mkv" if policy == "replace" else "movie (1).mkv")
        assert _publish(sync, other, fresh, out, policy) == ("downloaded", [str(expected)])
        assert expected.read_text() == "other"
    finally:
        other.finish("failed")


@pytest.mark.parametrize("restart", [True, False])
def test_activity_save_error_after_queue_completion_is_repaired(adopted, monkeypatch, restart):
    sync, job, stage, out, marker = adopted
    save = sync.EpisodeRun.save

    def fail_once(publisher):
        if publisher.card.get("outcome") == "downloaded":
            monkeypatch.setattr(sync.EpisodeRun, "save", save)
            raise OSError(errno.EIO, "Input/output error")
        save(publisher)

    monkeypatch.setattr(sync.EpisodeRun, "save", fail_once)
    sync.run_direct_child(job, job.children[0])
    assert sync.job_store().get_job(job.id).state == "completed"
    assert sync.list_run_cards()[0]["outcome"] != "failed"
    publisher = sync.list_run_cards()[0]["id"]
    if restart:
        sync.settle_publish_journals(sync.job_store().load(), sync.COORDINATOR)
    else:
        other = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="other", direct_child=job.children[0])
        try:
            with sync._reserved_publish_destinations(other, out, {out / FILES[0]}):
                assert sync.read_run_card(publisher)["outcome"] == "downloaded"
        finally:
            other.finish("failed")
    assert sync.read_run_card(publisher)["outcome"] == "downloaded"
    assert not stage.exists() and not marker.exists()


def test_failed_queue_failure_write_preserves_the_active_attempts_staging(adopted, monkeypatch):
    sync, job, stage, out, marker = adopted

    def fail_publish(*args, **kwargs):
        raise sync.JobFailed("Failed to publish")

    def fail_queue(*args, **kwargs):
        raise jobs.JobStoreError("Failed to save queue")

    monkeypatch.setattr(sync, "_publish_staged_direct_outputs", fail_publish)
    monkeypatch.setattr(jobs.JobStore, "fail_child", fail_queue)
    sync.run_direct_child(job, job.children[0])
    assert sync.job_store().get_job(job.id).children[0].attempt_job_id == "worker-job"
    assert stage.is_dir() and marker.exists()
    assert _contents(stage) == {name: f"new {name}" for name in FILES}


def test_a_failed_repair_cannot_complete_another_download(adopted, monkeypatch):
    sync, job, stage, out, _ = adopted
    coord, store = sync.COORDINATOR, sync.job_store()
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, job.children[0])
    store.complete_child(job.id, job.children[0].id)
    coord.active_runs.clear()
    coord.active_run_cards.clear()

    def submit(run, request, child, target, **kwargs):
        fresh = stage.with_name(run.id)
        fresh.mkdir()
        (fresh / FILES[0]).write_text("other")
        outcome, run.card["output_files"] = _publish(sync, run, fresh, target)
        return outcome, "", ""

    other = store.get_job(store.admit(job.request).job_id)
    monkeypatch.setattr(sync, "_submit_direct", submit)
    _fail_journal_sync(sync, monkeypatch, stage)
    sync.run_direct_child(other, other.children[0])

    assert store.get_job(other.id).state == "failed"
    (card,) = sync.runs_for_batches([other.id], coordinator=coord)
    assert "could not recover movie.mkv from an earlier download" in card["cause"]
    assert not card.get("output_files")
    assert sync._publish_journal_path(stage, coord).exists()
    assert (out / FILES[0]).read_text() == "new movie.mkv"


def test_invalid_journal_fails_the_resumed_child_without_pausing_the_batch(adopted, monkeypatch):
    sync, job, stage, out, marker = adopted
    coord = sync.COORDINATOR
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, 2)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    journal = sync._publish_journal_path(stage, coord)
    entries = json.loads(journal.read_text())
    del entries[0]["ino"]
    journal.write_text(json.dumps(entries))
    before = _contents(out), _contents(stage), journal.read_bytes()

    sync.run_direct_child(job, job.children[0])

    assert sync.job_store().get_job(job.id).children[0].state == "failed"
    assert "Invalid publish journal" in sync.list_run_cards()[0]["cause"]
    assert (_contents(out), _contents(stage), journal.read_bytes()) == before
    assert marker.exists()


def test_occupied_destination_keeps_the_journal_and_the_backup(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    (out / FILES[1]).write_text("a different download")  # lands where the backed-up original belongs

    assert sync._discard_staging(stage, sync.COORDINATOR) is False

    assert journal.is_file() and stage.is_dir()
    assert (out / FILES[1]).read_text() == "a different download"
    assert [p.read_text() for p in out.glob(".downstream-backup-*")] == [f"old {FILES[1]}"]
    # Once the other file is gone, the kept journal finishes restoring the original.
    (out / FILES[1]).unlink()
    assert sync._discard_staging(stage, sync.COORDINATOR) is True
    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}
    assert not journal.exists() and not stage.exists()


@pytest.mark.parametrize("moved", [1, len(FILES)])
def test_unreadable_output_fails_the_child_and_keeps_its_journal(adopted, monkeypatch, moved):
    sync, job, stage, out, marker = adopted
    coord = sync.COORDINATOR
    monkeypatch.setattr(sync, "_resolve_direct_existing_file_policy", lambda *_: "keep_both")
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, moved, after=True)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    stat_path = Path.stat

    def deny(path, *args, **kwargs):
        if path.parent == out:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return stat_path(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", deny)
    sync.run_direct_child(job, job.children[0])

    assert sync.job_store().get_job(job.id).state == "failed"
    assert sync._publish_journal_path(stage, coord).exists() and stage.exists() and marker.exists()
    assert sync.list_run_cards()[0]["cause"] == (
        "DownStream could not access movie (1).mkv. Check the download folder permissions and try again."
    )
    assert sync.job_store().retry_item(job.id, job.children[0].id).children[0].state == "waiting"


def test_resume_names_the_file_blocking_rollback(env, monkeypatch):
    sync, run, stage, out = env
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, 2)
        _publish(sync, run, stage, out)
    (out / FILES[1]).write_text("occupied")
    with pytest.raises(sync.JobFailed) as error:
        _publish(sync, run, stage, out)
    assert str(error.value) == (
        "DownStream could not restore movie.en.srt from an interrupted download. "
        "Check for a conflicting file and free space in the download folder, then try again."
    )


def test_recovery_refuses_paths_through_a_symlinked_folder(env, monkeypatch, tmp_path):
    sync, run, stage, out = env
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (stage / "sub").symlink_to(elsewhere)
    assert not sync._plain_under(stage.resolve() / "sub" / "movie.mkv", stage.resolve())
    assert sync._plain_under(stage.resolve() / "movie.mkv", stage.resolve())
    (stage / "sub").unlink()
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    out.rename(elsewhere / "target")
    out.symlink_to(elsewhere / "target")
    before = _contents(elsewhere / "target")

    assert sync._discard_staging(stage, sync.COORDINATOR) is False

    assert _contents(elsewhere / "target") == before
    assert sync._publish_journal_path(stage, sync.COORDINATOR).is_file()


def test_failed_in_process_rollback_keeps_the_journal(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    calls = 0

    def flaky_move(src, dst, on_copy=None):
        nonlocal calls
        calls += 1
        if calls in (2, 3):  # the sidecar move fails, then moving movie.mkv back fails too
            raise OSError("move failed")
        return real_move(src, dst, on_copy)

    monkeypatch.setattr(sync, "_move_with_exdev_fallback", flaky_move)
    with pytest.raises(sync.JobFailed, match="Failed to publish download atomically"):
        _publish(sync, run, stage, out)
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    assert journal.is_file()

    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    assert sync._discard_staging(stage, sync.COORDINATOR) is True
    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}
    assert not journal.exists()


@pytest.mark.parametrize("policy", ["keep_both", "refuse", "replace"])
@pytest.mark.parametrize("still_full", [False, True])
def test_retry_after_failed_rollback(env, monkeypatch, policy, still_full):
    sync, run, stage, out = env
    coord, store = run.coordinator, run.coordinator.job_store()
    batch, child_id = run.card["batch"], run.card["childId"]
    store.start_child_attempt(batch, child_id, "first")
    run.card["job_id"] = "first"
    run.save()
    if policy != "replace":
        for path in out.iterdir():
            path.unlink()
    real_replace = os.replace

    def full(src, dst):
        if (src, dst) in ((stage / FILES[1], out / FILES[1]), (out / FILES[0], stage / FILES[0])) or (
            Path(src).name.startswith(".downstream-backup-") and dst == out / FILES[0]
        ):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", full)
    with pytest.raises(sync.JobFailed, match="Failed to publish"):
        _publish(sync, run, stage, out, policy)
    assert not sync._discard_staging(stage, coord)
    run.finish("failed", "No space left on device")
    journal = sync._publish_journal_path(stage, coord)
    assert journal.exists() and (out / FILES[0]).read_text() == "new movie.mkv"
    store.retry_item(batch, child_id)
    child = store.start_child_attempt(batch, child_id, "second").children[0]
    retry = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch=batch, direct_child=child)
    retry.card["job_id"] = "second"
    fresh = stage.with_name(retry.id)
    fresh.mkdir()
    for name in FILES:
        (fresh / name).write_text(f"retry {name}")
    try:
        if still_full:
            before = _contents(out)
            with pytest.raises(sync.JobFailed, match="DownStream.*movie[.]mkv.*try again"):
                _publish(sync, retry, fresh, out, policy)
            assert _contents(out) == before and journal.exists() and stage.exists()
            assert _contents(fresh) == {name: f"retry {name}" for name in FILES}
        else:
            monkeypatch.setattr(os, "replace", real_replace)
            assert _publish(sync, retry, fresh, out, policy)[0] == "downloaded"
            assert _contents(out) == {name: f"retry {name}" for name in FILES}
            assert not journal.exists() and not stage.exists()
    finally:
        retry.finish("failed" if still_full else "downloaded")


@pytest.mark.parametrize("policy", ["refuse", "replace", "skip", "keep_both"])
def test_another_batch_cannot_undo_a_live_publish(env, monkeypatch, policy):
    sync, run, stage, out = env
    with monkeypatch.context() as patch:
        _kill_on_move(sync, patch, 2)
        with pytest.raises(Killed):
            _publish(sync, run, stage, out)
    journal = sync._publish_journal_path(stage, run.coordinator)
    before = _contents(out), _contents(stage), journal.read_bytes()
    other = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="another", direct_child=run.durable_child())
    fresh = stage.with_name(other.id)
    fresh.mkdir()
    (fresh / FILES[0]).write_text("other")
    try:
        if policy == "skip":
            assert _publish(sync, other, fresh, out, policy) == ("kept", [])
            assert other.card["skipped_files"] == [str(out / FILES[0])]
        elif policy == "keep_both":
            numbered = out / "movie (1).mkv"
            assert _publish(sync, other, fresh, out, policy) == ("downloaded", [str(numbered)])
            assert numbered.read_text() == "other"
            numbered.unlink()
        else:
            with pytest.raises(sync.JobFailed, match="movie[.]mkv"):
                _publish(sync, other, fresh, out, policy)
        assert (_contents(out), _contents(stage), journal.read_bytes()) == before
    finally:
        other.finish("failed")


@pytest.mark.parametrize(("partial", "policy"), [(False, "replace"), (True, "replace"), (True, "keep_both")])
def test_waiting_publisher_sees_the_journal_created_under_the_lock(env, monkeypatch, partial, policy):
    sync, run, stage, out = env
    if policy == "keep_both":
        for path in out.iterdir():
            path.unlink()
    other = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="other", direct_child=run.durable_child())
    fresh = stage.with_name(other.id)
    fresh.mkdir()
    (fresh / FILES[0]).write_text("other")
    waiting = threading.Event()
    owner = threading.current_thread()
    lock, replace = sync._publish_lock, os.replace

    @contextlib.contextmanager
    def contend(folder):
        if threading.current_thread() is not owner:
            waiting.set()
        with lock(folder):
            try:
                yield
            finally:
                if partial and threading.current_thread() is owner:
                    run.coordinator.active_runs.discard(run.id)

    def fail_rollback(src, dst):
        if (
            partial
            and threading.current_thread() is owner
            and (
                src == stage / FILES[1]
                or dst == stage / FILES[0]
                or (dst == out / FILES[0] and Path(src).name.startswith(".downstream-backup-"))
            )
        ):
            raise OSError(errno.ENOSPC, "No space left")
        return replace(src, dst)

    monkeypatch.setattr(sync, "_publish_lock", contend)
    monkeypatch.setattr(os, "replace", fail_rollback)
    write = sync._write_journal
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiter = None

        def write_while_contended(journal, entries):
            nonlocal waiter
            if waiter is None:
                waiter = pool.submit(_publish, sync, other, fresh, out, policy)
                assert waiting.wait(5)
            write(journal, entries)

        monkeypatch.setattr(sync, "_write_journal", write_while_contended)
        try:
            if partial:
                with pytest.raises(sync.JobFailed, match="Failed to publish"):
                    _publish(sync, run, stage, out, policy)
                assert waiter.result(timeout=5) == ("downloaded", [str(out / FILES[0])])
                assert (out / FILES[0]).read_text() == "other"
                assert not sync._publish_journal_path(stage, run.coordinator).exists()
                assert not list(out.glob(".downstream-backup-*"))
            else:
                _publish(sync, run, stage, out)
                with pytest.raises(sync.JobFailed, match="still publishing"):
                    waiter.result(timeout=5)
                assert (out / FILES[0]).read_text() == "new movie.mkv"
        finally:
            other.finish("failed")


@pytest.mark.parametrize("state", ["live", "inactive", "blocked"])
def test_keep_both_protects_an_interrupted_numbered_replacement(env, monkeypatch, state):
    sync, run, stage, out = env
    numbered = "movie (1).mkv"
    (out / numbered).write_text("original")
    (stage / FILES[0]).rename(stage / numbered)
    run.coordinator.job_store().start_child_attempt(run.card["batch"], run.card["childId"], "live")
    run.card["job_id"] = "live"
    run.save()
    with monkeypatch.context() as patch:
        _kill_on_move(sync, patch, 1)
        with pytest.raises(Killed):
            sync._publish_staged_direct_outputs(
                run, stage, out, [numbered], str(stage), require_video=True, policy="replace"
            )
    run.coordinator.active_runs.discard(run.id)
    if state != "live":
        run.finish("failed")
    assert not (out / numbered).exists()
    other = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="other", direct_child=run.durable_child())
    fresh = stage.with_name(other.id)
    fresh.mkdir()
    (fresh / FILES[0]).write_text("other")
    try:
        journal = sync._publish_journal_path(stage, run.coordinator)
        if state == "blocked":
            (out / numbered).write_text("conflict")
            with pytest.raises(sync.JobFailed, match=r"movie \(1\)\.mkv.*try again"):
                _publish(sync, other, fresh, out, "keep_both")
            assert (out / numbered).read_text() == "conflict"
            assert Path(json.loads(journal.read_text())[0]["backups"][0]).read_text() == "original"
            assert (fresh / FILES[0]).read_text() == "other"
            return
        assert _publish(sync, other, fresh, out, "keep_both") == ("downloaded", [str(out / "movie (2).mkv")])
        if state == "live":
            assert not (out / numbered).exists()
            assert sync._discard_staging(stage, run.coordinator)
        assert not journal.exists()
        assert (out / numbered).read_text() == "original"
    finally:
        other.finish("failed")


def test_an_inactive_numbered_publish_is_settled_before_the_next_keep_both(env):
    sync, run, stage, out = env
    _, run.card["output_files"] = _publish(sync, run, stage, out, "keep_both")
    run.finish("downloaded")
    journal = sync._publish_journal_path(stage, run.coordinator)
    assert journal.exists()
    other = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="other", direct_child=run.durable_child())
    fresh = stage.with_name(other.id)
    fresh.mkdir()
    (fresh / FILES[0]).write_text("other")
    try:
        assert _publish(sync, other, fresh, out, "keep_both") == ("downloaded", [str(out / "movie (2).mkv")])
        assert (out / "movie (1).mkv").read_text() == "new movie.mkv"
        assert (out / "movie (2).mkv").read_text() == "other"
        assert not journal.exists() and not stage.exists()
    finally:
        other.finish("failed")


def test_recovery_checks_the_journal_again_after_waiting_for_the_lock(env, monkeypatch):
    sync, run, stage, out = env
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    journal = sync._publish_journal_path(stage, run.coordinator)
    before = _contents(out), _contents(stage)
    lock = sync._publish_lock

    @contextlib.contextmanager
    def retired(folder):
        with lock(folder):
            journal.unlink()
            yield

    monkeypatch.setattr(sync, "_publish_lock", retired)
    with pytest.raises(OSError, match="changed during recovery"):
        sync._settle_publish_journal(stage, run.coordinator)
    assert (_contents(out), _contents(stage)) == before


def test_root_publish_locks_nested_subtitle_folder_before_restoring(env, monkeypatch):
    sync, run, stage, out = env
    for folder in (stage, out):
        (folder / "subs").mkdir()
        (folder / FILES[1]).rename(folder / "subs" / FILES[1])
    (stage / FILES[2]).unlink()
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, 2)
        _publish(sync, run, stage, out)
    run.finish("failed")
    held = []
    lock, replace = sync._publish_lock, os.replace
    restored = []

    @contextlib.contextmanager
    def track(folder):
        with lock(folder):
            held.append(folder)
            try:
                yield
            finally:
                held.pop()

    def restore(src, dst):
        if Path(src).name.startswith(".downstream-backup-"):
            assert held == [out, out / "subs"]
            restored.append(dst)
        replace(src, dst)

    monkeypatch.setattr(sync, "_publish_lock", track)
    monkeypatch.setattr(os, "replace", restore)
    other = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="other", direct_child=run.durable_child())
    fresh = stage.with_name(other.id)
    fresh.mkdir()
    (fresh / FILES[0]).write_text("other")
    try:
        assert _publish(sync, other, fresh, out, "keep_both") == ("downloaded", [str(out / "movie (1).mkv")])
        assert set(restored) == {out / FILES[0], out / "subs" / FILES[1]}
        assert (out / FILES[0]).read_text() == "old movie.mkv"
        assert (out / "subs" / FILES[1]).read_text() == "old movie.en.srt"
        assert not list(out.rglob(".downstream-backup-*"))
        assert not sync._publish_journal_path(stage, run.coordinator).exists()
    finally:
        other.finish("failed")


def test_retry_names_the_file_that_prevents_restoring_the_backup(env, monkeypatch):
    sync, run, stage, out = env
    with monkeypatch.context() as patch:
        _kill_on_move(sync, patch, 2)
        with pytest.raises(Killed):
            _publish(sync, run, stage, out)
    run.finish("failed")
    (out / FILES[1]).write_text("another download")
    retry = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="retry", direct_child=run.durable_child())
    fresh = stage.with_name(retry.id)
    fresh.mkdir()
    (fresh / FILES[0]).write_text("retry")
    try:
        with pytest.raises(sync.JobFailed, match="movie[.]en[.]srt"):
            _publish(sync, retry, fresh, out)
        assert (out / FILES[1]).read_text() == "another download"
        assert (fresh / FILES[0]).read_text() == "retry"
        assert sync._publish_journal_path(stage, run.coordinator).is_file()
    finally:
        retry.finish("failed")


@pytest.mark.parametrize("with_filename", [True, False])
def test_retry_hides_the_path_to_an_unreadable_destination(env, monkeypatch, with_filename):
    sync, run, stage, out = env
    with monkeypatch.context() as patch:
        _kill_on_move(sync, patch, 2)
        with pytest.raises(Killed):
            _publish(sync, run, stage, out)
    run.finish("failed")
    movie = out / FILES[0]
    stat_path = Path.stat

    def unreadable(path, *args, **kwargs):
        if path == movie:
            if not with_filename:
                raise OSError(f"Cannot read {path}")
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return stat_path(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", unreadable)
    with pytest.raises(sync.JobFailed) as failure, sync._reserved_publish_destinations(run, out, {movie}):
        pytest.fail("planned a publish while the destination was unreadable")
    assert str(failure.value) == (
        "DownStream could not recover movie.mkv from an earlier download. "
        "Check the download folder and free space, then try again."
    )
    assert sync._publish_journal_path(stage, run.coordinator).exists()


def test_cross_device_copy_whose_source_removal_fails_is_rolled_back(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    calls = 0

    def move(src, dst, on_copy=None):
        nonlocal calls
        calls += 1
        if calls == 3:  # the new sidecar, with no original, lands but its staged source cannot be removed
            shutil.copy2(src, dst)
            raise OSError("unlink failed")
        return real_move(src, dst, on_copy)

    monkeypatch.setattr(sync, "_move_with_exdev_fallback", move)
    with pytest.raises(sync.JobFailed, match="Failed to publish download atomically"):
        _publish(sync, run, stage, out)

    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}
    assert sorted(_contents(stage)) == sorted(FILES)
    assert not sync._publish_journal_path(stage, sync.COORDINATOR).exists()


def test_a_superseded_attempt_never_settles_a_journal(env, monkeypatch):
    sync, run, stage, out = env
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)

    def superseded():
        raise jobs.AttemptConflict("Attempt superseded")

    monkeypatch.setattr(run, "verify_ownership", superseded)
    with pytest.raises(jobs.AttemptConflict):
        _publish(sync, run, stage, out)

    assert sync._publish_journal_path(stage, sync.COORDINATOR).is_file()
    assert (out / "movie.mkv").read_text() == "new movie.mkv"


def test_published_files_are_flushed_before_the_journal_goes(env, monkeypatch):
    sync, run, stage, out = env
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    flushed: list[Path] = []

    def flush(paths):
        assert journal.is_file()  # a power cut before this point still has the journal to undo the moves
        flushed.extend(paths)

    monkeypatch.setattr(sync, "_flush_publish", flush)
    _publish(sync, run, stage, out)

    assert {out / name for name in FILES} <= set(flushed) and journal.exists()


def test_another_file_of_the_same_size_and_time_is_never_taken_for_the_publish(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    # A different file, the published one's size and time, takes movie.mkv's place before recovery.
    impostor = out / "impostor.tmp"
    impostor.write_text("NEW movie.mkv")
    shutil.copystat(out / FILES[0], impostor)
    os.replace(impostor, out / FILES[0])

    assert sync._discard_staging(stage, sync.COORDINATOR) is False

    assert (out / FILES[0]).read_text() == "NEW movie.mkv"
    assert [p.read_text() for p in out.glob(".downstream-backup-*")] == [f"old {FILES[0]}"]
    assert sync._publish_journal_path(stage, sync.COORDINATOR).is_file() and stage.is_dir()


def test_a_takeover_while_waiting_for_the_folder_lock_keeps_the_backups(env, monkeypatch):
    sync, run, stage, out = env
    store = run.coordinator.job_store()
    batch, child_id = run.card["batch"], run.card["childId"]
    store.start_child_attempt(batch, child_id, "first")
    run.card["job_id"] = "first"
    with monkeypatch.context() as patch:
        _kill_on_move(sync, patch, len(FILES), after=True)
        with pytest.raises(Killed):
            _publish(sync, run, stage, out)
    journal = sync._publish_journal_path(stage, run.coordinator)
    before = _contents(out), journal.read_bytes()
    lock = sync._publish_lock

    @contextlib.contextmanager
    def takeover(folder):
        store.clear_child_attempt(batch, child_id, "first")
        store.start_child_attempt(batch, child_id, "second")
        with lock(folder):
            yield

    monkeypatch.setattr(sync, "_publish_lock", takeover)
    with pytest.raises(jobs.AttemptConflict):
        _publish(sync, run, stage, out)
    assert (_contents(out), journal.read_bytes()) == before


def test_an_unreadable_journal_only_blocks_its_output_folder(env, monkeypatch):
    sync, run, stage, out = env
    with monkeypatch.context() as patch:
        _kill_on_move(sync, patch, 2)
        with pytest.raises(Killed):
            _publish(sync, run, stage, out)
    journal = sync._publish_journal_path(stage, run.coordinator)
    journal.write_text("[")
    before = _contents(out), _contents(stage), journal.read_bytes()
    other = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="another", direct_child=run.durable_child())
    fresh = stage.with_name(other.id)
    fresh.mkdir()
    (fresh / FILES[0]).write_text("other")
    try:
        with pytest.raises(sync.JobFailed, match="could not read"):
            _publish(sync, other, fresh, out)
        elsewhere = out.with_name("elsewhere")
        assert _publish(sync, other, fresh, elsewhere) == ("downloaded", [str(elsewhere / FILES[0])])
        assert (_contents(out), _contents(stage), journal.read_bytes()) == before
    finally:
        other.finish("failed")


def test_a_superseded_attempt_leaves_staging_and_the_journal_alone(env, monkeypatch):
    sync, run, stage, out = env
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    store = sync.job_store()
    batch, child_id = run.card["batch"], run.card["childId"]
    store.start_child_attempt(batch, child_id, "attempt-1", backend="")
    # A retry hands the item to generation 2 while generation 1 resumes to publish what it downloaded.
    store.fail_child(batch, child_id, jobs.FailureClassification("child", "download"))
    store.retry_item(batch, child_id)
    store.start_child_attempt(batch, child_id, "attempt-2", backend="")

    def resumed(stale, *_):
        stale.attempt_generation = 1
        stale.card.update(job_id="attempt-1", staging_dir=str(stage), output_files=[FILES[0]])
        return "downloaded"

    monkeypatch.setattr(sync.COORDINATOR.engine.system, "config", lambda: SimpleNamespace(dl={}))
    monkeypatch.setattr(sync, "resume_durable_attempt", resumed)
    sync.run_direct_child(store.get_job(batch), store.get_job(batch).children[0])

    assert journal.is_file() and stage.is_dir()
    assert (out / "movie.mkv").read_text() == "new movie.mkv"
    assert store.get_job(batch).children[0].attempt_job_id == "attempt-2"


def _fail_journal_sync(sync, monkeypatch, stage) -> None:
    journal_dir = sync._publish_journal_path(stage, sync.COORDINATOR).parent
    real_sync = sync.fsync_directory

    def fsync_directory(folder):
        if Path(folder) == journal_dir:
            raise OSError(errno.EIO, "Input/output error")
        return real_sync(folder)

    monkeypatch.setattr(sync, "fsync_directory", fsync_directory)


def test_an_io_error_syncing_the_journal_folder_keeps_the_backups(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    _kill_on_move(sync, monkeypatch, len(FILES), after=True)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    _fail_journal_sync(sync, monkeypatch, stage)

    with pytest.raises(sync.JobFailed, match="Input/output error"):
        _publish(sync, run, stage, out)

    assert sorted(p.read_text() for p in out.glob(".downstream-backup-*")) == sorted(
        f"old {name}" for name in FILES[:2]
    )


def test_an_io_error_syncing_the_journal_folder_fails_the_publish(env, monkeypatch):
    sync, run, stage, out = env
    _fail_journal_sync(sync, monkeypatch, stage)

    with pytest.raises(sync.JobFailed, match="Input/output error"):
        _publish(sync, run, stage, out)

    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}


def test_failed_completion_sync_and_partial_rollback_preserve_the_originals(env, monkeypatch):
    sync, run, stage, out = env
    journal = sync._publish_journal_path(stage, run.coordinator)
    fsync, replace = sync.fsync_directory, os.replace

    def fail_completion(folder):
        if folder == journal.parent and json.loads(journal.read_text())[0].get("done"):
            raise OSError(errno.EIO, "Input/output error")
        return fsync(folder)

    def fail_restore(src, dst):
        if dst == out / FILES[0] and Path(src).name.startswith(".downstream-backup-"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(sync, "fsync_directory", fail_completion)
        patch.setattr(os, "replace", fail_restore)
        with pytest.raises(sync.JobFailed, match="Input/output error"):
            _publish(sync, run, stage, out)
        assert not sync._discard_staging(stage, run.coordinator)
        assert journal.exists() and stage.exists()
    assert sync._discard_staging(stage, run.coordinator)
    assert _contents(out) == {name: f"old {name}" for name in FILES[:2]}


@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENOTSUP])
def test_a_share_that_cannot_sync_folders_still_publishes(env, monkeypatch, code):
    sync, run, stage, out = env
    monkeypatch.setattr(sync, "fsync_directory", lambda _folder: (_ for _ in ()).throw(OSError(code, "no sync")))

    assert _publish(sync, run, stage, out)[0] == "downloaded"
    assert _contents(out) == {name: f"new {name}" for name in FILES}


@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENOTSUP])
def test_a_share_whose_folders_refuse_fsync_still_writes_the_journal(env, monkeypatch, code):
    sync, run, stage, out = env
    real_fsync = os.fsync

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(code, "no sync")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)

    assert _publish(sync, run, stage, out)[0] == "downloaded"
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert sync._publish_journal_path(stage, sync.COORDINATOR).exists()


def test_an_io_error_after_the_journal_goes_puts_it_back(env, monkeypatch):
    sync, run, stage, out = env
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    real_move, real_sync = sync._move_with_exdev_fallback, sync.fsync_directory
    _kill_on_move(sync, monkeypatch, len(FILES), after=True)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)

    def fsync_directory(folder):
        if Path(folder) == journal.parent and not journal.exists():
            raise OSError(errno.EIO, "Input/output error")
        return real_sync(folder)

    monkeypatch.setattr(sync, "fsync_directory", fsync_directory)

    assert not sync._discard_staging(stage, sync.COORDINATOR)
    assert journal.is_file() and stage.is_dir()
    assert len(list(out.glob(".downstream-backup-*"))) == 2

    monkeypatch.setattr(sync, "fsync_directory", real_sync)
    assert sync._discard_staging(stage, sync.COORDINATOR)
    assert not journal.exists() and not stage.exists()
    assert _contents(out) == {name: f"new {name}" for name in FILES}


def test_startup_preserves_staging_on_state_db_error_during_journal_owner_lookup(env, monkeypatch):
    from downstream.web.state_db import StateDBError

    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    monkeypatch.setattr(sync, "read_run_card", lambda *_a, **_k: (_ for _ in ()).throw(StateDBError("busy")))

    sync.settle_publish_journals([], sync.COORDINATOR)

    assert sync._publish_journal_path(stage, sync.COORDINATOR).is_file()
    assert stage.is_dir()
    assert (out / "movie.mkv").read_text() == "new movie.mkv"


def test_startup_missing_run_row_preserves_staging_only_when_live_attempts_exist(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)

    # Delete the run row from SQLite to simulate a pruned/missing run card.
    sync.delete_run_cards([run.id], coordinator=sync.COORDINATOR, remove_sidecars=False)
    store = sync.job_store()
    store.start_child_attempt(run.card["batch"], run.card["childId"], "attempt-live", backend="")
    live_records = store.load()

    # With a live attempt present, confirmed missing row preserves staging & journal.
    sync.settle_publish_journals(live_records, sync.COORDINATOR)
    assert sync._publish_journal_path(stage, sync.COORDINATOR).is_file()
    assert stage.is_dir()

    # With no live attempts, confirmed missing row settles journal and restores backups.
    sync.settle_publish_journals([], sync.COORDINATOR)
    assert not sync._publish_journal_path(stage, sync.COORDINATOR).exists()
    assert not stage.exists()
    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}


def test_discard_staging_keeps_journal_and_staging_while_destination_folder_is_missing(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    away = out.with_name("target-away")
    out.rename(away)

    assert sync._discard_staging(stage, sync.COORDINATOR) is False
    assert journal.is_file() and stage.is_dir()
    assert sorted(p.read_text() for p in away.glob(".downstream-backup-*")) == [
        "old movie.en.srt",
        "old movie.mkv",
    ]

    away.rename(out)
    assert sync._discard_staging(stage, sync.COORDINATOR) is True
    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}
    assert not list(out.glob(".downstream-backup-*"))
    assert not journal.exists() and not stage.exists()


def test_startup_without_folder_keeps_journal_reports_missing_and_next_start_restores_originals(adopted, monkeypatch):
    import downstream.web.web as web

    sync, job, stage, out, marker = adopted
    coord, store = sync.COORDINATOR, sync.job_store()
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, 2)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    journal = sync._publish_journal_path(stage, coord)
    away = out.with_name("target-away")
    out.rename(away)

    web = importlib.reload(web)
    monkeypatch.setattr(sync, "probe_attempt", lambda *_: jobs.AttemptObservation("missing"))
    monkeypatch.setattr(web, "launch_durable_records", lambda *a, **kw: 0)
    monkeypatch.setattr(sync, "_submit_direct", lambda *a, **kw: pytest.fail("downloaded while folder was missing"))

    web.resume_queue()
    resumed = store.get_job(job.id)
    assert resumed.children[0].attempt_job_id == "worker-job"
    assert journal.is_file() and stage.is_dir()

    sync.run_direct_child(resumed, resumed.children[0])
    assert store.get_job(job.id).state == "failed"
    card = sync.list_run_cards()[0]
    assert card["outcome"] == "failed"
    assert "folder target is missing" in card["cause"]
    assert str(out) not in card["cause"]
    assert journal.is_file() and stage.is_dir() and marker.exists()

    away.rename(out)
    web.resume_queue()

    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}
    assert not list(out.glob(".downstream-backup-*"))
    assert not journal.exists() and not stage.exists()


def test_retry_after_missing_folder_returns_restores_originals_without_second_start(adopted, monkeypatch):
    import downstream.web.web as web

    sync, job, stage, out, marker = adopted
    coord, store = sync.COORDINATOR, sync.job_store()
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, 2)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    journal = sync._publish_journal_path(stage, coord)
    away = out.with_name("target-away")
    out.rename(away)

    web = importlib.reload(web)
    monkeypatch.setattr(sync, "probe_attempt", lambda *_: jobs.AttemptObservation("missing"))
    monkeypatch.setattr(web, "launch_durable_records", lambda *a, **kw: 0)
    monkeypatch.setattr(sync, "_submit_direct", lambda *a, **kw: pytest.fail("downloaded while folder was missing"))

    web.resume_queue()
    resumed = store.get_job(job.id)
    sync.run_direct_child(resumed, resumed.children[0])
    assert store.get_job(job.id).state == "failed"
    assert journal.is_file() and stage.is_dir()

    # Retrying while the folder is still missing reports it and does not recreate an empty folder.
    retried = store.retry_item(job.id, job.children[0].id)
    sync.run_direct_child(retried, retried.children[0])
    assert store.get_job(job.id).state == "failed"
    assert "folder target is missing" in sync.list_run_cards()[0]["cause"]
    assert not out.exists() and journal.is_file() and stage.is_dir()

    # Once the folder is back, retrying settles the journal before starting a new download.
    away.rename(out)
    seen_before_download = {}

    def submit(run, request, child, target, **kwargs):
        seen_before_download["contents"] = _contents(out)
        seen_before_download["backups"] = list(out.glob(".downstream-backup-*"))
        seen_before_download["journal_exists"] = journal.exists()
        seen_before_download["stage_exists"] = stage.exists()
        return "kept", "", ""

    monkeypatch.setattr(sync, "_submit_direct", submit)
    retried = store.retry_item(job.id, job.children[0].id)
    sync.run_direct_child(retried, retried.children[0])

    assert seen_before_download == {
        "contents": {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"},
        "backups": [],
        "journal_exists": False,
        "stage_exists": False,
    }
    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}


def test_missing_folder_journal_claims_no_names_for_other_downloads(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    for folder in (stage, out):
        (folder / "subs").mkdir()
        (folder / FILES[1]).rename(folder / "subs" / FILES[1])
    (stage / FILES[2]).unlink()
    _kill_on_move(sync, monkeypatch, 2)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)

    # While a folder named by the journal (subs) is missing, the journal stays and claims no names.
    subs_away = out.with_name("subs-away")
    (out / "subs").rename(subs_away)
    other = sync.EpisodeRun({}, {"service": "RTLP"}, "direct", batch="other", direct_child=run.durable_child())
    fresh = stage.with_name(other.id)
    fresh.mkdir()
    (fresh / FILES[0]).write_text("other movie")
    try:
        with sync._reserved_publish_destinations(other, out, {out / FILES[0]}) as reserved:
            assert reserved == set()
        assert _publish(sync, other, fresh, out, "keep_both") == ("downloaded", [str(out / "movie (1).mkv")])
        assert (out / "movie (1).mkv").read_text() == "other movie"
        assert journal.is_file() and stage.is_dir()

        # Also when the entire destination folder is missing, reserving the same names is not blocked.
        target_away = out.with_name("target-away")
        out.rename(target_away)
        with sync._reserved_publish_destinations(other, out, {out / FILES[0]}) as reserved:
            assert reserved == set()
        assert journal.is_file() and stage.is_dir()
        target_away.rename(out)
    finally:
        other.finish("failed")

    subs_away.rename(out / "subs")
    assert sync._discard_staging(stage, sync.COORDINATOR) is True
    assert (out / FILES[0]).read_text() == "old movie.mkv"
    assert (out / "subs" / FILES[1]).read_text() == "old movie.en.srt"
    assert (out / "movie (1).mkv").read_text() == "other movie"
    assert not journal.exists() and not stage.exists()


def test_uncreated_subdir_before_kill_still_settles_when_target_folder_exists(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    (stage / FILES[1]).unlink()
    (stage / FILES[2]).unlink()
    (out / FILES[1]).unlink()
    (stage / "SAMPLE").mkdir()
    (stage / "SAMPLE" / "movie.SAMPLE.mkv").write_text("sample")
    _kill_on_move(sync, monkeypatch, 1, after=True)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    assert not (out / "SAMPLE").exists()

    assert sync._discard_staging(stage, sync.COORDINATOR) is True
    assert _contents(out) == {"movie.mkv": "old movie.mkv"}
    assert not journal.exists() and not stage.exists()


def test_completed_publish_with_missing_folder_survives_until_folder_returns(adopted, monkeypatch):
    import downstream.web.web as web

    sync, job, stage, out, marker = adopted
    coord, store = sync.COORDINATOR, sync.job_store()
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _kill_on_move(sync, patch, len(FILES), after=True)
        sync.run_direct_child(job, job.children[0])
    coord.active_runs.clear()
    coord.active_run_cards.clear()
    journal = sync._publish_journal_path(stage, coord)
    away = out.with_name("target-away")
    out.rename(away)

    web = importlib.reload(web)
    monkeypatch.setattr(sync, "probe_attempt", lambda *_: jobs.AttemptObservation("missing"))
    monkeypatch.setattr(web, "launch_durable_records", lambda *a, **kw: 0)
    monkeypatch.setattr(sync, "_submit_direct", lambda *a, **kw: pytest.fail("downloaded twice"))

    web.resume_queue()
    resumed = store.get_job(job.id)
    sync.run_direct_child(resumed, resumed.children[0])
    assert store.get_job(job.id).state == "failed"
    assert "folder target is missing" in sync.list_run_cards()[0]["cause"]
    assert journal.is_file() and stage.is_dir() and marker.exists()

    away.rename(out)
    web.resume_queue()

    assert store.get_job(job.id).state == "completed"
    assert _contents(out) == {name: f"new {name}" for name in FILES}
    assert not list(out.glob(".downstream-backup-*"))
    assert not journal.exists() and not stage.exists() and not marker.exists()


def test_moved_nested_file_in_missing_subdir_keeps_journal_until_subdir_returns(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    (stage / FILES[2]).unlink()
    (stage / "SAMPLE").mkdir()
    (stage / "SAMPLE" / "movie.SAMPLE.mkv").write_text("sample")
    # Videos move before subtitles: move 1 is movie.mkv, move 2 is SAMPLE/movie.SAMPLE.mkv,
    # leaving movie.en.srt staged so done=False and the publish is still incomplete.
    _kill_on_move(sync, monkeypatch, 2, after=True)
    with pytest.raises(Killed):
        _publish(sync, run, stage, out)
    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    assert not (stage / "SAMPLE" / "movie.SAMPLE.mkv").exists()
    assert (out / "SAMPLE" / "movie.SAMPLE.mkv").is_file()
    assert (stage / FILES[1]).is_file()

    away = out.with_name("SAMPLE-away")
    (out / "SAMPLE").rename(away)
    assert sync._discard_staging(stage, sync.COORDINATOR) is False
    assert journal.is_file() and stage.is_dir()

    away.rename(out / "SAMPLE")
    assert sync._discard_staging(stage, sync.COORDINATOR) is True
    assert _contents(out) == {"movie.en.srt": "old movie.en.srt", "movie.mkv": "old movie.mkv"}
    assert not (out / "SAMPLE" / "movie.SAMPLE.mkv").exists()
    assert not journal.exists() and not stage.exists()


def test_in_process_rollback_with_missing_destination_folder_keeps_journal(env, monkeypatch):
    sync, run, stage, out = env
    real_move = sync._move_with_exdev_fallback
    (stage / FILES[1]).unlink()
    (out / FILES[0]).unlink()  # no backup for FILES[0], so only the missing-folder guard prevents dropping the journal
    away = out.with_name("target-away")

    def move(src: Path, dst: Path, on_copy=None) -> None:
        # Simulate a cross-device copy landing while source removal fails and the folder vanishes.
        shutil.copy2(src, dst)
        if on_copy is not None:
            on_copy(dst.stat())
        out.rename(away)
        raise OSError(errno.EIO, "move failed")

    monkeypatch.setattr(sync, "_move_with_exdev_fallback", move)
    with pytest.raises(sync.JobFailed, match="Failed to publish download atomically"):
        _publish(sync, run, stage, out)
    journal = sync._publish_journal_path(stage, sync.COORDINATOR)
    assert journal.is_file() and stage.is_dir()
    assert (away / FILES[0]).read_text() == f"new {FILES[0]}"

    monkeypatch.setattr(sync, "_move_with_exdev_fallback", real_move)
    away.rename(out)
    assert sync._discard_staging(stage, sync.COORDINATOR) is True
    assert not (out / FILES[0]).exists()
    assert not journal.exists() and not stage.exists()
