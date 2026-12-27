"""Saved season qualities hold only for the options, seasons and engine they were read with (#277).

Every test goes through the app's own entry points (the hourly pass, the sync's listing, the page's routes) against a
fake Engine and Sonarr.
"""

import asyncio
import hmac
import importlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from downstream.downloader.core.api.errors import EngineError
from downstream.downloader.core.engine import EngineConfig, FakeEngine, TrackList
from downstream.downloader.core.remote_protocol import APIErrorCode
from tests.web.test_stream_profiles import config_for
from tests.web.cache_helpers import seed_service_list

TVDB = 7
SERIE = {"id": 8, "tvdbId": TVDB, "title": "Show"}
EPISODES = {1: 101, 2: 201}  # Sonarr's season: the id of its one episode
PROXY = "http://viewer:hunter2@proxy.example:8080"

# One service; a season with a page of its own on another; two sources that each have both seasons.
SINGLE = {"service": "STAN", "title": "stan-show"}
PAGED = {**SINGLE, "season_pages": {2: {"url": "nf-show", "service": "NF", "season": 2}}}
MULTI = {"sources": [{"service": "STAN", "title": "stan-show"}, {"service": "NF", "title": "nf-show"}]}


class Install:
    """A DownStream with one series, its services' listings and tracks in the test's hands."""

    def __init__(self, folder, monkeypatch, show):
        monkeypatch.setenv("DOWNSTREAM_DATA", str(folder))
        import downstream.web.sync
        import downstream.web.web

        importlib.reload(downstream.web.sync)
        self.web = web = importlib.reload(downstream.web.web)
        self.sync = sync = web.sonarr_sync
        self.folder = folder
        self.now = datetime.now(timezone.utc)
        self.height = 1080
        self.heights: dict[str, int] = {}  # a service's own, or one of its pages'
        self.asked: list[str] = []  # "STAN S01E01", one for each season asked for its tracks
        self.down: set[str] = set()  # the same, a service, or "NF listing" / "nf-show listing": these fail
        self.after_answer = None  # run once, between a service's answer and its use
        self.fake = FakeEngine(services=[{"tag": tag, "cli_params": []} for tag in ("STAN", "NF", "BINGE", "ATVP")])
        self.fake.on_call("catalogue.list_tracks", self._tracks)
        self.fake.on_call("catalogue.list_titles", self._titles)
        sync.set_engine(self.fake)
        self.listed = {
            "STAN": [1, 2],
            "NF": [1, 2],
            "BINGE": [1, 2],
            "ATVP": [1, 2],
        }  # a service's, or one of its pages'
        episodes = [
            {"id": i, "seasonNumber": s, "episodeNumber": 1, "title": f"Episode {s}"} for s, i in EPISODES.items()
        ]
        monkeypatch.setattr(sync, "sonarr_get", lambda path, **q: episodes if path == "episode" else {})
        monkeypatch.setattr(sync, "sonarr_series", lambda ids=None: {TVDB: dict(SERIE)})
        monkeypatch.setattr(web, "seasons_elsewhere", lambda *a: {})
        monkeypatch.setattr(web, "tmdb_key", lambda: "")
        monkeypatch.setattr(web.time, "sleep", lambda s: None)
        real = sync.list_tracks

        def list_tracks(*args, **kwargs):
            answer = real(*args, **kwargs)
            if then := self.after_answer:
                self.after_answer = None
                then()
            return answer

        monkeypatch.setattr(sync, "list_tracks", list_tracks)
        self.save(lambda config: config["series"].update({TVDB: json.loads(json.dumps(show))}))

    def _tracks(self, service, title_id, *, wanted=None, **_):
        asked = f"{service} {wanted[0]}"
        self.asked.append(asked)
        if {service, asked} & self.down:
            raise EngineError(APIErrorCode.SERVICE_ERROR, "timed out")
        video = {
            "height": self.heights.get(title_id, self.heights.get(service, self.height)),
            "codec": "HEVC",
            "range": "SDR",
            "bitrate": 5_000_000,
        }
        return TrackList(raw={"episodes": [{"video": [video], "audio": [{"codec_display": "AAC", "channels": "2.0"}]}]})

    def _titles(self, service, title_id, **_):
        from downstream.downloader.core.engine import TitlesResult

        if {f"{service} listing", f"{title_id} listing"} & self.down:
            raise EngineError(APIErrorCode.SERVICE_ERROR, "timed out")
        seasons = self.listed.get(title_id, self.listed.get(service, []))
        return TitlesResult(
            titles=[{"type": "episode", "season": s, "number": 1, "name": f"Episode {s}"} for s in seasons]
        )

    def save(self, change):
        config = self.web.read_config()
        change(config)
        self.web.write_config(config)

    def options(self, where, values):
        """Set these options, and no other, at this level: what saving that settings page does."""

        def change(config):
            show = config["series"][TVDB]
            if where == "series":
                show["options"] = values
            elif where == "defaults":
                config["defaults"] = values
            elif where == "service defaults":
                config["service_defaults"] = {"STAN": {"options": values}}
            elif where == "service's own defaults":
                config["service_defaults"] = {"STAN": {"service_options": values}}
            elif where == "series' own for the service":
                (show["sources"][0] if "sources" in show else show)["service_options"] = values

        if where == "downstream.yaml":
            self.fake.system.config_data = EngineConfig(dl=values)
        else:
            self.save(change)

    def hourly_pass(self, hours=0):
        """The seasons this hour's pass asked for their tracks."""
        self.asked.clear()
        self.web.refresh_service_lists(self.now + timedelta(hours=hours))
        return sorted(self.asked)

    def sync_lists(self, source=None):
        """The listing the sync asks for before a download, of the series or of one of its sources."""
        show = source or self.web.read_config()["series"][TVDB]
        self.web.title_matches(show, {"seriesId": SERIE["id"], "series": SERIE})

    def row(self):
        return self.web._read_service_list_entry(TVDB)

    def seasons(self):
        """Each season's saved height, as the page reads it. The listing itself must be there."""
        listing = self.get()
        assert listing["available"], "the listing was dropped too"
        return {s: q["video"].split("p ")[0] for s, q in (listing.get("qualities") or {}).items()}

    def winners(self):
        return {s: f"{q['service']} {q['video'].split('p ')[0]}" for s, q in (self.get()["qualities"] or {}).items()}

    def choose_tracks(self, season):
        """The service Choose Tracks opens a season with."""
        answer = self._call(self.web.series_tracks, {"seasons": [season]}, {"tvdb": str(TVDB)})
        return answer["seasons"][str(season)]["service"]

    def get(self):
        return self._call(self.web.service_list, match_info={"tvdb": str(TVDB)})

    def page_show(self):
        """The series as the browser holds it: proxy credentials masked."""
        return {**SINGLE, **self.web.public_config(self.web.read_config())["series"][TVDB]}

    def ask_page(self, **body):
        """What the series page shows after it asks for qualities."""
        self.asked.clear()
        asked = {"tvdbId": TVDB, "seriesId": 8, "title": "Show", "show": self.page_show(), **body}
        return self._call(self.web.probe_qualities, asked)

    def check_episodes(self):
        """The page's Check Episodes button."""
        asked = {"tvdbId": TVDB, "seriesId": 8, "title": "Show", "show": self.page_show()}
        return self._call(self.web.probe, asked)

    def _call(self, handler, body=None, match_info=None):
        class Request:
            headers: dict = {}
            query: dict = {}

            async def json(self):
                return body

        Request.match_info = match_info or {}
        return json.loads(asyncio.run(handler(Request())).text)


@pytest.fixture
def install(tmp_path, monkeypatch):
    def make(show, name="data"):
        folder = tmp_path / name
        folder.mkdir()
        return Install(folder, monkeypatch, show)

    return make


WEEK = 24 * 8  # hours from now: every pass made by then is a week old


@pytest.mark.parametrize(
    ("show", "track", "mix", "profile"),
    [
        (SINGLE, {"name": "Director commentary"}, "commentary", False),
        (SINGLE, {"name": "Director commentary"}, "commentary", True),
        (MULTI, {"name": "Director commentary"}, "commentary", True),
        (MULTI, {"data": {"audio_variant": True}}, "alternate mix", False),
        (SINGLE, {"descriptive": True}, "audio description", True),
    ],
)
def test_saved_season_estimates_keep_secondary_mix_labels_in_the_track_list(
    install, monkeypatch, show, track, mix, profile
):
    from downstream.web import quality

    app = install(show)
    if profile:
        defaults = {"--audio-description-only": True} if track.get("descriptive") else {}
        app.save(lambda config: config.update(config_for(), defaults=defaults))
    listed = {
        "video": [{"height": 1080, "codec": "HEVC", "range": "HDR10", "bitrate": 5000000}],
        "audio": [{"language": "en", "codec": "EC3", "channels": "5.1", "bitrate": 384000, **track}],
    }
    monkeypatch.setattr(app.sync, "list_tracks", lambda *args, **kwargs: [listed])
    app.hourly_pass()
    summary = app.get()["qualities"]["1"]
    label = f"EC3 5.1 ({mix})"
    assert quality.audio_formats([listed]) == ({"language": "en", "format": label},)
    assert summary["audio"] == (label if track.get("descriptive") else "")
    if profile:
        assert summary["estimate"]
        assert "Director commentary" not in str(summary)
    if "sources" in show:
        assert {row["audio"] for row in summary["by_service"].values()} == {summary["audio"]}


