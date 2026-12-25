"""An answer that arrives after its screen was left draws nothing and says nothing (#513).

One case for each view of each route in frontend/src/app/routeMeta.ts's ROUTE_RULES, read from the file: a route added
there, or a view added to its optional part, is a case here. Every request the screen makes on opening is held, the page
leaves for another screen, then they are answered: each as the server answers it, and again each as a failure (a 500).
"""

import re
from datetime import date
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, expect

from beta_harness import FAILED_RUN, FILM, PASSWORD, configured, on_screen, seed_downloads
from test_beta_movies import answer as answer_movies
from test_beta_movies import import_ends, movies_url, status_on, waiting_on_radarr

ROUTE_META = Path(__file__).resolve().parents[3] / "frontend" / "src" / "app" / "routeMeta.ts"
# a param's value where the route takes more than a plain word: Harbor Lights, managed in configured(); the failed run
# seed_downloads() leaves; the first built-in ladder; a built-in profile preset
PARAMS = {
    "tvdb": "900001",
    "tmdb": "700001",
    "run": FAILED_RUN,
    "ladder": "0",
    "preset": "1080p%20Quality%20HDR",
    "query": "signin=DSNP&return=%23%2Fseries",
}
ELSEWHERE = [
    "#/downloads/stats",
    "#/settings",
]  # where the page goes: the first of another screen, drawn once
BLOCK = ROUTE_META.read_text(encoding="utf8").split("const ROUTE_RULES:", 1)[1].split("];", 1)[0]
ROUTES = re.findall(
    r"\[\s*/(\^.+?\$)/,\s*\{\s*label:\s*'[^']+',\s*screen:\s*'([^']+)'",
    BLOCK,
    re.DOTALL,
)  # (its JS pathname pattern, its screen token)


def matches(pattern: str, hash: str) -> bool:
    path = hash.removeprefix("#").split("?", 1)[0]
    return bool(re.fullmatch(pattern, path))


def closing(rx: str, i: int) -> int:
    """Where the group opened at rx[i] closes."""
    depth = 0
    while True:
        depth += {"(": 1, ")": -1}.get(rx[i], 0)
        if depth == 0:
            return i
        i += 2 if rx[i] == "\\" else 1


def _param_for_token(token: str, prefix: str) -> str:
    if token == r"\d+":
        if "/movies" in prefix:
            return PARAMS["tmdb"]
        if "/quality" in prefix or "/profiles" in prefix:
            return PARAMS["ladder"]
        return PARAMS["tvdb"]
    if token == r"[\w-]+":
        return PARAMS["run"]
    if token == r"[^/]+":
        return PARAMS["preset"]
    raise AssertionError(f"Unexpected route parameter pattern {token!r} after {prefix!r}")


def views(rx: str, prefix: str = "") -> list[str]:
    """Each pathname a route's pattern reads as: each alternative of a group, an optional group left out and put in,
    and each dynamic token expanded with its PARAMS value."""
    alts, depth, last, i = [], 0, 0, 0
    while i < len(rx):
        if rx[i] == "|" and not depth:
            alts.append(rx[last:i])
            last = i + 1
        depth += {"(": 1, ")": -1}.get(rx[i], 0)
        i += 2 if rx[i] == "\\" else 1
    paths = []
    for alt in [*alts, rx[last:]]:
        heads, i = [""], 0
        while i < len(alt):
            if alt[i] == "(":
                end = closing(alt, i)
                group = re.match(r"\(\?:", alt[i:])
                assert group is not None, f"Unexpected capture group in {alt[i:]}"
                parts = []
                for h in heads:
                    for sub in views(alt[i + group.end() : end], prefix + h):
                        parts.append((h, sub))
                i = end + 1
                optional = alt[i : i + 1] == "?"
                if optional:
                    i += 1
                next_heads = []
                if optional:
                    next_heads.extend(heads)
                next_heads.extend(h + sub for h, sub in parts)
                heads = next_heads
            elif alt.startswith(r"\d+", i):
                heads = [h + _param_for_token(r"\d+", prefix + h) for h in heads]
                i += 3
            elif alt.startswith(r"[\w-]+", i):
                heads = [h + _param_for_token(r"[\w-]+", prefix + h) for h in heads]
                i += 6
            elif alt.startswith(r"[^/]+", i):
                heads = [h + _param_for_token(r"[^/]+", prefix + h) for h in heads]
                i += 5
            else:
                ch = alt[i + 1] if alt[i] == "\\" else alt[i]
                heads = [h + ch for h in heads]
                i += 2 if alt[i] == "\\" else 1
        paths += heads
    return paths


