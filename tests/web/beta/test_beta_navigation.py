"""The beta navigation (#488): the tab bar's five, the sidebar's groups, the current place for every route, the counts
and badges, and a phone's ways to the places inside Downloads, Services and Settings. Each runs at 390px and 1280px.

A place whose screen is not built yet opens the shell's own Can't Load state: the tests that follow it expect that.
"""

import json
import re

import pytest
from playwright.sync_api import Locator, Page, Route, expect

import downstream.web.sync as web_sync
from beta_harness import (
    series_action,
    FILM,
    PASSWORD,
    SETTLED,
    airing,
    ask_audio,
    assert_accessible,
    configured,
    on_screen,
    rich,
    series,
    tab_key,
    with_radarr,
)
from downstream.web.profiles import templates

FIVE = ["Home", "Library", "Schedule", "Downloads", "Settings"]
FIVE_TITLES = {
    "Home": "Home",
    "Library": "Series",
    "Schedule": "Schedule",
    "Downloads": "Downloads",
    "Settings": "Display",
}
# a route, the primary nav item marked for it, and the tab title
PLACES = [
    ("#/", "Home", "Home"),
    ("#/series", "Library", "Series"),
    ("#/series/900001/episodes", "Library", "Series"),
    ("#/schedule", "Schedule", "Schedule"),
    ("#/downloads/languages", "Settings", "Languages"),
    ("#/services/devices", "Settings", "Devices"),
    ("#/settings/quality/new", "Settings", "Quality"),
    ("#/settings/downloader", "Settings", "Downloader"),
    ("#/downloads", "Downloads", "Downloads"),
    ("#/downloads/upgrades", "Downloads", "Upgrades"),
    ("#/downloads/stats", "Settings", "Statistics"),
    ("#/services", "Settings", "Services"),
    ("#/settings", "Settings", "Display"),
    ("#/settings/audio", "Settings", "Audio preferences"),
    ("#/settings/notifications", "Settings", "Notification delivery"),
    ("#/settings/backups", "Settings", "Backups"),
    ("#/settings/connections", "Settings", "Connections"),
    ("#/settings/account", "Settings", "Account"),
    ("#/settings/display", "Settings", "Display"),
]


def wide(page: Page) -> bool:
    return page.viewport_size["width"] >= 701


def nav(page: Page):
    """The navigation shown: the sidebar when wide, else the tab bar."""
    return page.get_by_role("navigation", name="DownStream")


def place(page: Page, name: str):
    return nav(page).get_by_role("link", name=re.compile(rf"^{name}\b"))  # a count or a badge may follow


def go(page: Page, hash: str) -> None:
    page.evaluate("hash => { location.hash = hash; }", hash)


def until(page: Page, check) -> None:
    """Waits for check, letting the page's requests and routes go on meanwhile."""
    for _ in range(100):
        if check():
            return
        page.wait_for_timeout(50)
    raise AssertionError("still not true after 5 s")