# Two sources on one service, and a source whose season 2 has a page on another service. Netflix has both seasons too.
TWO_ON_STAN = {
    "sources": [
        {"service": "STAN", "title": "stan-a"},
        {"service": "STAN", "title": "stan-b"},
        {"service": "NF", "title": "nf-show"},
    ]
}
PAGE_ON_BINGE = {
    "sources": [
        {**SINGLE, "season_pages": {2: {"url": "binge-two", "service": "BINGE", "season": 2}}},
        {"service": "NF", "title": "nf-show"},
    ]
}


# What is down, what else stops listing a season, and which season that is.
PARTLY_DOWN = [
    pytest.param(
        TWO_ON_STAN, {"stan-a": [1, 2], "stan-b": [1]}, "stan-b", "stan-a", 2, id="two sources on one service"
    ),
    pytest.param(
        PAGE_ON_BINGE, {"stan-show": [1], "binge-two": [2]}, "binge-two", "stan-show", 1, id="a season's page"
    ),
]


def with_a_part_down(app, listed, down, leaves, season, netflix):
    """Stan won both seasons. Then one part of the series is down, and one that answers no longer has a season."""
    app.heights = {"STAN": 2160, "BINGE": 2160, "NF": 720}
    app.listed = {**listed, "NF": [1, 2]}
    app.hourly_pass()
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}
    app.down = {f"{down} listing"}
    app.listed[leaves] = [s for s in app.listed[leaves] if s != season] or [9]
    if not netflix:
        app.listed["NF"] = [s for s in (1, 2) if s != season]


@pytest.mark.parametrize("netflix", [True, False], ids=["Netflix has it", "nothing has it"])
@pytest.mark.parametrize(("show", "listed", "down", "leaves", "season"), PARTLY_DOWN)
def test_the_weekly_check_moves_a_season_though_another_part_is_down(
    install, show, listed, down, leaves, season, netflix
):
    """The two sequences that parked the first attempt (#648). These passed before it."""
    app = install(show)
    with_a_part_down(app, listed, down, leaves, season, netflix)
    app.hourly_pass(WEEK)
    assert app.winners().get(str(season)) == ("NF 720" if netflix else None)
    if netflix:
        assert app.choose_tracks(season) == "NF"


@pytest.mark.parametrize("netflix", [True, False], ids=["Netflix has it", "nothing has it"])
@pytest.mark.parametrize(("show", "listed", "down", "leaves", "season"), PARTLY_DOWN)
def test_a_listing_drops_a_season_though_another_part_is_down(install, show, listed, down, leaves, season, netflix):
    app = install(show)
    with_a_part_down(app, listed, down, leaves, season, netflix)
    app.sync_lists()
    kept = {str(3 - season): "STAN 2160"}
    assert app.winners() == kept  # the part that is down says nothing of the season it gave
    assert bool(app.hourly_pass(1)) == netflix
    if netflix:
        assert app.winners()[str(season)] == "NF 720" and app.choose_tracks(season) == "NF"
    assert app.hourly_pass(2) == []


ONE_OF_EACH = [
    {"--profile": "second"},
    {"--proxy": PROXY},
    {"--proxy": PROXY.replace("hunter2", "hunter3")},
    {"--no-proxy": True},
    {"--cdm-type": "playready"},
    {"--server": "attic"},
    {"--remote": True},
    {},
]


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
@pytest.mark.parametrize(
    ("where", "changes"),
    [
        ("series", ONE_OF_EACH),
        ("defaults", ONE_OF_EACH),
        ("service defaults", ONE_OF_EACH),
        ("series' own for the service", [{"--region": "au"}, {"--region": "nz"}, {}]),
        ("service's own defaults", [{"--region": "au"}, {"--region": "nz"}, {}]),
        ("downstream.yaml", [{"profile": "second"}, {"proxy": "http://proxy.example:1"}, {"no_proxy": True}, {}]),
    ],
)
def test_a_changed_track_option_drops_the_qualities_not_the_listing(install, show, where, changes):
    app = install(show)
    assert app.hourly_pass()
    heights = {"1": "1080", "2": "1080"}
    assert app.seasons() == heights
    for number, values in enumerate(changes):
        app.options(where, values)
        assert app.seasons() == {}, values
        app.height = (720, 2160)[number % 2]
        app.hourly_pass()
        # A series whose every copy is on a remote server has none to show. The second source is not one of them.
        remote = "--remote" in values and (show is SINGLE or where != "service defaults")
        assert app.seasons() == ({} if remote else {"1": str(app.height), "2": str(app.height)}), values
        assert app.hourly_pass(1) == [], values  # asked once, then kept for the week as before


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
def test_an_unrelated_option_or_another_order_keeps_the_qualities(install, show):
    app = install(show)
    app.options("series", {"--profile": "second", "--proxy": PROXY})
    app.hourly_pass()
    heights = {"1": "1080", "2": "1080"}
    app.options("series", {"--proxy": PROXY, "--profile": "second", "--a-lang": "en", "--workers": "4"})
    assert app.seasons() == heights
    app.options("defaults", {"--no-subs": True, "--proxy": ""})
    app.options("downstream.yaml", {"workers": 2, "no_proxy": False})
    assert app.seasons() == heights
    assert app.hourly_pass(1) == []


def test_only_the_seasons_a_change_touches_lose_their_quality(install):
    app = install(PAGED)
    assert app.hourly_pass() == ["NF S02E01", "STAN S01E01"]
    app.save(lambda config: config["service_defaults"].update({"NF": {"options": {"--profile": "second"}}}))
    assert app.seasons() == {"1": "1080"}
    checked = app.row()["qualities_checked"]
    assert app.hourly_pass(1) == ["NF S02E01"]
    assert app.seasons() == {"1": "1080", "2": "1080"}
    assert app.row()["qualities_checked"] == checked  # the weekly check stays when it was
    assert app.hourly_pass(2) == []


def test_a_season_follows_the_options_of_every_source_that_lists_it(install):
    """Two pages on one service: the first has season 2 on a page of its own, the second in its own listing."""
    page = {"url": "nf-show", "service": "NF", "season": 2}
    first = {"service": "STAN", "title": "stan-a", "season_pages": {2: page}}
    app = install({"sources": [first, {"service": "STAN", "title": "stan-b"}]})
    app.listed = {"STAN": [1, 2], "NF": [2], "stan-a": [1]}
    app.hourly_pass()
    both = {"1": "1080", "2": "1080"}
    for number, options in enumerate(({"--profile": "second"}, {"--profile": "third"}, {})):
        app.save(lambda config: config["series"][TVDB]["sources"][1].update(options=options))
        assert app.seasons() == {}, options
        app.hourly_pass(number)
        assert app.seasons() == both
    app.save(lambda config: config["service_defaults"].update({"NF": {"options": {"--profile": "second"}}}))
    assert app.seasons() == {"1": "1080"}


def test_a_season_page_on_the_series_own_service_follows_its_options(install):
    app = install({**SINGLE, "season_pages": {2: {"url": "stan-two", "season": 2}}})
    for number, values in enumerate(({"--profile": "second"}, {"--profile": "third"}, {})):
        app.hourly_pass(number)
        assert app.seasons() == {"1": "1080", "2": "1080"}
        app.options("series", values)
        assert app.seasons() == {}, values


def test_choose_tracks_opens_the_priority_service_once_the_winners_options_changed(install):
    app = install(MULTI)
    app.heights = {"STAN": 720, "NF": 2160}
    app.hourly_pass()
    assert app.choose_tracks(1) == "NF"
    app.save(lambda config: config["service_defaults"].update({"NF": {"options": {"--profile": "second"}}}))
    assert app.choose_tracks(1) == "STAN"


def test_a_service_moved_to_a_worker_drops_its_qualities_without_asking_the_worker(install, monkeypatch):
    app = install(SINGLE)
    app.hourly_pass()
    monkeypatch.setattr(app.web.JobCoordinator, "resolve_engine", lambda *a, **k: pytest.fail("asked the worker"))
    app.save(lambda config: config["service_defaults"].update({"STAN": {"worker": "box"}}))
    assert app.seasons() == {}


def test_this_installs_downstream_yaml_is_no_option_of_a_worker(install, monkeypatch):
    app = install(SINGLE)
    app.save(lambda config: config["service_defaults"].update({"STAN": {"worker": "box"}}))
    engine = app.sync.current_coordinator().engine
    monkeypatch.setattr(app.sync, "resolve_worker", lambda *_: ("box", engine))
    app.hourly_pass()
    app.options("downstream.yaml", {"profile": "second"})
    assert app.seasons() == {"1": "1080", "2": "1080"}


def test_a_refused_option_value_stops_neither_the_page_nor_the_pass(install):
    app = install(SINGLE)
    app.hourly_pass()
    app.options("series", {"--proxy": {"clear": True}})  # only by hand: a download refuses it
    assert app.seasons() == {}
    assert app.hourly_pass(1) == []
    app.options("series", {})  # nothing was saved meanwhile: the qualities hold again
    assert app.seasons() == {"1": "1080", "2": "1080"}


def test_a_downloader_that_gives_no_settings_stops_neither_the_page_nor_the_pass(install, monkeypatch):
    app = install(SINGLE)
    app.hourly_pass()

    def refuse(*_, **__):
        raise EngineError(APIErrorCode.SERVICE_ERROR, "no settings")

    monkeypatch.setattr(app.fake.system, "config", refuse)
    assert app.seasons() == {"1": "1080", "2": "1080"}
    assert app.hourly_pass(1) == []