def every(pattern: str) -> list[str]:
    hashes = [f"#{path}" for path in views(pattern.strip("^$"))]
    if pattern == r"^\/services$":
        hashes.append(f"#/services?{PARAMS['query']}")
    for hash in hashes:
        assert matches(pattern, hash), f"{hash} does not match its route {pattern}"
    return hashes


CASES = [
    pytest.param(hash, file, id=hash.replace(FAILED_RUN, "<run>"))  # an id that stays
    for pattern, file in ROUTES
    for hash in every(pattern)
]

# What the page has asked and been answered (its body read, or no answer at all), and its timers of 100 ms or less still
# to run (say waits 50 ms): the test waits on these, not on a guess at how long a screen takes
NET = """(() => {
  const net = window.net = { asked: 0, done: 0, soon: new Set() }, fetch = window.fetch, set = window.setTimeout, clear = window.clearTimeout;
  window.fetch = (...args) => {
    net.asked++;
    return fetch(...args).then(r => {
      const text = r.text.bind(r);
      r.text = () => text().finally(() => net.done++);
      return r;
    }, e => { net.done++; throw e; });
  };
  window.setTimeout = (fn, ms, ...args) => {
    const id = set(() => { net.soon.delete(id); fn(...args); }, ms);
    if (!(ms > 100)) net.soon.add(id);
    return id;
  };
  window.clearTimeout = id => { net.soon.delete(id); clear(id); };
})()"""
FRAMES = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(net.soon.size ? -1 : net.asked))))"
IDLE = (
    "() => net.done === net.asked && !net.soon.size"  # polled each frame: what an answer led to has run by the next one
)


def go(page: Page, hash: str) -> None:
    page.evaluate("hash => { location.hash = hash; }", hash)


def until(page: Page, check) -> None:
    """Playwright hands a request to its route only while the test waits on the page."""
    for _ in range(100):
        if check():
            return
        page.wait_for_timeout(50)
    raise AssertionError("still not true after 5 s")


def seen(page: Page) -> dict:
    """What a late answer must leave as it is: the screen now shown, the place, what is said, focus, an open sheet, and
    the left screen's own root, which nothing is drawn into once it is gone."""
    return page.evaluate("""() => ({ main: document.querySelector('main').innerHTML, live: document.getElementById('live').textContent,
        hash: location.hash, title: document.title, open: document.querySelectorAll('dialog[open]').length,
        focus: document.activeElement?.outerHTML.slice(0, 200), left: window.leftRoot.innerHTML })""")


def settled(page: Page) -> str:
    """The screen drawn whole: no row still loading, and the same twice in a row."""
    last = None

    def same() -> bool:
        nonlocal last
        now = page.evaluate("() => document.querySelector('main:not(:has(.sk))')?.innerHTML ?? null")
        done, last = now is not None and now == last, now
        return done

    until(page, same)
    return last


