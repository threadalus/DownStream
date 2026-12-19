"""The broadcast schedule's episodes come from the Sonarr configured now, never from the one before it (#524)."""

import contextlib
import importlib
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from downstream.web.sonarr import FakeSonarr

A, B = "http://sonarr-a.invalid", "http://sonarr-b.invalid"
# Both Sonarrs have a series 12, not the same one: the first show is 12 on A and 34 on B, the second 34 on A and 12 on B
FIRST, SECOND = 1001, 1002
SERIES = {A: {FIRST: 12, SECOND: 34}, B: {FIRST: 34, SECOND: 12}}
WEEKLY = {"service": "ATVP", "broadcast": {"start": "2026-06-01", "time": "20:30", "every": "weekly", "days": [0]}}
CONFIG = {"series": {FIRST: WEEKLY, SECOND: WEEKLY}}


class TwoSonarrs(FakeSonarr):
    """Answers as whichever Sonarr is asked. An episode's title names the Sonarr, its key, the series and the version
    of the library it was read from."""

    def __init__(self):
        super().__init__()
        self.version = 1
        self.asked: list[str] = []
        self.after_series = lambda: None
        self.hold: tuple[threading.Event, threading.Event] | None = None
        self.on_call(
            "series_list",
            lambda target: [
                {"id": sid, "tvdbId": tvdb, "from": target.url} for tvdb, sid in SERIES[target.url].items()
            ],
        )
        self.on_call("episodes", self._answer)

    def series_by_tvdb(self, *args, **kwargs):
        found = super().series_by_tvdb(*args, **kwargs)
        self.after_series()
        return found

    def _answer(self, target, *, series_id, **_):
        self.asked.append(f"{target.url} {target.api_key} {series_id}")
        answer = [
            {
                "id": series_id * 10,
                "seriesId": series_id,
                "seasonNumber": 1,
                "episodeNumber": 1,
                "title": f"{self.asked[-1]} v{self.version}",
            }
        ]
        hold, self.hold = self.hold, None
        if hold:
            read, send = hold
            read.set()
            assert send.wait(10)
        return answer

    @contextlib.contextmanager
    def late(self, call, *args, **kwargs):
        """Start `call`, whose answer Sonarr has read when the block starts and sends when it ends."""
        read, send = self.hold = threading.Event(), threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(call, *args, **kwargs)
            try:
                assert read.wait(10)
                yield future
            finally:
                send.set()
            future.result(timeout=10)


@pytest.fixture
def sync(tmp_path, monkeypatch):
    monkeypatch.setenv("DOWNSTREAM_DATA", str(tmp_path))
    import downstream.web.sync

    return importlib.reload(downstream.web.sync)


@pytest.fixture
def fake(sync):
    fake = TwoSonarrs()
    sync.set_sonarr(fake)
    return fake


def connect(sync, url: str, key: str = "k1", **settings) -> None:
    """Save the Sonarr settings, as the settings page does."""
    sync.CONFIG_STORE.write({"settings": {"sonarr_url": url, "sonarr_api_key": key, **settings}})


def title(sync, series_id: int = 12, **kwargs) -> str:
    (episode,) = sync.series_episodes(series_id, **kwargs)
    return episode["title"]


def test_a_switch_asks_the_new_sonarr_for_the_same_series_id(sync, fake):
    connect(sync, A)
    assert title(sync) == f"{A} k1 12 v1"
    connect(sync, B)
    assert title(sync) == f"{B} k1 12 v1"


def test_a_new_api_key_alone_asks_sonarr_again(sync, fake):
    connect(sync, A, "k1")
    assert title(sync) == f"{A} k1 12 v1"
    connect(sync, A, "k2")
    assert title(sync) == f"{A} k2 12 v1"


@pytest.mark.parametrize("new_one_first", [True, False])
def test_a_late_answer_from_the_old_sonarr_is_not_kept(sync, fake, new_one_first):
    connect(sync, A)
    with fake.late(sync.series_episodes, 12) as late:
        connect(sync, B)
        if new_one_first:
            assert title(sync) == f"{B} k1 12 v1"
    assert late.result()[0]["title"] == f"{A} k1 12 v1"  # its caller asked about A's series 12, not B's
    assert title(sync) == f"{B} k1 12 v1"
    assert fake.asked == [f"{A} k1 12", f"{B} k1 12"]  # A's answer did not push B's out either