def refuse_settings(app, monkeypatch):
    def refuse(*_, **__):
        raise EngineError(APIErrorCode.SERVICE_ERROR, "no settings")

    monkeypatch.setattr(app.fake.system, "config", refuse)


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
def test_settings_that_cannot_be_read_are_not_a_change(install, monkeypatch, show):
    app = install(show)
    app.options("downstream.yaml", {"profile": "second"})
    app.hourly_pass()
    before, heights = app.row(), {"1": "1080", "2": "1080"}
    with monkeypatch.context() as patch:
        refuse_settings(app, patch)
        assert app.seasons() == heights
        app.sync_lists()
        assert app.hourly_pass(1) == []
        assert app.hourly_pass(WEEK) == []  # due, and what it would ask with isn't known
        assert app.seasons() == heights
    assert {k: v for k, v in app.row().items() if k.startswith("qualities")} == {
        k: v for k, v in before.items() if k.startswith("qualities")
    }
    assert app.hourly_pass(1) == []
    assert app.hourly_pass(WEEK)
    app.options("downstream.yaml", {})
    assert app.seasons() == {}


def test_an_answer_is_saved_though_the_settings_cannot_be_read_by_then(install, monkeypatch):
    app = install(SINGLE)
    app.options("downstream.yaml", {"profile": "second"})
    app.sync_lists()
    with monkeypatch.context() as patch:
        app.after_answer = lambda: refuse_settings(app, patch)
        app.ask_page(seasons=[1])
    assert app.seasons() == {"1": "1080"}


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
def test_an_answer_asked_while_the_settings_cannot_be_read_is_not_saved(install, monkeypatch, show):
    """Nothing tells which options it was asked with, and they may have changed by the time it comes."""
    app = install(show)
    app.options("downstream.yaml", {"profile": "first"})
    app.sync_lists()
    with monkeypatch.context() as patch:
        real = app.sync.download_request

        def request_once_they_can_be_read(*args, **kwargs):
            patch.undo()
            return real(*args, **kwargs)

        refuse_settings(app, patch)
        patch.setattr(app.sync, "download_request", request_once_they_can_be_read)
        app.after_answer = lambda: app.options("downstream.yaml", {"profile": "second"})
        assert app.ask_page()["qualities"].keys() == {"1", "2"}
    assert app.seasons() == {}


def test_a_pass_reads_the_settings_once_to_look_at_every_series(install, monkeypatch):
    app = install(SINGLE)
    shows = {tvdb: {"id": tvdb + 1, "tvdbId": tvdb, "title": "Show"} for tvdb in range(TVDB, TVDB + 5)}
    monkeypatch.setattr(app.sync, "sonarr_series", lambda ids=None: shows)
    app.save(lambda config: config["series"].update({tvdb: dict(SINGLE) for tvdb in shows}))
    app.hourly_pass()
    app.fake.calls.clear()
    assert app.hourly_pass(1) == []
    assert [call[0] for call in app.fake.calls] == ["system.config"]


def test_the_options_of_a_fallback_service_do_not_count(install):
    app = install({**SINGLE, "fallback": {"service": "NF", "title": "nf-show"}})
    app.hourly_pass()
    app.save(lambda config: config["service_defaults"].update({"NF": {"options": {"--profile": "second"}}}))
    assert app.seasons() == {"1": "1080", "2": "1080"}  # they are read from the series' own service only


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
def test_no_option_value_reaches_the_database_the_browser_or_the_log(install, show, capsys):
    import hashlib

    values = {"--proxy": PROXY, "--profile": "kitchen"}
    service_values = {"--token": "tok-5f1c"}
    rows = []
    for name in ("one", "two"):
        app = install(show, name)
        app.options("series", values)
        app.options("series' own for the service", service_values)
        app.hourly_pass()
        answers = [app.ask_page(refresh=True), app.get(), app.check_episodes()]
        rows.append(app.row())
        files = b"".join(p.read_bytes() for p in app.folder.glob("state.db*"))
        out = capsys.readouterr()
        seen = files.decode("latin-1") + json.dumps(answers) + out.out + out.err
        secrets = [PROXY, "hunter2", "viewer:hunter2", "kitchen", "tok-5f1c"]
        for secret in secrets:
            assert secret not in seen
            for plain in (hashlib.sha256, hashlib.sha1, hashlib.md5):
                assert plain(secret.encode()).hexdigest() not in seen
        key = (app.folder / "quality_stamps.key").read_bytes()
        assert (app.folder / "quality_stamps.key").stat().st_mode & 0o077 == 0
        assert key not in files and key.hex() not in seen
        assert all(answer["qualities"] for answer in answers)
        assert "qualities_stamps" not in seen.removeprefix(files.decode("latin-1")) and "_seasons" not in seen
    # The same options, another install: another stamp. One worked out from the options alone could be guessed at.
    assert rows[0]["qualities_stamps"].keys() == rows[1]["qualities_stamps"].keys()
    one, two = ({h for pages in row["qualities_stamps"].values() for h in pages.values()} for row in rows)
    assert one and two and not one & two


def test_a_full_disk_does_not_have_every_quality_asked_each_hour(install, monkeypatch):
    app = install(SINGLE)
    app.options("series", {"--proxy": PROXY})
    real = app.web.write_atomic

    def full(path, *args, **kwargs):
        if "quality_stamps.key" in path.name:
            raise OSError("disk full")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(app.web, "write_atomic", full)
    assert app.hourly_pass()
    assert app.seasons() == {"1": "1080", "2": "1080"}
    assert app.hourly_pass(1) == []


def test_two_processes_that_start_at_once_share_the_first_ones_key(install, monkeypatch):
    app = install(SINGLE)
    app.options("series", {"--proxy": PROXY})
    key, first = app.folder / "quality_stamps.key", b"1" * 32
    real, modes = app.web.write_atomic, []

    def write(path, *args, **kwargs):
        if "quality_stamps.key" in path.name and not modes:
            real(key, first, 0o600)  # the other process, between this one's look for a key and its own
        real(path, *args, **kwargs)
        modes.append(path.stat().st_mode & 0o777)

    monkeypatch.setattr(app.web, "write_atomic", write)
    assert app.hourly_pass()
    assert modes == [0o600]
    assert key.read_bytes() == first and key.stat().st_mode & 0o777 == 0o600
    assert list(app.folder.glob("*quality_stamps*")) == [key]
    assert not list(app.folder.glob(".quality_stamps*"))
    app.web._quality_stamp_keys.clear()  # the other process, which read its own back
    assert app.seasons() == {"1": "1080", "2": "1080"}
    assert app.hourly_pass(1) == []


def test_a_process_that_could_not_save_its_key_takes_the_one_another_saved(install):
    app = install(SINGLE)
    app.options("series", {"--proxy": PROXY})
    app.hourly_pass()
    app.web._quality_stamp_keys[app.folder / "quality_stamps.key"] = b"2" * 32
    assert app.seasons() == {"1": "1080", "2": "1080"}
    assert app.hourly_pass(1) == []


def test_a_key_that_was_cut_short_is_replaced(install):
    app = install(SINGLE)
    app.options("series", {"--proxy": PROXY})
    key = app.folder / "quality_stamps.key"
    key.write_bytes(b"short")
    app.hourly_pass()
    assert len(key.read_bytes()) == 32
    assert app.seasons() == {"1": "1080", "2": "1080"}


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
def test_a_season_that_leaves_the_listing_loses_its_quality_and_is_asked_again_when_it_returns(install, show):
    app = install(show)
    app.hourly_pass()
    app.listed = {"STAN": [1], "NF": [1]}
    app.sync_lists()
    assert app.seasons() == {"1": "1080"}
    app.listed = {"STAN": [1, 2], "NF": [1, 2]}
    app.height = 2160
    app.sync_lists()
    assert app.seasons() == {"1": "1080"}  # not the old one
    app.ask_page()
    assert {a.split()[1] for a in app.asked} == {"S02E01"}
    assert app.seasons() == {"1": "1080", "2": "2160"}


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
@pytest.mark.parametrize("weeks_away", [0, 1])
def test_a_season_that_returns_is_asked_the_next_hour(install, show, weeks_away):
    app = install(show)
    app.hourly_pass()
    app.listed = {"STAN": [1], "NF": [1]}
    app.sync_lists()
    assert app.hourly_pass(1) == []  # nothing to ask: the others keep their week
    if weeks_away:
        assert {a.split()[1] for a in app.hourly_pass(WEEK)} == {"S01E01"}
    app.listed = {"STAN": [1, 2], "NF": [1, 2]}
    app.height = 2160
    app.sync_lists()
    assert {a.split()[1] for a in app.hourly_pass(2)} == {"S02E01"}
    assert app.seasons() == {"1": "1080", "2": "2160"}
    assert app.hourly_pass(3) == []


def test_a_listing_made_without_sonarrs_episodes_says_nothing_of_a_season(install, monkeypatch):
    app = install(SINGLE)
    app.hourly_pass()
    with monkeypatch.context() as patch:
        patch.setattr(app.sync, "sonarr_get", lambda path, **q: [] if path == "episode" else {})  # one just added again
        app.sync_lists()
    assert app.get()["qualities"].keys() == {"1", "2"}
    app.listed["STAN"] = [1]
    app.sync_lists()
    assert app.seasons() == {"1": "1080"}