@pytest.mark.parametrize(("hash", "module"), CASES)
def test_an_answer_after_the_screen_was_left_draws_and_says_nothing(downstream, tmp_path, page, hash, module):
    elsewhere = next(h for h in ELSEWHERE if next(f for p, f in ROUTES if matches(p, h)) != module)
    if FAILED_RUN in hash:  # a run's log: the run is kept
        seed_downloads(tmp_path)
    server = downstream(configured(tmp_path))
    server.log_in(page)
    page.set_viewport_size(
        {"width": 390 if FAILED_RUN in hash else 1280, "height": 800}
    )  # a run's log is a screen of its own on a phone
    page.add_init_script(NET)
    api_pattern = re.compile(r"/api/(?!runs/live$)")
    keep, drawn = (
        "() => { window.leftRoot = document.querySelector('main'); }",
        "() => document.querySelector('main') !== window.leftRoot",
    )

    for index, answer in enumerate(("failed", "answered")):
        if index:
            page.goto("about:blank")
        page.goto(f"{server.url}/{elsewhere}")
        settled(page)

        held, holding = [], [True]

        def intercept(route):
            if holding[0]:
                held.append(route)
            else:
                route.fallback()

        page.route(api_pattern, intercept)
        try:
            page.evaluate(keep)
            base = page.evaluate("() => net.asked")
            go(page, hash)
            page.wait_for_function(drawn)  # a new root: the screen asked for, not the one before it

            def opened() -> bool:  # every request the screen asks on opening is held, and two frames on it asks no more
                asked = page.evaluate(FRAMES)
                return asked - base == len(held) and page.evaluate(FRAMES) == asked

            try:
                until(page, opened)
            except AssertionError as error:
                requested = page.evaluate("() => net.asked") - base
                error.add_note(f"{hash} ({answer}): {requested} requests seen, {len(held)} held")
                raise
            # /api/counts is the shell's, asked on every view: a screen that asks nothing of its own has no late answer to test
            assert any(not r.request.url.endswith("/api/counts") for r in held), (
                f"{hash} asked nothing of its own on opening"
            )
            page.evaluate(keep)  # the screen to be left: nothing may be drawn into its root once it is gone
            holding[0] = False

            go(page, elsewhere)  # left before any answer
            page.wait_for_function(drawn)
            settled(page)
            before = seen(page)
            for route in held:
                if answer == "answered":
                    route.continue_()
                else:
                    route.fulfill(status=500, content_type="text/plain", body="Late failure")
            page.wait_for_function(
                IDLE
            )  # the answers in, what they led to asked and answered too, and anything said after them
            after = seen(page)
            assert after == before
            assert after["live"] == ""
        finally:
            page.unroute(api_pattern, intercept)


def gone(route) -> None:
    """/api/state answered as the server answers it, less the series PARAMS names: it has left Sonarr (#587)."""
    body = route.fetch().json()
    route.fulfill(
        json={
            **body,
            "series": [s for s in body["series"] if s["tvdbId"] != int(PARAMS["tvdb"])],
        }
    )


def test_a_series_gone_from_sonarr_says_so_on_its_own_screen(downstream, tmp_path, page):
    """Still on the series when the answer no longer lists it: the late-answer guard leaves the not-found state drawn (#587)."""
    server = downstream(configured(tmp_path))
    server.log_in(page)
    page.route(re.compile(r"/api/state$"), gone)
    page.goto(f"{server.url}/#/series/{PARAMS['tvdb']}")
    expect(on_screen(page, "Can’t Find This Series")).to_be_visible()


@pytest.mark.parametrize(
    ("hash", "answer"),
    [
        ("#/series", "failed"),
        ("#/series/900001", "failed"),
        ("#/series/900001", "gone"),
    ],
)
def test_a_late_answer_while_the_next_screen_loads_draws_nothing(downstream, tmp_path, page, hash, answer):
    """Left for a screen whose module is still loading, the old root still shows: a failure then is not drawn in it (#545, #546),
    nor a series that left Sonarr meanwhile (#587)."""
    server = downstream(configured(tmp_path))
    server.log_in(page)
    page.add_init_script(NET)
    state, module = [], []
    from beta_harness import vite_asset

    page.route(re.compile(r"/api/state$"), lambda route: state.append(route))
    page.route(f"**{vite_asset('stats.js')}", lambda route: module.append(route))
    page.goto(f"{server.url}/{hash}")
    until(page, lambda: len(state) > 0)
    go(page, "#/downloads/stats")
    until(page, lambda: len(module) > 0)
    page.evaluate("() => { window.leftRoot = document.querySelector('main'); }")
    before = seen(page)
    for route in state:
        route.fulfill(status=500, content_type="text/plain", body="Late failure") if answer == "failed" else gone(route)
    page.wait_for_function(IDLE)
    assert seen(page) == before
    module[0].continue_()
    expect(page.get_by_role("heading", name="Statistics")).to_be_visible()


