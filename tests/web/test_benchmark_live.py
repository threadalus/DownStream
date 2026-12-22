"""A live server is measured only once read-only evidence shows it idle. Every activity reply comes from the real
handler, on isolated data and a fake engine. The case tests record what that handler does today: if one fails because the
app improved, update docs/web/benchmark.md."""

import asyncio
import importlib
import json
import sqlite3
import sys
from contextlib import closing

import pytest
from aiohttp import web as aiohttp_web
from aiohttp.test_utils import make_mocked_request

from downstream.downloader.core.engine import (
    APIErrorCode,
    AuthStatus,
    EngineError,
    FakeEngine,
    PromptState,
    RelayLogin,
)
from downstream.web.coordinator import JobCoordinator
from tools.ci import benchmark_frontend as runner
from tools.ci import benchmark_live as live

SHOWN = {"inbox_in_database": True, "no_sign_in_waiting": True, "sources_answer": True, "work_count": 7}
QUESTION = {"kind": "confirm-audio", "id": "audio:1", "episode": 1, "service": "STAN", "label": "x", "text": "x"}
SESSION = {"service": "RTLP", "backend": "", "session_id": "session-one"}
APPROVAL = RelayLogin(id="login-1", remote="vault", service="HMAX", approval={"message": "Approve"})
INBOX_ERROR = "DownStream couldn’t read the inbox. Refresh the page to try again."
REMOTE_ERROR = (
    "DownStream couldn’t check sign-ins on the remote server. Check that the server is running, then try again."
)


class Server:
    def __init__(self, data, web):
        self.data, self.web, self.sync = data, web, web.sonarr_sync
        self.engine = FakeEngine(prompts={"session-one": PromptState(status=AuthStatus.AUTHENTICATING)})
        self.coordinator = JobCoordinator(data_dir=data, engine=self.engine)
        self.app = aiohttp_web.Application()
        self.app["_coordinator"] = self.coordinator
        self.replies = []

    def activity(self):
        response = asyncio.run(self.web.busy(make_mocked_request("GET", "/api/busy", app=self.app)))
        assert response.status == 200
        self.replies.append(json.loads(response.body))
        return self.replies[-1]

    def counts(self):
        response = asyncio.run(self.web.counts(make_mocked_request("GET", "/api/counts", app=self.app)))
        assert response.status == 200
        return json.loads(response.body)

    def saved(self):
        """The files, the database rows and the engine calls so far. Reading them changes none of them."""
        files = {p.name: p.read_bytes() for p in self.data.rglob("*") if p.is_file() and "state.db" not in p.name}
        path, rows = self.data / "state.db", []
        if path.exists():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                rows = list(db.iterdump())
        return files, rows, [name for name, *_ in self.engine.calls]

    def ask(self):
        with self.sync.on_coordinator(self.coordinator):
            self.sync.inbox_add("warning", "Audio to add", "x", action=QUESTION)

    def sign_ins(self, sessions, cleanups):
        owner = {"backend_identity": self.sync._authentication_engine_identity()}
        with self.sync.on_coordinator(self.coordinator):
            self.sync._write_authentication_checkpoint(
                {key: {**row, **owner} for key, row in sessions.items()},
                {key: {**row, **owner} for key, row in cleanups.items()},
            )

    def fail_lookup(self):
        def fail(**_):
            raise EngineError(APIErrorCode.NETWORK_ERROR, "unreachable")

        self.engine.on_call("auth.list_relay_logins", fail)


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("DOWNSTREAM_DATA", str(tmp_path / "default"))
    import downstream.web.sync
    import downstream.web.web

    importlib.reload(downstream.web.sync)
    data = tmp_path / "server"
    data.mkdir()
    return Server(data, importlib.reload(downstream.web.web))


def idle(server):
    server.coordinator.state_db().migrate_all()  # as a normal start does


def legacy_inbox(server):
    item = {"id": "q", "at": "2026-12-19T00:00:00+00:00", "level": "warning", "title": "x", "message": "x"}
    (server.data / "inbox.json").write_text(json.dumps({"read_at": None, "items": [{**item, "action": QUESTION}]}))


def unreadable_inbox(server):
    idle(server)
    server.ask()
    assert server.activity()["audio_questions"] == 1
    with closing(sqlite3.connect(server.data / "state.db")) as db:
        db.execute("ALTER TABLE inbox_items RENAME TO unreadable")


def failed_lookup(server):
    idle(server)
    server.engine.auth.relay_logins.append(APPROVAL)
    assert server.activity()["approvals"] == [{"service": "HMAX", "message": "Approve"}]
    server.fail_lookup()


def leftover_session(server):
    idle(server)
    server.sign_ins({}, {"a" * 32: SESSION})


# ---- What reading the activity does today ----


def test_activity_read_moves_an_inbox_still_in_its_old_file(server):
    legacy_inbox(server)
    (original,) = server.saved()[0].values()
    assert server.activity() == {**live.IDLE, "audio_questions": 1}
    files, rows, _ = server.saved()
    assert files == {"inbox.json.migrated": original}
    assert sum("confirm-audio" in row for row in rows if row.startswith("INSERT")) == 1