@pytest.mark.parametrize("listing", ["of the series", "of that source"])
def test_a_season_that_leaves_the_source_of_its_quality_is_asked_again(install, listing):
    app = install(MULTI)
    app.heights = {"STAN": 2160, "NF": 720}
    app.hourly_pass()
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}
    app.listed["STAN"] = [1]
    app.sync_lists(dict(MULTI["sources"][0]) if listing == "of that source" else None)
    assert app.winners() == {"1": "STAN 2160"}
    assert app.choose_tracks(2) == "NF"
    assert app.hourly_pass(1) == ["NF S02E01"]
    assert app.winners() == {"1": "STAN 2160", "2": "NF 720"}
    assert app.hourly_pass(2) == []


@pytest.mark.parametrize("listing", ["of the series", "of that source"])
def test_a_season_that_leaves_another_source_keeps_its_quality(install, listing):
    app = install(MULTI)
    app.heights = {"STAN": 2160, "NF": 720}
    app.hourly_pass()
    app.listed["NF"] = [1]
    app.sync_lists(dict(MULTI["sources"][1]) if listing == "of that source" else None)
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}
    assert app.hourly_pass(1) == []
    app.save(lambda config: config["series"][TVDB]["sources"][1].update(options={"--profile": "second"}))
    assert app.winners() == {"2": "STAN 2160"}  # Netflix's options count only where it has the season


def test_generate_dv_rechecks_only_seasons_ranked_by_hybrid(install, monkeypatch):
    app = install(MULTI)
    list_tracks = app.sync.list_tracks

    def with_hdr10_plus(page, *args, **kwargs):
        parts = list_tracks(page, *args, **kwargs)
        if page["service"] == "NF":
            parts[0]["video"][0]["range"] = "HDR10P"
        return parts

    monkeypatch.setattr(app.sync, "list_tracks", with_hdr10_plus)

    def configure(config):
        config["settings"].update(quality_ladder="Hybrid", service_priority=["STAN", "NF"])
        config["quality_ladders"] = [
            {"name": "Hybrid", "steps": [{"range": "HYBRID", "min": 1080}, {"min": 1080}]},
            {"name": "HD", "steps": [{"min": 1080}]},
        ]
        config["series"][TVDB]["season_ladders"] = {"1": "HD"}

    app.save(configure)
    app.hourly_pass()
    assert app.winners() == {"1": "STAN 1080", "2": "STAN 1080"}
    app.options("series", {"--generate-dv": True})
    assert app.winners() == {"1": "STAN 1080"}
    assert app.hourly_pass(1) == ["NF S02E01", "STAN S02E01"]
    assert app.winners() == {"1": "STAN 1080", "2": "NF 1080"}
    assert app.ask_page(refresh=True, seasons=[2])["qualities"]["2"]["service"] == "NF"

    seed_previous_listing(app)
    assert app.hourly_pass(2) == []
    assert app.hourly_pass(WEEK) == BOTH_SOURCES
    app.options("series", {})
    assert app.hourly_pass(3) == ["NF S02E01", "STAN S02E01"]
    assert app.winners() == {"1": "STAN 1080", "2": "STAN 1080"}


@pytest.fixture
def ranked_series(install):
    app = install(MULTI)
    app.heights = {"STAN": 1080, "NF": 2160}

    def configure(config):
        config["settings"].update(quality_ladder="4K first", service_priority=["STAN", "NF"])
        hd = {"min": 1080, "max": 1080}
        config["quality_ladders"] = [
            {"name": "4K first", "steps": [{"min": 2160}, hd]},
            {"name": "HD only", "steps": [hd]},
        ]

    app.save(configure)
    return app


@pytest.mark.parametrize(
    "change",
    [
        lambda cfg: cfg["series"][TVDB].update(ladder="HD only"),
        lambda cfg: cfg["settings"].update(quality_ladder="HD only"),
        lambda cfg: cfg["quality_ladders"][0]["steps"].reverse(),
    ],
    ids=["series", "inherited default", "changed steps under the same name"],
)
def test_a_changed_series_ladder_drops_the_cached_quality_until_the_next_hour(ranked_series, change):
    app = ranked_series
    app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": "off"}))
    app.hourly_pass()
    assert app.winners() == {"1": "NF 2160", "2": "NF 2160"}
    assert app.choose_tracks(1) == "NF"
    checked = app.row()["qualities_checked"]

    app.save(change)
    assert app.winners() == {"2": "NF 2160"}
    assert app.choose_tracks(1) == "STAN"
    assert app.hourly_pass(1) == ["NF S01E01", "STAN S01E01"]
    assert app.winners() == {"1": "STAN 1080", "2": "NF 2160"}
    assert app.get()["qualities"]["1"]["step"] == 1
    assert app.row()["qualities_checked"] == checked
    assert app.hourly_pass(2) == []


def test_only_the_changed_season_is_checked_when_switching_to_and_from_off(ranked_series):
    app = ranked_series
    app.save(lambda cfg: cfg["series"][TVDB].update(ladder="HD only"))
    app.hourly_pass()
    for hour, ladder, winner, step in [(1, "off", "NF 2160", None), (2, "HD only", "STAN 1080", 1)]:
        app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": ladder}))
        assert app.winners() == {"1": "STAN 1080"}
        assert app.hourly_pass(hour) == ["NF S02E01", "STAN S02E01"]
        assert app.winners() == {"1": "STAN 1080", "2": winner}
        assert app.get()["qualities"]["2"]["step"] == step
    assert app.hourly_pass(3) == []


@pytest.fixture
def profiled_series(install, monkeypatch):
    app = install(PAGE_ON_BINGE)
    app.listed.update({"stan-show": [1], "binge-two": [2]})
    app.heights = {"STAN": 2160, "BINGE": 2160, "NF": 1080}
    list_tracks = app.sync.list_tracks

    def with_audio(*args, **kwargs):
        parts = list_tracks(*args, **kwargs)
        parts[0]["audio"] = [{"language": "en", "codec": "EC3", "channels": "5.1", "bitrate": 384000}]
        return parts

    monkeypatch.setattr(app.sync, "list_tracks", with_audio)
    return app


@pytest.mark.parametrize("scope", ["default", "season"])
def test_a_profile_change_rechecks_seasons_without_a_winner(profiled_series, scope):
    app = profiled_series
    app.heights["NF"] = 2160
    app.save(lambda cfg: cfg.update(config_for("1080p Balanced")))
    both = ["BINGE S02E01", "NF S01E01", "NF S02E01", "STAN S01E01"]
    assert app.hourly_pass() == both
    assert app.winners() == {}
    app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": "1080p Balanced"}))
    assert app.hourly_pass(1) == []

    if scope == "default":
        app.save(lambda cfg: cfg["series"][TVDB].pop("season_ladders"))
        app.save(lambda cfg: cfg["settings"].update(quality_ladder="Maximum Quality"))
        assert app.hourly_pass(2) == both
        assert app.seasons() == {"1": "2160", "2": "2160"}
    else:
        app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": "Maximum Quality"}))
        assert app.hourly_pass(2) == ["BINGE S02E01", "NF S02E01"]
        assert app.seasons() == {"2": "2160"}
    assert app.hourly_pass(3) == []


def test_relaxing_one_sources_profile_rechecks_seasons_without_a_winner(profiled_series):
    app = profiled_series
    app.heights["NF"] = 2160
    strict = {"ladder": "1080p Balanced"}
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.save(lambda cfg: cfg["service_defaults"].update(NF=strict, STAN=strict, BINGE=strict))
    both = ["BINGE S02E01", "NF S01E01", "NF S02E01", "STAN S01E01"]
    assert app.hourly_pass() == both
    assert app.winners() == {}
    assert app.hourly_pass(1) == []
    app.save(lambda cfg: cfg["service_defaults"].pop("BINGE"))
    assert app.hourly_pass(2) == ["BINGE S02E01", "NF S02E01"]
    assert app.seasons() == {"2": "2160"}
    app.save(lambda cfg: cfg["service_defaults"].pop("NF"))
    assert app.hourly_pass(3) == both
    assert app.seasons() == {"1": "2160", "2": "2160"}
    assert app.hourly_pass(4) == []


def seed_previous_listing(app, *, unstamped=False):
    """The previous release saved the profile on the listing and hashed only track options."""
    row = app.row()
    cfg = app.web.read_config()
    show = cfg["series"][TVDB]
    if stamp := app.web.profile_fingerprint(show, cfg, for_listing=True):
        row["profile_stamp"] = stamp
    if unstamped:
        for winner in row["qualities"].values():
            winner.pop("ladder_stamp")
    row["qualities_stamps"] = {}
    if profile := cfg["defaults"].get("--profile"):
        key = (app.folder / "quality_stamps.key").read_bytes()
        track = hmac.digest(key, json.dumps({"profile": profile}).encode(), "sha256").hex()
        for source in show.get("sources") or [show]:
            pages = ["", *map(str, source.get("season_pages", {}))]
            row["qualities_stamps"][source["service"] if "sources" in show else ""] = dict.fromkeys(pages, track)
    seed_service_list(TVDB, row)