def test_the_navigation_lists_every_place_and_marks_where_you_are(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    screen.goto(f"{server.url}/#/series")
    expect(nav(screen).get_by_role("link")).to_have_count(len(FIVE))
    for name in FIVE:
        expect(place(screen, name)).to_be_visible()
    expect(screen.get_by_role("button", name="Search everything")).to_be_visible()
    expect(screen.get_by_role("button", name=re.compile(r"^Notifications\b"))).to_be_visible()
    for hash_path, current_nav, title in PLACES:
        go(screen, hash_path)
        if wide(screen) or hash_path != "#/series/900001/episodes":
            expect(nav(screen).locator('[aria-current="page"]')).to_have_accessible_name(
                re.compile(rf"^{current_nav}\b")
            )
            expect(nav(screen).locator("[aria-current]")).to_have_count(1)
        else:
            expect(screen.get_by_role("toolbar", name="Selection")).to_be_visible()
        expect(screen).to_have_title(f"{title} – DownStream")
    go(screen, "#/services/devices")
    expect(
        screen.get_by_role("heading", name="No Decryption Devices")
    ).to_be_visible()  # built (#462): the harness has none
    screen.locator("main").evaluate("m => Promise.all(m.getAnimations().map(a => a.finished))")
    assert_accessible(screen)


def assert_phone_tabs(page: Page):
    links = nav(page).get_by_role("link")
    problems = links.evaluate_all("""links => {
        const overlaps = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
        const boxes = links.map(link => link.getBoundingClientRect());
        const backgrounds = links.map(link => getComputedStyle(link).backgroundColor);
        return links.filter((link, i) => {
            const box = boxes[i];
            const children = [...link.children].map(el => ({
                el,
                rect: el.getBoundingClientRect(),
                isBadge: el.classList.contains('dot'),
                isIcon: el.tagName.toLowerCase() === 'svg',
            }));
            return (link.ariaCurrent === 'page' && backgrounds.filter(c => c === backgrounds[i]).length !== 1)
                || Math.min(box.width, box.height) < 44 || box.left < 0 || box.right > innerWidth
                || link.scrollWidth > link.clientWidth || link.scrollHeight > link.clientHeight
                || box.top < 0 || box.bottom > innerHeight || boxes.some(b => b !== box && overlaps(box, b))
                || children.some(p => p.rect.left < box.left || p.rect.right > box.right
                    || p.rect.top < box.top || p.rect.bottom > box.bottom
                    || children.some(q => p !== q && !(p.isBadge && q.isIcon) && !(p.isIcon && q.isBadge)
                        && overlaps(p.rect, q.rect)));
        }).map(link => link.innerText);
    }""")
    assert not problems, (page.viewport_size, problems)


@pytest.mark.browser_context_args(has_touch=True)
@pytest.mark.parametrize("movies", [True, False], ids=["movies", "series"])
@pytest.mark.parametrize("size", [100, 200])
def test_phone_navigation_keeps_each_destination_readable(downstream, tmp_path, page: Page, movies, size):
    server = downstream(with_radarr(tmp_path) if movies else configured(tmp_path))
    server.log_in(page)
    ask_audio()
    page.goto(f"{server.url}/#/series")
    page.evaluate("size => document.documentElement.style.fontSize = size + '%'", size)
    for width in (320, 390, 430, 800):
        page.set_viewport_size({"width": width, "height": 640})
        expect(nav(page).get_by_role("link")).to_have_count(len(FIVE))
        settings = place(page, "Settings")
        expect(settings).to_have_accessible_name("Settings, 1 needs you")
        expect(settings.get_by_text("1", exact=True)).to_be_visible()
        for name in FIVE:
            link = place(page, name)
            link.tap()
            expect(page).to_have_title(f"{FIVE_TITLES[name]} – DownStream")
            expect(link).to_have_attribute("aria-current", "page")
            expect(nav(page).locator("[aria-current]")).to_have_count(1)
            if name == "Library":
                expect(page.get_by_role("button", name="Movies", exact=True)).to_have_count(int(movies))
            if wide(page):
                continue
            assert_phone_tabs(page)
            label = link.get_by_text(name, exact=True)
            expect(label).to_be_visible()
            lines = label.evaluate("""el => {
                const text = new Range();
                text.selectNodeContents(el);
                return text.getClientRects().length;
            }""")
            assert lines == 1, (width, name)
        if not wide(page):
            last = page.get_by_role("navigation", name="Settings sections").get_by_role(
                "link", name=re.compile(r"^Statistics\b")
            )
            last.evaluate("el => el.scrollIntoView({block: 'end'})")
            box, panel = last.bounding_box(), page.get_by_role("dialog", name="Settings").bounding_box()
            assert box["y"] + box["height"] <= panel["y"] + panel["height"], width
        page.get_by_role("button", name="Close settings").tap()
        expect(page.get_by_role("dialog", name="Settings")).to_be_hidden()


def test_visible_sidebar_links_keep_their_position_independently_of_the_screen(downstream, tmp_path, page: Page):
    page.set_viewport_size({"width": 1280, "height": 240})
    server = downstream(with_radarr(tmp_path))
    server.log_in(page)
    page.goto(f"{server.url}/#/series")
    expect(page.locator('[data-item-key="900001"]')).to_be_visible()
    expect(place(page, "Home")).to_be_visible()
    sidebar, content = nav(page), page.locator(".scroll")
    content.evaluate("el => el.scrollTop = el.scrollHeight")
    main_offset = content.evaluate("el => el.scrollTop")
    assert main_offset > 0
    sidebar.evaluate("el => el.scrollTop = el.scrollHeight")
    offset = sidebar.evaluate("el => el.scrollTop")
    assert offset > 0
    assert content.evaluate("el => el.scrollTop") == main_offset
    content.evaluate("el => el.scrollTop = 0")
    assert sidebar.evaluate("el => el.scrollTop") == offset

    settings = place(page, "Settings")
    expect(settings).to_be_in_viewport(ratio=1)
    settings.click()
    expect(settings).to_have_attribute("aria-current", "page")
    assert sidebar.evaluate("el => el.scrollTop") == offset
    expect(settings).to_be_in_viewport(ratio=1)

    page.get_by_role("button", name="Close settings").click()
    expect(settings).to_be_focused()
    downloads = place(page, "Downloads")
    expect(downloads).to_be_in_viewport(ratio=1)
    downloads.press("Enter")
    expect(downloads).to_have_attribute("aria-current", "page")
    assert sidebar.evaluate("el => el.scrollTop") == offset
    expect(downloads).to_be_in_viewport(ratio=1)


def test_sidebar_reveals_nested_destinations_and_back_at_the_nearest_edge(downstream, tmp_path, page: Page):
    page.set_viewport_size({"width": 1280, "height": 480})
    server = downstream(with_radarr(tmp_path))
    server.log_in(page)
    page.goto(f"{server.url}/#/series")
    expect(place(page, "Library")).to_have_attribute("aria-current", "page")
    go(page, "#/services/devices")
    settings = place(page, "Settings")
    expect(settings).to_have_attribute("aria-current", "page")
    expect(settings).to_be_in_viewport(ratio=1)
    page.go_back()
    library = place(page, "Library")
    expect(library).to_have_attribute("aria-current", "page")
    expect(library).to_be_in_viewport(ratio=1)


def test_sidebar_keeps_the_current_place_visible_across_resizes_and_phone_tabs(downstream, tmp_path, page: Page):
    page.set_viewport_size({"width": 1280, "height": 800})
    server = downstream(configured(tmp_path))
    server.log_in(page)
    page.goto(f"{server.url}/#/inbox")
    bell = page.get_by_role("dialog", name="Notifications")
    expect(bell).to_be_visible()
    bell.get_by_role("button", name="Close", exact=True).click()
    expect(bell).to_be_hidden()
    home = place(page, "Home")
    expect(home).to_have_attribute("aria-current", "page")
    expect(home).to_be_in_viewport(ratio=1)
    assert nav(page).evaluate("el => el.scrollTop") == 0
    page.set_viewport_size({"width": 1280, "height": 480})
    expect(home).to_be_in_viewport(ratio=1)

    page.set_viewport_size({"width": 390, "height": 844})
    expect(nav(page).get_by_role("link")).to_have_count(len(FIVE))
    settings = place(page, "Settings")
    settings.click()
    expect(settings).to_have_attribute("aria-current", "page")
    expect(page.get_by_role("heading", name="Display", exact=True)).to_be_visible()
    page.set_viewport_size({"width": 1280, "height": 480})
    expect(settings).to_have_attribute("aria-current", "page")
    expect(settings).to_be_in_viewport(ratio=1)


def test_the_navigation_counts_what_waits_on_you(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    answer = ask_audio()

    # Apple TV+, which Harbor Lights downloads from, waits on a sign-in. Answered here, not fetched: a call after the
    # test's server stopped would fail inside Playwright's route
    state = screen.request.get(f"{server.url}/api/state").json()
    state["authentication"]["ATVP"] = {
        **state["authentication"].get("ATVP", {}),
        "needs_user_action": True,
    }
    screen.route(re.compile(r"/api/state$"), lambda route: route.fulfill(json=state))
    screen.goto(f"{server.url}/#/downloads")  # a screen with links of its own beside the navigation's
    expect(place(screen, "Settings")).to_have_accessible_name("Settings, 2 need you")  # 1 service + 1 audio question
    expect(place(screen, "Settings").get_by_text("2", exact=True)).to_be_visible()
    expect(screen.get_by_role("button", name="Notifications, 1 unread")).to_be_visible()
    screen.locator("main").evaluate("m => Promise.all(m.getAnimations().map(a => a.finished))")
    assert_accessible(screen)

    web_sync.close_question(answer)  # answered: audio question clears from Settings while unread inbox note stays
    place(screen, "Settings").click()
    expect(place(screen, "Settings")).to_have_accessible_name("Settings, 1 needs you")
    expect(screen.get_by_role("button", name="Notifications, 1 unread")).to_be_visible()

    screen.get_by_role("navigation", name="Settings sections").get_by_role(
        "link", name=re.compile(r"^Services\b")
    ).click()
    expect(screen.get_by_role("heading", name="Services", exact=True)).to_be_visible()
    expect(place(screen, "Settings")).to_have_accessible_name("Settings")
    expect(place(screen, "Settings").locator(".dot")).to_have_count(0)


def test_an_inbox_failure_keeps_settings_and_navigation_counts_until_recovery(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    error = "DownStream couldn’t read the inbox. Refresh the page to try again."
    base = {"running": 0, "queued": 0, "approvals": []}
    counts = {**base, "audio_questions": 2, "unread": 7}
    screen.route(re.compile(r"/api/counts$"), lambda route: route.fulfill(json=counts))
    screen.goto(f"{server.url}/#/settings")
    languages = screen.get_by_role("navigation", name="Settings sections").get_by_role(
        "link", name=re.compile("^Languages")
    )
    bell = screen.locator("[data-bell-trigger]")
    expect(languages).to_have_accessible_name("Languages 2")
    expect(bell).to_have_accessible_name("Notifications, 7 unread")

    counts = {**base, "running": 1, "queued": 2, "inbox_error": error}
    screen.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(screen.locator("[data-floating-progress]")).to_contain_text("3 active")
    expect(languages).to_have_accessible_name("Languages 2")
    expect(on_screen(screen.locator(".scroll"), error)).to_be_visible()
    go(screen, "#/series")
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(place(screen, "Settings")).to_have_accessible_name("Settings, 2 need you")
    expect(bell).to_have_accessible_name("Notifications, 7 unread")
    expect(on_screen(screen.locator(".scroll"), error)).to_be_visible()

    counts = {**base, "audio_questions": 0, "unread": 0}
    screen.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(bell).to_have_accessible_name("Notifications")
    expect(place(screen, "Settings")).to_have_accessible_name("Settings")
    expect(on_screen(screen.locator(".scroll"), error)).to_have_count(0)
    place(screen, "Settings").click()
    expect(languages).to_have_accessible_name("Languages")


def test_settings_reports_a_failed_first_inbox_read(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    error = "DownStream couldn’t read the inbox. Refresh the page to try again."
    screen.route(
        re.compile(r"/api/counts$"),
        lambda route: route.fulfill(json={"running": 0, "queued": 0, "approvals": [], "inbox_error": error}),
    )
    screen.goto(f"{server.url}/#/settings")
    expect(on_screen(screen.locator(".scroll"), error)).to_be_visible()
    languages = screen.get_by_role("navigation", name="Settings sections").get_by_role(
        "link", name=re.compile("^Languages")
    )
    expect(languages).to_have_accessible_name("Languages")
    expect(screen.locator("[data-bell-trigger]")).to_have_accessible_name("Notifications")


def test_the_downloads_waiting_on_a_question_or_an_approval_count(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    cards = [
        {
            "id": "r1",
            "prompt": {
                "id": "p1",
                "text": "Enter the code",
                "service": "ATVP",
                "run": "r1",
            },
        },
        {"id": "r2"},
        {"id": "r3"},
    ]
    screen.route(
        re.compile(r"/api/runs/live$"),
        lambda route: route.fulfill(body=f"data: {json.dumps(cards)}\n\n", content_type="text/event-stream"),
    )
    approval = {
        "run": "r2",
        "service": "ATVP",
        "message": "Approve the sign-in on your phone",
    }
    screen.route(
        re.compile(r"/api/counts$"),
        lambda route: route.fulfill(
            json={
                "running": 3,
                "queued": 0,
                "approvals": [approval],
                "audio_questions": 0,
            }
        ),
    )
    screen.goto(f"{server.url}/#/settings")  # a screen that draws no downloads of its own
    expect(place(screen, "Downloads")).to_have_accessible_name(
        "Downloads, 2 need you"
    )  # r1's question, r2's approval; r3 waits on nothing


def test_the_counts_show_on_a_screen_opened_straight(downstream, tmp_path, screen):
    """Opened on a screen that reads no state of its own: the navigation asks for the counts it draws from."""
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    state = screen.request.get(f"{server.url}/api/state").json()
    state["authentication"]["ATVP"] = {
        **state["authentication"].get("ATVP", {}),
        "needs_user_action": True,
    }
    screen.route(re.compile(r"/api/state$"), lambda route: route.fulfill(json=state))
    screen.goto(f"{server.url}/#/settings")
    expect(screen.get_by_role("heading", name="Display", exact=True)).to_be_visible()
    expect(place(screen, "Settings")).to_have_accessible_name("Settings, 1 needs you")


def test_a_count_asked_for_while_one_is_out_is_asked_again(downstream, tmp_path, screen):
    """The answer on its way may be older than what asked again: it is not the last word."""
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    seen, counts = (
        [],
        {"running": 0, "queued": 0, "approvals": [], "audio_questions": 2},
    )  # as it is when asked again
    screen.route(
        re.compile(r"/api/counts$"),
        lambda route: seen.append(route) if not seen else route.fulfill(json=counts),
    )
    screen.goto(f"{server.url}/#/series")
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    place(screen, "Settings").click()  # asks again while the first is out
    expect(screen.get_by_role("heading", name="Display", exact=True)).to_be_visible()
    screen.wait_for_timeout(300)  # the run stream's first message has asked too
    seen[0].fulfill(json={**counts, "audio_questions": 1})  # as it was when first asked
    expect(place(screen, "Settings")).to_have_accessible_name("Settings, 2 need you")


def test_an_episode_queued_elsewhere_is_counted_at_once(downstream, tmp_path, page: Page):
    """The live stream's mark of the queue changed alone, within 5 s of the last count: counted again all the same."""
    page.set_viewport_size({"width": 1280, "height": 800})
    server = downstream(configured(tmp_path))
    server.log_in(page)
    live, counts = (
        [],
        {"running": 0, "queued": 0, "approvals": [], "audio_questions": 0},
    )
    page.route(re.compile(r"/api/runs/live$"), lambda route: live.append(route))
    page.route(re.compile(r"/api/counts$"), lambda route: route.fulfill(json=counts))
    page.goto(f"{server.url}/#/settings")
    until(page, lambda: live)
    live[0].fulfill(status=200, content_type="text/event-stream", body="retry: 100\n\ndata: []\n\n")  # back 0.1 s on
    until(page, lambda: len(live) > 1)
    counts["queued"] = 1  # queued in another tab
    counts["audio_questions"] = 1
    live[1].fulfill(
        status=200,
        content_type="text/event-stream",
        body="retry: 600000\n\nid: 1\ndata: []\n\n",
    )
    expect(place(page, "Settings")).to_have_accessible_name("Settings, 1 needs you")


# The page's requests, listed as it asks, and its live stream, silent until the test speaks for it
WIRE = """(() => {
  const fetch = window.fetch;
  window.asked = [];
  window.fetch = (url, ...rest) => { asked.push(String(url)); return fetch(url, ...rest); };
  window.EventSource = class {
    constructor() { window.runStream = this; }
    close() {}
  };
})()"""
SAY = "cards => runStream.onmessage({ data: JSON.stringify(cards), lastEventId: '' })"
FRAMES = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
RUNNING = {
    "id": "r1",
    "series": "Harbor Lights",
    "tvdbId": 900001,
    "sxxeyy": "S01E01",
    "service": "ATVP",
    "episodeId": 1001,
    "step": "downloading",
    "live": {"progress": 40},
    "outcome": "running",
}
WAITING = {**RUNNING, "id": "w1", "sxxeyy": "S01E04", "episodeId": 1004, "step": "queued", "live": {}, "waiting": True}


def wired(downstream, tmp_path, page: Page, hash: str, cards: list) -> list[Route]:
    """hash open, the live stream having said cards: returns the page's reads of the counts from now on, each held."""
    server = downstream({**with_radarr(tmp_path), **templates()})
    server.log_in(page)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.add_init_script(WIRE)
    held: list[Route] = []
    page.route(re.compile(r"/api/counts$"), lambda route: held.append(route))
    page.goto(f"{server.url}/{hash}")
    counted(page, held, 1)
    page.evaluate(SAY, cards)
    counted(page, held, 2)
    return held


def counted(page: Page, held: list[Route], questions: int) -> None:
    """The read of the counts answered and drawn: one that its answer asked again is asked by then."""
    until(page, lambda: held)
    held.pop(0).fulfill(json={"running": 0, "queued": 0, "approvals": [], "audio_questions": questions})
    expect(place(page, "Settings")).to_have_accessible_name(re.compile(rf"^Settings, {questions} need"))


def arrive(page: Page, move, name: str) -> None:
    page.evaluate("() => { asked.length = 0; }")
    move(page)
    expect(page.locator("#app")).to_have_attribute("data-screen", name)
    page.evaluate(FRAMES)  # what the screen asks on opening is asked


def reads(page: Page) -> list[str]:
    """The reads of the counts, the queue and the history since the last move."""
    return sorted(url for url in page.evaluate("() => asked") if re.match(r"/api/(counts|runs)\b", url))


def to(hash: str):
    return lambda page: go(page, hash)


def tab(name: str):
    return lambda page: (
        page.get_by_role("group", name="Library section").get_by_role("button", name=name, exact=True).click()
    )


@pytest.mark.parametrize(
    "there, name, back, queue",
    [
        (tab("Movies"), "series detail movies", tab("TV Shows"), 0),
        (to("#/settings/profiles/0"), "quality", to("#/series"), 0),
        (to("#/settings/profiles/new/1080p%20Quality%20HDR"), "quality", to("#/series"), 0),
        (to("#/downloads/catchup"), "catchup", to("#/series"), 1),
        (to("#/"), "home", to("#/series"), 1),
        (to("#/series/900001"), "detail", to("#/series"), 1),
    ],
    ids=["movies", "profile", "new-profile", "catch-up", "home", "series"],
)
def test_a_move_while_nothing_runs_reads_the_counts_and_the_queue_once(
    downstream, tmp_path, page: Page, there, name, back, queue
):
    """There from TV Shows and back, twice (#538)."""
    held = wired(downstream, tmp_path, page, "#/series", [])
    page.route(re.compile(r"/api/runs\?live=1$"), lambda route: route.fulfill(json=[]))
    moves = [(there, name, queue), (back, "series", 1)] * 2
    for questions, (move, screen, expected) in enumerate(moves, start=3):
        arrive(page, move, screen)
        counted(page, held, questions)
        assert reads(page) == ["/api/counts"] + ["/api/runs?live=1"] * expected


@pytest.mark.parametrize("hash, name", [("#/series", "series"), ("#/downloads/catchup", "catchup")])
@pytest.mark.parametrize(
    "before, after, answer",
    [([], [RUNNING], {"json": [WAITING]}), ([RUNNING], [], {"status": 500})],
    ids=["starts-and-another-waits", "ends-and-the-read-fails"],
)
def test_a_job_that_starts_or_ends_during_a_read_is_read_again(
    downstream, tmp_path, page: Page, hash, name, before, after, answer
):
    held = wired(downstream, tmp_path, page, "#/settings", before)
    queue: list[Route] = []
    page.route(re.compile(r"/api/runs\?live=1$"), lambda route: queue.append(route))
    arrive(page, to(hash), name)
    until(page, lambda: held and queue)
    out = len(queue)
    page.evaluate(SAY, after)
    until(page, lambda: len(queue) == out + 1)  # the queue at once: an older answer is dropped
    counted(page, held, 3)
    counted(page, held, 4)  # the counts once the read that was out is answered
    queue[-1].fulfill(**answer)
    until(page, lambda: len(queue) == out + 2)  # 3 s on, though the stream says no more


def test_a_count_answered_after_signing_out_leaves_the_counts_to_the_next_sign_in(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    held, asked = [], []
    screen.route(
        re.compile(r"/api/counts$"),
        lambda route: held.append(route) if not held else route.continue_(),
    )
    screen.on(
        "request",
        lambda request: asked.append(request.url.split("?")[0].rsplit("/api/", 1)[-1]),
    )
    screen.goto(f"{server.url}/#/series")
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    place(screen, "Settings").click()  # asks again once the first is answered
    screen.get_by_role("navigation", name="Settings sections").get_by_role(
        "link", name=re.compile(r"^Account\b")
    ).click()
    screen.get_by_role("main").get_by_role("button", name="Sign Out", exact=True).click()
    screen.get_by_role("alertdialog", name="Sign out of this browser?").get_by_role(
        "button", name="Sign out", exact=True
    ).click()
    expect(screen.get_by_label("Password")).to_be_visible()
    held[0].fulfill(json={"running": 0, "queued": 0, "approvals": [], "audio_questions": 0})
    screen.get_by_label("Password").fill(PASSWORD)
    screen.get_by_role("button", name="Sign in", exact=True).click()
    expect(screen.get_by_role("heading", name="Account", level=1)).to_be_visible()
    until(
        screen,
        lambda: "counts" in asked[max(i for i, name in enumerate(asked) if name == "login") :],
    )  # asked anew once signed in


def test_a_screens_fresh_sign_ins_outlast_an_older_state(downstream, tmp_path, screen):
    """Services reads the sign-ins afresh while the state Series asked for is still out: that older answer keeps them."""
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    state = screen.request.get(f"{server.url}/api/state").json()
    stale = {
        **state,
        "series": state["series"][:1],
        "authentication": {
            **state["authentication"],
            "ATVP": {
                **state["authentication"].get("ATVP", {}),
                "needs_user_action": True,
            },
        },
    }
    held, hold = [], []
    screen.route(
        re.compile(r"/api/state$"),
        lambda route: held.append(route) if hold and not held else route.continue_(),
    )
    screen.goto(f"{server.url}/#/series")
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(screen.locator('[data-item-key="900001"]')).to_be_visible()  # else its answer serves the next visit
    hold.append(True)
    place(screen, "Settings").click()
    screen.get_by_role("button", name="Close settings").click()  # back to Library, its state held
    until(screen, lambda: held)
    go(screen, "#/services")
    expect(screen.get_by_role("heading", name="Services", exact=True)).to_be_visible()
    with screen.expect_response("**/api/state"):
        held[0].fulfill(json=stale)
    screen.wait_for_timeout(200)  # the older answer is in
    expect(place(screen, "Settings")).to_have_accessible_name("Settings")


def test_settings_opens_with_no_audio_languages_saved(downstream, tmp_path, screen):
    config = configured(tmp_path)
    config["settings"]["audio_accept"] = False  # as a restored backup can hold it
    server = downstream(config)
    server.log_in(screen)
    screen.goto(f"{server.url}/#/settings/downloads")
    expect(screen.get_by_role("main").get_by_role("link", name=re.compile(r"^Audio\b"))).to_be_visible()


def test_tab_from_the_last_episode_picked_goes_to_download(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    screen.goto(f"{server.url}/#/series/900001/episodes")
    screen.get_by_role("checkbox").last.focus()
    screen.keyboard.press("Space")
    screen.keyboard.press(tab_key(screen))
    bar = screen.get_by_role("toolbar", name="Selection")
    get = bar.get_by_role("button", name="Download")
    expect(get).to_be_focused()
    if wide(screen):  # beside the heading, as before it moved after the list
        box, title = get.bounding_box(), screen.get_by_role("heading", name="Episodes", level=1).bounding_box()
        assert title["y"] <= box["y"] + box["height"] / 2 <= title["y"] + title["height"]
    else:  # at the foot of the screen, in the tab bar's place
        box = bar.bounding_box()
        assert box["y"] + box["height"] == screen.viewport_size["height"] - 12


def test_a_phone_reaches_the_places_inside_each_section(downstream, tmp_path, screen):
    server = downstream(rich(tmp_path))
    server.log_in(screen)
    ask_audio()
    screen.goto(f"{server.url}/#/downloads")
    rows = screen.get_by_role("navigation", name="More downloads")
    expect(screen.get_by_role("heading", name="Downloads", exact=True)).to_be_visible()
    if wide(screen):
        expect(rows).to_be_hidden()
        expect(place(screen, "Settings")).to_have_accessible_name("Settings, 1 needs you")
        screen.locator("main").evaluate("m => Promise.all(m.getAnimations().map(a => a.finished))")
        assert_accessible(screen)
    else:  # the same places in the same order
        expect(rows.get_by_role("link")).to_have_count(4)
        for i, (name, href) in enumerate(
            [
                ("Catch-Up", "catchup"),
                ("Upgrades", "upgrades"),
                ("Languages, 1 needs you", "languages"),
                ("Stats", "stats"),
            ]
        ):
            expect(rows.get_by_role("link").nth(i)).to_have_accessible_name(name)
            expect(rows.get_by_role("link").nth(i)).to_have_attribute("href", f"#/downloads/{href}")
        expect(rows.get_by_role("link", name=re.compile("^Languages")).get_by_text("1", exact=True)).to_be_visible()
        screen.locator("main").evaluate("m => Promise.all(m.getAnimations().map(a => a.finished))")
        assert_accessible(screen)
        rows.get_by_role("link", name="Upgrades").click()
        expect(screen.get_by_role("heading", name="Upgrades", level=1)).to_be_visible()
        expect(nav(screen).locator('[aria-current="page"]')).to_have_accessible_name("Downloads")

    place(screen, "Settings").click()
    main = screen.get_by_role("navigation", name="Settings sections")
    expect(main.get_by_role("link")).to_have_count(15)
    expect(main.get_by_role("link", name=re.compile(r"^Languages\b")).get_by_text("1", exact=True)).to_be_visible()

    main.get_by_role("link", name=re.compile(r"^Services\b")).click()
    expect(screen.get_by_role("heading", name="Services", exact=True)).to_be_visible()
    devices = screen.get_by_role("navigation", name="More services").get_by_role("link", name="Devices")
    expect(devices).to_be_hidden() if wide(screen) else expect(devices).to_have_attribute("href", "#/services/devices")

    for part, name, href, shows in [
        ("Connections", "Tools and Log", "downloader", ""),
        ("Automation", "Notifications", "notifications", ""),
        ("Maintenance", "Automatic Backups", "backups", "Every 1 Day"),
    ]:
        main.get_by_role("link", name=re.compile(rf"^{part}\b")).click()
        row = screen.get_by_role("main").get_by_role("link", name=re.compile(rf"^{name}\b"))
        expect(row).to_have_attribute("href", f"#/settings/{href}")
        expect(row).to_have_text(re.compile(rf"^\s*{name}\s*{shows}\s*$"))
        screen.locator("main").evaluate("m => Promise.all(m.getAnimations().map(a => a.finished))")
        assert_accessible(screen)
    main.get_by_role("link", name=re.compile(r"^Audio preferences\b")).click()
    expect(screen.get_by_role("heading", name="Audio preferences", level=1)).to_be_visible()
    expect(nav(screen).locator('[aria-current="page"]')).to_have_accessible_name("Settings, 1 needs you")
    main.get_by_role("link", name=re.compile(r"^Download Profiles\b")).click()
    expect(screen.get_by_role("heading", name="Download Profiles", level=1)).to_be_visible()
    expect(nav(screen).locator('[aria-current="page"]')).to_have_accessible_name("Settings, 1 needs you")
    expect(screen).to_have_url(re.compile(r"#/settings/profiles$"))


TITLES = {  # a search result: its name, its Library key, its path and its own back link
    "series": ("Harbor Lights", "900001", "/series", "TV Shows"),
    "movie": ("The Long Harbor", "700001", "/movies", "Back to Movies"),
    "ep": ("Episode 15", "900001:1015:Harbor 15", "/series", "Back to Harbor Lights"),
}


EPISODES = re.compile(r"/api/series/1/episodes(\?.*)?$")  # of Harbor Lights


def harbor(downstream, tmp_path, page: Page, monkeypatch, *, seasons: int = 1, managed: bool = True) -> list[Route]:
    """Signed in at Home, with more titles named Harbor than the search dialog shows at once and more episodes of Harbor
    Lights than its page does. Each request for those episodes is held until episodes_arrive()."""
    config = with_radarr(tmp_path)
    if not managed:
        del config["series"][900001]
    server = downstream(config)
    show = server.web.series_entry(series(1))
    more = range(50, 70)
    shows = [show, *(dict(show, id=i, tvdbId=900000 + i, title=f"Harbor {i}") for i in more)]
    monkeypatch.setattr(server.web, "sonarr_series", lambda: shows)
    server.sonarr.radarr = [FILM, *(dict(FILM, id=i, tmdbId=700000 + i, title=f"Harbor {i}") for i in more)]
    for n in range(6, 30):
        airing(server.sonarr, 1, n, n)
    if seasons == 2:
        airing(server.sonarr, 1, 99, 99)
        server.sonarr.added[-1]["seasonNumber"] = 2
    held: list[Route] = []
    page.route(EPISODES, lambda route: held.append(route))
    server.log_in(page)
    page.goto(f"{server.url}/#/")
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    return held


def episodes_arrive(page: Page, held: list[Route], shown: str = '[data-ep-link="1001"]') -> None:
    until(page, lambda: held)
    while held:
        held.pop().continue_()
    expect(page.locator(shown)).to_be_visible()


def click_scrolled_to(link: Locator, scroller: str) -> int:
    """Scrolls down to the link and clicks it: returns how far scroller was as the click landed, as a click may scroll."""
    landed = link.evaluate_handle(
        """(el, scroller) => {
            const landed = {};
            el.scrollIntoView({block: "center"});
            el.addEventListener("click", () => {
                landed.top = document.querySelector(scroller).scrollTop;
            }, {once: true});
            return landed;
        }""",
        scroller,
    )
    link.click()
    top = landed.json_value()["top"]
    assert top > 0
    return top


def open_from_search(page: Page, kind: str) -> int:
    """Opens the title from Search everything, scrolled down to it: returns how far."""
    title, key, _, _ = TITLES[kind]
    page.get_by_role("button", name="Search everything").click()
    dialog = page.get_by_role("dialog", name="Search everything")
    search = dialog.get_by_role("searchbox")
    expect(search).to_be_focused()  # WebKit can lose what is typed before this
    search.fill("Harbor")
    top = click_scrolled_to(dialog.locator(f'[data-gs-item="{kind}:{key}"]'), ".gs-body")
    expect(page.get_by_role("main").get_by_role("heading", name=title, exact=True)).to_be_visible()
    expect(dialog).to_have_count(0)
    return top


def expect_search_restored(page: Page, kind: str, top: int) -> None:
    dialog = page.get_by_role("dialog", name="Search everything")
    expect(dialog.get_by_role("searchbox")).to_have_value("Harbor")
    result = dialog.locator(f'[data-gs-item="{kind}:{TITLES[kind][1]}"]')
    expect(result).to_be_focused()
    expect(result).to_be_in_viewport()
    expect(dialog.locator(".gs-body")).to_have_js_property("scrollTop", top)


def back(page: Page, name: str) -> None:
    page.get_by_role("main").get_by_role("link", name=name, exact=True).click()


@pytest.mark.parametrize(
    "kind, loaded, origin",
    [("series", True, "Home"), ("series", False, "Home"), ("series", True, "Schedule"), ("movie", True, "Home")],
    ids=["series", "series-before-its-episodes", "series-from-schedule", "movie"],
)
def test_back_from_a_search_result_restores_the_search_where_it_was_opened(
    downstream, tmp_path, screen, monkeypatch, kind, loaded, origin
):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    place(screen, origin).click()
    expect(screen.get_by_role("heading", name=origin, exact=True)).to_be_visible()
    top = open_from_search(screen, kind)
    if kind == "series" and loaded:
        episodes_arrive(screen, held)
    back(screen, TITLES[kind][3])
    expect(screen).to_have_url(re.compile(r"#/$" if origin == "Home" else r"#/schedule$"))
    expect_search_restored(screen, kind, top)


@pytest.mark.parametrize("returned", [False, True], ids=["first-search", "after-back"])
def test_editing_a_scrolled_search_starts_again_at_the_top(downstream, tmp_path, screen, monkeypatch, returned):
    harbor(downstream, tmp_path, screen, monkeypatch)
    if returned:
        top = open_from_search(screen, "movie")
        back(screen, TITLES["movie"][3])
        expect_search_restored(screen, "movie", top)
    else:
        screen.get_by_role("button", name="Search everything").click()
    dialog = screen.get_by_role("dialog", name="Search everything")
    search, results = dialog.get_by_role("searchbox"), dialog.locator(".gs-body")
    if not returned:
        expect(search).to_be_focused()
        search.fill("Harbor")
        dialog.locator('[data-gs-item="series:900001"]').scroll_into_view_if_needed()
        expect(results).not_to_have_js_property("scrollTop", 0)
    search.fill("Harb")
    expect(results).to_have_js_property("scrollTop", 0)
    expect(search).to_be_focused()


def test_back_from_an_episode_then_its_series_restores_the_episode_then_the_search(
    downstream, tmp_path, screen, monkeypatch
):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    top = open_from_search(screen, "series")
    episodes_arrive(screen, held)
    scroll = screen.locator(".scroll")
    # Otherwise the browser moves the list itself when something above it loads late.
    scroll.evaluate("el => { el.style.overflowAnchor = 'none'; }")
    episode = screen.locator('[data-ep-link="1015"]')
    offset = click_scrolled_to(episode, ".scroll")
    episodes_arrive(screen, held, 'h1:text-is("Episode 15")')
    back(screen, "Back to Harbor Lights")
    expect(screen).to_have_url(re.compile(r"#/series/900001$"))
    episodes_arrive(screen, held)
    expect(episode).to_be_focused()
    expect(scroll).to_have_js_property("scrollTop", offset)
    back(screen, "TV Shows")
    expect(screen).to_have_url(re.compile(r"#/$"))
    expect_search_restored(screen, "series", top)


def test_back_from_a_series_opened_in_the_library_opens_no_search(downstream, tmp_path, screen, monkeypatch):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    place(screen, "Library").click()
    screen.locator('[data-item-key="900001"] .lib-open').click()
    episodes_arrive(screen, held)
    back(screen, "TV Shows")
    expect(screen).to_have_url(re.compile(r"#/series$"))
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(screen.get_by_role("dialog")).to_have_count(0)


@pytest.mark.parametrize(
    "kind, loaded",
    [("series", True), ("series", False), ("movie", True)],
    ids=["series", "series-before-its-episodes", "movie"],
)
def test_leaving_a_search_result_by_the_navigation_forgets_the_search(
    downstream, tmp_path, screen, monkeypatch, kind, loaded
):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    open_from_search(screen, kind)
    if kind == "series" and loaded:
        episodes_arrive(screen, held)
    title, key, library, link = TITLES[kind]
    place(screen, "Library").click()
    screen.locator(f'[data-item-key="{key}"] .lib-open').click()
    expect(screen.get_by_role("main").get_by_role("heading", name=title, exact=True)).to_be_visible()
    back(screen, link)
    expect(screen).to_have_url(re.compile(rf"#{library}$"))
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(screen.get_by_role("dialog")).to_have_count(0)


def redrawn(page: Page) -> None:
    """Two frames have been drawn, so whatever a screen does as it opens has been done."""
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def open_harbor_lights(page: Page, held: list[Route]) -> None:
    place(page, "Library").click()
    page.locator('[data-item-key="900001"] .lib-open').click()
    episodes_arrive(page, held, ".season-tabs")
    # Otherwise the browser moves the list itself when something above it loads late.
    page.locator(".scroll").evaluate("el => { el.style.overflowAnchor = 'none'; }")


def open_episode(page: Page, held: list[Route], number: int = 15) -> int:
    """Opens the episode from its series page, scrolled down to it: returns how far."""
    offset = click_scrolled_to(page.locator(f'[data-ep-link="{1000 + number}"]'), ".scroll")
    episodes_arrive(page, held, f'h1:text-is("Episode {number}")')
    return offset


def back_to_harbor_lights(page: Page, held: list[Route]) -> None:
    """Back on the series page, its episodes still to arrive."""
    back(page, "Back to Harbor Lights")
    expect(page).to_have_url(re.compile(r"#/series/900001$"))
    until(page, lambda: held)
    redrawn(page)


@pytest.mark.parametrize("season", [1, 2], ids=["latest-season", "earlier-season"])
@pytest.mark.parametrize("late", [False, True], ids=["at-once", "late"])
def test_back_from_an_episode_returns_to_it_on_the_series_page(downstream, tmp_path, screen, monkeypatch, late, season):
    held = harbor(downstream, tmp_path, screen, monkeypatch, seasons=season)
    open_harbor_lights(screen, held)
    if season == 2:  # the page opens at its latest season
        screen.get_by_role("button", name="Season 1", exact=True).click()
    offset = open_episode(screen, held)
    if late:
        back_to_harbor_lights(screen, held)
        episodes_arrive(screen, held, '[data-ep-link="1015"]')
    else:
        screen.unroute(EPISODES)
        back(screen, "Back to Harbor Lights")
    expect(screen.locator('[data-ep-link="1015"]')).to_be_focused()
    expect(screen.locator(".scroll")).to_have_js_property("scrollTop", offset)
    back(screen, "TV Shows")
    expect(screen).to_have_url(re.compile(r"#/series$"))
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(screen.get_by_role("dialog")).to_have_count(0)


def expect_first_episode_in_view(screen: Page, offset: int) -> None:
    expect(screen.locator(".scroll")).to_have_js_property("scrollTop", offset)
    focused = screen.locator("[data-ep-link]:focus")
    expect(focused).to_have_count(1)
    expect(focused).to_be_in_viewport(ratio=1)
    assert focused.evaluate("""el => {
        const links = [...document.querySelectorAll("[data-ep-link]")];
        const above = links[links.indexOf(el) - 1].getBoundingClientRect();
        const toolbar = document.querySelector('[role="toolbar"][aria-label="Episode selection"]');
        const edge = toolbar.getBoundingClientRect().bottom;
        return above.top < edge && el.getBoundingClientRect().top >= edge;
    }""")  # the first one in view


def test_back_to_an_episode_that_is_gone_keeps_the_place_and_a_focus(downstream, tmp_path, screen, monkeypatch):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    open_harbor_lights(screen, held)
    expect(series_action(screen, "Check for Upgrades")).to_be_visible()
    screen.keyboard.press("Escape")
    # A click during the transition can scroll episode 15 to the bottom, leaving even episode 1 fully visible.
    screen.wait_for_function(SETTLED)
    offset = open_episode(screen, held)
    upgrades = hold(screen, r"/api/upgrades\?tvdb=900001")
    services = hold(screen, r"/api/series/900001/availability\?cached=1")
    back_to_harbor_lights(screen, held)
    route = held.pop()
    answer = route.fetch()
    route.fulfill(response=answer, json=[episode for episode in answer.json() if episode["id"] != 1015])
    expect(screen.locator('[data-ep-link="1014"]')).to_be_visible()
    expect_first_episode_in_view(screen, offset)

    until(screen, lambda: upgrades and services)
    upgrades.pop().continue_()
    expect(screen.locator("[data-upcheck]")).to_be_attached()
    redrawn(screen)
    expect_first_episode_in_view(screen, offset)

    services.pop().fulfill(json={"services": [{"service": "STAN", "status": "found"}]})
    expect(screen.get_by_role("button", name="Refresh Stan")).to_be_enabled()
    redrawn(screen)
    expect_first_episode_in_view(screen, offset)
    expect(series_action(screen, "Check for Upgrades")).to_be_visible()


@pytest.mark.parametrize("both_visits", [False, True], ids=["new-services", "same-services"])
def test_back_to_a_deleted_early_episode_keeps_the_first_link_in_view(
    downstream, tmp_path, screen, monkeypatch, both_visits
):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    listings = [
        {
            "service": tag,
            "status": "found",
            "url": f"https://example.invalid/{tag}/harbor-lights",
            "eligibility": "needs_confirmation",
            "seasons": {
                "1": {"quality": {"video": "1080p"}, "verified": {"S01E01": "1080p"}},
                "2": {"quality": {"video": "2160p"}, "verified": {"S02E01": "2160p"}},
            },
        }
        for tag in ("STAN", "DSNP", "BINGE", "HAYU", "SBS")
    ]
    services = hold(screen, r"/api/series/900001/availability\?cached=1")
    refresh = screen.get_by_role("button", name="Refresh Stan")
    open_harbor_lights(screen, held)
    until(screen, lambda: services)
    services.pop().fulfill(json={"services": listings if both_visits else []})
    if both_visits:
        expect(refresh).to_be_enabled()
    expect(series_action(screen, "Check for Upgrades")).to_be_visible()
    screen.keyboard.press("Escape")
    screen.wait_for_function(SETTLED)
    offset = open_episode(screen, held, 2)
    back_to_harbor_lights(screen, held)
    route = held.pop()
    answer = route.fetch()
    route.fulfill(response=answer, json=[ep for ep in answer.json() if ep["id"] != 1002])
    first = screen.locator('[data-ep-link="1001"]')
    expect(first).to_be_visible()
    redrawn(screen)
    until(screen, lambda: services)
    services.pop().fulfill(json={"services": listings})
    expect(refresh).to_be_enabled()
    redrawn(screen)
    expect(first).to_be_focused()
    expect(first).to_be_in_viewport(ratio=1)
    if both_visits:
        expect(screen.locator(".scroll")).to_have_js_property("scrollTop", offset)
    else:
        # Reveal just enough to clear the space reserved for the bottom bar, allowing for pixel rounding.
        assert first.evaluate("""el => {
            const scroll = el.closest(".scroll");
            const edge = scroll.getBoundingClientRect().bottom - parseFloat(getComputedStyle(scroll).scrollPaddingBottom);
            return Math.abs(el.getBoundingClientRect().bottom - edge) <= 1;
        }""")


@pytest.mark.parametrize(
    "arrival, moved_on",
    [("held", False), ("held", True), ("cached", False), ("refetched", False)],
    ids=["at-episode", "tabbed-away", "cached", "refetched"],
)
def test_late_services_keep_the_returned_episode_in_view_until_you_move_on(
    downstream, tmp_path, screen, monkeypatch, arrival, moved_on
):
    if arrival == "refetched":
        screen.add_init_script(WIRE)
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    open_harbor_lights(screen, held)
    expect(series_action(screen, "Check for Upgrades")).to_be_visible()
    screen.keyboard.press("Escape")
    screen.wait_for_function(SETTLED)
    open_episode(screen, held)
    services = hold(screen, r"/api/series/900001/availability\?cached=1")
    if arrival == "cached":
        episodes = screen.request.get(f"{screen.url.split('#')[0]}api/series/1/episodes").json()
        screen.route(EPISODES, lambda route: route.fulfill(json=episodes))
        back(screen, "Back to Harbor Lights")
    else:
        back_to_harbor_lights(screen, held)
        episodes_arrive(screen, held)
    episode = screen.locator('[data-ep-link="1015"]')
    expect(episode).to_be_focused()
    expect(episode).to_be_in_viewport(ratio=1)
    if arrival == "refetched":
        screen.evaluate(SAY, [RUNNING])
        expect(screen.locator("[data-floating-progress]")).to_be_visible()
        screen.evaluate(SAY, [])
        until(screen, lambda: held)
        route = held.pop()
        answer = route.fetch()
        refreshed = [dict(ep, title="Revised") if ep["id"] == 1015 else ep for ep in answer.json()]
        route.fulfill(response=answer, json=refreshed)
        expect(episode).to_contain_text("Revised")
    if moved_on:
        screen.keyboard.press(tab_key(screen))
        expect(episode).not_to_be_focused()
        before = screen.evaluate_handle("document.activeElement")
        offset = screen.locator(".scroll").evaluate("el => el.scrollTop")
    until(screen, lambda: services)
    tags = ["STAN", "DSNP", "BINGE", "HAYU", "SBS"]
    services.pop().fulfill(json={"services": [{"service": tag, "status": "found"} for tag in tags]})
    expect(screen.get_by_role("button", name="Refresh Stan")).to_be_enabled()
    redrawn(screen)
    if moved_on:
        assert before.evaluate("el => el === document.activeElement")
        expect(screen.locator(".scroll")).to_have_js_property("scrollTop", offset)
    else:
        expect(episode).to_be_focused()
        expect(episode).to_be_in_viewport(ratio=1)


@pytest.mark.parametrize("observer", [True, False], ids=["resize-observer", "no-resize-observer"])
def test_episodes_that_fail_to_load_keep_the_place_for_the_next_try(
    downstream, tmp_path, screen, monkeypatch, observer
):
    if not observer:
        screen.add_init_script("delete window.ResizeObserver")
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    open_harbor_lights(screen, held)
    offset = open_episode(screen, held)
    back_to_harbor_lights(screen, held)
    held.pop().fulfill(status=502, body="Sonarr did not answer")
    again = screen.locator("#episodes").get_by_role("button", name="Try Again")
    expect(again).to_be_visible()
    expect(screen.get_by_role("heading", name="Harbor Lights", exact=True)).to_be_focused()
    again.click()
    episodes_arrive(screen, held, '[data-ep-link="1015"]')
    expect(screen.locator('[data-ep-link="1015"]')).to_be_focused()
    expect(screen.locator(".scroll")).to_have_js_property("scrollTop", offset)


@pytest.mark.parametrize("act", ["scrolls", "types", "taps", "opens", "touches", "clicks-only"])
def test_late_episodes_leave_a_person_who_has_moved_on_alone(downstream, tmp_path, screen, monkeypatch, act):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    open_harbor_lights(screen, held)
    open_episode(screen, held)
    back_to_harbor_lights(screen, held)
    scroll = screen.locator(".scroll")
    if act == "scrolls":
        scroll.hover()
        screen.mouse.wheel(0, 5)
    elif act == "types":
        screen.keyboard.press(tab_key(screen))
    elif act == "taps":
        screen.get_by_role("heading", name="Harbor Lights", exact=True).click()
    elif act == "touches":  # a phone scrolls with no press and no wheel
        scroll.dispatch_event("touchstart")
    elif act == "clicks-only":  # as a screen reader can
        screen.get_by_role("main").get_by_role("link", name="TV Shows", exact=True).focus()
        screen.get_by_role("heading", name="Harbor Lights", exact=True).dispatch_event("click")
    else:
        screen.get_by_role("button", name="Search everything").click()
        expect(screen.get_by_role("dialog", name="Search everything")).to_be_visible()
    redrawn(screen)
    scroll.evaluate("el => { window.focusBefore = document.activeElement; window.topBefore = el.scrollTop; }")
    episodes_arrive(screen, held)
    redrawn(screen)
    assert screen.evaluate("document.activeElement === window.focusBefore")
    assert scroll.evaluate("el => el.scrollTop <= window.topBefore")  # WebKit itself goes back to 0 as the page grows


def test_a_series_opened_again_from_the_library_starts_at_its_top(downstream, tmp_path, screen, monkeypatch):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    open_harbor_lights(screen, held)
    open_episode(screen, held)
    back(screen, "Back to Harbor Lights")  # then away again before the episodes arrive
    back(screen, "TV Shows")
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    held.clear()
    open_harbor_lights(screen, held)
    redrawn(screen)
    expect(screen.get_by_role("heading", name="Harbor Lights", exact=True)).to_be_focused()
    expect(screen.locator(".scroll")).to_have_js_property("scrollTop", 0)


def test_back_from_an_episode_shows_it_in_a_window_of_another_size(downstream, tmp_path, screen, monkeypatch):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    open_harbor_lights(screen, held)
    open_episode(screen, held, 28)
    screen.set_viewport_size({"width": 390 if wide(screen) else 1280, "height": 500})
    back_to_harbor_lights(screen, held)
    episodes_arrive(screen, held, '[data-ep-link="1028"]')
    expect(screen.locator('[data-ep-link="1028"]')).to_be_focused()
    expect(screen.locator('[data-ep-link="1028"]')).to_be_in_viewport(ratio=1)


def test_search_finds_calendar_and_missing_episodes_once_on_each_open(downstream, tmp_path, screen):
    server = downstream(with_radarr(tmp_path))
    airing(server.sonarr, 1, 6, 1)
    airing(server.sonarr, 1, 7, -1)
    server.log_in(screen)
    screen.goto(f"{server.url}/#/movies")
    dialog = screen.get_by_role("dialog", name="Search everything")
    search = dialog.get_by_role("searchbox")
    calendar = []
    missing = []
    screen.on("response", lambda r: calendar.append(r.status) if "/api/calendar" in r.url else None)
    screen.on("request", lambda r: missing.append(r) if r.url.endswith("/api/missing") else None)

    for _ in range(2):
        screen.get_by_role("button", name="Search everything").click()
        expect(search).to_be_focused()
        search.fill("Harbor Lights")
        for number in (3, 6, 7):
            episode = dialog.locator(f'a[href="#/series/900001/episodes/100{number}"]')
            expect(episode).to_have_count(1)
            expect(episode).to_contain_text(f"Harbor Lights · S01E0{number}")
        overlap = dialog.locator('a[href="#/series/900001/episodes/1007"]')
        expect(overlap.get_by_role("img", name="Apple TV+")).to_be_visible()
        for number in (3, 6):
            for term in (f"S01E0{number}", f"Episode {number}"):
                search.fill(term)
                expect(dialog.locator(f'a[href="#/series/900001/episodes/100{number}"]')).to_be_visible()
                expect(overlap).to_have_count(0)
        expect(dialog.get_by_role("status")).to_have_count(0)
        screen.evaluate("window.dispatchEvent(new Event('visibilitychange'))")
        redrawn(screen)
        dialog.get_by_role("button", name="Close").click()
    assert calendar == [200]
    assert len(missing) == 2


@pytest.mark.browser_context_args(has_touch=True, device_scale_factor=3, is_mobile=True)
@pytest.mark.parametrize("width", [320, 375, 390])
@pytest.mark.parametrize("incomplete", [False, True], ids=["complete", "incomplete"])
def test_global_search_keeps_controls_inside_narrow_dialog(downstream, tmp_path, page, width, incomplete):
    server = downstream(with_radarr(tmp_path))
    server.sonarr.radarr = [FILM]
    server.log_in(page)
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(f"{server.url}/#/series")
    if incomplete:
        page.route("**/api/missing", lambda route: route.fulfill(json={"items": [], "incomplete": True}))

    page.get_by_role("button", name="Search everything").tap()
    dialog = page.get_by_role("dialog", name="Search everything")
    search = dialog.get_by_role("searchbox")
    clear = dialog.get_by_role("button", name="Clear search")
    close = dialog.get_by_role("button", name="Close")
    expect(search).to_be_focused()
    search.press_sequentially("Harbor")
    expect(dialog.get_by_role("link", name=re.compile("^Harbor Lights"))).to_be_visible()
    expect(dialog.get_by_role("link", name="The Long Harbor")).to_be_visible()
    expect(dialog.get_by_role("status")).to_have_count(int(incomplete))

    def assert_controls_fit() -> None:
        assert dialog.evaluate("d => d.scrollWidth - d.clientWidth") == 0
        expect(dialog).to_be_in_viewport(ratio=1)
        expect(close).to_be_in_viewport(ratio=1)

    assert_controls_fit()
    expect(clear).to_be_in_viewport(ratio=1)
    search.fill("x" * 200)
    expect(search).to_have_value("x" * 200)
    assert_controls_fit()
    expect(clear).to_be_in_viewport(ratio=1)
    page.keyboard.press(tab_key(page))
    expect(clear).to_be_focused()
    page.keyboard.press("Enter")
    expect(search).to_have_value("")
    expect(search).to_be_focused()
    expect(clear).to_have_count(0)
    assert_controls_fit()
    page.keyboard.press(tab_key(page))
    expect(close).to_be_focused()
    page.keyboard.press("Enter")
    expect(dialog).to_have_count(0)


@pytest.mark.parametrize("source", ["calendar", "missing", "movies", "incomplete"])
def test_search_warns_about_incomplete_results_and_keeps_matches(downstream, tmp_path, page, source):
    server = downstream(with_radarr(tmp_path))
    server.sonarr.radarr = [FILM]
    airing(server.sonarr, 1, 6, 1)
    server.log_in(page)
    page.goto(f"{server.url}/#/downloads")
    if source == "incomplete":
        page.route("**/api/missing", lambda route: route.fulfill(json={"items": [], "incomplete": True}))
    else:
        page.route(
            re.compile(rf"/api/{source}(\?.*)?$"),
            lambda route: route.fulfill(
                status=502, content_type="text/plain", body="DownStream could not load the list."
            ),
        )
    page.get_by_role("button", name="Search everything").click()
    dialog = page.get_by_role("dialog", name="Search everything")
    search = dialog.get_by_role("searchbox")
    expect(search).to_be_focused()
    search.fill("Harbor")
    expect(dialog.locator('a[href="#/series/900001"]')).to_be_visible()
    if source != "movies":
        expect(dialog.get_by_role("link", name=re.compile("The Long Harbor"))).to_be_visible()
    warning = dialog.get_by_role("status")
    expect(warning).to_contain_text("Results are incomplete")
    expect(warning).to_contain_text("Sonarr" if source == "incomplete" else "DownStream could not load the list.")
    number = 3 if source == "calendar" else 6
    search.fill(f"Episode {number}")
    expect(dialog.locator(f'a[href="#/series/900001/episodes/100{number}"]')).to_be_visible()
    expect(dialog.locator('a[href="#/series/900001"]')).to_have_count(0)


def test_search_reports_each_failure_once(downstream, tmp_path, page):
    server = downstream(with_radarr(tmp_path))
    server.log_in(page)
    page.goto(f"{server.url}/#/downloads")
    sonarr = "Sonarr did not answer. Check that it is running, then try again."
    page.route(
        re.compile(r"/api/(calendar|missing)(\?.*)?$"),
        lambda route: route.fulfill(status=502, content_type="text/plain", body=sonarr),
    )
    movies = hold(page, "/api/movies")
    with page.expect_response("**/api/missing"), page.expect_response("**/api/calendar?*"):
        page.get_by_role("button", name="Search everything").click()
    warning = page.get_by_role("dialog", name="Search everything").get_by_role("status")
    expect(warning).to_contain_text(sonarr)
    until(page, lambda: movies)
    movies.pop().fulfill(status=502, content_type="text/plain", body="Radarr did not answer.")
    expect(warning).to_contain_text("Radarr did not answer.")
    assert warning.inner_text().count(sonarr) == 1


def test_reopening_search_keeps_missing_episodes_if_the_refresh_fails(downstream, tmp_path, page):
    server = downstream(configured(tmp_path))
    server.log_in(page)
    page.goto(f"{server.url}/#/series")
    opener = page.get_by_role("button", name="Search everything")
    dialog = page.get_by_role("dialog", name="Search everything")
    search = dialog.get_by_role("searchbox")
    episode = dialog.locator('a[href="#/series/900001/episodes/1003"]')
    opener.click()
    expect(search).to_be_focused()
    search.fill("S01E03")
    expect(episode).to_be_visible()
    dialog.get_by_role("button", name="Close").click()
    page.route("**/api/missing", lambda route: route.fulfill(status=502))
    opener.click()
    expect(search).to_be_focused()
    search.fill("S01E03")
    expect(dialog.get_by_role("status")).to_contain_text("Results are incomplete")
    expect(episode).to_be_visible()
    dialog.get_by_role("button", name="Close").click()
    pending = hold(page, "/api/missing")
    opener.click()
    expect(search).to_be_focused()
    search.fill("S01E03")
    until(page, lambda: pending)
    expect(dialog.get_by_role("status")).to_have_count(0)
    pending.pop().continue_()
    expect(episode).to_be_visible()


def found_episodes(*numbers: int) -> dict:
    """The answer Search everything finds episodes in, for these of Harbor Lights."""
    return {"items": [{"tvdbId": 900001, "episodeId": 1000 + n, "title": f"Harbor {n}"} for n in numbers]}


def answer_missing(page: Page, *numbers: int) -> None:
    page.route(re.compile(r"/api/missing$"), lambda route: route.fulfill(json=found_episodes(*numbers)))


def hold(page: Page, path: str) -> list[Route]:
    held: list[Route] = []
    page.route(re.compile(rf"{path}$"), lambda route: held.append(route))
    return held


def missing_arrive(page: Page, held: list[Route], *numbers: int) -> None:
    """Answers the search, and the Home page under it, which asks for the same."""
    until(page, lambda: held)
    redrawn(page)
    answer_missing(page, *numbers)
    while held:
        held.pop().fulfill(json=found_episodes(*numbers))


def test_a_late_title_change_keeps_the_episode_result_focused(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    airing(server.sonarr, 1, 15, -1)
    server.log_in(screen)
    screen.goto(f"{server.url}/#/series")
    late = hold(screen, "/api/missing")
    screen.get_by_role("button", name="Search everything").click()
    dialog = screen.get_by_role("dialog", name="Search everything")
    search = dialog.get_by_role("searchbox")
    expect(search).to_be_focused()
    search.fill("Harbor")
    episode = dialog.locator('a[href="#/series/900001/episodes/1015"]')
    expect(episode).to_contain_text("Episode 15")
    episode.focus()
    expect(episode).to_be_focused()
    missing_arrive(screen, late, 15)
    expect(episode).to_contain_text("Harbor 15")
    expect(episode).to_be_focused()


@pytest.mark.parametrize("kind", ["series", "ep"])
def test_back_from_available_services_restores_the_search(downstream, tmp_path, screen, monkeypatch, kind):
    """For a series DownStream doesn't manage, an episode's page links to the services on its series page."""
    held = harbor(downstream, tmp_path, screen, monkeypatch, managed=False)
    answer_missing(screen, *range(6, 16))
    if kind == "series":
        top = open_from_search(screen, kind)
        episodes_arrive(screen, held)
        open_episode(screen, held)
        screen.unroute(EPISODES)
    else:
        screen.unroute(EPISODES)
        top = open_from_search(screen, kind)
    screen.get_by_role("link", name="Available Services", exact=True).click()
    expect(screen).to_have_url(re.compile(r"#/series/900001/setup$"))
    expect(screen.locator('[data-ep-link="1015"]')).to_be_visible()
    redrawn(screen)
    expect(screen.get_by_role("heading", name="Available Services", exact=True)).to_be_focused()
    back(screen, "TV Shows")
    expect(screen).to_have_url(re.compile(r"#/$"))
    expect_search_restored(screen, kind, top)


@pytest.mark.parametrize(
    "episodes, origin",
    [([15], "#/series/900001"), ([15, 14, 15], "#/series/900001/episodes/1014")],
    ids=["new-episode", "same-episode-again"],
)
def test_back_from_available_services_restores_the_latest_search(
    downstream, tmp_path, screen, monkeypatch, episodes, origin
):
    harbor(downstream, tmp_path, screen, monkeypatch, managed=False)
    screen.unroute(EPISODES)
    answer_missing(screen, *range(6, 16))
    open_from_search(screen, "series")
    dialog = screen.get_by_role("dialog", name="Search everything")
    search = dialog.get_by_role("searchbox")
    for number in episodes:
        screen.get_by_role("button", name="Search everything").click()
        expect(search).to_be_focused()
        search.fill(f"Harbor {number}")
        dialog.locator(f'a[href="#/series/900001/episodes/{1000 + number}"]').click()
        expect(screen.get_by_role("heading", name=f"Episode {number}", exact=True)).to_be_visible()

    back(screen, "Available Services")
    back(screen, "TV Shows")
    expect(search).to_have_value("Harbor 15")
    expect(dialog.locator('a[href="#/series/900001/episodes/1015"]')).to_be_focused()
    expect(screen).to_have_url(re.compile(f"{origin}$"))


def test_a_new_search_keeps_the_episode_selected_on_the_series_page(downstream, tmp_path, screen, monkeypatch):
    harbor(downstream, tmp_path, screen, monkeypatch, managed=False)
    screen.unroute(EPISODES)
    answer_missing(screen, *range(6, 16))
    open_from_search(screen, "series")
    episode = screen.locator('[data-ep-link="1014"]')
    episode.click()
    expect(screen.get_by_role("heading", name="Episode 14", exact=True)).to_be_visible()
    top = open_from_search(screen, "ep")
    back(screen, "Available Services")
    back(screen, "TV Shows")
    expect(screen).to_have_url(re.compile(r"#/series/900001/episodes/1014$"))
    expect_search_restored(screen, "ep", top)
    screen.keyboard.press("Escape")
    back(screen, "Back to Harbor Lights")
    expect(episode).to_be_focused()


def test_back_from_the_series_reopens_the_previous_search_after_the_latest_one(
    downstream, tmp_path, screen, monkeypatch
):
    harbor(downstream, tmp_path, screen, monkeypatch, managed=False)
    screen.unroute(EPISODES)
    answer_missing(screen, *range(6, 16))
    first_top = open_from_search(screen, "series")

    screen.get_by_role("button", name="Search everything").click()
    dialog = screen.get_by_role("dialog", name="Search everything")
    search = dialog.get_by_role("searchbox")
    expect(search).to_be_focused()
    search.fill("Harbor 15")
    episode = dialog.locator('a[href="#/series/900001/episodes/1015"]')
    episode.click()
    expect(screen.get_by_role("heading", name="Episode 15", exact=True)).to_be_visible()

    back(screen, "Back to Harbor Lights")
    expect(screen).to_have_url(re.compile(r"#/series/900001$"))
    expect(search).to_have_value("Harbor 15")
    expect(episode).to_be_focused()
    screen.keyboard.press("Escape")
    back(screen, "TV Shows")
    expect(screen).to_have_url(re.compile(r"#/$"))
    expect_search_restored(screen, "series", first_top)


@pytest.mark.parametrize("change", ["title", "proxy-user"])
def test_earlier_searches_are_forgotten_when_the_title_or_user_changes(
    downstream, tmp_path, screen, monkeypatch, change
):
    session = {"configured": True, "logged_in": True, "proxy_user": "alice"}
    if change == "proxy-user":
        screen.route("**/api/session", lambda route: route.fulfill(json=session))
    harbor(downstream, tmp_path, screen, monkeypatch, managed=False)
    screen.unroute(EPISODES)
    answer_missing(screen, *range(6, 16))
    open_from_search(screen, "series")
    open_from_search(screen, "ep")

    if change == "title":
        go(screen, "#/movies/700001")
        expect(screen.get_by_role("heading", name="The Long Harbor", exact=True)).to_be_visible()
    else:
        session["proxy_user"] = "bob"
        screen.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        screen.wait_for_function("() => sessionStorage.getItem('ds:session:id')?.includes('bob')")

    go(screen, "#/series/900001")
    expect(screen.get_by_role("heading", name="Harbor Lights", exact=True)).to_be_visible()
    top = open_from_search(screen, "ep")
    back(screen, "Back to Harbor Lights")
    expect(screen).to_have_url(re.compile(r"#/series/900001$"))
    expect_search_restored(screen, "ep", top)
    screen.keyboard.press("Escape")
    back(screen, "TV Shows")
    expect(screen).to_have_url(re.compile(r"#/series$"))
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(screen.get_by_role("dialog")).to_have_count(0)


def test_back_from_an_episode_reopened_on_its_series_returns_there_before_search(
    downstream, tmp_path, screen, monkeypatch
):
    harbor(downstream, tmp_path, screen, monkeypatch, managed=False)
    screen.unroute(EPISODES)
    answer_missing(screen, *range(6, 16))
    top = open_from_search(screen, "ep")
    back(screen, "Available Services")
    screen.locator('[data-ep-link="1015"]').click()
    back(screen, "Back to Harbor Lights")
    expect(screen).to_have_url(re.compile(r"#/series/900001$"))
    expect(screen.get_by_role("dialog")).to_have_count(0)
    back(screen, "TV Shows")
    expect(screen).to_have_url(re.compile(r"#/$"))
    expect_search_restored(screen, "ep", top)


def test_a_result_that_arrives_late_is_gone_back_to(downstream, tmp_path, screen, monkeypatch):
    harbor(downstream, tmp_path, screen, monkeypatch)
    screen.unroute(EPISODES)
    answer_missing(screen, *range(6, 30))
    top = open_from_search(screen, "ep")
    late = hold(screen, "/api/missing")
    back(screen, TITLES["ep"][3])
    expect(screen.get_by_role("dialog", name="Search everything").get_by_role("searchbox")).to_be_focused()
    missing_arrive(screen, late, *range(6, 30))
    expect_search_restored(screen, "ep", top)


def test_late_movies_leave_the_series_gone_back_to_in_view(downstream, tmp_path, screen, monkeypatch):
    """At the top of the results, where the browser doesn't hold the place itself as more come in above."""
    late = hold(screen, "/api/movies")
    harbor(downstream, tmp_path, screen, monkeypatch)
    screen.get_by_role("button", name="Search everything").click()
    dialog = screen.get_by_role("dialog", name="Search everything")
    expect(dialog.get_by_role("searchbox")).to_be_focused()
    dialog.get_by_role("searchbox").fill("Harbor")
    result = dialog.locator('[data-gs-item="series:900050"]')
    result.click()
    expect(screen.get_by_role("main").get_by_role("heading", name="Harbor 50", exact=True)).to_be_visible()
    back(screen, "TV Shows")
    expect(result).to_be_focused()
    expect(dialog.locator(".gs-body")).to_have_js_property("scrollTop", 0)
    redrawn(screen)
    while late:
        late.pop().continue_()
    expect(dialog.locator('[data-gs-item="movie:700001"]')).to_be_attached()  # above it
    redrawn(screen)
    expect(result).to_be_focused()
    expect(result).to_be_in_viewport(ratio=0.9)  # all of it, but for a part of a pixel


def test_late_episodes_that_rank_higher_leave_the_one_gone_back_to(downstream, tmp_path, screen, monkeypatch):
    harbor(downstream, tmp_path, screen, monkeypatch)
    screen.unroute(EPISODES)
    answer_missing(screen, 15)
    open_from_search(screen, "ep")
    answer_missing(screen, 15, *range(100, 131))  # more than the 24 shown come before Harbor 15
    back(screen, TITLES["ep"][3])
    expect(screen.locator('[data-gs-item^="ep:900001:1100:"]')).to_be_attached()
    result = screen.locator('[data-gs-item="ep:900001:1015:Harbor 15"]')
    expect(result).to_be_focused()
    expect(result).to_be_in_viewport(ratio=0.9)  # all of it, but for a part of a pixel


@pytest.mark.parametrize("act", ["types", "scrolls", "tabs", "opens"])
def test_late_results_leave_a_person_who_has_moved_on_alone(downstream, tmp_path, screen, monkeypatch, act):
    harbor(downstream, tmp_path, screen, monkeypatch)
    answer_missing(screen, *range(6, 30))
    screen.unroute(EPISODES)
    open_from_search(screen, "ep")
    late = hold(screen, "/api/missing")
    back(screen, TITLES["ep"][3])
    dialog = screen.get_by_role("dialog", name="Search everything")
    expect(dialog.get_by_role("searchbox")).to_be_focused()
    expect(screen).to_have_url(re.compile(r"#/$"))
    until(screen, lambda: late)
    if act == "types":
        dialog.get_by_role("searchbox").fill("Harbo")
    elif act == "scrolls":
        dialog.locator(".gs-body").hover()
        screen.mouse.wheel(0, -400)
    elif act == "tabs":
        screen.keyboard.press(tab_key(screen))
    else:
        dialog.locator('[data-gs-item="movie:700001"]').click()
        expect(screen.get_by_role("main").get_by_role("heading", name="The Long Harbor", exact=True)).to_be_visible()
    redrawn(screen)
    screen.evaluate("""() => {
        window.focusBefore = document.activeElement;
        window.topBefore = document.querySelector(".gs-body")?.scrollTop;
    }""")
    missing_arrive(screen, late, *range(6, 30))
    if act != "opens":
        expect(dialog.locator('[data-gs-item^="ep:"]').first).to_be_attached()
    redrawn(screen)
    assert screen.evaluate("document.activeElement === window.focusBefore")
    assert screen.evaluate("document.querySelector('.gs-body')?.scrollTop === window.topBefore")


@pytest.mark.parametrize("kind, second", [("series", "before"), ("movie", "at-once"), ("ep", "after")])
def test_a_double_click_goes_back_to_the_search_as_one_click_does(
    downstream, tmp_path, screen, monkeypatch, kind, second
):
    """Its second press lands on the page before the search shows, or on the search."""
    harbor(downstream, tmp_path, screen, monkeypatch)
    screen.unroute(EPISODES)
    answer_missing(screen, *range(6, 30))
    top = open_from_search(screen, kind)
    late = hold(screen, "/api/missing")
    link = screen.get_by_role("main").get_by_role("link", name=TITLES[kind][3], exact=True)
    if second == "before":
        link.evaluate("""link => {
            const second = { bubbles: true, cancelable: true, detail: 2 };  // as a browser marks the second press
            link.click();
            setTimeout(() => link.dispatchEvent(new MouseEvent("click", second)));
        }""")
    elif second == "at-once":
        link.dblclick()
    else:
        box = link.bounding_box()
        link.click()
        expect(screen.get_by_role("dialog", name="Search everything")).to_be_visible()
        expect(screen).to_have_url(re.compile(r"#/$"))
        screen.wait_for_function(SETTLED)
        screen.mouse.move(box["x"] + 5, box["y"] + box["height"] / 2)
        screen.mouse.down(click_count=2)
        screen.mouse.up(click_count=2)
    missing_arrive(screen, late, *range(6, 30))
    expect(screen).to_have_url(re.compile(r"#/$"))
    expect_search_restored(screen, kind, top)


@pytest.mark.parametrize("returned", [False, True], ids=["the-other-title", "back-on-the-first"])
def test_opening_another_title_finishes_the_search(downstream, tmp_path, screen, monkeypatch, returned):
    """A search lasts until another title is opened in any way but from it."""
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    open_from_search(screen, "series")
    episodes_arrive(screen, held)
    kind = "movie"
    go(screen, "#/movies/700001")  # as a link in the notifications does
    expect(screen.get_by_role("main").get_by_role("heading", name=TITLES[kind][0], exact=True)).to_be_visible()
    if returned:
        kind = "series"
        go(screen, "#/series/900001")
        expect(screen.get_by_role("main").get_by_role("heading", name=TITLES[kind][0], exact=True)).to_be_visible()
    back(screen, TITLES[kind][3])
    expect(screen).to_have_url(re.compile(rf"#{TITLES[kind][2]}$"))
    expect(screen.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(screen.get_by_role("dialog")).to_have_count(0)


def test_a_search_from_an_episode_keeps_its_place_on_the_series_page(downstream, tmp_path, screen, monkeypatch):
    held = harbor(downstream, tmp_path, screen, monkeypatch)
    open_harbor_lights(screen, held)
    offset = open_episode(screen, held)
    top = open_from_search(screen, "movie")
    back(screen, TITLES["movie"][3])
    episodes_arrive(screen, held, 'h1:text-is("Episode 15")')
    expect_search_restored(screen, "movie", top)
    screen.keyboard.press("Escape")
    expect(screen.get_by_role("dialog")).to_have_count(0)
    back_to_harbor_lights(screen, held)
    episodes_arrive(screen, held, '[data-ep-link="1015"]')
    expect(screen.locator('[data-ep-link="1015"]')).to_be_focused()
    expect(screen.locator(".scroll")).to_have_js_property("scrollTop", offset)


@pytest.mark.parametrize("fallback", [False, True])
def test_close_settings_returns_to_the_latest_entry_on_the_same_path(downstream, tmp_path, page: Page, fallback):
    if fallback:
        page.add_init_script("Object.defineProperty(window, 'navigation', {value: undefined})")
    server = downstream(configured(tmp_path))
    server.log_in(page)
    page.goto(f"{server.url}/#/series")
    expect(page.locator('[data-item-key="900001"]')).to_be_visible()
    origin = "#/series?tab=mine#spot"
    go(page, origin)
    page.wait_for_function(SETTLED)
    opener = place(page, "Settings")
    opener.press("Enter")
    page.get_by_role("navigation", name="Settings sections").get_by_role("link", name="Account").press("Enter")
    expect(page.get_by_role("heading", name="Account", level=1)).to_be_visible()
    page.get_by_role("button", name="Close settings").click()
    expect(page).to_have_url(f"{server.url}/{origin}")
    expect(opener).to_be_focused()