def test_a_failed_prompt_read_does_not_end_or_replace_a_live_session(server):
    server.sign_ins({"RTLP": SESSION}, {})
    setup = {"service": "RTLP", "backend": "", "state": "authenticating"}
    assert server.activity()["authentication_setups"] == [setup]
    server.engine.fail_next("auth.get_prompt", EngineError(APIErrorCode.NETWORK_ERROR, "unreachable", http_status=0))
    assert server.activity()["authentication_setups"] == [{**setup, "state": "unavailable"}]
    assert server.activity()["authentication_setups"] == [setup]
    assert [args for args, _ in server.engine.recorded("auth.get_prompt")] == [("session-one",)] * 3


def test_a_network_error_with_a_status_is_terminal_not_unavailable(server):
    server.sign_ins({"RTLP": SESSION}, {})
    server.engine.fail_next("auth.get_prompt", EngineError(APIErrorCode.NETWORK_ERROR, "bad gateway"))
    assert server.activity()["authentication_setups"] == [
        {"service": "RTLP", "backend": "", "state": "error", "failure": "network"}
    ]


@pytest.mark.parametrize("fail", [unreadable_inbox, failed_lookup])
def test_failed_read_identifies_the_missing_activity_and_keeps_other_counts(server, fail):
    fail(server)
    server.coordinator.active_runs.add("run-1")
    server.coordinator.waiting.update({1: {}, 2: {}})
    expected = {**live.IDLE, "running": 1, "queued": 2}
    if fail is unreadable_inbox:
        server.engine.auth.relay_logins.append(APPROVAL)
        del expected["audio_questions"]
        expected.update(inbox_error=INBOX_ERROR, approvals=[{"service": "HMAX", "message": "Approve"}])
    else:
        server.ask()
        expected.update(remote_sign_in_error=REMOTE_ERROR, audio_questions=1)
    files, rows, calls = server.saved()
    assert server.activity() == expected
    assert server.saved() == (files, rows, [*calls, "auth.list_relay_logins"])


def test_counts_reports_an_unreadable_inbox_and_keeps_the_queue_and_run_approvals(server):
    unreadable_inbox(server)
    server.coordinator.active_runs.add("run-1")
    server.coordinator.waiting.update({1: {}, 2: {}})
    approval = {"run": "run-1", "service": "STAN", "message": "Approve"}
    server.coordinator._approvals["run-1"] = approval
    assert server.counts() == {"running": 1, "queued": 2, "approvals": [approval], "inbox_error": INBOX_ERROR}


def test_both_lookups_can_fail_without_hiding_a_local_sign_in(server):
    unreadable_inbox(server)
    server.fail_lookup()
    server.sign_ins({"RTLP": SESSION}, {})
    server.engine.auth.prompts["session-one"] = PromptState(
        status=AuthStatus.AUTHENTICATING, approval={"message": "Approve on TV"}
    )
    reply = server.activity()
    assert reply["inbox_error"] == INBOX_ERROR
    assert reply["remote_sign_in_error"] == REMOTE_ERROR
    assert reply["approvals"] == [{"service": "RTLP", "message": "Approve on TV", "setup": True}]
    assert reply["authentication_setups"][0]["state"] == "authenticating"


@pytest.mark.parametrize("fail", [unreadable_inbox, failed_lookup])
def test_an_unavailable_lookup_cannot_pass_for_idle(server, fail):
    fail(server)
    verdict = live.check(lambda: SHOWN, server.activity, lambda: pytest.fail("Measured despite a failed read"))
    assert verdict == "unavailable, because the activity reply is incomplete"


def test_activity_read_closes_a_leftover_sign_in_and_still_looks_idle(server):
    leftover_session(server)
    before = server.saved()
    assert "session-one" in before[0]["authentication-sessions.json"].decode()
    assert server.activity() == live.IDLE
    files, rows, calls = server.saved()
    assert files == {"authentication-sessions.json": b"{}"}
    assert rows == before[1]
    assert calls == ["auth.list_relay_logins", "auth.close_session"]


# ---- What the check answers ----


@pytest.mark.parametrize(
    "prepare, fault",
    [
        (idle, None),
        (legacy_inbox, "inbox_in_database"),
        (unreadable_inbox, "sources_answer"),
        (failed_lookup, "sources_answer"),
        (leftover_session, "no_sign_in_waiting"),
    ],
)
def test_server_is_untouched_when_the_evidence_falls_short(server, prepare, fault):
    prepare(server)
    before = server.saved()
    for evidence in [live.RELEASED_BUILD, *([{**SHOWN, fault: False}] if fault else [])]:
        verdict = live.check(lambda e=evidence: e, server.activity, lambda: pytest.fail("Measured without evidence"))
        assert verdict == live.refusal(evidence)
        assert verdict.startswith("unavailable, because ")
        assert server.saved() == before