def test_a_relisted_winner_without_a_ladder_stamp_follows_the_profile(profiled_series):
    app = profiled_series
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.hourly_pass()
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}
    seed_previous_listing(app, unstamped=True)
    app.sync_lists()
    assert app.hourly_pass(1) == []

    app.save(lambda cfg: cfg["settings"].update(quality_ladder="1080p Balanced"))
    assert app.hourly_pass(2) == ["BINGE S02E01", "NF S01E01", "NF S02E01", "STAN S01E01"]
    assert app.winners() == {"1": "NF 1080", "2": "NF 1080"}


@pytest.mark.parametrize("scope", ["default", "season"])
@pytest.mark.parametrize(
    ("show", "ladder", "titles"),
    [
        pytest.param(SINGLE, "", 1, id="none"),
        pytest.param(SINGLE, "HD", 1, id="plain"),
        pytest.param(PAGED, "Maximum Quality", 2, id="single"),
        pytest.param(PAGE_ON_BINGE, "", 3, id="multi"),
        pytest.param(PAGE_ON_BINGE, "Maximum Quality", 3, id="audio"),
        pytest.param(PAGE_ON_BINGE, "Hybrid", 3, id="hybrid"),
    ],
)
def test_an_upgrade_keeps_saved_qualities_until_a_season_changes(profiled_series, show, ladder, titles, scope):
    app = profiled_series
    if show is SINGLE:
        app.listed["stan-show"] = [1, 2]

    def configure(cfg):
        cfg.update(config_for(ladder))
        cfg["series"][TVDB] = {**show}
        if ladder or "sources" in show:
            cfg["defaults"]["--profile"] = "first"
        if ladder == "HD":
            cfg["quality_ladders"].append({"name": "HD", "steps": [{"min": 1080}]})
        elif ladder == "Maximum Quality" and "sources" in show:
            cfg["settings"]["audio_accept"] = "en"
        elif ladder == "Hybrid":
            cfg["quality_ladders"].append({"name": "Hybrid", "steps": [{"range": "HYBRID"}, {"min": 1080}]})
            cfg["series"][TVDB]["options"] = {"--generate-dv": True}

    app.save(configure)
    requested = app.hourly_pass()
    assert len(requested) == (4 if "sources" in show else 2)
    seed_previous_listing(app, unstamped="sources" in show and not ladder)
    before = app.row()["qualities"]
    assert set(before) == {"1", "2"}
    app.fake.calls.clear()
    assert app.hourly_pass(1) == []
    assert not [name for name, *_ in app.fake.calls if name.startswith("catalogue.")]
    assert app.get()["qualities"] == before

    if scope == "default":
        app.save(lambda cfg: cfg["settings"].update(quality_ladder="1080p Balanced"))
        assert app.hourly_pass(2) == requested
    else:
        app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": "1080p Balanced"}))
        assert app.hourly_pass(2) == [call for call in requested if "S02" in call]
        assert app.get()["qualities"]["1"] == before["1"]
    assert sum(name == "catalogue.list_titles" for name, *_ in app.fake.calls) == titles
    assert app.seasons()["2"] == ("" if show is SINGLE else "1080")
    assert app.hourly_pass(3) == []


@pytest.mark.parametrize("show", [PAGED, PAGE_ON_BINGE], ids=["single", "multi"])
def test_an_upgrade_keeps_a_season_whose_profile_comes_from_its_pages_service(profiled_series, show):
    app = profiled_series
    service = show.get("season_pages", {2: {"service": "BINGE"}})[2]["service"]

    def configure(cfg):
        cfg.update(config_for(""))
        cfg["series"][TVDB] = {**show}
        cfg["service_defaults"] = {service: {"ladder": "Maximum Quality"}}

    app.save(configure)
    app.hourly_pass()
    seed_previous_listing(app)
    row = app.row()
    assert "profile_stamp" not in row and row["qualities"]["2"]["estimate"]
    app.fake.calls.clear()
    assert app.hourly_pass(1) == [] and app.hourly_pass(2) == []
    assert not [name for name, *_ in app.fake.calls if name.startswith("catalogue.")]
    assert app.get()["qualities"] == row["qualities"]


def test_a_single_sources_unused_default_does_not_recheck_a_season(profiled_series):
    app = profiled_series
    app.listed["stan-show"] = [1, 2]

    def configure(cfg):
        cfg.update(config_for(""))
        cfg["quality_ladders"].append({"name": "HD", "steps": [{"min": 1080}]})
        cfg["series"][TVDB] = {**SINGLE, "season_ladders": {"2": "Maximum Quality"}}
        cfg["service_defaults"] = {"STAN": {"ladder": "HD"}}

    app.save(configure)
    app.hourly_pass()
    before = app.get()["qualities"]["2"]
    app.save(lambda cfg: cfg["service_defaults"].pop("STAN"))
    assert "STAN S02E01" not in app.hourly_pass(1)
    assert app.get()["qualities"]["2"] == before


def test_an_option_change_retries_a_missing_season_on_a_listing_without_stamps(install):
    app = install(PAGED)
    app.down.add("NF S02E01")
    assert app.hourly_pass() == ["NF S02E01", "STAN S01E01"]
    row = app.row()
    assert row["qualities_left"] == {"2": False}
    row.pop("qualities_stamps")
    seed_service_list(TVDB, row)
    app.down.clear()
    assert app.hourly_pass(1) == []
    app.save(lambda cfg: cfg["service_defaults"].update(NF={"options": {"--profile": "second"}}))
    assert app.hourly_pass(2) == ["NF S02E01"]
    assert app.seasons() == {"1": "1080", "2": "1080"}
    assert app.hourly_pass(3) == []


@pytest.mark.parametrize("setting", ["audio_accept", "subs_accept"])
def test_a_language_change_rechecks_profile_winners(profiled_series, setting):
    app = profiled_series
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.hourly_pass()
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}
    app.save(lambda cfg: cfg["settings"].update({setting: "fr"}))
    assert app.hourly_pass(1) == ["BINGE S02E01", "NF S01E01", "NF S02E01", "STAN S01E01"]
    assert app.winners() == {}
    assert app.hourly_pass(2) == []


def test_an_upgrade_still_checks_the_saved_track_options(profiled_series, monkeypatch):
    app = profiled_series
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.hourly_pass()
    seed_previous_listing(app)
    previous = app.row()
    with monkeypatch.context() as patch:
        refuse_settings(app, patch)
        assert app.hourly_pass(1) == []
    assert app.row() == previous
    app.save(lambda cfg: cfg["service_defaults"].update(BINGE={"options": {"--profile": "second"}}))
    assert app.hourly_pass(2) == ["BINGE S02E01", "NF S02E01"]
    assert app.hourly_pass(3) == []


def test_an_upgrade_keeps_a_newer_listing_saved_during_the_pass(profiled_series, monkeypatch):
    app = profiled_series
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.hourly_pass()
    seed_previous_listing(app)
    newer = {**app.row(), "elsewhere": {"3": {"service": "ATVP"}}}
    config = app.fake.system.config

    def save_during_check(**kwargs):
        seed_service_list(TVDB, newer)
        return config(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(app.fake.system, "config", save_during_check)
        assert app.hourly_pass(1) == []
    assert app.get()["elsewhere"] == newer["elsewhere"]


def test_only_a_changed_season_profile_needs_a_new_winner(profiled_series):
    app = profiled_series
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.hourly_pass()
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}

    app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": "Maximum Quality"}))
    assert app.hourly_pass(1) == []
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}

    app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": "1080p Balanced"}))
    assert app.winners() == {"1": "STAN 2160"}
    assert app.hourly_pass(2) == ["BINGE S02E01", "NF S02E01"]
    assert app.winners() == {"1": "STAN 2160", "2": "NF 1080"}


def test_a_single_source_rechecks_only_the_changed_season_profile(profiled_series):
    app = profiled_series
    app.save(lambda cfg: cfg["series"].update({TVDB: PAGED}))
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.hourly_pass()
    assert app.seasons() == {"1": "2160", "2": "1080"}
    app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": "1080p Balanced"}))
    assert app.seasons() == {"1": "2160"}
    assert app.hourly_pass(1) == ["NF S02E01"]
    assert app.hourly_pass(2) == []


def test_a_season_pinned_to_the_previous_default_keeps_its_answer_during_refresh(profiled_series):
    app = profiled_series
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": "Maximum Quality"}))
    app.sync_lists()
    app.after_answer = lambda: app.save(lambda cfg: cfg["settings"].update(quality_ladder="1080p Balanced"))
    response = app.ask_page(refresh=True)
    assert set(response["qualities"]) == {"2"}
    assert app.winners() == {"2": "STAN 2160"}
    assert response["qualities"] == app.row()["qualities"]


@pytest.mark.parametrize("legacy", [False, True])
def test_refresh_returns_only_winners_still_valid_after_a_default_change(profiled_series, legacy):
    app = profiled_series
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.sync_lists()
    if legacy:
        config = app.web.read_config()
        stamp = app.web.profile_fingerprint(config["series"][TVDB], config, for_listing=True)
        seed_service_list(TVDB, {**app.row(), "profile_stamp": stamp})
    app.after_answer = lambda: app.save(lambda cfg: cfg["settings"].update(quality_ladder="1080p Balanced"))
    response = app.ask_page(refresh=True)
    assert sorted(app.asked) == ["BINGE S02E01", "NF S01E01", "NF S02E01", "STAN S01E01"]
    assert response["qualities"] == {}
    assert response["qualities_checked"] is None
    assert not (app.get() or {}).get("qualities")
    assert not app.row().get("qualities")
    assert app.ask_page(refresh=True)["qualities"]["1"]["service"] == "NF"