def movies_held(downstream, tmp_path, page: Page) -> tuple:
    """The Long Harbor is out today, so Home lists it. Every request for the movies waits for the test's answer."""
    server = waiting_on_radarr(downstream, tmp_path, page)
    server.sonarr.radarr[0]["digitalRelease"] = date.today().isoformat()
    page.request.get(f"{server.url}/api/movies", headers={"X-DownStream": "1"})  # Radarr's first read asks pages again
    held: list = []
    page.route(re.compile(r"/api/movies$"), lambda route: held.append(route))
    return server, held


def ask_from(server, page: Page, asker: str) -> None:
    """Home, or Search everything over a screen that asks for no movies."""
    page.goto(f"{server.url}/#/" + ("" if asker == "home" else "downloads"))
    if asker == "search":
        page.get_by_role("button", name="Search everything").click()


def film_in(page: Page, asker: str) -> Locator:
    if asker == "home":
        return page.locator(".home-upcoming-card").filter(has_text=FILM["title"])
    dialog = page.get_by_role("dialog", name="Search everything")
    dialog.get_by_role("searchbox").fill(FILM["title"])
    return dialog.locator(f'[data-gs-item="movie:{FILM["tmdbId"]}"]')


def expect_saved(page: Page, held: list, status: str) -> None:
    """The movie's page opens on the saved list, its own request still held."""
    asked = len(held)
    go(page, f"#/movies/{FILM['tmdbId']}")
    until(page, lambda: len(held) == asked + 1)
    expect(status_on(page, "movie", status)).to_be_visible()


@pytest.mark.parametrize("older", ["downloading", None], ids=["answered", "failed"])
@pytest.mark.parametrize("asker", ["home", "search"])
def test_a_late_movie_answer_never_replaces_a_newer_one(downstream, tmp_path, page, monkeypatch, asker, older):
    server, held = movies_held(downstream, tmp_path, page)
    ask_from(server, page, asker)
    until(page, lambda: len(held) == 1)
    go(page, "#/movies")  # search stays open over it; shares the in-flight queryKeys.movies fetch
    assert len(held) == 1
    answer_movies(server, page, held[0], "downloading")
    import_ends(server, monkeypatch)
    until(page, lambda: len(held) == 2)
    import_ends(server, monkeypatch)
    until(page, lambda: len(held) == 3)
    answer_movies(server, page, held[2], "imported")
    expect(status_on(page, "shelf", "On disk")).to_be_visible()

    answer_movies(server, page, held[1], older)
    if asker == "search":
        expect(film_in(page, asker)).to_contain_text("On Disk")
        page.keyboard.press("Escape")
    expect_saved(page, held, "On disk")


@pytest.mark.parametrize("older", ["downloading", None], ids=["answered", "failed"])
@pytest.mark.parametrize("screen_of", ["shelf", "movie"])
def test_a_late_answer_on_the_movies_screens_never_replaces_the_one_search_got(
    downstream, tmp_path, page, monkeypatch, screen_of, older
):
    server, held = movies_held(downstream, tmp_path, page)
    page.goto(movies_url(server, screen_of))
    until(page, lambda: len(held) == 1)
    page.get_by_role("button", name="Search everything").click()
    assert len(held) == 1  # Search shares the in-flight queryKeys.movies request
    answer_movies(server, page, held[0], "downloading")
    import_ends(server, monkeypatch)
    until(page, lambda: len(held) == 2)
    import_ends(server, monkeypatch)
    until(page, lambda: len(held) == 3)
    answer_movies(server, page, held[2], "imported")
    expect(film_in(page, "search")).to_contain_text("On Disk")

    answer_movies(server, page, held[1], older)
    page.keyboard.press("Escape")
    expect(status_on(page, screen_of, "On disk")).to_be_visible()


