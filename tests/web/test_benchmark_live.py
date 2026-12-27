"""A live server is measured only once read-only evidence shows it idle. Every activity reply comes from the real
handler, on isolated data and a fake engine. The case tests record what that handler does today: if one fails because the
app improved, update docs/web/benchmark.md."""

import asyncio
import importlib
import json
import sqlite3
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


def test_activity_counts_paused_episodes_within_the_queue(server):
    idle(server)
    server.coordinator.waiting.update({1: {"paused": True}, 2: {"paused": False}})
    for reply in (server.counts(), server.activity()):
        assert reply["queued"] == 2 and reply["paused"] == 1


def test_v1_status_distinguishes_an_unreadable_inbox_from_zero(server):
    def status():
        request = make_mocked_request("GET", "/api/v1/status", app=server.app)
        response = asyncio.run(server.web.v1_status(request))
        assert response.status == 200
        return json.loads(response.body)

    idle(server)
    server.ask()
    server.coordinator.waiting.update({1: {}, 2: {}})
    before = status()
    assert before["unread"] == 1 and "inbox_error" not in before
    assert before["downloads"] == {"running": 0, "queued": 2}
    with closing(sqlite3.connect(server.data / "state.db")) as db:
        db.execute("ALTER TABLE inbox_items RENAME TO unreadable")
        assert status() == {**before, "unread": 0, "inbox_error": "DownStream couldn’t read the inbox. Try again."}
        db.execute("ALTER TABLE unreadable RENAME TO inbox_items")
    assert status() == before
    with server.sync.on_coordinator(server.coordinator):
        server.sync.change_inbox(lambda box: box["items"].clear())
    assert status() == {**before, "unread": 0}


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