@pytest.mark.parametrize(("shared", "own"), [("", "4K HDR"), ("Maximum Quality", "HD only")])
def test_a_season_page_inherits_its_own_services_ladder(profiled_series, shared, own):
    app = profiled_series

    def configure(config):
        config.update(config_for(shared))
        config["settings"].update(service_priority=["NF", "STAN"])
        config["quality_ladders"].append({"name": "HD only", "steps": [{"max": 1080}]})

    app.save(configure)
    app.hourly_pass()
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}

    app.save(lambda cfg: cfg["service_defaults"].update(BINGE={"ladder": own}))
    assert app.winners() == {"1": "STAN 2160"}
    assert app.choose_tracks(2) == "NF"
    assert app.hourly_pass(1) == ["BINGE S02E01", "NF S02E01"]
    assert app.winners() == {"1": "STAN 2160", "2": "NF 1080"}
    assert app.hourly_pass(2) == []


@pytest.mark.parametrize("edit", ["fill defaults", "rename profile", "rename rule"])
def test_saving_a_profile_without_changing_its_rules_keeps_the_winners(profiled_series, edit):
    app = profiled_series
    app.save(lambda cfg: cfg.update(config_for("Maximum Quality")))
    app.hourly_pass()
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}

    config = app.web.read_config()
    body = app.web.public_config(config)
    if edit == "rename profile":
        body["rename_ladder"] = ["Maximum Quality", "Best available"]
        body["quality_ladders"][0]["name"] = "Best available"
        body["settings"]["quality_ladder"] = "Best available"
    elif edit == "rename rule":
        body["scoring_rules"][0]["name"] = "Prefer HEVC"
    app.web.write_config(app.web.checked_config(body, config, None))
    assert app.hourly_pass(1) == []
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}


def test_changing_rule_points_rechecks_the_seasons(profiled_series):
    app = profiled_series
    profile = config_for("Maximum Quality")
    profile["quality_ladders"][0]["profile"].update(order="score", rules=["netflix"])
    app.save(lambda cfg: cfg.update(profile))
    app.hourly_pass()
    assert app.winners() == {"1": "NF 1080", "2": "NF 1080"}

    config = app.web.read_config()
    body = app.web.public_config(config)
    netflix = next(rule for rule in body["scoring_rules"] if rule["id"] == "netflix")
    netflix["points"] = 0
    app.web.write_config(app.web.checked_config(body, config, None))
    assert not (app.get() or {}).get("qualities")
    assert app.hourly_pass(1) == ["BINGE S02E01", "NF S01E01", "NF S02E01", "STAN S01E01"]
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}
    assert app.hourly_pass(2) == []


@pytest.mark.parametrize("level", ["series", "season", "inherited default"])
def test_renaming_a_ladder_keeps_the_winner(ranked_series, level):
    app = ranked_series

    def assign(config, name):
        config["settings"]["quality_ladder"] = name if level == "inherited default" else "HD only"
        show = config["series"][TVDB]
        if level == "series":
            show["ladder"] = name
        elif level == "season":
            show["season_ladders"] = {"1": name}

    app.save(lambda cfg: assign(cfg, "4K first"))
    app.hourly_pass()
    before = app.winners()
    assert before["1"] == "NF 2160"

    config = app.web.read_config()
    body = app.web.public_config(config)
    body["rename_ladder"] = ["4K first", "Prefer UHD"]
    body["quality_ladders"][0]["name"] = "Prefer UHD"
    assign(body, "Prefer UHD")
    app.web.write_config(app.web.checked_config(body, config, None))
    assert app.winners() == before
    assert app.choose_tracks(1) == "NF"
    assert app.hourly_pass(1) == []


def test_saving_the_same_effective_ladder_keeps_the_winner(ranked_series):
    app = ranked_series
    app.hourly_pass()
    app.save(lambda cfg: cfg["series"][TVDB].update(ladder="4K first"))
    app.save(lambda cfg: cfg["settings"].update(quality_ladder="HD only"))
    assert app.winners() == {"1": "NF 2160", "2": "NF 2160"}
    assert app.hourly_pass(1) == []


def test_saving_settings_can_fill_in_empty_step_fields_without_another_check(ranked_series):
    app = ranked_series
    app.hourly_pass()
    config = app.web.read_config()
    app.web.write_config(app.web.checked_config(app.web.public_config(config), config, None))
    assert app.hourly_pass(1) == []
    assert app.winners() == {"1": "NF 2160", "2": "NF 2160"}


def test_a_page_loaded_before_the_ladder_changed_cannot_replace_the_new_winner(ranked_series):
    app = ranked_series
    old = app.page_show()
    app.save(lambda cfg: cfg["series"][TVDB].update(ladder="HD only"))
    app.hourly_pass()
    assert app.winners() == {"1": "STAN 1080", "2": "STAN 1080"}
    assert app.ask_page(show=old, refresh=True)["qualities"]["1"]["service"] == "STAN"
    assert app.hourly_pass(1) == []


@pytest.mark.parametrize("check", ["hourly_pass", "ask_page"])
def test_a_ladder_change_during_a_check_leaves_the_season_due(ranked_series, check):
    app = ranked_series
    app.sync_lists()
    app.after_answer = lambda: app.save(lambda cfg: cfg["series"][TVDB].update(ladder="HD only"))
    getattr(app, check)()
    assert app.seasons() == {}
    assert app.hourly_pass(1) == BOTH_SOURCES
    assert app.winners() == {"1": "STAN 1080", "2": "STAN 1080"}


@pytest.mark.parametrize("check", ["hourly_pass", "ask_page"])
def test_a_ladder_change_mid_check_keeps_the_other_seasons_winner(ranked_series, check):
    app = ranked_series
    app.sync_lists()
    app.after_answer = lambda: app.save(lambda cfg: cfg["series"][TVDB].update(season_ladders={"2": "HD only"}))
    getattr(app, check)()
    assert app.winners() == {"1": "NF 2160"}
    assert {"NF S02E01", "STAN S02E01"} <= set(app.hourly_pass(1))
    assert app.winners() == {"1": "NF 2160", "2": "STAN 1080"}
    assert app.hourly_pass(2) == []


def test_older_winners_keep_their_week_until_each_is_checked(ranked_series):
    app = ranked_series
    app.hourly_pass()
    old = app.row()
    for winner in old["qualities"].values():
        winner.pop("ladder_stamp", None)
    seed_service_list(TVDB, old)
    app.ask_page(seasons=[1], refresh=True)
    app.save(lambda cfg: cfg["series"][TVDB].update(ladder="HD only"))
    assert app.winners() == {"2": "NF 2160"}
    assert app.hourly_pass(1) == ["NF S01E01", "STAN S01E01"]
    assert app.hourly_pass(2) == []
    assert app.hourly_pass(WEEK) == BOTH_SOURCES
    assert app.winners() == {"1": "STAN 1080", "2": "STAN 1080"}


def as_saved_before(row):
    """A row as the version before these checks saved it: no stamps, and not which source a quality is from."""
    old = {k: v for k, v in row.items() if k not in ("qualities_stamps", "qualities_left")}
    old["qualities"] = {
        s: {k: v for k, v in q.items() if k not in ("source", "listed_on", "ladder_stamp")}
        for s, q in row["qualities"].items()
    }
    return old


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
@pytest.mark.parametrize("netflix", [True, False], ids=["Netflix has it", "nothing has it"])
def test_a_row_from_before_keeps_a_season_that_left_until_its_next_pass(install, show, netflix):
    app = install(show)
    app.heights = {"STAN": 2160, "NF": 720}
    app.hourly_pass()
    seed_service_list(TVDB, as_saved_before(app.row()))
    app.listed = {"STAN": [1], "NF": [1, 2] if netflix else [1]}
    app.sync_lists()
    assert app.seasons() == {"1": "2160", "2": "2160"}
    assert app.hourly_pass(1) == []
    app.ask_page(seasons=[1], refresh=True)  # one season's answer is not a pass
    app.sync_lists()
    assert app.seasons() == {"1": "2160", "2": "2160"}
    app.hourly_pass(WEEK)
    assert app.seasons() == {"1": "2160"} | ({"2": "720"} if netflix and show is MULTI else {})


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
def test_a_row_from_before_is_judged_like_any_other_after_its_next_pass(install, show):
    app = install(show)
    app.hourly_pass()
    seed_service_list(TVDB, as_saved_before(app.row()))
    app.hourly_pass(WEEK)
    app.listed = {"STAN": [1], "NF": [1]}
    app.sync_lists()
    assert app.seasons() == {"1": "1080"}


def test_a_season_that_leaves_a_source_while_it_was_down_is_asked_again(install):
    app = install(MULTI)
    app.heights = {"STAN": 2160, "NF": 720}
    app.hourly_pass()
    app.down = {"STAN listing"}
    app.sync_lists()
    assert app.winners() == {"1": "STAN 2160", "2": "STAN 2160"}
    app.down, app.listed["STAN"] = set(), [1]
    app.sync_lists()
    assert app.winners() == {"1": "STAN 2160"}