@pytest.mark.parametrize("asker", ["home", "search"])
def test_movies_load_where_none_are_saved_yet(downstream, tmp_path, page, asker):
    server, held = movies_held(downstream, tmp_path, page)
    ask_from(server, page, asker)
    until(page, lambda: len(held) == 1)
    answer_movies(server, page, held[0], "imported")
    expect(film_in(page, asker)).to_be_visible()


def test_a_failed_refresh_on_home_keeps_the_last_good_list(downstream, tmp_path, page):
    server, held = movies_held(downstream, tmp_path, page)
    ask_from(server, page, "home")
    until(page, lambda: len(held) == 1)
    answer_movies(server, page, held[0], "imported")
    go(page, "#/downloads/stats")
    expect(page.get_by_role("heading", name="Statistics")).to_be_visible()
    go(page, "#/")
    until(page, lambda: len(held) == 2)
    answer_movies(server, page, held[1], None)
    expect(film_in(page, "home")).to_be_visible()
    expect_saved(page, held, "On disk")


def test_a_movie_changed_while_home_was_asking_stays_changed(downstream, tmp_path, page, monkeypatch):
    server, held = movies_held(downstream, tmp_path, page)
    before = page.request.get(f"{server.url}/api/movies", headers={"X-DownStream": "1"}).json()
    ask_from(server, page, "home")
    until(page, lambda: len(held) == 1)
    held[0].fulfill(json=before)
    import_ends(server, monkeypatch)
    until(page, lambda: len(held) == 2)  # Home's refresh is still in flight
    go(page, f"#/movies/{FILM['tmdbId']}")
    page.get_by_role("button", name="Monitored", exact=True).click()
    until(page, lambda: len(held) == 3)
    held[2].continue_()
    changed = page.get_by_role("button", name="Unmonitored", exact=True)
    expect(changed).to_be_visible()

    with page.expect_response(lambda r: r.request == held[1].request):
        held[1].fulfill(json=before)
    go(page, "#/movies")
    until(page, lambda: len(held) == 4)
    go(page, f"#/movies/{FILM['tmdbId']}")
    expect(changed).to_be_visible()
    assert len(held) == 4


def test_a_movie_answer_from_before_signing_out_is_dropped_after_signing_in(downstream, tmp_path, page):
    server, held = movies_held(downstream, tmp_path, page)
    listed = page.request.get(f"{server.url}/api/movies", headers={"X-DownStream": "1"}).json()
    ask_from(server, page, "home")
    until(page, lambda: len(held) == 1)
    answer_movies(server, page, held[0], "imported")
    go(page, f"#/movies/{FILM['tmdbId']}")
    until(page, lambda: len(held) == 2)  # still out when the session ends
    go(page, "#/settings/account")
    page.get_by_role("button", name="Sign Out", exact=True).click()
    page.get_by_role("alertdialog", name="Sign out of this browser?").get_by_role(
        "button", name="Sign out", exact=True
    ).click()
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.get_by_role("heading", name="Account", level=1)).to_be_visible()

    held[1].fulfill(json=listed)
    go(page, "#/")
    until(page, lambda: len(held) == 3)
    expect(page.locator(".home-upcoming")).to_be_visible()
    expect(film_in(page, "home")).to_have_count(0)
    answer_movies(server, page, held[2], "imported")
    expect(film_in(page, "home")).to_be_visible()