@pytest.mark.parametrize("name", SHOWN)
@pytest.mark.parametrize("value", [None, False, "yes"])
def test_each_kind_of_evidence_is_required(name, value):
    assert live.refusal(SHOWN) is None
    others = [proof for key, (_, proof) in live.EVIDENCE.items() if key != name]
    reason = live.refusal({**SHOWN, name: value})
    assert live.EVIDENCE[name][1] in reason
    assert not any(proof in reason for proof in others)


def test_a_flag_is_no_count_of_work():
    assert live.EVIDENCE["work_count"][1] in live.refusal({**SHOWN, "work_count": True})


def test_idle_server_is_measured_once_when_the_evidence_is_complete(server):
    idle(server)
    files, rows, calls = server.saved()
    samples = []
    assert live.check(lambda: SHOWN, server.activity, lambda: samples.append(len(server.replies))) == "measure"
    assert samples == [1]
    assert server.replies == [live.IDLE, live.IDLE]
    assert server.saved() == (files, rows, [*calls, "auth.list_relay_logins", "auth.list_relay_logins"])


@pytest.mark.parametrize("during_sample", [False, True])
@pytest.mark.parametrize("field", live.IDLE)
def test_pending_work_is_refused(server, field, during_sample):
    start = {
        "running": lambda: server.coordinator.active_runs.add("run-1"),
        "queued": lambda: server.coordinator.waiting.update({1: {}}),
        "approvals": lambda: server.engine.auth.relay_logins.append(APPROVAL),
        "authentication": lambda: server.coordinator._authentications.update(
            {"run-1": {"service": "STAN", "observation": {"state": "waiting"}}}
        ),
        "authentication_setups": lambda: server.sign_ins({"RTLP": SESSION}, {}),
        "audio_questions": server.ask,
    }[field]
    idle(server)
    samples = []

    def sample():
        samples.append("sampled")
        start()

    if not during_sample:
        start()
    verdict = live.check(lambda: SHOWN, server.activity, sample)
    assert verdict == "unavailable, because work is running or waiting"
    assert samples == (["sampled"] if during_sample else [])
    assert [key for key, value in server.replies[-1].items() if value != live.IDLE[key]] == [field]


@pytest.mark.parametrize("during_sample", [False, True])
@pytest.mark.parametrize("field", live.IDLE)
@pytest.mark.parametrize("value", ["missing", None])
def test_partial_reply_is_refused(server, field, during_sample, value):
    idle(server)
    samples = []

    def activity():
        reply = server.activity()
        if bool(samples) == during_sample:
            del reply[field]
            if value is None:
                reply[field] = None
        return reply

    verdict = live.check(lambda: SHOWN, activity, lambda: samples.append("sampled"))
    assert verdict == "unavailable, because the activity reply is incomplete"
    assert samples == (["sampled"] if during_sample else [])


def test_short_job_between_two_idle_replies_is_refused(server):
    idle(server)
    evidence = dict(SHOWN)

    def sample():
        server.coordinator.active_runs.add("run-1")
        evidence["work_count"] += 1
        assert server.activity()["running"] == 1
        server.coordinator.active_runs.discard("run-1")

    files, rows, _ = server.saved()
    verdict = live.check(lambda: evidence, server.activity, sample)
    assert verdict == "unavailable, because the server changed during the check"
    first, _, last = server.replies
    assert first == last == live.IDLE
    assert server.saved()[:2] == (files, rows)


def test_source_that_fails_during_the_sample_is_refused(server):
    idle(server)
    evidence = dict(SHOWN)

    def sample():
        server.engine.auth.relay_logins.append(APPROVAL)
        server.fail_lookup()
        evidence["sources_answer"] = False

    verdict = live.check(lambda: evidence, server.activity, sample)
    assert verdict == "unavailable, because the activity reply is incomplete"
    assert server.replies == [live.IDLE, {**live.IDLE, "remote_sign_in_error": REMOTE_ERROR}]


def test_first_reply_that_changes_the_server_stops_the_sample(server):
    leftover_session(server)

    def evidence():
        return {**SHOWN, "work_count": len(server.engine.recorded("auth.close_session"))}

    verdict = live.check(evidence, server.activity, lambda: pytest.fail("Measured a server that changed"))
    assert verdict == "unavailable, because the server changed during the check"
    assert server.replies == [live.IDLE]


def test_saved_results_mark_the_live_measurement_unavailable(monkeypatch, tmp_path):
    output = tmp_path / "result.json"
    monkeypatch.setattr(sys, "argv", ["benchmark", "--state", "api", "--runs", "1", "--output", str(output)])
    monkeypatch.setenv("TZ", "Australia/Melbourne")
    monkeypatch.setattr(runner, "benchmark", lambda *_: None)
    for name in ("provenance", "final_provenance"):
        monkeypatch.setattr(runner, name, lambda: {"instrumentation": "test"})
    runner.main()
    verdict = json.loads(output.read_text())["live_measurement"]
    assert verdict.startswith("unavailable, because ")
    assert all(proof in verdict for _, proof in live.EVIDENCE.values())