def test_a_season_that_leaves_its_only_source_loses_its_quality(install):
    app = install(MULTI)
    app.listed = {"STAN": [1, 2], "NF": [1]}
    app.hourly_pass()
    app.listed = {"STAN": [1], "NF": [1]}
    app.sync_lists(dict(MULTI["sources"][1]))  # one source's listing says nothing of the other's
    assert app.seasons() == {"1": "1080", "2": "1080"}
    app.sync_lists(dict(MULTI["sources"][0]))
    assert app.seasons() == {"1": "1080"}


@pytest.mark.parametrize("first", ["hourly_pass", "sync_lists"], ids=["a saved quality", "none yet"])
def test_an_answer_from_before_a_season_left_does_not_bring_it_back(install, first):
    app = install(SINGLE)

    def leaves():
        app.listed = {"STAN": [1], "NF": [1]}
        app.sync_lists()

    getattr(app, first)()
    before = app.seasons()
    app.after_answer = leaves
    app.ask_page(seasons=[2], refresh=True)
    assert app.seasons() == {season: height for season, height in before.items() if season != "2"}


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
def test_a_failed_listing_clears_nothing(install, show):
    app = install(show)
    app.hourly_pass()
    before = app.row()
    app.down = {"STAN listing", "NF listing"}
    assert app.hourly_pass(WEEK) == []
    with pytest.raises(EngineError):
        app.sync_lists()
    assert app.row() == before


def test_a_listing_with_a_failed_part_clears_nothing(install):
    app = install(MULTI)
    app.listed = {"STAN": [1], "NF": [1, 2]}
    app.hourly_pass()
    app.down = {"NF listing"}
    app.sync_lists()
    assert app.seasons() == {"1": "1080", "2": "1080"}
    app.hourly_pass(WEEK)  # a whole pass, with one source missing
    assert app.seasons() == {"1": "1080", "2": "1080"}


BOTH_SOURCES = ["NF S01E01", "NF S02E01", "STAN S01E01", "STAN S02E01"]


@pytest.mark.parametrize("show", [MULTI, TWO_ON_STAN, PAGE_ON_BINGE], ids=["a source", "one of two on Stan", "a page"])
def test_a_part_that_is_down_gives_way_to_what_answers_until_it_is_back(install, show):
    app = install(show)
    down = {id(MULTI): "stan-show", id(TWO_ON_STAN): "stan-a", id(PAGE_ON_BINGE): "binge-two"}[id(show)]
    app.heights = {down: 2160, "STAN": 1440 if show is PAGE_ON_BINGE else 720, "NF": 1080}
    app.listed = {"STAN": [1, 2], "NF": [1, 2], "BINGE": [2]}
    app.hourly_pass()
    assert app.seasons()["2"] == "2160"
    app.down = {f"{down} listing"}
    app.sync_lists()
    assert app.hourly_pass(1) == []
    assert app.seasons()["2"] == "2160"  # a listing that failed clears nothing
    assert app.hourly_pass(WEEK)
    assert app.winners()["2"] == "NF 1080"  # the weekly check goes to what can be watched now
    assert app.hourly_pass(1) == []
    app.down = set()
    app.sync_lists()
    assert app.hourly_pass(2)  # not a week later
    assert app.seasons()["2"] == "2160"
    app.sync_lists()
    assert app.hourly_pass(3) == []


def test_a_source_that_stays_down_leaves_the_others_their_week(install):
    app = install(MULTI)
    app.heights = {"STAN": 720, "NF": 2160}
    app.down = {"NF listing"}
    assert app.hourly_pass() == BOTH_SOURCES[2:]
    assert app.winners() == {"1": "STAN 720", "2": "STAN 720"}
    listings = len(app.fake.calls)
    assert app.hourly_pass(1) == []
    assert not [call for call in app.fake.calls[listings:] if "list_titles" in str(call)]
    app.heights["STAN"] = 1080
    assert app.hourly_pass(WEEK) == BOTH_SOURCES[2:]
    assert app.winners() == {"1": "STAN 1080", "2": "STAN 1080"}


def test_an_option_changed_while_its_source_is_down_is_asked_once_the_source_is_back(install):
    app = install(MULTI)
    app.heights = {"STAN": 720, "NF": 2160}
    app.hourly_pass()
    app.down = {"NF listing"}
    app.save(lambda config: config["service_defaults"].update({"NF": {"options": {"--profile": "second"}}}))
    assert app.seasons() == {}
    assert app.hourly_pass(1) == BOTH_SOURCES[2:]
    assert app.hourly_pass(2) == []
    app.down = set()
    app.sync_lists()
    assert app.hourly_pass(3) == BOTH_SOURCES
    assert app.winners() == {"1": "NF 2160", "2": "NF 2160"}
    assert app.hourly_pass(4) == []


def test_a_season_no_profile_allows_is_not_asked_each_hour_while_another_source_is_down(install):
    app = install(MULTI)
    app.save(lambda config: config.update({k: v for k, v in config_for("4K HDR").items() if k != "series"}))
    app.save(lambda config: config["series"][TVDB].update(ladder="4K HDR"))
    app.down = {"NF listing"}
    assert app.hourly_pass() == BOTH_SOURCES[2:]
    assert app.hourly_pass(1) == app.hourly_pass(2) == []


@pytest.mark.parametrize("listing", ["of the series", "of that source"])
def test_a_season_that_leaves_a_source_keeps_the_better_copy_of_one_that_is_down(install, listing):
    app = install(MULTI)
    app.heights = {"STAN": 720, "NF": 2160}
    app.hourly_pass()
    app.down = {"NF listing"}
    app.sync_lists()
    app.listed["STAN"] = [1]
    app.sync_lists(dict(MULTI["sources"][0]) if listing == "of that source" else None)
    assert app.winners() == {"1": "NF 2160", "2": "NF 2160"}
    app.hourly_pass(WEEK)
    assert app.winners() == {"1": "STAN 720", "2": "NF 2160"}  # nothing that answers has season 2
    app.down, app.listed["NF"] = set(), [1]
    app.sync_lists()
    assert app.winners() == {"1": "STAN 720"}


def test_a_season_that_leaves_its_best_source_loses_its_quality_though_another_is_down(install):
    app = install(MULTI)
    app.heights = {"STAN": 2160, "NF": 720}
    app.hourly_pass()
    app.down, app.listed["STAN"] = {"NF listing"}, [1]
    app.sync_lists()
    assert app.winners() == {"1": "STAN 2160"}
    app.down = set()
    app.sync_lists()
    assert app.hourly_pass(1) == ["NF S02E01"]
    assert app.winners() == {"1": "STAN 2160", "2": "NF 720"}


def test_an_option_changed_for_a_source_that_is_down_is_asked_though_the_page_asked_first(install):
    """The page asks by the last listing, where Netflix failed. The new option may be what Netflix needed."""
    app = install(MULTI)
    app.heights = {"STAN": 720, "NF": 2160}
    app.hourly_pass()
    app.down = {"NF listing"}
    app.sync_lists()
    app.down = set()
    app.options("defaults", {"--proxy": PROXY})
    assert app.ask_page()["qualities"].keys() == {"1", "2"}
    assert app.winners() == {"1": "STAN 720", "2": "STAN 720"}
    assert app.hourly_pass(1) == BOTH_SOURCES
    assert app.winners() == {"1": "NF 2160", "2": "NF 2160"}
    assert app.hourly_pass(2) == []


def test_a_season_that_fails_when_its_source_is_back_keeps_the_quality_it_has(install):
    app = install(MULTI)
    app.heights = {"STAN": 2160, "NF": 1080}
    app.hourly_pass()
    app.down = {"STAN listing"}
    app.sync_lists()
    app.options("service defaults", {"--profile": "second"})
    app.ask_page()
    assert app.winners() == {"1": "NF 1080", "2": "NF 1080"}
    app.down = {"STAN S01E01", "NF S01E01"}
    app.hourly_pass(1)
    assert app.winners() == {"1": "NF 1080", "2": "STAN 2160"}


def test_asking_for_one_season_again_leaves_the_others_to_their_weekly_check(install):
    app = install({"sources": [*MULTI["sources"], {"service": "BINGE", "title": "binge-show"}]})
    app.heights = {"STAN": 1080, "NF": 2160, "BINGE": 720}
    app.listed = {"STAN": [1, 2], "NF": [1], "BINGE": [2]}
    app.hourly_pass()
    assert app.winners() == {"1": "NF 2160", "2": "STAN 1080"}
    app.down, app.listed["STAN"] = {"NF listing"}, [1]
    app.sync_lists()
    assert app.hourly_pass(1) == ["BINGE S02E01"]
    assert app.winners() == {"1": "NF 2160", "2": "BINGE 720"}
    assert app.hourly_pass(2) == []


def test_the_page_does_not_clear_the_quality_of_a_source_that_is_down(install, monkeypatch):
    app = install(MULTI)
    app.heights = {"STAN": 720, "NF": 2160}
    app.hourly_pass()
    app.down = {"NF listing"}
    app.sync_lists()
    real = app.sync.download_request
    monkeypatch.setattr(app.sync, "download_request", lambda *a, **k: {**real(*a, **k), "remote": True})
    app.ask_page(seasons=[1], refresh=True)  # the only source that answers is remote: no track to list
    assert app.winners() == {"1": "NF 2160", "2": "NF 2160"}


def test_a_listing_with_a_failed_season_page_clears_nothing(install):
    app = install(PAGED)
    app.hourly_pass()
    app.down = {"NF listing"}
    app.sync_lists()
    assert app.seasons() == {"1": "1080", "2": "1080"}