def test_switching_there_and_back_never_gives_the_other_sonarrs_episodes(sync, fake):
    connect(sync, B)
    assert title(sync) == f"{B} k1 12 v1"
    connect(sync, A)
    assert title(sync) == f"{A} k1 12 v1"
    connect(sync, B)
    assert title(sync) == f"{B} k1 12 v1"
    connect(sync, A)
    with fake.late(sync.series_episodes, 12, fresh=True):
        connect(sync, B)
        assert title(sync) == f"{B} k1 12 v1"
        with fake.late(sync.series_episodes, 12, fresh=True):
            connect(sync, A)
    assert title(sync) == f"{A} k1 12 v1"


@pytest.mark.parametrize("fresh", [False, True])
@pytest.mark.parametrize("moment", ["before the episodes", "between two series"])
def test_a_switch_while_planning_leaves_one_sonarr_in_the_plans(sync, fake, moment, fresh):
    connect(sync, A)
    if moment == "before the episodes":
        fake.after_series = lambda: connect(sync, B)
        plans = sync.broadcast_plans(CONFIG, fresh)
    else:
        with fake.late(sync.broadcast_plans, CONFIG, fresh) as late:
            connect(sync, B)
        plans = late.result()
    assert [(serie["from"], serie["id"], episodes[0]["title"]) for serie, episodes, _ in plans] == [
        (B, 34, f"{B} k1 34 v1"),
        (B, 12, f"{B} k1 12 v1"),
    ]


@pytest.mark.parametrize("call", ["series_list", "episodes"])
def test_an_error_from_the_sonarr_switched_away_from_does_not_fail_the_planning(sync, fake, call):
    connect(sync, A)
    answer = fake._handlers[call]

    def down(target, **kwargs):
        if target.url == A:
            connect(sync, B)
            raise ConnectionError("A is down")
        return answer(target, **kwargs)

    fake.on_call(call, down)
    assert [serie["from"] for serie, _, _ in sync.broadcast_plans(CONFIG)] == [B, B]


def test_an_error_from_the_configured_sonarr_is_still_raised(sync, fake):
    connect(sync, A)
    fake.set_error("episodes", ConnectionError("A is down"))
    with pytest.raises(ConnectionError):
        sync.broadcast_plans(CONFIG)


def test_planning_begun_on_the_old_sonarr_leaves_the_new_ones_episodes_kept(sync, fake):
    connect(sync, A)
    with fake.late(sync.broadcast_plans, CONFIG):
        connect(sync, B)
        assert title(sync, 34) == f"{B} k1 34 v1"
    assert fake.asked == [f"{A} k1 12", f"{B} k1 34", f"{A} k1 34", f"{B} k1 12"]


def test_an_answer_read_before_an_episode_run_ended_is_not_kept(sync, fake):
    connect(sync, A)
    ep = {
        "id": 120,
        "seriesId": 12,
        "seasonNumber": 1,
        "episodeNumber": 1,
        "title": "Pilot",
        "series": {"id": 12, "tvdbId": FIRST, "title": "Show"},
    }
    run = sync.EpisodeRun(ep, {"service": "ATVP"}, "manual", "S01E01", None)
    with fake.late(sync.series_episodes, 12):
        fake.version = 2  # the run put a file in the library
        run.finish("downloaded")
    assert title(sync) == f"{A} k1 12 v2"


def test_of_two_fetches_at_once_the_later_one_is_kept(sync, fake):
    connect(sync, A)
    with fake.late(sync.series_episodes, 12) as early:
        fake.version = 2
        assert title(sync, fresh=True) == f"{A} k1 12 v2"
    assert early.result()[0]["title"] == f"{A} k1 12 v1"
    assert title(sync) == f"{A} k1 12 v2"
    assert len(fake.asked) == 2


def test_the_same_connection_is_asked_once_in_five_minutes(sync, fake, monkeypatch):
    connect(sync, A)
    now = [1000.0]
    monkeypatch.setattr(sync.time, "monotonic", lambda: now[0])
    first = sync.broadcast_plans(CONFIG)
    connect(sync, A, auto_days=3)  # another setting saved: the same Sonarr
    now[0] += 299
    assert sync.broadcast_plans(CONFIG) == first
    assert title(sync) == f"{A} k1 12 v1"
    assert fake.asked == [f"{A} k1 12", f"{A} k1 34"]
    now[0] += 2
    assert title(sync) == f"{A} k1 12 v1"
    assert fake.asked[2:] == [f"{A} k1 12"]