def test_a_season_that_lost_its_quality_is_asked_though_another_seasons_page_is_down(install):
    app = install(PAGED)
    app.hourly_pass()
    app.down = {"NF listing"}
    app.options("series", {"--profile": "second"})
    assert app.seasons() == {}
    app.height = 2160
    assert app.hourly_pass(1) == ["STAN S01E01"]
    assert app.seasons() == {"1": "2160"}
    assert app.hourly_pass(2) == []  # once; season 2 waits for its page
    app.down = set()
    assert app.hourly_pass(3) == ["NF S02E01"]
    assert app.seasons() == {"1": "2160", "2": "2160"}
    assert app.hourly_pass(4) == []


# Season 1 is on Stan and season 2 on Netflix, as a page of its own or as the only source that has it.
SPLIT = [(PAGED, {"STAN": [1], "NF": [2]}), (MULTI, {"STAN": [1], "NF": [2]})]


@pytest.mark.parametrize(("show", "listed"), SPLIT, ids=["single", "multi"])
@pytest.mark.parametrize("seen_in", ["its options", "its answer only"])
def test_a_season_now_remote_loses_its_quality_though_every_other_season_fails(
    install, monkeypatch, show, listed, seen_in
):
    app = install(show)
    app.listed = listed
    app.hourly_pass()
    checked = app.row()["qualities_checked"]
    if seen_in == "its options":
        app.save(lambda config: config["service_defaults"].update({"NF": {"options": {"--remote": True}}}))
    else:  # a worker's own downstream.yaml can say so: nothing here shows it before the season is asked
        real = app.sync.download_request
        monkeypatch.setattr(
            app.sync,
            "download_request",
            lambda page, *a, **k: {**real(page, *a, **k), **({"remote": True} if page["service"] == "NF" else {})},
        )
    app.down = {"STAN"}
    assert app.hourly_pass(WEEK) == ["STAN S01E01"]
    assert app.seasons() == {"1": "1080"}
    assert app.row()["qualities_checked"] == checked  # the pass is not complete
    assert app.hourly_pass(WEEK + 1) == ["STAN S01E01"]  # so it is asked again the next hour
    app.down, app.height = set(), 2160
    assert app.hourly_pass(WEEK + 2) == ["STAN S01E01"]
    assert app.seasons() == {"1": "2160"}


def test_an_incomplete_first_pass_stays_incomplete(install):
    app = install(PAGED)
    app.save(lambda config: config["service_defaults"].update({"NF": {"options": {"--remote": True}}}))
    app.down = {"STAN"}
    for hour in range(2):
        assert app.hourly_pass(hour) == ["STAN S01E01"]
    assert "qualities_checked" not in app.row()


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
def test_every_season_remote_is_reported_as_remote_and_clears_the_qualities(install, monkeypatch, show):
    app = install(show)
    app.hourly_pass()
    real = app.sync.download_request
    monkeypatch.setattr(app.sync, "download_request", lambda *a, **k: {**real(*a, **k), "remote": True})
    saved = app.web.read_config()["series"][TVDB]
    found = app.web.probe_series(saved, SERIE["id"], "Show")
    outcomes: dict = {}
    assert app.web.season_qualities(saved, SERIE, found, app.row()["qualities"], outcomes=outcomes) == {}
    assert outcomes == {"1": "remote", "2": "remote"}
    assert app.ask_page(seasons=[1], refresh=True)["qualities"].keys() == {"2"}
    app.hourly_pass(WEEK)
    assert app.seasons() == {}


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
@pytest.mark.parametrize("source", ["database", "old JSON file"])
@pytest.mark.parametrize(("options", "asked_again"), [({}, False), ({"--proxy": PROXY}, True)], ids=["plain", "proxy"])
def test_a_row_from_before_the_stamps_loads_and_is_asked_once_more_at_most(install, show, source, options, asked_again):
    app = install(show, "before")
    app.options("series", options)
    app.hourly_pass()
    old = as_saved_before(app.row())
    if source == "database":
        seed_service_list(TVDB, old)
    else:
        app = install(show, "after")
        app.options("series", options)
        (app.folder / "service_lists.json").write_text(json.dumps({str(TVDB): old}))
        assert app.row() == old
    assert app.seasons() == ({} if asked_again else {"1": "1080", "2": "1080"})
    assert bool(app.hourly_pass(1)) == asked_again
    assert app.seasons() == {"1": "1080", "2": "1080"}
    assert app.hourly_pass(2) == []


CHANGES_WHILE_ASKED = {
    "the series": lambda app: app.options("series", {"--proxy": PROXY}),
    "the defaults": lambda app: app.options("defaults", {"--profile": "second"}),
    "the service defaults": lambda app: app.options("service defaults", {"--cdm-type": "playready"}),
    "downstream.yaml": lambda app: app.options("downstream.yaml", {"profile": "second"}),
}


@pytest.mark.parametrize("show", [SINGLE, MULTI], ids=["single", "multi"])
@pytest.mark.parametrize("what", CHANGES_WHILE_ASKED)
@pytest.mark.parametrize("asker", ["hourly pass", "page"])
def test_an_answer_that_comes_after_its_options_changed_is_not_saved(install, show, what, asker):
    app = install(show)
    app.after_answer = lambda: CHANGES_WHILE_ASKED[what](app)
    if asker == "page":
        app.sync_lists()
        assert app.ask_page()["qualities"] == {}
    else:
        assert app.hourly_pass()
    assert app.seasons() == {}
    app.height = 2160
    assert app.hourly_pass(1)  # not complete: asked with the new options the next hour
    assert app.seasons() == {"1": "2160", "2": "2160"}


def test_a_late_answer_leaves_the_newer_one_alone(install):
    app = install(SINGLE)
    app.hourly_pass()

    def newer():
        app.options("series", {"--proxy": PROXY})
        app.height = 2160
        app.hourly_pass(1)

    app.after_answer = newer
    app.ask_page(refresh=True)
    assert app.seasons() == {"1": "2160", "2": "2160"}
    assert app.hourly_pass(2) == []


def test_a_pass_that_cannot_ask_a_season_keeps_what_the_page_saved_meanwhile(install, monkeypatch):
    app = install(SINGLE)
    app.hourly_pass()
    listing = app.web.probe_series

    def page_first(*args, **kwargs):
        monkeypatch.setattr(app.web, "probe_series", listing)
        app.height = 2160
        app.ask_page(seasons=[2], refresh=True)
        app.down = {"STAN S02E01"}
        return listing(*args, **kwargs)

    monkeypatch.setattr(app.web, "probe_series", page_first)
    app.hourly_pass(WEEK)
    assert app.seasons() == {"1": "2160", "2": "2160"}


def test_a_page_loaded_before_a_change_saves_nothing_over_the_new_qualities(install):
    app = install(SINGLE)
    old = app.page_show()
    app.options("series", {"--proxy": PROXY})
    app.hourly_pass()
    app.height = 2160
    assert app.ask_page(show=old, refresh=True)["qualities"].keys() == {"1", "2"}
    assert app.asked and app.seasons() == {"1": "1080", "2": "1080"}


def test_one_season_refreshed_after_a_change_leaves_the_others_due(install):
    app = install(SINGLE)
    app.hourly_pass()
    app.options("series", {"--proxy": PROXY})
    app.height = 2160
    assert app.ask_page(seasons=[1], refresh=True)["qualities"].keys() == {"1"}
    assert app.asked == ["STAN S01E01"]
    assert app.seasons() == {"1": "2160"}
    assert app.hourly_pass(1) == ["STAN S02E01"]
    assert app.seasons() == {"1": "2160", "2": "2160"}
    assert app.ask_page(seasons=[2], refresh=True)["qualities"].keys() == {"1", "2"}
    assert app.asked == ["STAN S02E01"]
    assert app.hourly_pass(2) == []


def test_the_page_asks_for_every_missing_season_once(install):
    app = install(SINGLE)
    app.hourly_pass()
    app.options("series", {"--proxy": PROXY})
    assert "qualities" not in app.check_episodes() or app.check_episodes()["qualities"] == {}
    app.ask_page()
    assert app.asked == ["STAN S01E01", "STAN S02E01"]
    assert app.hourly_pass(1) == []  # every season answered: as good as a pass


def test_season_qualities_split_atvp_subscription_and_itunes_by_service(install):
    show = {
        "sources": [
            {"service": "ATVP", "title": "apple-sub", "service_options": {"--catalog": "subscription"}},
            {"service": "ATVP", "title": "apple-itunes", "service_options": {"--catalog": "itunes"}},
        ]
    }
    app = install(show)
    app.heights = {"apple-sub": 1080, "apple-itunes": 2160}
    app.hourly_pass()
    summary = app.get()["qualities"]["1"]
    assert summary["service"] == "ATVP"
    assert summary["display_service"] == "ITUNES"
    assert summary["catalog"] == "itunes"
    assert set(summary["by_service"]) == {"ATVP", "ITUNES"}
    assert summary["by_service"]["ATVP"]["catalog"] == "subscription"
    assert summary["by_service"]["ATVP"]["video"].startswith("1080p")
    assert summary["by_service"]["ITUNES"]["display_service"] == "ITUNES"
    assert summary["by_service"]["ITUNES"]["catalog"] == "itunes"
    assert summary["by_service"]["ITUNES"]["video"].startswith("2160p")
