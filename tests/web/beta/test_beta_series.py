"""The Series and Episodes screens (#451): each state of Shelf v6 and each refusal, at 390px and 1280px.

Against the real server and its fakes (Harbor Lights managed, The Long Field not). A state the fakes cannot reach (Sonarr
with no series, Sonarr down, an answer that never comes) is an API answer replaced in the page: what is tested is what
the screen makes of it, the server's words shown as written.
"""

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import Page, Route, expect

from beta_harness import (
    series_action,
    HEADERS,
    NOW,
    PASTED_TITLE,
    SEEDED,
    SERIES,
    SIGN_IN_PROMPT,
    activate,
    assert_accessible,
    configured,
    edit_listing,
    is_webkit,
    searchable_services,
    jobs_for,
    on_screen,
    rich,
    save_config,
    tab_key,
    wait_until,
)
from downstream.web import episode_cache

DOWN = "Sonarr didn't answer: connection refused"  # a server's words for an answer the page shows as written
MELBOURNE = pytest.mark.browser_context_args(
    timezone_id="Australia/Melbourne"
)  # the one time zone DownStream is built for
MEL = ZoneInfo("Australia/Melbourne")
MARKUP = '"><b class="pwned">x</b>'  # a value drawn as markup, in text or in an attribute, leaves a .pwned on the page


def opened(downstream, tmp_path, page: Page, where: str = "", config: dict | None = None):
    server = signed_in(downstream, tmp_path, page, config)
    page.goto(f"{server.url}/#/series{where}")
    return server


def signed_in(downstream, tmp_path, page: Page, config: dict | None = None):
    """The server up and the page signed in, not yet opened: a route set now sees the page's first requests."""
    server = downstream(config or configured(tmp_path))
    server.log_in(page)
    return server


def replace(page: Page, path: str, status: int = 200, body: str | None = None) -> None:
    """The page's answer to path replaced: its body as text, or none at all (still loading)."""

    def answer(route: Route):
        if body is not None:
            route.fulfill(
                status=status,
                body=body,
                content_type="text/plain" if status >= 400 else "application/json",
            )

    page.route(re.compile(rf"/api/{path}$"), answer)


def heading(page: Page, name: str):
    return page.get_by_role("heading", name=name, exact=True)


def iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def changed(page: Page, path: str, change) -> None:
    """The server's own answer to path, change(answer) applied on its way to the page."""

    def answer(route: Route):
        response = route.fetch()
        route.fulfill(response=response, json=change(response.json()))

    page.route(re.compile(rf"/api/{path}(\?.*)?$"), answer)


def airing(when: str | None, tvdb: int = 900001, **more):
    """A change to /api/state: the series' next airing (the fake Sonarr sends none) and more of its fields."""

    def change(state: dict) -> dict:
        next(s for s in state["series"] if s["tvdbId"] == tvdb).update(nextAiring=when, **more)
        return state

    return change


def held(page: Page, path: str) -> list[Route]:
    """The first request to path held until the test answers it; the others go on to the server."""
    routes: list[Route] = []
    page.route(
        re.compile(rf"/api/{path}(\?.*)?$"),
        lambda route: route.fallback() if routes else routes.append(route),
    )
    return routes


def settle_stale_read(page: Page, route: Route) -> None:
    """Cancellation can reach Playwright during fulfill, after the test checked for it."""
    request = route.request
    until(page, lambda: request.failure or request.existing_response)
    drawn(page)
    if failure := request.failure:
        assert "abort" in failure.lower() or "cancel" in failure.lower(), failure


def stream(page: Page) -> list[Route]:
    """The live stream held silent: the test sends what it carries with sse()."""
    routes: list[Route] = []
    page.route(re.compile(r"/api/runs/live$"), lambda route: routes.append(route))
    return routes


def sse(*sends: list) -> dict:
    """The stream's answer, a message for each send, then quiet: the page asks again only after ten minutes."""
    return {
        "status": 200,
        "content_type": "text/event-stream",
        "body": "retry: 600000\n\n" + "".join(f"data: {json.dumps(send)}\n\n" for send in sends),
    }


def until(page: Page, check) -> None:
    """For what the page's own routes see: Playwright hands a request to its route only while the test waits on the page."""
    for _ in range(100):
        if check():
            return
        page.wait_for_timeout(50)
    raise AssertionError("still not true after 5 s")


def card(episode: int = 1003, **more) -> dict:
    """A download of Harbor Lights going on, as the live stream carries it."""
    code = f"S01E{episode % 1000:02}"
    return {
        "id": f"{NOW:%Y%m%d-%H%M%S}-000009-900001-{code}",
        "series": "Harbor Lights",
        "tvdbId": 900001,
        "sxxeyy": code,
        "service": "ATVP",
        "episodeId": episode,
        "step": "downloading",
        "live": {"progress": 40},
        "outcome": "running",
        **more,
    }


def ran(data, outcome: str, n: int = 1, numbering: dict | None = None, after: int = 0) -> None:
    """n downloads of Harbor Lights S01E04 that ended so, a minute apart; numbering: the newest one's own."""
    from downstream.web.state_db import StateDB

    cards: list[tuple[str, dict]] = []
    for i in range(n):
        started = SEEDED + timedelta(minutes=after + i)
        run = f"{started:%Y%m%d-%H%M%S}-00000{i}-900001-S01E04"
        cards.append(
            (
                run,
                {
                    "id": run,
                    "series": "Harbor Lights",
                    "tvdbId": 900001,
                    "sxxeyy": "S01E04",
                    "service": "ATVP",
                    "kind": "manual",
                    "episodeId": 1004,
                    "started": started.isoformat(),
                    "ended": (started + timedelta(seconds=30)).isoformat(),
                    "outcome": outcome,
                    "step": "done",
                    "tracks": [],
                    "cause": "session expired" if outcome == "failed" else "",
                    "detail": "",
                    "attempts": 1,
                    **({"numbering": numbering} if numbering and i == n - 1 else {}),
                },
            )
        )
    StateDB.for_path(data / "state.db").upsert_runs(cards)


def ep(season: int, number: int, airs: str, has_file: bool = False, **more) -> dict:
    """An episode as /api/series/<id>/episodes answers it."""
    return {
        "id": 5000 + season * 100 + number,
        "seasonNumber": season,
        "episodeNumber": number,
        "title": f"Episode {number}",
        "airDateUtc": airs,
        "hasFile": has_file,
        "monitored": True,
        "runtime": 45,
        "still": None,
        "file": {"height": 1080, "size": 2e9} if has_file else None,
        **more,
    }


SETTLED = "() => document.getAnimations().every(a => a.effect.getTiming().iterations === Infinity)"


def start_and_edit(page: Page, server):
    searchable_services(server)
    page.get_by_role("button", name="Start Managing").click()
    return edit_listing(page)


def switch_listing(page: Page, service: str):
    dialog = page.locator("dialog.match-panel[open]")
    dialog.get_by_role("button", name="Close").click()
    discard = dialog.get_by_role("button", name="Discard")
    if discard.count():
        discard.click()
    return edit_listing(page, service)


def save_match(page: Page) -> None:
    dialog = page.locator("dialog.match-panel[open]")
    dialog.locator("[data-match-review]").click()
    dialog.locator("[data-match-confirm-save]").click()


def open_sort_filter(page: Page):
    page.get_by_role("button", name=re.compile(r"^Sort & filter")).click()
    dialog = page.get_by_role("dialog", name="Sort and filter")
    expect(dialog).to_be_visible()
    return dialog


def set_series_filter(page: Page, *, status: str | None = None, service: str | None = None) -> None:
    dialog = open_sort_filter(page)
    if status is not None:
        dialog.get_by_role("combobox", name="Status").select_option(status)
    if service is not None:
        dialog.get_by_role("combobox", name="Service").select_option(service)
    dialog.locator("button.primary").click()
    expect(dialog).to_be_hidden()


def download_episode(page: Page, episode_id: int) -> None:
    page.locator(f'[data-ep-pick="{episode_id}"]').click()
    dialog = page.locator("dialog.detail-dialog[open]")
    expect(dialog).to_be_visible()
    dialog.locator("[data-offer-action]").first.click()
    dialog.get_by_role("button", name="Review", exact=True).click()
    dialog.locator("[data-quick-confirm]").click()


def download_missing_batch(page: Page) -> None:
    missing_btn = page.locator("[data-batch-missing]")
    if missing_btn.get_attribute("aria-pressed") != "true":
        missing_btn.click()
    page.locator("[data-batch-review]").click()
    dialog = page.locator("dialog.detail-dialog[open]")
    expect(dialog).to_be_visible()
    dialog.locator("[data-batch-confirm]").click()


def test_the_library_searches_and_jumps_to_the_series_not_managed(downstream, tmp_path, screen):
    opened(downstream, tmp_path, screen)
    expect(heading(screen, "Library")).to_be_visible()
    set_series_filter(screen, status="off")
    expect(screen.locator('.lib-tile[data-item-key="900002"]')).to_be_visible()
    expect(screen.locator('.lib-tile[data-item-key="900001"]')).to_have_count(0)
    box = screen.get_by_role("searchbox", name="Filter TV Shows")
    box.fill("long")
    expect(screen.locator('.lib-tile[data-item-key="900002"]')).to_be_visible()
    expect(screen.locator('.lib-tile[data-item-key="900001"]')).to_have_count(0)
    box.fill("nothing like it")
    expect(heading(screen, "No Results for “nothing like it”")).to_be_visible()
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)
    screen.get_by_role("button", name="Clear filters").click()
    expect(screen.locator('.lib-tile[data-item-key="900001"]')).to_be_visible()
    expect(box).to_be_focused()  # focus goes back to the search, not lost with the button
    expect(box).to_have_value("")


def test_the_library_says_when_sonarr_has_none_is_down_or_is_still_answering(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    replace(screen, "state")
    screen.goto(f"{server.url}/#/series")
    expect(screen.locator("main .sk").first).to_be_visible()
    screen.unroute(re.compile(r"/api/state$"))
    state = screen.request.get(f"{server.url}/api/state").json()
    replace(screen, "state", body=json.dumps({**state, "series": []}))
    screen.reload()
    expect(heading(screen, "No Series in Sonarr")).to_be_visible()
    screen.unroute(re.compile(r"/api/state$"))
    replace(screen, "state", 502, DOWN)
    screen.reload()
    expect(heading(screen, "Can’t Reach Sonarr")).to_be_visible()
    expect(on_screen(screen, DOWN)).to_be_visible()
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)


def test_a_series_shows_what_is_missing_and_downloads_one(downstream, tmp_path, screen):
    server = opened(downstream, tmp_path, screen, "/900001")
    expect(heading(screen, "Harbor Lights")).to_be_visible()
    expect(screen.locator("[data-batch-missing]")).to_have_text("Missing (2)")
    expect(screen.locator('[data-episode-row="1003"]')).to_contain_text("Missing")
    expect(screen.locator('[data-episode-row="1004"]')).to_contain_text("Missing")
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)
    download_episode(screen, 1004)
    wait_until(lambda: jobs_for(server, "S01E04"), 15)
    expect(screen.locator('[data-ep-pick="1004"]')).to_have_count(0)  # its row follows the run
    expect(screen.locator("[data-batch-missing]")).to_have_text("Missing (1)")


def test_a_series_checks_its_service_and_says_why_a_check_failed(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001")
    series_action(page, "Check Episodes").click()
    expect(page.locator("[data-listing]")).to_have_text("Service listing · Season 1 · 4 episodes")
    replace(page, "probe", 502, "Apple TV+ didn't answer")
    series_action(page, "Check Episodes").click()
    expect(on_screen(page, "Check Failed")).to_be_visible()
    expect(on_screen(page, "Apple TV+ didn't answer")).to_be_visible()
    page.unroute(re.compile(r"/api/probe$"))
    with page.expect_response(re.compile(r"/api/probe$")):
        page.get_by_role("region", name="Harbor Lights").get_by_role("button", name="Try Again").click()
    expect(on_screen(page, "Check Failed")).to_have_count(0)


def test_a_series_whose_episodes_fail_to_load_tries_again(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    replace(screen, r"series/1/episodes", 502, DOWN)
    screen.goto(f"{server.url}/#/series/900001")
    expect(on_screen(screen, DOWN)).to_be_visible()
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)
    screen.unroute(re.compile(r"/api/series/1/episodes$"))
    screen.get_by_role("button", name="Try Again").click()
    expect(screen.locator("[data-batch-missing]")).to_have_text("Missing (2)")


@pytest.mark.browser_context_args(has_touch=True)
@pytest.mark.parametrize("dismiss", ["Done", "backdrop"])
def test_dismissing_series_actions_returns_focus_to_the_trigger(downstream, tmp_path, screen, dismiss):
    opened(downstream, tmp_path, screen, "/900001")
    trigger = screen.get_by_role("button", name="Series actions")
    trigger.tap()
    dialog = screen.get_by_role("dialog", name="Series actions")
    expect(dialog).to_be_visible()
    if dismiss == "Done":
        dialog.get_by_role("button", name="Done").tap()
    else:
        box = dialog.bounding_box()
        screen.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] / 2)
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()


@pytest.mark.parametrize("dismiss", ["Escape", "navigate"])
def test_announcements_survive_leaving_series_actions(downstream, tmp_path, page, dismiss):
    server = opened(downstream, tmp_path, page, "/900001")
    checks = held(page, "probe")
    series_action(page, "Check Episodes").click()
    until(page, lambda: checks)
    page.get_by_role("button", name="Series actions").click()
    dialog = page.get_by_role("dialog", name="Series actions")
    expect(dialog).to_be_visible()
    checks[0].continue_()
    expect(dialog.get_by_role("status")).to_have_text("Season 1 · 4 episodes")
    if dismiss == "Escape":
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(page.get_by_role("status").and_(page.locator("#live"))).to_have_text("Season 1 · 4 episodes")
    page.goto(f"{server.url}/#/series")
    page.get_by_role("searchbox", name="Filter TV Shows").fill("nothing like it")
    expect(page.get_by_role("status")).to_have_text("No Results for “nothing like it”")


def test_stop_managing_asks_first(downstream, tmp_path, screen):
    server = opened(downstream, tmp_path, screen, "/900001")
    series_action(screen, "Stop Managing").click()
    dialog = screen.get_by_role("alertdialog", name="Stop Managing Harbor Lights?")
    dialog.get_by_role("button", name="Cancel").click()
    expect(series_action(screen, "Stop Managing")).to_be_visible()
    screen.keyboard.press("Escape")
    assert 900001 in server.config()["series"]


def test_set_up_shows_each_refusal_where_it_happened(downstream, tmp_path, screen):
    server = opened(downstream, tmp_path, screen, "/900002")
    expect(heading(screen, "The Long Field")).to_be_visible()
    dialog = start_and_edit(screen, server)
    refusal = "Apple TV+ didn't answer"
    replace(screen, "series/search", 502, refusal)
    dialog.locator("[data-match-search]").click()
    expect(dialog.get_by_role("alert")).to_contain_text(refusal)
    screen.unroute(re.compile(r"/api/series/search$"))
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)
    dialog.get_by_label("Listing URL or ID", exact=True).fill("https://tv.apple.com/show/no-such-series")
    expect(dialog.get_by_role("alert")).to_have_count(0)  # typing takes it back
    with screen.expect_response(re.compile(r"/api/probe$")) as checked:
        dialog.locator("[data-match-check]").click()
    assert not checked.value.ok
    expect(dialog.get_by_role("alert")).to_contain_text(checked.value.text())
    assert not server.config()["series"][900002].get("sources")


def test_set_up_results_are_picked_from_the_keyboard(downstream, tmp_path, screen):
    server = opened(downstream, tmp_path, screen, "/900002")
    dialog = start_and_edit(screen, server)
    dialog.get_by_label("Listing URL or ID", exact=True).fill("h")  # the fake finds both series
    dialog.locator("[data-match-search]").click()
    results = dialog.locator(".m31-result-btn")
    expect(results).to_have_count(2)
    results.first.focus()
    screen.keyboard.press(tab_key(screen))
    screen.keyboard.press("Enter")
    expect(results.nth(1)).to_be_focused()  # focus stays on the one picked
    expect(results.nth(1)).to_have_attribute("aria-pressed", "true")
    expect(dialog.get_by_label("Listing URL or ID", exact=True)).to_have_value(SERIES[1][3])


def test_a_save_refused_is_shown_under_save(downstream, tmp_path, page):
    server = opened(downstream, tmp_path, page, "/900001/setup")
    dialog = edit_listing(page)
    dialog.get_by_label("Listing URL or ID", exact=True).fill(PASTED_TITLE)
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    unit = server.config()["series"][900001]
    save_config(
        page,
        server.url,
        {"series:900001": {**unit, "title": "https://tv.apple.com/show/elsewhere"}},
    )  # another tab
    dialog.locator("[data-match-review]").click()
    with page.expect_response(re.compile(r"/api/ui/config$")) as saved:
        dialog.locator("[data-match-confirm-save]").click()
    assert saved.value.status == 409  # the same key changed both ways
    expect(dialog.get_by_role("alert")).to_contain_text(saved.value.text())


def test_episodes_select_a_season_missing_and_say_how_many(downstream, tmp_path, screen):
    opened(downstream, tmp_path, screen, "/900001/episodes")
    expect(heading(screen, "Season 1")).to_be_visible()
    get = screen.get_by_role("toolbar", name="Selection").get_by_role("button", name="Download")
    expect(get).to_be_disabled()
    screen.get_by_role("button", name="Select Missing, Season 1").click()
    expect(screen.get_by_role("toolbar", name="Selection").get_by_role("status")).to_have_text(
        "2 Selected"
    )  # said as it changes
    expect(screen.get_by_role("checkbox", checked=True)).to_have_count(
        2
    )  # E03 and E04; E05 has not aired, E01 and E02 are on disk
    expect(screen.get_by_role("checkbox", name=re.compile("S01E03"))).to_be_checked()
    expect(screen.get_by_role("checkbox", name=re.compile("S01E04"))).to_be_checked()
    expect(get).to_be_enabled()
    screen.wait_for_function("() => document.getAnimations().every(a => a.effect.getTiming().iterations === Infinity)")
    assert_accessible(screen)
    screen.get_by_role("button", name="Deselect Missing, Season 1").click()
    expect(on_screen(screen, "Select Episodes")).to_be_visible()


def test_episodes_say_when_sonarr_lists_none_or_fails(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    replace(screen, r"series/1/episodes", body="[]")
    screen.goto(f"{server.url}/#/series/900001/episodes")
    expect(heading(screen, "No Episodes in Sonarr")).to_be_visible()
    screen.unroute(re.compile(r"/api/series/1/episodes$"))
    replace(screen, r"series/1/episodes", 502, DOWN)
    screen.reload()
    expect(heading(screen, "Can’t Load Episodes")).to_be_visible()
    expect(on_screen(screen, DOWN)).to_be_visible()
    assert_accessible(screen)


@pytest.mark.parametrize("pick", [1004, 1001], ids=["missing", "replace"])
def test_a_failed_episodes_read_blocks_cached_selections_until_retry(downstream, tmp_path, page, pick):
    server = opened(downstream, tmp_path, page, "/900001")
    expect(page.locator("[data-batch-missing]")).to_have_text("Missing (2)")
    first = held(page, "series/1/episodes")
    page.goto(f"{server.url}/#/series/900001/episodes")
    until(page, lambda: first)
    missing = page.locator('input[data-kind="miss"]')
    expect(missing).to_have_count(2)
    picked = page.locator(f'[data-ep="{pick}"] input')
    picked.check()
    toolbar = page.get_by_role("toolbar", name="Selection")
    expect(toolbar.locator("[data-get]")).to_be_enabled()
    sent = held(page, "ui/download")
    if pick == 1001:
        toolbar.get_by_role("button", name="Replace 1 Episode").click()
        confirm = page.get_by_role("alertdialog")
        expect(confirm).to_be_visible()
    first[0].fulfill(status=502, content_type="text/plain", body=DOWN)
    if pick == 1001:
        expect(page.locator("[data-reload]")).to_be_attached()
        confirm.get_by_role("button", name="Replace").click()
    expect(heading(page, "Can’t Load Episodes")).to_be_visible()
    expect(on_screen(page, DOWN)).to_be_visible()

    def blocked():
        expect(page.locator("[data-ep]")).to_have_count(0)
        expect(toolbar.locator("[data-get]")).to_be_disabled()
        expect(toolbar.locator("[data-tracks]")).to_be_disabled()

    blocked()
    retry = held(page, "series/1/episodes")
    page.get_by_role("button", name="Try Again").click()
    until(page, lambda: retry)
    expect(on_screen(page, "Loading episodes")).to_be_attached()
    blocked()
    response = retry[0].fetch()
    retry[0].fulfill(response=response, json=[e for e in response.json() if e["id"] != 1003])
    expect(missing).to_have_count(1)
    expect(page.locator('[data-ep="1003"]')).to_have_count(0)
    expect(picked).not_to_be_checked()
    assert not sent
    missing.check()
    expect(toolbar.locator("[data-get]")).to_be_enabled()


def test_editing_a_listing_does_not_silently_lift_a_numbering_hold(downstream, tmp_path, page):
    config = configured(tmp_path)  # numbered for Sonarr's DVD order; Sonarr numbers it in the aired order now
    config["series"][900002] = {
        "service": "ATVP",
        "title": SERIES[1][3],
        "season_map": {1: 3},
        "sonarr_order": "dvd",
        "since": (NOW - timedelta(days=60)).isoformat(),
    }
    server = opened(downstream, tmp_path, page, "/900002/setup", config)
    dialog = edit_listing(page)
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    dialog.locator("[data-match-suggest]").click()
    save_match(page)
    wait_until(lambda: server.config()["series"][900002].get("sources"))
    assert server.config()["series"][900002]["sources"][0]["season_map"] == {1: 2}
    assert server.web.sonarr_sync.order_changed(server.config()["series"][900002], server.sonarr.series(2))
    page.get_by_role("button", name="Check numbering").click()
    page.get_by_role("alertdialog").get_by_role("button", name="Keep and resume").click()
    expect(page.locator("[data-match-banner]")).to_have_count(0)
    assert server.web.sonarr_sync.order_changed(server.config()["series"][900002], server.sonarr.series(2)) == ""


def test_episodes_name_what_the_selection_does_and_confirm_a_file_replaced(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001/episodes")
    sent = []
    page.on("request", lambda r: r.url.endswith("/api/ui/download") and sent.append(r))
    bar = page.get_by_role("toolbar", name="Selection")
    miss, disk = page.locator('.tick[data-kind="miss"]').first, page.locator('.tick[data-kind="disk"]').first
    miss.check()
    expect(bar.get_by_role("button", name="Download 1 Episode")).to_be_enabled()
    disk.check()
    bar.get_by_role("button", name="Review 2 Episodes").click()  # a mix: each kind listed before anything is sent
    confirm = page.get_by_role("alertdialog", name="Download 2 Episodes?")
    expect(confirm).to_contain_text("Downloads S01E03 Episode 3.")  # the very episodes picked, each by its kind
    expect(confirm).to_contain_text("Replaces the file on disk of S01E01 Episode 1.")
    confirm.get_by_role("button", name="Cancel").click()
    miss.uncheck()
    bar.get_by_role("button", name="Replace 1 Episode").click()
    page.get_by_role("alertdialog").get_by_role("button", name="Cancel").click()
    page.wait_for_timeout(300)
    assert not sent  # cancelled: no file replaced, nothing downloaded


def test_a_replacement_sends_the_file_it_was_confirmed_against(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    live, moved = stream(page), []

    def episodes(route: Route):  # once moved: Sonarr has imported another file for S01E01
        response = route.fetch()
        listed = response.json()
        route.fulfill(
            response=response, json=[{**e, "episodeFileId": 9999} if moved and e["id"] == 1001 else e for e in listed]
        )

    page.route(re.compile(r"/api/series/1/episodes$"), episodes)
    page.goto(f"{server.url}/#/series/900001/episodes")
    until(page, lambda: live)
    page.locator('.tick[data-kind="disk"][value="1001"]').check()
    page.get_by_role("toolbar", name="Selection").get_by_role("button", name="Replace 1 Episode").click()
    confirm = page.get_by_role("alertdialog", name="Replace 1 Episode?")
    expect(confirm).to_contain_text("Replaces the file on disk of S01E01 Episode 1.")
    moved.append(True)
    with page.expect_response(re.compile(r"/api/series/1/episodes$")):
        live[0].fulfill(**sse([card()], []))  # a run ends while it asks: the list is read again
    with page.expect_request(re.compile(r"/api/ui/download$")) as sent:
        confirm.get_by_role("button", name="Replace").click()
    assert sent.value.post_data_json["episodeFileIds"] == {
        "1001": 1501
    }  # the file seen, which the server checks is still there


def test_a_redownload_on_detail_asks_before_replacing_its_file(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001")
    sent = []
    page.on("request", lambda r: r.url.endswith("/api/ui/download") and sent.append(r))
    page.locator('[data-ep-pick="1001"]').click()
    dialog = page.locator("dialog.detail-dialog[open]")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Replace").click()
    dialog.get_by_role("button", name="Review", exact=True).click()
    expect(dialog).to_contain_text("Replace preview")
    expect(dialog).to_contain_text("Replace")
    dialog.get_by_role("button", name="Close").click()
    expect(dialog).to_be_hidden()
    page.wait_for_timeout(300)
    assert not sent


def test_numbering_a_check_suggests_is_chosen_before_saving(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900002] = {
        "service": "ATVP",
        "title": SERIES[1][3],
        "since": (NOW - timedelta(days=60)).isoformat(),
    }
    server = opened(downstream, tmp_path, page, "/900002/setup", config)
    saves = []
    page.on("request", lambda r: r.url.endswith("/api/ui/config") and r.method != "GET" and saves.append(r))
    dialog = edit_listing(page)
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    s1 = dialog.get_by_label("Season map")
    s1.fill("1: 3\n1: 4")
    dialog.locator("[data-match-review]").click()
    expect(dialog.get_by_role("alert")).to_contain_text("Enter one distinct mapping per line.")
    page.wait_for_timeout(300)
    assert not saves  # duplicates must not overwrite a previous mapping
    s1.fill("")
    dialog.locator("[data-match-suggest]").click()
    expect(s1).to_have_value("1: 2")
    expect(dialog).to_contain_text("S1 → S2")
    save_match(page)
    wait_until(lambda: server.config()["series"][900002].get("sources"))
    assert server.config()["series"][900002]["sources"][0]["season_map"] == {1: 2}


def test_a_result_picked_after_a_check_drops_that_check(downstream, tmp_path, page):
    server = opened(downstream, tmp_path, page, "/900002")
    errors = []
    page.on("pageerror", lambda e: errors.append(e))
    dialog = start_and_edit(page, server)
    dialog.get_by_label("Listing URL or ID", exact=True).fill("h")  # the fake finds both series
    dialog.locator("[data-match-search]").click()
    results = dialog.locator(".m31-result-btn")
    expect(results).to_have_count(2)
    results.first.click()
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    activate(results.nth(1))  # another result, once the first is checked
    expect(dialog.locator(".m31-good")).to_have_count(0)  # its check was of the first: dropped
    expect(results.nth(1)).to_be_focused()
    expect(dialog.locator("[data-match-check]")).to_be_in_viewport()
    assert not errors
    with page.expect_request(re.compile(r"/api/probe$")) as check:
        dialog.locator("[data-match-check]").click()
    assert check.value.post_data_json["show"]["title"] == SERIES[1][3]


def test_editing_numbering_keeps_the_seasons_a_check_leaves_alone(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900002] = {
        "service": "ATVP",
        "title": SERIES[1][3],
        "since": (NOW - timedelta(days=60)).isoformat(),
        "season_map": {3: 4},
    }
    server = opened(downstream, tmp_path, page, "/900002/setup", config)
    dialog = edit_listing(page)
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    dialog.locator("[data-match-suggest]").click()
    expect(dialog.get_by_label("Season map")).to_have_value("1: 2\n3: 4")
    save_match(page)
    wait_until(lambda: server.config()["series"][900002].get("sources"))
    assert server.config()["series"][900002]["sources"][0]["season_map"] == {1: 2, 3: 4}


def test_a_service_changed_while_a_search_is_out_is_searched_for(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["service_defaults"] = {"DSNP": {"service_options": {"--region": "us"}}}
    server = opened(downstream, tmp_path, page, "/900002", config)
    searches = held(page, r"series/search")
    dialog = start_and_edit(page, server)
    dialog.get_by_label("Listing URL or ID").fill("The Long Field")
    dialog.locator("[data-match-search]").click()
    until(page, lambda: searches)
    dialog = switch_listing(page, "Disney+")
    with page.expect_request(re.compile(r"/api/series/search$")) as again:
        dialog.locator("[data-match-search]").click()
    assert again.value.post_data_json["show"]["service"] == "DSNP"
    searches[0].fulfill(response=searches[0].fetch())


def test_a_worker_waiting_on_sign_in_leaves_set_up_here_open(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900002] = {"managed": True}
    server = signed_in(downstream, tmp_path, page, config)
    searchable_services(server)
    state = page.request.get(f"{server.url}/api/state").json()
    state["authentication"]["ATVP"] = {**state["authentication"].get("ATVP", {}), "needs_user_action": False}
    state["authentication"]["ATVP@gpu"] = {
        "state": "needs_user_action",
        "needs_user_action": True,
        "service": "ATVP",
        "backend": "gpu",
    }
    page.route(re.compile(r"/api/state$"), lambda route: route.fulfill(json=state))
    page.goto(f"{server.url}/#/series/900002")
    page.get_by_role("button", name="Refresh", exact=True).click()
    dialog = edit_listing(page)
    expect(dialog.locator('[data-match-signin="ATVP"]')).to_have_count(0)  # the worker signs in on its machine
    dialog.get_by_label("Listing URL or ID").fill("The Long Field")
    dialog.locator("[data-match-search]").click()
    expect(dialog.locator(".m31-result-btn")).not_to_have_count(0)


def test_set_up_guides_each_step_with_one_action_and_signs_in_on_the_way(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900002] = {"managed": True}
    server = signed_in(downstream, tmp_path, page, config)
    searchable_services(server)
    state = page.request.get(f"{server.url}/api/state").json()
    state["authentication"]["ATVP"] = {**state["authentication"].get("ATVP", {}), "needs_user_action": True}
    page.route(re.compile(r"/api/state$"), lambda route: route.fulfill(json=state))
    page.goto(f"{server.url}/#/series/900002")
    page.get_by_role("button", name="Refresh", exact=True).click()
    dialog = edit_listing(page)
    sign_in = dialog.locator('[data-match-signin="ATVP"]')
    expect(sign_in).to_be_visible()
    expect(dialog.locator("[data-match-search]")).to_be_disabled()
    expect(dialog.locator("[data-match-check]")).to_be_disabled()
    sign_in.click()
    sheet = page.locator("dialog.sheet[open]")
    sheet.get_by_label(SIGN_IN_PROMPT).fill("654321")
    state["authentication"]["ATVP"]["needs_user_action"] = False  # signed in, as the server then says
    sheet.get_by_role("button", name="Send").click()
    expect(page).to_have_url(re.compile(r"#/series/900002/setup$"), timeout=5_000)
    dialog = page.locator("dialog.match-panel[open]")
    expect(dialog.get_by_role("heading", name=re.compile("Apple TV"))).to_be_visible()
    dialog.get_by_label("Listing URL or ID", exact=True).fill(SERIES[1][3])
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    dialog.locator("[data-match-suggest]").click()
    expect(dialog).to_contain_text("S1 → S2")
    save_match(page)
    wait_until(lambda: server.config()["series"][900002].get("sources"))
    assert server.config()["series"][900002]["sources"][0]["season_map"] == {1: 2}


def test_an_answer_to_a_form_edited_since_is_dropped(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    checks, searches = held(page, "probe"), held(page, r"series/search")
    page.goto(f"{server.url}/#/series/900001/setup")
    dialog = edit_listing(page)
    dialog.locator("[data-match-check]").click()  # the page as saved
    dialog.get_by_label("Listing URL or ID", exact=True).fill(PASTED_TITLE)  # then another page
    until(page, lambda: checks)
    checks[0].fulfill(response=checks[0].fetch())
    expect(dialog.locator("[data-match-check]:not([aria-busy])")).to_be_visible()
    expect(dialog.locator(".m31-good")).to_have_count(0)  # stale check answer dropped
    dialog.get_by_label("Listing URL or ID", exact=True).fill("h")
    dialog.locator("[data-match-search]").click()
    dialog.get_by_label("Listing URL or ID", exact=True).fill("harbor")
    until(page, lambda: searches)
    searches[0].fulfill(response=searches[0].fetch())
    expect(dialog.locator("[data-match-search]:not([aria-busy])")).to_be_visible()
    expect(dialog.locator(".m31-result-btn")).to_have_count(0)


def test_a_form_changed_while_it_is_checked_or_searched_can_be_asked_about_again(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    checks, searches = held(page, "probe"), held(page, r"series/search")
    page.goto(f"{server.url}/#/series/900001/setup")
    dialog = edit_listing(page)
    dialog.locator("[data-match-check]").click()
    until(page, lambda: checks)
    dialog.get_by_label("Listing URL or ID", exact=True).fill("harbor")  # the check not yet answered
    dialog.locator("[data-match-search]").click()
    until(page, lambda: searches)  # asked: the check given up does not hold it back
    dialog.get_by_label("Listing URL or ID", exact=True).fill(PASTED_TITLE)  # nor the search given up, the next check
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    for route in (*checks, *searches):
        route.fulfill(response=route.fetch())


def test_a_check_answered_after_its_series_was_left_says_nothing(downstream, tmp_path, page):
    server = opened(downstream, tmp_path, page, "/900001")
    checks = held(page, "probe")
    series_action(page, "Check Episodes").click()
    until(page, lambda: checks)
    page.goto(f"{server.url}/#/series/900001/episodes")
    expect(heading(page, "Episodes")).to_be_visible()
    with page.expect_response(re.compile(r"/api/probe$")):
        checks[0].fulfill(status=502, body="Apple TV+ didn't answer", content_type="text/plain")
    page.wait_for_timeout(200)
    expect(page.locator("#live")).not_to_contain_text("Check Failed")


def press_episodes_download(page: Page) -> None:
    page.get_by_role("checkbox").first.check()  # on disk: replaced once confirmed
    page.get_by_role("toolbar", name="Selection").get_by_role("button", name="Replace 1 Episode").click()
    page.get_by_role("alertdialog").get_by_role("button", name="Replace").click()


@pytest.mark.parametrize(
    ("view", "failing", "press", "status", "body"),
    [  # each way Detail and Episodes download, all through download() (#500)
        pytest.param(
            "",
            False,
            download_missing_batch,
            429,
            "Too many downloads requested at once: wait for some to finish",
            id="detail-refused",
        ),
        pytest.param(
            "",
            False,
            lambda page: download_episode(page, 1004),
            200,
            json.dumps({"running": True, "outcome": "queued", "job_id": "late"}),
            id="detail-row-queued",
        ),
        pytest.param(
            "",
            True,
            lambda page: page.locator("[data-retry-all]").click(),
            429,
            "Too many downloads requested at once: wait for some to finish",
            id="retry-refused",
        ),
        pytest.param(
            "/episodes",
            False,
            press_episodes_download,
            200,
            json.dumps({"running": True, "outcome": "queued", "job_id": "late"}),
            id="episodes-queued",
        ),
    ],
)
def test_a_download_answered_after_its_series_was_left_says_nothing(
    downstream, tmp_path, page, view, failing, press, status, body
):
    if failing:
        ran(tmp_path, "failed", 3)
    opened(downstream, tmp_path, page, f"/900001{view}")
    answer = {
        "status": status,
        "body": body,
        "content_type": "text/plain" if status >= 400 else "application/json",
    }
    asked: list[Route] = []  # the first held until the screen is left; any next ones answered alike
    page.route(
        re.compile(r"/api/ui/download$"),
        lambda route: route.fulfill(**answer) if asked else asked.append(route),
    )
    press(page)
    until(page, lambda: asked)
    page.evaluate("location.hash = '#/downloads'")  # left before the server answers
    expect(heading(page, "Downloads")).to_be_visible()
    expect(page.locator("main .sk")).to_have_count(0)
    page.wait_for_timeout(200)  # anything the new screen says of itself, said
    shown, said = (
        page.locator("main").inner_html(),
        page.locator("#live").text_content(),
    )
    with page.expect_response(re.compile(r"/api/ui/download$")):
        asked[0].fulfill(**answer)
    page.wait_for_timeout(300)
    assert page.locator("#live").text_content() == said
    assert page.locator("main").inner_html() == shown


# say()'s 50 ms timers held until release() runs them, so the screen can change between a say and its words being read
HOLD_SAY = """() => {
  const held = window.held = new Map(), set = window.setTimeout, clear = window.clearTimeout;
  let n = 0;
  window.setTimeout = (fn, ms, ...args) => ms === 50 ? (held.set(--n, () => fn(...args)), n) : set(fn, ms, ...args);
  window.clearTimeout = id => held.delete(id) || clear(id);
  window.release = () => { held.forEach(fn => fn()); held.clear(); };
}"""


def test_search_and_check_take_turns(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    checks, searches = held(page, "probe"), held(page, r"series/search")
    page.goto(f"{server.url}/#/series/900001/setup")
    dialog = edit_listing(page)
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator("[data-match-search]")).to_be_disabled()
    expect(dialog.locator("[data-match-search]")).not_to_have_attribute("aria-busy", "true")  # not while it checks
    until(page, lambda: checks)
    checks[0].fulfill(response=checks[0].fetch())
    expect(dialog.locator(".m31-good")).to_be_visible()
    dialog.get_by_label("Listing URL or ID", exact=True).fill(PASTED_TITLE)
    dialog.locator("[data-match-search]").click()
    expect(dialog.locator("[data-match-check]")).to_be_disabled()
    expect(dialog.locator("[data-match-check]")).not_to_have_attribute(
        "aria-busy", "true"
    )  # nor checks while it searches
    until(page, lambda: searches)
    searches[0].fulfill(response=searches[0].fetch())


def retry_series(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    # The last attempt mapped S01E04 to S02E04. Both must actually be listed.
    server.downloader.titles_by_source[("ATVP", SERIES[0][3])] = [
        {
            "type": "episode",
            "season": season,
            "number": number,
            "name": f"Episode {number}",
            "series_title": SERIES[0][2],
            "availability": {"access": "granted"},
        }
        for season, number in [(1, 1), (1, 2), (1, 3), (1, 4), (2, 4)]
    ]
    page.goto(f"{server.url}/#/series/900001")
    return server


def test_retry_repeats_the_numbering_of_the_attempt_it_retries(downstream, tmp_path, page):
    ran(tmp_path, "failed", 3, numbering={"season_map": {"1": 2}})  # the last attempt was given the service's numbering
    server = retry_series(downstream, tmp_path, page)
    expect(on_screen(page, "Last 3 Downloads Failed")).to_be_visible()
    head, banner = (
        page.locator(".detail-head").bounding_box(),
        page.locator(".banner").bounding_box(),
    )
    assert banner["y"] >= head["y"] + head["height"]  # below the compact detail header
    download_episode(page, 1004)
    wait_until(lambda: jobs_for(server, "S02E04"), 10)


def test_retrying_every_missing_episode_retries_each_as_it_was_asked(downstream, tmp_path, page):
    ran(tmp_path, "failed", 3, numbering={"season_map": {"1": 2}})  # S01E04's own numbering; S01E03 was never tried
    server = retry_series(downstream, tmp_path, page)
    with page.expect_request(re.compile(r"/api/ui/download$")) as asked:
        page.locator("[data-retry-all]").click()
    assert asked.value.post_data_json["episodeIds"] == [1003, 1004]  # one request, not one per episode (#108)
    wait_until(lambda: server.downloader.jobs, 15)
    for job in list(server.downloader.jobs.values()):  # one job: its episodes go one after the other
        job["status"] = "cancelled"
    wait_until(lambda: jobs_for(server, "S02E04") and jobs_for(server, "S01E03"), 15)
    assert not jobs_for(server, "S02E03")


def test_a_refused_retry_queues_none_of_its_episodes_and_says_why(downstream, tmp_path, page):
    ran(tmp_path, "failed", 3)
    server = opened(downstream, tmp_path, page, "/900001/episodes")
    expect(page.locator('input[data-kind="miss"]')).to_have_count(2)
    replace(page, "series/1/episodes", 502, DOWN)
    page.goto(f"{server.url}/#/series/900001")
    expect(on_screen(page, DOWN)).to_be_visible()
    expect(on_screen(page, "Last 3 Downloads Failed")).to_be_visible()
    expect(page.locator("[data-retry-all]")).to_have_count(0)
    retry = held(page, "series/1/episodes")
    page.get_by_role("button", name="Try Again").click()
    until(page, lambda: retry)
    expect(on_screen(page, DOWN)).to_have_count(0)
    expect(page.locator("[data-retry-all]")).to_have_count(0)
    retry[0].fulfill(response=retry[0].fetch())
    asked = []

    def answer(route: Route):  # the server has no room: the one request for every episode is refused whole
        asked.append(route.request.post_data_json)
        route.fulfill(status=429, body="Too many downloads requested at once", content_type="text/plain")

    page.route(re.compile(r"/api/ui/download$"), answer)
    page.locator("[data-retry-all]").click()
    expect(on_screen(page, "Too many downloads requested at once")).to_be_visible()
    expect(page.locator("#live")).to_have_text("Too many downloads requested at once")
    assert [body["episodeIds"] for body in asked] == [[1003, 1004]]


def test_what_the_server_sends_is_drawn_as_text(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)

    def marked(state: dict) -> dict:
        airing(iso(NOW + timedelta(days=2)), year=MARKUP)(state)
        state["config"]["series"]["900001"]["release_time"] = MARKUP
        return state

    changed(page, "state", marked)
    changed(page, r"series/1/episodes", lambda eps: [{**e, "runtime": MARKUP} for e in eps])
    page.route(
        re.compile(r"/api/probe$"),
        lambda route: route.fulfill(
            json={
                "titles": [{"key": "S01E01", "part": 1, "name": "Episode 1"}],
                "series": "Harbor Lights",
                "count": 1,
                "seasons": [1],
                "season_map": {MARKUP: MARKUP},
                "checked": iso(NOW),
            }
        ),
    )
    live = stream(page)
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).to_contain_text("Upcoming")  # its release time
    expect(page.locator(".pwned")).to_have_count(0)
    until(page, lambda: live)
    live[0].fulfill(**sse([card(live={"progress": MARKUP})]))
    expect(page.locator("[data-home-hero]")).to_contain_text("Downloading")  # its progress
    expect(page.locator(".pwned")).to_have_count(0)
    page.goto(f"{server.url}/#/series/900001")
    expect(
        page.locator('[data-episode-row="1003"] .ring')
    ).to_be_attached()  # the year, the runtimes, the ring, the next release
    expect(page.locator('[data-episode-row="1005"]')).to_contain_text("S01E05")
    expect(page.locator(".pwned")).to_have_count(0)
    page.goto(f"{server.url}/#/series/900001/setup")
    dialog = edit_listing(page)
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    expect(page.locator(".pwned")).to_have_count(0)


def test_new_listing_has_its_own_numbering_and_keeps_series_overrides(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900001].update(
        season_map={1: 3}, release_day=-1, release_time="21:00", release_zone="Europe/Paris"
    )
    server = opened(downstream, tmp_path, page, "/900001/setup", config)
    dialog = edit_listing(page)
    dialog.get_by_label("Listing URL or ID", exact=True).fill(PASTED_TITLE)
    with page.expect_request(
        re.compile(r"/api/probe$")
    ) as check:  # checked as it will be saved: a map it needs is then suggested
        dialog.locator("[data-match-check]").click()
    assert check.value.post_data_json["show"]["season_map"] == {}
    expect(dialog.locator(".m31-good")).to_have_text("Season 1 · 4 episodes")
    save_match(page)
    wait_until(lambda: server.config()["series"][900001].get("sources"))
    saved = server.config()["series"][900001]
    assert not saved["sources"][0].get("season_map")
    assert saved["sources"][0]["title"] == PASTED_TITLE
    assert (saved["release_day"], saved["release_time"], saved["release_zone"]) == (-1, "21:00", "Europe/Paris")


def test_accepting_numbering_keeps_the_order_of_episode_numbering_it_did_not_show(downstream, tmp_path, page):
    config = configured(
        tmp_path
    )  # an episode set by hand for the DVD order stays as it is: its order stays the one to check
    config["series"][900002] = {
        "service": "ATVP",
        "title": SERIES[1][3],
        "season_map": {1: 3},
        "episode_map": {"S01E03": "S01E07"},
        "sonarr_order": "dvd",
        "since": (NOW - timedelta(days=60)).isoformat(),
    }
    server = opened(downstream, tmp_path, page, "/900002/setup", config)
    dialog = edit_listing(page)
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    dialog.locator("[data-match-suggest]").click()
    save_match(page)
    wait_until(lambda: server.config()["series"][900002].get("sources"))
    assert server.config()["series"][900002]["sources"][0]["season_map"] == {1: 2}
    assert server.config()["series"][900002]["sonarr_order"] == "dvd"
    assert server.web.sonarr_sync.order_changed(
        server.config()["series"][900002], server.sonarr.series(2)
    )  # still held


def test_an_older_state_never_replaces_a_newer_one(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    older = held(page, "state")
    page.goto(f"{server.url}/#/series")
    until(page, lambda: older)
    page.goto(f"{server.url}/#/series/900001")
    expect(page.locator("[data-batch-missing]")).to_be_visible()  # drawn from the newer answer
    # Signal-aware cancelQueries aborts the superseded /api/state fetch outright; otherwise verify a late answer is ignored.
    if older[0].request.failure:
        assert "abort" in older[0].request.failure.lower() or "cancel" in older[0].request.failure.lower()
    else:
        response = older[0].fetch()
        with page.expect_response(re.compile(r"/api/state$")):
            older[0].fulfill(response=response, json=airing(None, title="Stale Lights")(response.json()))
    page.wait_for_timeout(200)
    page.unroute(re.compile(r"/api/state(\?.*)?$"))
    page.route(re.compile(r"/api/state$"), lambda route: None)  # from now on the screens draw from what they have
    page.goto(f"{server.url}/#/series/900001/episodes")
    expect(page.locator(".eptop .back")).to_have_text("Harbor Lights")


@pytest.mark.parametrize(
    "where, missing",
    [
        (
            "",
            lambda page: expect(page.locator("[data-batch-missing]")).to_have_text("Missing (2)"),
        ),
        (
            "/episodes",
            lambda page: expect(page.locator('input[data-kind="miss"]')).to_have_count(2),
        ),
    ],
    ids=["series", "episodes"],
)
def test_an_older_episode_list_never_replaces_a_newer_one(downstream, tmp_path, page, where, missing):
    server = signed_in(downstream, tmp_path, page)
    live, first = stream(page), held(page, r"series/1/episodes")
    page.goto(f"{server.url}/#/series/900001{where}")
    until(page, lambda: live and first)
    live[0].fulfill(**sse([card()], []))  # a run of the series ends: its list is read again
    missing(page)
    if not first[0].request.failure:
        response = first[0].fetch()
        first[0].fulfill(response=response, json=[{**e, "hasFile": True} for e in response.json()])
    settle_stale_read(page, first[0])
    missing(page)


def test_the_feature_shows_the_next_episode_of_its_own_series(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900002] = {
        "service": "ATVP",
        "title": SERIES[1][3],
        "since": (NOW - timedelta(days=60)).isoformat(),
    }
    server = signed_in(downstream, tmp_path, page, config)
    page.clock.install(time=NOW)
    changed(
        page,
        "state",
        lambda state: airing(iso(NOW + timedelta(days=2)), 900002)(airing(iso(NOW + timedelta(minutes=30)))(state)),
    )
    live, harbor = stream(page), held(page, r"series/1/episodes")
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).to_contain_text("Harbor Lights")
    until(page, lambda: live and harbor)
    page.clock.fast_forward("01:00:00")  # Harbor Lights' episode is out: The Long Field's comes next
    live[0].fulfill(**sse([]))
    expect(page.locator("[data-home-hero]")).to_contain_text("The Long Field")
    expect(page.locator("[data-home-hero]")).to_contain_text("S01E05 · Episode 5")
    response = harbor[0].fetch()
    with page.expect_response(re.compile(r"/api/series/1/episodes$")):
        harbor[0].fulfill(
            response=response,
            json=[{**e, "title": "Harbor Lights' Own"} for e in response.json()],
        )
    page.wait_for_timeout(200)
    expect(page.locator("[data-home-hero]")).not_to_contain_text("Harbor Lights' Own")


def test_the_feature_asks_for_its_next_episode_once(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    changed(page, "state", airing(iso(NOW + timedelta(days=7))))
    asked = []
    page.on(
        "request",
        lambda request: re.search(r"/api/series/1/episodes$", request.url) and asked.append(request.url),
    )
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).to_contain_text("S01E05 · Episode 5")
    page.goto(f"{server.url}/#/series/900002")
    expect(heading(page, "The Long Field")).to_be_visible()
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).to_contain_text("S01E05 · Episode 5")
    assert len(asked) == 1


def test_the_library_finds_a_series_by_its_other_titles_and_says_when_none_match(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    changed(page, "state", airing(None, altTitles=["Les Phares"]))
    page.goto(f"{server.url}/#/series")
    box = page.get_by_role("searchbox", name="Filter TV Shows")
    box.fill("phares")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_be_visible()
    box.fill("nothing like it")
    expect(page.locator("#live")).to_have_text("No Results for “nothing like it”")


def test_a_failure_shown_goes_once_a_download_of_the_series_succeeds(downstream, tmp_path, page):
    ran(tmp_path, "failed", 3)
    server = signed_in(downstream, tmp_path, page)
    live = stream(page)
    page.goto(f"{server.url}/#/series")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_contain_text("Failing")
    page.goto(f"{server.url}/#/series/900001")
    expect(on_screen(page, "Last 3 Downloads Failed")).to_be_visible()
    ran(tmp_path, "downloaded", after=10)  # then a download of it succeeds
    until(page, lambda: live)
    live[0].fulfill(**sse([card(1004)], []))
    expect(on_screen(page, "Last 3 Downloads Failed")).to_have_count(0)
    expect(page.locator("[data-retry-all]")).to_have_count(0)
    expect(page.locator("[data-batch-missing]")).to_have_text("Missing (2)")


@MELBOURNE
def test_next_is_the_earliest_episode_to_come_of_season_1_and_up(downstream, tmp_path, page):
    year = NOW.year
    page.clock.set_fixed_time(datetime(year, 12, 20, 10, tzinfo=MEL))
    eps = [
        ep(0, 1, f"{year}-12-25T09:00:00Z"),
        ep(1, 1, f"{year}-12-01T09:00:00Z", True),
        ep(1, 2, f"{year + 1}-02-01T09:00:00Z"),
        ep(1, 3, f"{year + 1}-01-05T09:00:00Z"),
    ]  # Sonarr lists them by number: the special and S01E02 come first
    server = signed_in(downstream, tmp_path, page)
    changed(page, "state", airing(f"{year}-12-25T09:00:00Z"))
    page.route(re.compile(r"/api/series/1/episodes$"), lambda route: route.fulfill(json=eps))
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).to_contain_text("S01E03 · Episode 3")
    page.goto(f"{server.url}/#/series/900001")
    weekday = datetime(year + 1, 1, 5).strftime("%a")
    expect(page.locator('[data-episode-row="5103"]')).to_contain_text(f"{weekday} 5 Jan {year + 1} · 20:00")


def test_a_save_that_ends_after_leaving_does_not_bring_its_screen_back(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    saves = held(page, "ui/config")
    page.goto(f"{server.url}/#/series/900001/setup")
    edit_listing(page)
    save_match(page)
    until(page, lambda: saves)
    page.goto(f"{server.url}/#/series")
    expect(heading(page, "Library")).to_be_visible()
    with page.expect_response(re.compile(r"/api/ui/config$")):
        saves[0].fulfill(response=saves[0].fetch())
    page.wait_for_timeout(300)
    assert page.evaluate("location.hash") == "#/series"


def test_a_refused_series_batch_keeps_the_selection_for_retry(downstream, tmp_path, screen):
    server = signed_in(downstream, tmp_path, screen)
    replace(screen, "ui/download", 409, "DownStream couldn’t queue this download. Try again.")
    screen.goto(f"{server.url}/#/series")
    screen.get_by_role("button", name="Select", exact=True).click()
    screen.get_by_role("button", name="Select Harbor Lights").click()
    screen.get_by_role("button", name="Review downloads").click()
    review = screen.get_by_role("dialog", name="Review downloads")
    queue = review.get_by_role("button", name="Queue 1 title")
    queue.click()
    expect(review.get_by_role("alert")).to_have_text("DownStream couldn’t queue this download. Try again.")
    expect(review).to_contain_text("Harbor Lights")
    expect(queue).to_be_enabled()
    screen.unroute(re.compile(r"/api/ui/download$"))
    with screen.expect_response("**/api/ui/download") as queued:
        queue.click()
    assert queued.value.ok
    expect(review).to_be_hidden()
    expect(screen.get_by_role("button", name="Review downloads")).to_have_count(0)


def test_a_paused_download_shows_paused_on_every_screen(downstream, tmp_path, screen):
    page = screen
    server = signed_in(downstream, tmp_path, page)
    batch = page.request.post(
        f"{server.url}/api/ui/download", data={"episodeIds": [1003, 1004]}, headers=HEADERS
    ).json()["job_id"]
    wait_until(lambda: server.downloader.jobs, 10)
    assert page.request.post(f"{server.url}/api/jobs/{batch}/pause", headers=HEADERS).ok
    for job in server.downloader.jobs.values():  # S01E03 fails; S01E04 waits behind the pause
        job.update(input_prompt=None, status="failed")
    wait_until(lambda: not server.web.sonarr_sync.EpisodeRun.active, 10)
    page.goto(f"{server.url}/#/series")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_contain_text("Paused")
    page.goto(f"{server.url}/#/series/900001")
    expect(page.locator('[data-episode-row="1004"] .ep-state')).to_have_text("Paused")
    expect(page.locator('[data-ep-pick="1004"]')).to_have_count(0)
    page.goto(f"{server.url}/#/series/900001/episodes")
    expect(page.locator('input[data-kind="miss"]')).to_have_count(1)  # S01E03 alone
    page.goto(f"{server.url}/#/downloads")
    progress = page.locator("[data-floating-progress]")
    expect(progress).to_contain_text("1 paused")
    expect(progress).not_to_contain_text("Downloading")
    expect(progress.get_by_role("progressbar")).to_have_count(0)
    page.get_by_role("button", name="Resume Harbor Lights").click()
    expect(progress).to_contain_text("Harbor Lights")
    expect(progress).not_to_contain_text("paused")
    expect(progress).not_to_contain_text("more")
    stopped = page.request.post(f"{server.url}/api/jobs/{batch}/stop", headers=HEADERS)
    assert stopped.ok and stopped.json()["cancelled"]
    expect(progress).to_be_hidden()


def test_a_download_shows_its_question_its_queue_and_its_progress(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    assert page.request.post(f"{server.url}/api/ui/download", data={"episodeIds": [1003, 1004]}, headers=HEADERS).ok
    page.goto(f"{server.url}/#/series")
    tile = page.locator('.lib-tile[data-item-key="900001"]')
    expect(tile).to_contain_text("Question")
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).to_contain_text("Needs your answer")
    page.goto(f"{server.url}/#/series/900001")
    expect(page.locator('[data-episode-row="1003"]')).to_contain_text("Needs your answer")
    expect(page.locator('[data-episode-row="1004"] .ep-state')).to_have_text("Queued")  # behind S01E03
    run = next(c for c in page.request.get(f"{server.url}/api/runs?live=1").json() if c.get("prompt"))
    assert page.request.post(
        f"{server.url}/api/runs/{run['id']}/input",
        data={"response": "123456"},
        headers=HEADERS,
    ).ok
    expect(page.get_by_role("img", name="Downloading 10%")).to_be_visible()
    page.goto(f"{server.url}/#/series")
    expect(tile).to_contain_text("Downloading · 10%")
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).to_contain_text("Downloading · 10%")


def test_a_download_just_started_is_queued_not_finishing(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    live = stream(page)
    page.goto(f"{server.url}/#/series")
    until(page, lambda: live)
    live[0].fulfill(**sse([card(step="queued", live={})]))
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_contain_text("Queued")
    page.goto(f"{server.url}/#/series/900001")
    expect(page.locator('[data-episode-row="1003"] .ep-state')).to_have_text("Queued")


def test_what_is_missing_is_what_the_server_counts(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    gone, coming = iso(NOW - timedelta(days=5)), iso(NOW + timedelta(days=5))
    eps = [
        ep(0, 1, gone),
        ep(1, 1, gone, True, file={"height": None, "size": 0}),
        ep(1, 2, gone),
        ep(1, 3, gone, monitored=False),
        ep(1, 4, coming),
    ]
    page.route(re.compile(r"/api/series/1/episodes$"), lambda route: route.fulfill(json=eps))
    page.goto(f"{server.url}/#/series/900001")
    expect(page.locator("[data-batch-missing]")).to_have_text(
        "Missing (1)"
    )  # S01E02: not the special, nor one not monitored
    page.goto(f"{server.url}/#/series/900001/episodes")
    expect(heading(page, "Specials")).to_be_visible()
    expect(page.locator('[data-ep="5101"]')).to_contain_text("On disk")  # a file Sonarr has not measured yet
    expect(page.locator('input[data-kind="miss"]')).to_have_count(
        3
    )  # the special, S01E02 and S01E03 can still be picked


def test_a_check_that_finds_no_episodes_says_so(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    replace(
        page,
        "probe",
        body=json.dumps(
            {
                "titles": [],
                "series": "Harbor Lights",
                "count": 0,
                "seasons": [],
                "season_map": {},
                "checked": iso(NOW),
            }
        ),
    )
    page.goto(f"{server.url}/#/series/900001/setup")
    dialog = edit_listing(page)
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_have_text("No episodes found")
    expect(dialog.locator("[data-match-review]")).to_be_visible()


def test_the_service_sheet_says_why_downloader_lists_none(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    down = "Downloader didn't answer: connection refused"
    changed(page, "state", lambda state: {**state, "services": [], "downloader_error": down})
    page.goto(f"{server.url}/#/series/900002")
    available = page.get_by_role("region", name="Available Services")
    expect(available.get_by_role("alert")).to_contain_text(down)
    page.wait_for_function(SETTLED)
    assert_accessible(page)


def test_a_series_says_when_sonarr_lists_no_episodes_or_none_has_aired(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    answers = [[], [ep(1, 1, iso(NOW + timedelta(days=3)))]]
    page.route(
        re.compile(r"/api/series/1/episodes$"),
        lambda route: route.fulfill(json=answers.pop(0) if len(answers) > 1 else answers[0]),
    )
    page.goto(f"{server.url}/#/series/900001")
    expect(on_screen(page, "No Episodes in Sonarr")).to_be_visible()
    page.reload()
    expect(page.locator("[data-batch-missing]")).to_have_text("Missing (0)")
    expect(page.locator("[data-batch-missing]")).to_be_disabled()
    expect(page.locator('[data-episode-row="5101"]')).to_be_visible()
    expect(page.locator('[data-episode-row="5101"]')).not_to_contain_text("Missing")


def released_airing(server, when):
    show = server.config()["series"][900001]
    release = iso(server.web.sonarr_sync.release_slot(show, {"airDateUtc": when}))
    return airing(when, nextRelease=release, upcomingReleases=[{"at": release, "newMissing": 1}])


@MELBOURNE
def test_a_release_time_already_gone_is_not_coming_up(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900001].update(release_day=-2, release_time="21:00")  # out two days before it airs
    server = signed_in(downstream, tmp_path, page, config)
    page.clock.set_fixed_time(NOW)
    changed(page, "state", released_airing(server, iso(NOW + timedelta(days=1))))
    page.goto(f"{server.url}/#/series")
    tile = page.locator('.lib-tile[data-item-key="900001"]')
    expect(tile).to_contain_text("Apple TV+")
    expect(tile).not_to_contain_text("Today")
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).not_to_contain_text("Upcoming")


@MELBOURNE
def test_a_release_time_abroad_is_shown_on_this_browser_clock(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900001].update(release_time="06:00", release_zone="Europe/Paris")
    server = signed_in(downstream, tmp_path, page, config)
    page.clock.set_fixed_time(datetime(2026, 1, 13, 10, tzinfo=MEL))
    changed(page, "state", released_airing(server, "2026-01-13T20:00:00Z"))
    page.goto(f"{server.url}/#/series")
    # 06:00 in Paris on the 13th is 16:00 here that day, not 06:00 on the 14th
    expect(page.get_by_role("link", name=re.compile("^Harbor Lights"))).to_contain_text("Today 16:00")


@MELBOURNE
def test_a_release_zone_this_browser_cannot_read_is_shown_on_local_time(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["settings"]["timezone"] = "Australia/Melbourne"
    config["series"][900001].update(release_time="06:00", release_zone="Factory")  # typed into config.yaml by hand
    server = signed_in(downstream, tmp_path, page, config)
    page.clock.set_fixed_time(datetime(NOW.year, 12, 31, 10, tzinfo=MEL))
    changed(page, "state", released_airing(server, f"{NOW.year + 1}-01-01T09:00:00Z"))
    page.goto(f"{server.url}/#/series")
    expect(page.get_by_role("link", name=re.compile("^Harbor Lights"))).to_contain_text("Tomorrow 06:00")


@MELBOURNE
@pytest.mark.parametrize("days", [1, -1])
def test_a_broadcast_out_on_another_day_shows_one_moment_on_every_screen(downstream, tmp_path, page, days):
    out = NOW.astimezone(MEL).date() + timedelta(days=2)
    config = configured(tmp_path)
    config["settings"]["timezone"] = "Australia/Melbourne"
    config["series"][900001].update(
        release_day=days,
        broadcast={"from": "S01E05", "start": (out - timedelta(days=days)).isoformat(), "time": "21:00"},
    )
    server = signed_in(downstream, tmp_path, page, config)
    page.clock.set_fixed_time(NOW)
    calendar = page.request.get(f"{server.url}/api/calendar?start={out - timedelta(days=2)}&days=7").json()
    moment = datetime(out.year, out.month, out.day, 21, tzinfo=MEL)
    assert [e["release"] for e in calendar if e["sxxeyy"] == "S01E05"] == [moment.isoformat()]  # the server's own
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).to_contain_text(f"Upcoming · {out:%a} 21:00")
    page.goto(f"{server.url}/#/series")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_contain_text(f"{out:%a} 21:00")
    dated = re.compile(rf"{out:%a} {out.day} \w+( {out.year})? · 21:00")
    page.goto(f"{server.url}/#/series/900001")
    expect(page.locator('[data-episode-row="1005"]')).to_contain_text(dated)
    page.goto(f"{server.url}/#/series/900001/episodes")
    expect(page.locator('[data-ep="1005"] .ep-pill')).to_have_text(dated)
    page.goto(f"{server.url}/#/series/900001/episodes/1005")
    expect(page.locator(".detail-pill")).to_have_text(dated)


@MELBOURNE
@pytest.mark.parametrize("days", [1, -1])
def test_missing_and_download_selection_follow_release_on_each_series_page(downstream, tmp_path, page, days):
    out = NOW.astimezone(MEL).date() + timedelta(days=2)
    config = configured(tmp_path)
    config["settings"]["timezone"] = "Australia/Melbourne"
    config["series"][900001].update(
        release_day=days,
        broadcast={"from": "S01E05", "start": (out - timedelta(days=days)).isoformat(), "time": "21:00"},
    )
    server = signed_in(downstream, tmp_path, page, config)
    for hour, missing in [(20, False), (21, True)]:
        page.clock.set_fixed_time(datetime(out.year, out.month, out.day, hour, tzinfo=MEL))
        page.goto(f"{server.url}/#/series/900001")
        label = "Missing" if missing else "21:00"
        expect(page.locator('[data-episode-row="1005"]')).to_contain_text(label)
        expect(page.locator("[data-batch-missing]")).to_have_text("Missing (3)" if missing else "Missing (2)")
        page.goto(f"{server.url}/#/series/900001/episodes")
        expect(page.locator('[data-ep="1005"] .ep-pill')).to_contain_text(label)
        page.get_by_role("button", name="Select Missing, Season 1").click()
        expect(page.get_by_role("checkbox", checked=True)).to_have_count(3 if missing else 2)
        page.goto(f"{server.url}/#/series/900001/episodes/1005")
        expect(page.locator(".detail-pill")).to_have_text(re.compile(label))


@MELBOURNE
@pytest.mark.parametrize("days, expected", [(1, [1003, 1004]), (-1, [1003, 1004, 1005])])
def test_library_download_missing_queues_only_released_episodes(downstream, tmp_path, page, days, expected):
    release = NOW.astimezone(MEL) + timedelta(hours=12 * days)
    config = configured(tmp_path)
    config["settings"]["timezone"] = "Australia/Melbourne"
    config["series"][900001].update(
        release_day=days,
        broadcast={
            "from": "S01E05",
            "start": (release.date() - timedelta(days=days)).isoformat(),
            "time": release.strftime("%H:%M"),
        },
    )
    server = signed_in(downstream, tmp_path, page, config)
    page.goto(f"{server.url}/#/series")
    page.get_by_role("button", name="Choose download options for Harbor Lights").click()
    with page.expect_request("**/api/ui/download") as pending:
        page.get_by_role("button", name=f"Download {len(expected)} missing episodes").click()
    assert pending.value.post_data_json["episodeIds"] == expected


def test_library_download_missing_waits_for_release_dates(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    server.warm_catalogue()

    page.route(
        "**/api/series/1/episodes",
        lambda route: route.fulfill(json=server.sonarr.episodes(1), headers={"X-DownStream-Incomplete": "1"}),
        times=1,
    )
    downloads = held(page, "ui/download")
    page.goto(f"{server.url}/#/series")
    page.get_by_role("button", name="Choose download options for Harbor Lights").click()
    page.get_by_role("button", name="Download 2 missing episodes").click()
    alert = page.get_by_role("dialog").get_by_role("alert")
    expect(alert).to_be_visible()
    expect(alert).to_have_text("DownStream is loading episodes. Try again in a moment.")
    expect(page.locator("#live")).not_to_have_text("DownStream is loading episodes. Try again in a moment.")
    assert not downloads
    assert_accessible(page)

    with page.expect_request("**/api/ui/download") as queued:
        page.get_by_role("button", name="Download 2 missing episodes").click()
    assert queued.value.post_data_json["episodeIds"] == [1003, 1004]
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert_accessible(page)


def test_library_download_missing_with_nothing_due(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    server.warm_catalogue()
    release = iso(NOW + timedelta(days=1))
    episodes = [
        {**episode, **({"release": release} if not episode["hasFile"] else {})} for episode in server.sonarr.episodes(1)
    ]
    page.route(
        "**/api/series/1/episodes",
        lambda route: route.fulfill(json=episodes),
        times=1,
    )
    downloads = held(page, "ui/download")
    page.goto(f"{server.url}/#/series")
    page.get_by_role("button", name="Choose download options for Harbor Lights").click()
    page.get_by_role("button", name="Download 2 missing episodes").click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(page.locator("#live")).to_have_text("Nothing missing")
    assert not downloads


def test_closing_the_picker_discards_its_pending_episode_check(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    server.warm_catalogue()
    episodes = held(page, "series/1/episodes")
    downloads = held(page, "ui/download")
    page.goto(f"{server.url}/#/series")
    picker = page.get_by_role("button", name="Choose download options for Harbor Lights")
    download = page.get_by_role("button", name="Download 2 missing episodes")
    picker.click()
    download.click()
    until(page, lambda: episodes)
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)

    picker.click()
    episodes[0].fulfill(json=server.sonarr.episodes(1))
    expect(download).to_be_enabled()
    assert not downloads


def evening_release(tmp_path):
    today = NOW.astimezone(MEL).date() + timedelta(days=2)
    config = configured(tmp_path)
    config["settings"]["timezone"] = "Australia/Melbourne"
    config["series"][900001]["broadcast"] = {
        "from": "S01E03",
        "start": today.isoformat(),
        "time": "21:00",
        "every": "daily",
    }
    return config, datetime(today.year, today.month, today.day, 20, 59, 50, tzinfo=MEL)


@MELBOURNE
def test_episode_page_keeps_a_delayed_release_when_the_tv_catalogue_is_busy(downstream, tmp_path, page, monkeypatch):
    config, before = evening_release(tmp_path)
    show = config["series"][900001]
    show["release_day"] = 1
    show["broadcast"]["start"] = (before.date() - timedelta(days=1)).isoformat()
    server = signed_in(downstream, tmp_path, page, config)
    read = server.web.catalogue.Shelf.read

    async def busy(shelf, **kwargs):
        if shelf.name == "tv" and kwargs.get("cached_only"):
            return None
        return await read(shelf, **kwargs)

    monkeypatch.setattr(server.web.catalogue.Shelf, "read", busy)
    page.clock.set_fixed_time(before)
    page.goto(f"{server.url}/#/series/900001/episodes/1003")
    expect(page.locator(".detail-pill")).to_contain_text("21:00")
    page.goto(f"{server.url}/#/series/900001/episodes")
    expect(page.locator('[data-ep="1003"] .ep-pill')).to_contain_text("21:00")
    page.goto(f"{server.url}/#/series/900001")
    expect(page.locator('[data-episode-row="1003"]')).to_contain_text("21:00")


@MELBOURNE
def test_open_tab_waits_for_delayed_releases_after_restart(downstream, tmp_path, page, monkeypatch):
    config, before = evening_release(tmp_path)
    show = config["series"][900001]
    show["release_day"] = 1
    show["broadcast"]["start"] = (before.date() - timedelta(days=1)).isoformat()
    server = signed_in(downstream, tmp_path, page, config)
    server.warm_catalogue()
    page.clock.set_fixed_time(before)
    page.goto(f"{server.url}/#/series")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_be_visible()

    server = downstream(config, replaces=server)
    shelf = server.web.app[server.web.catalogue.SHELVES]["tv"]
    read = shelf.read
    resume = asyncio.Event()

    async def delayed_read(**kwargs):
        if not kwargs.get("cached_only"):
            await resume.wait()
        return await read(**kwargs)

    monkeypatch.setattr(shelf, "read", delayed_read)
    cache = server.web.app[episode_cache.CACHE]
    cache.db.delete_cache_entry("catalogue.v1", "tv")
    cache.db.delete_cache_entry(episode_cache.INDEX, cache.key(server.web.COORDINATOR.sonarr_target(), 1))
    client = server.web.sonarr_sync._sonarr_client(server.web.COORDINATOR)
    monkeypatch.setattr(client, "cached_series", lambda target: [])
    with page.expect_response("**/api/series/1/episodes") as first:
        page.goto(f"{server.url}/#/series/900001/episodes")
    assert "release" not in first.value.json()[2]
    row = page.locator('[data-ep="1003"]')
    drawn(page)
    expect(on_screen(page, "Loading episodes")).to_be_attached()
    expect(row.get_by_role("checkbox")).to_have_count(0)
    server.loop.call_soon_threadsafe(resume.set)
    expect(row.locator(".ep-pill")).to_contain_text("21:00")
    expect(row.get_by_role("checkbox")).to_have_count(0)
    expect(page.get_by_role("button", name="Select Missing, Season 1")).to_have_count(0)


def _release_episode_cache_refresh(server) -> None:
    cache = server.web.app.get(server.web.episode_cache.CACHE)
    ready = getattr(cache, "ready", None)
    if ready is not None and hasattr(ready, "hold"):
        ready.hold = False
        ready.set()


def _evict_cached_episodes(server, sonarr_series_id: int) -> None:
    web = server.web
    cache = web.app.get(web.episode_cache.CACHE)
    target = web.sonarr_sync.COORDINATOR.sonarr_target()
    key = cache.key(target, sonarr_series_id)
    db = web.sonarr_sync.COORDINATOR.state_db()
    db.delete_cache_entry(web.episode_cache.ROWS, key)
    db.delete_cache_entry(web.episode_cache.INDEX, key)
    db.delete_cache_entry(web.episode_cache.CALENDAR, cache.calendar_key(target))
    cache.quality.pop(key, None)
    cache._aired.pop(key, None)
    cache._calendar_target = None
    cache._calendar_fetched_at = None
    cache.refresh_requested.add(key)


@MELBOURNE
def test_home_upcoming_fills_in_after_episode_cache_warms_on_cold_start(downstream, tmp_path, page, monkeypatch):
    import asyncio

    import tests.web.beta.conftest as beta_conftest

    class HoldingReady(beta_conftest._TrackedReady):
        def __init__(self) -> None:
            super().__init__()
            self.hold = True

    monkeypatch.setattr(beta_conftest, "_TrackedReady", HoldingReady)

    config, before = evening_release(tmp_path)
    config["series"][900001]["release_time"] = "20:00"
    server = downstream(config)
    _evict_cached_episodes(server, 1)
    warm_episodes = {"ready": False}
    local_calendar_calls: list[int] = []
    web = server.web
    cache = web.app.get(web.episode_cache.CACHE)
    read_saved = cache.cached_with_saved
    local_calendar = web._local_calendar_items

    def cached_with_saved_cold(target, revisions):
        if not warm_episodes["ready"]:
            return {}
        return read_saved(target, revisions)

    def local_calendar_cold(snapshot, episode_cache, target, config, start, end, now, runs, coord):
        local_calendar_calls.append(1)
        if not warm_episodes["ready"]:
            missing = {str(series["id"]) for series in snapshot.get("series", []) if series.get("id") is not None}
            return [], missing
        return local_calendar(snapshot, episode_cache, target, config, start, end, now, runs, coord)

    cache.cached_with_saved = cached_with_saved_cold
    monkeypatch.setattr(server.web, "_local_calendar_items", local_calendar_cold)

    async def _tv_snapshot_ready() -> bool:
        shelf = web.app[web.catalogue.SHELVES]["tv"]
        snapshot = await shelf.read(cached_only=True)
        return bool(snapshot and snapshot.get("versions"))

    def snapshot_ready() -> bool:
        return asyncio.run_coroutine_threadsafe(_tv_snapshot_ready(), server.loop).result(2)

    wait_until(snapshot_ready, 15)

    calendar_payloads: list = []
    calendar_requests: list[str] = []
    home_calendar = re.compile(r"/api/calendar\?.*\bdays=20\b")

    def record_calendar(response) -> None:
        if home_calendar.search(response.url) and response.ok:
            calendar_payloads.append(response.json())

    page.on("response", record_calendar)
    page.on(
        "request",
        lambda req: calendar_requests.append(req.url) if home_calendar.search(req.url) else None,
    )

    server.log_in(page)
    page.clock.install(time=before - timedelta(hours=2))
    page.goto(server.url)
    expect(page.locator("[data-home-hero]")).to_contain_text("Today 20:00")
    wait_until(lambda: len(calendar_payloads) >= 1)
    assert local_calendar_calls, "Home calendar should use the local catalogue path"
    assert calendar_payloads[0] == []
    assert page.request.get(f"{server.url}/api/missing").json().get("incomplete") is True
    upcoming_empty = page.locator(".home-upcoming-empty")
    expect(upcoming_empty).to_contain_text("Checking upcoming releases")
    expect(upcoming_empty).not_to_contain_text("No upcoming releases in the next 3 days")

    requests_before_poll = len(calendar_requests)

    def home_calendar_response(response) -> bool:
        return home_calendar.search(response.url) and response.ok

    with page.expect_response(home_calendar_response) as polled:
        page.clock.run_for(1_000)
    polled_calendar = polled.value.json()
    calendar_payloads.append(polled_calendar)
    assert len(calendar_requests) > requests_before_poll
    assert polled_calendar == []

    async def _warm_episodes() -> None:
        cache = server.web.app.get(server.web.episode_cache.CACHE)
        index = await cache._hydrate_index()
        await cache.refresh_calendar(force=True, _index=index)
        await cache.refresh(_index=index)

    _release_episode_cache_refresh(server)
    asyncio.run_coroutine_threadsafe(_warm_episodes(), server.loop).result(15)
    warm_episodes["ready"] = True
    assert page.request.get(f"{server.url}/api/missing").json().get("incomplete") is False

    with page.expect_response(home_calendar_response, timeout=60_000) as warmed:
        page.clock.run_for(30_000)
    warmed_calendar = warmed.value.json()
    calendar_payloads.append(warmed_calendar)
    assert any(ep.get("sxxeyy") == "S01E04" for ep in warmed_calendar)

    tomorrow = page.locator(".home-upcoming-card").filter(has_text="S01E04")
    expect(tomorrow).to_contain_text("20:00", timeout=15_000)
    assert len(calendar_requests) >= 3


@MELBOURNE
def test_home_shows_empty_upcoming_when_the_calendar_has_no_near_releases(downstream, tmp_path, page):
    config, before = evening_release(tmp_path)
    far = before.date() + timedelta(days=10)
    config["series"][900001]["broadcast"].update({"from": "S01E01", "start": far.isoformat()})
    server = signed_in(downstream, tmp_path, page, config)
    server.warm_catalogue()
    page.clock.set_fixed_time(before - timedelta(hours=2))
    page.goto(server.url)
    expect(page.locator(".home-upcoming-empty")).to_contain_text("No upcoming releases in the next 3 days.")


@MELBOURNE
def test_saved_release_time_updates_home_and_library(downstream, tmp_path, page):
    config, before = evening_release(tmp_path)
    config["series"][900001]["release_time"] = "20:00"
    server = signed_in(downstream, tmp_path, page, config)
    server.warm_catalogue()
    page.clock.set_fixed_time(before - timedelta(hours=2))
    page.goto(server.url)
    expect(page.locator("[data-home-hero]")).to_contain_text("Today 20:00")
    tomorrow = page.locator(".home-upcoming-card").filter(has_text="S01E04")
    expect(tomorrow).to_contain_text("20:00")
    page.goto(f"{server.url}/#/series/900001")
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog")
    sheet.get_by_text("Release Schedule", exact=True).click()
    sheet.get_by_label("Release Time", exact=True).fill("22:00")
    sheet.get_by_role("button", name="Save", exact=True).click()
    expect(sheet).not_to_be_visible()
    assert server.config()["series"][900001]["release_time"] == "22:00"
    page.goto(f"{server.url}/#/")
    expect(page.locator("[data-home-hero]")).to_contain_text("Today 22:00")
    expect(tomorrow).to_contain_text("22:00")
    page.goto(f"{server.url}/#/series")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_contain_text("Today 22:00")


@MELBOURNE
def test_home_links_to_the_corrected_episode_at_the_same_release_time(downstream, tmp_path, page):
    config, before = evening_release(tmp_path)
    config["series"][900001]["release_time"] = "21:00"
    server = signed_in(downstream, tmp_path, page, config)
    page.clock.set_fixed_time(before - timedelta(hours=2))
    page.goto(server.url)
    hero = page.locator("[data-home-hero]")
    expect(hero).to_contain_text("S01E03")
    expect(hero).to_have_attribute("href", "#/series/900001/episodes/1003")
    page.goto(f"{server.url}/#/series/900001")
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog")
    sheet.get_by_text("Broadcast Schedule", exact=True).click()
    sheet.get_by_label("First Episode Code").fill("S01E04")
    sheet.get_by_label("Broadcast Time").fill("20:00")
    sheet.get_by_role("button", name="Save", exact=True).click()
    expect(sheet).not_to_be_visible()
    assert server.config()["series"][900001]["broadcast"]["from"] == "S01E04"
    page.goto(f"{server.url}/#/")
    expect(hero).to_contain_text("Today 21:00")
    expect(hero).to_contain_text("S01E04")
    expect(hero).to_have_attribute("href", "#/series/900001/episodes/1004")


@MELBOURNE
def test_home_catch_up_count_advances_at_a_delayed_release(downstream, tmp_path, page, monkeypatch):
    config, before = evening_release(tmp_path)
    show = config["series"][900001]
    show["release_day"] = 1
    show["broadcast"].update({"from": "S01E04", "start": (before.date() - timedelta(days=1)).isoformat()})
    server = signed_in(downstream, tmp_path, page, config)
    now = before

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(server.web, "datetime", Clock)
    requests = []
    page.on("request", lambda request: request.url.endswith("/api/missing") and requests.append(request.url))
    page.clock.install(time=before - timedelta(minutes=1))
    page.goto(server.url)
    count = page.locator('a[href="#/downloads/catchup"] .num')
    expect(count).to_have_text("1")
    expect(page.locator("[data-home-hero]")).to_contain_text("S01E04")
    wait_until(lambda: len(requests) >= 1)
    missing_before_release = len(requests)
    page.clock.fast_forward("01:00")
    expect(count).to_have_text("1")
    assert len(requests) == missing_before_release
    now = before + timedelta(minutes=2, seconds=13)
    with page.expect_response("**/api/missing") as response:
        page.clock.fast_forward("02:13")
    items = response.value.json()["items"]
    assert [ep["episodeId"] for ep in items] == [1003, 1004]
    expect(count).to_have_text("2")


@MELBOURNE
def test_home_advances_to_the_next_release_of_the_same_series(downstream, tmp_path, page):
    config, before = evening_release(tmp_path)
    config["series"][900002] = {
        "service": "ATVP",
        "title": SERIES[1][3],
        "broadcast": {"from": "S01E05", "start": (before.date() + timedelta(days=1)).isoformat(), "time": "22:00"},
    }
    server = signed_in(downstream, tmp_path, page, config)
    page.clock.install(time=before)
    page.goto(server.url)
    hero = page.locator("[data-home-hero]")
    expect(hero).to_contain_text("Today 21:00")
    expect(hero).to_contain_text("S01E03")
    page.clock.fast_forward("02:13")
    expect(hero).to_contain_text("Tomorrow 21:00")
    expect(hero).to_contain_text("Harbor Lights")
    expect(hero).to_contain_text("S01E04")


@MELBOURNE
def test_library_offers_download_missing_when_the_release_passes(downstream, tmp_path, page):
    config, before = evening_release(tmp_path)
    server = signed_in(downstream, tmp_path, page, config)
    page.clock.install(time=before)
    page.goto(f"{server.url}/#/series")
    tile = page.locator('.lib-tile[data-item-key="900001"]')
    expect(tile).to_contain_text("Today 21:00")
    page.clock.fast_forward("02:13")
    expect(tile).to_contain_text("1 missing")
    page.get_by_role("button", name="Choose download options for Harbor Lights").click()
    with page.expect_request("**/api/ui/download") as pending:
        page.get_by_role("button", name="Download 1 missing episode").click()
    assert pending.value.post_data_json["episodeIds"] == [1003]


@MELBOURNE
def test_home_features_the_first_release_and_keeps_yesterdays_later_one(downstream, tmp_path, page):
    today = NOW.astimezone(MEL).date() + timedelta(days=2)
    config = configured(tmp_path)
    config["settings"]["timezone"] = "Australia/Melbourne"
    config["series"][900001].update(
        release_day=1,
        broadcast={"from": "S01E05", "start": (today - timedelta(days=1)).isoformat(), "time": "21:00"},
    )
    config["series"][900002] = {
        "service": "ATVP",
        "title": SERIES[1][3],
        "broadcast": {"from": "S01E05", "start": today.isoformat(), "time": "19:00"},
    }
    server = signed_in(downstream, tmp_path, page, config)
    server.warm_catalogue()
    page.clock.install(time=datetime(today.year, today.month, today.day, 18, tzinfo=MEL))
    page.goto(server.url)
    expect(page.locator("[data-home-hero]")).to_contain_text("The Long Field")
    expect(page.locator("[data-home-hero]")).to_contain_text("Today 19:00")
    upcoming = page.locator(".home-upcoming-card").filter(has_text="Harbor Lights")
    expect(upcoming).to_contain_text("21:00")
    page.clock.fast_forward("03:00:00")
    expect(page.locator("[data-home-hero]")).not_to_contain_text("Upcoming")
    expect(upcoming).to_have_count(0)


def test_series_settings_actions_stay_in_reach_through_the_last_override(downstream, tmp_path, screen):
    title = "HarborLights" * 6
    changed(screen, "state", airing(None, title=title))
    opened(downstream, tmp_path, screen, "/900001")
    series_action(screen, "Series Settings").click()
    sheet = screen.get_by_role("dialog", name=f"{title} Settings")
    save = sheet.get_by_role("button", name="Save")
    cancel = sheet.get_by_role("button", name="Cancel")
    expect(save).to_be_in_viewport(ratio=1)
    expect(cancel).to_be_in_viewport(ratio=1)
    overrides = sheet.get_by_text("Service Overrides", exact=True)
    last = sheet.get_by_label("Fallback Profiles")
    expect(last).to_be_hidden()
    overrides.press("Enter")
    screen.keyboard.press("Tab")
    expect(sheet.get_by_label("Service Options")).to_be_focused()
    screen.keyboard.press("Tab")
    expect(last).to_be_focused()
    expect(last).to_be_in_viewport(ratio=1)
    expect(save).to_be_in_viewport(ratio=1)
    expect(cancel).to_be_in_viewport(ratio=1)
    cancel.click()
    expect(sheet).not_to_be_visible()


def test_series_settings_keep_edits_when_changing_sections(downstream, tmp_path, screen):
    opened(downstream, tmp_path, screen, "/900001")
    series_action(screen, "Series Settings").click()
    sheet = screen.get_by_role("dialog")
    quality = sheet.get_by_label("Quality Priority")
    expect(quality).to_be_in_viewport(ratio=1)
    quality.select_option("off")
    for section, label in (
        ("Release Schedule", "Release Time"),
        ("Broadcast Schedule", "First Episode Date"),
        ("Episode Numbering", "Parts per Episode"),
        ("Naming", "File Name Pattern"),
        ("Service Overrides", "Service Options (--flag value)"),
    ):
        toggle = sheet.get_by_text(section, exact=True)
        field = sheet.get_by_label(label, exact=True)
        expect(field).to_be_hidden()
        toggle.press("Space")
        expect(field).to_be_visible()
        toggle.press("Enter")
        expect(field).to_be_hidden()
    expect(quality).to_have_value("off")


def test_series_settings_save_common_edits_without_rewriting_other_options(downstream, tmp_path, page):
    config = rich(tmp_path)
    config["series"][900001].update(
        service_options={"--limit": 3, "--preview": False, "--label": "New  York"},
        sonarr_order="aired",
    )
    server = opened(downstream, tmp_path, page, "/900001", config)

    def saved():
        return page.request.get(f"{server.url}/api/ui/config", headers=HEADERS).json()["config"]["series"]["900001"]

    before = saved()
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog")
    skip = sheet.get_by_role("switch", name="Skip Quality Upgrades")
    skip.check()
    sheet.get_by_role("button", name="Save").click()
    expect(sheet).not_to_be_visible()
    page.reload()
    series_action(page, "Series Settings").click()
    expect(skip).to_be_checked()
    assert saved() == {**before, "skip_upgrades": True}


def test_series_settings_prevent_edits_during_both_save_requests(downstream, tmp_path, screen):
    opened(downstream, tmp_path, screen, "/900001")
    series_action(screen, "Series Settings").click()
    sheet = screen.get_by_role("dialog")
    hidden = sheet.get_by_label("Hide from Schedule")
    hidden.check()
    since = sheet.get_by_label("Download Since")
    since.fill("2026-10-01")
    held: list[Route] = []
    screen.route(re.compile(r"/api/(ui/config|hidden)$"), lambda route: held.append(route), times=2)
    since.press("Enter")
    for path in ("/api/ui/config", "/api/hidden"):
        wait_until(lambda: screen.evaluate("1") and held)
        route = held.pop()
        assert route.request.url.endswith(path)
        box = since.bounding_box()
        screen.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        screen.keyboard.type("9")
        expect(since).to_have_value("2026-10-01")
        route.continue_()
    expect(sheet).not_to_be_visible()
    screen.reload()
    series_action(screen, "Series Settings").click()
    expect(since).to_have_value("2026-10-01")
    expect(hidden).to_be_checked()


def test_series_settings_allow_correction_after_hide_from_schedule_fails(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001")
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog")
    hidden = sheet.get_by_label("Hide from Schedule")
    skip = sheet.get_by_label("Skip Quality Upgrades")
    hidden.check()
    skip.check()
    sheet.get_by_text("Service Overrides", exact=True).click()
    options = sheet.get_by_label("Service Options")
    options.fill("--region us")
    page.route("**/api/hidden", lambda route: route.abort(), times=1)
    save = sheet.get_by_role("button", name="Save")
    save.click()
    expect(sheet.get_by_role("alert")).to_contain_text("Hide from Schedule failed")
    expect(hidden).to_be_focused()
    expect(hidden).to_be_checked()
    skip.uncheck()
    options.fill("--region us\n--limit 3")
    save.click()
    expect(sheet).not_to_be_visible()
    page.reload()
    series_action(page, "Series Settings").click()
    expect(hidden).to_be_checked()
    expect(skip).not_to_be_checked()
    sheet.get_by_text("Service Overrides", exact=True).click()
    assert set(options.input_value().splitlines()) == {"--region us", "--limit 3"}


def test_editing_one_service_option_keeps_the_other_flags_intact(downstream, tmp_path, page):
    config = configured(tmp_path)
    flags = {"--limit": 3, "--preview": False, "--label": "New  York", "--other": "Los  Angeles"}
    config["series"][900001]["service_options"] = flags
    server = opened(downstream, tmp_path, page, "/900001", config)
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog")
    sheet.get_by_text("Service Overrides", exact=True).click()
    options = sheet.get_by_label("Service Options")
    options.fill(options.input_value().replace("New  York", "New York") + "\n--region us")
    sheet.get_by_role("button", name="Save").click()
    expect(sheet).not_to_be_visible()
    saved = page.request.get(f"{server.url}/api/ui/config", headers=HEADERS).json()["config"]
    assert saved["series"]["900001"]["service_options"] == {**flags, "--label": "New York", "--region": "us"}


def test_series_settings_reveal_the_field_to_correct(downstream, tmp_path, screen):
    opened(downstream, tmp_path, screen, "/900001")
    cases = [
        ("Release Schedule", "Release Day Offset", "-15", "-14"),
        ("Release Schedule", "Release Time Zone", "Mars/Olympus", "Europe/Paris"),
        ("Audio & Subtitles", "Accepted Audio Languages", "x-" * 1500, "fr"),
        ("Audio & Subtitles", "Preferred Audio Language", "all", "fr"),
        ("Audio & Subtitles", "Accepted Subtitles", "best", "en"),
        ("Service Overrides", "Service Options (--flag value)", "missing-dashes", "--region us"),
    ]
    for section, label, invalid, correction in cases:
        series_action(screen, "Series Settings").click()
        sheet = screen.get_by_role("dialog")
        sheet.get_by_label("Quality Priority").select_option("off")
        sheet.get_by_label("Download Since").fill("2026-10-01")
        toggle = sheet.get_by_text(section, exact=True)
        field = sheet.get_by_label(label, exact=True)
        toggle.click()
        field.fill(invalid)
        toggle.click()
        save = sheet.get_by_role("button", name="Save")
        save.click()
        alert = sheet.get_by_role("alert")
        expect(alert).to_be_in_viewport(ratio=1)
        expect(field).to_have_accessible_description(alert.inner_text())
        expect(field).to_be_focused()
        expect(field).to_be_in_viewport(ratio=1)
        expect(field).to_have_value(invalid)
        expect(save).to_be_in_viewport(ratio=1)
        field.fill(correction)
        expect(alert).to_have_count(0)
        save.click()
        expect(sheet).not_to_be_visible()


@pytest.mark.parametrize(
    ("label", "value", "saved"),
    [
        ("First Episode Code", "S02E03", "S02E03"),
        ("Cadence", "daily", "daily"),
        ("Days (mon, tue...)", "MON, Thursday 6", "mon, thu, sun"),
    ],
)
def test_series_settings_keep_a_partial_broadcast_until_date_and_time_are_set(
    downstream, tmp_path, page, label, value, saved
):
    opened(downstream, tmp_path, page, "/900001")
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog")
    broadcast = sheet.get_by_text("Broadcast Schedule", exact=True)
    broadcast.click()
    field = sheet.get_by_label(label, exact=True)
    if label == "Cadence":
        field.select_option(value)
    else:
        field.fill(value)
    save = sheet.get_by_role("button", name="Save")
    for required, correction in (("First Episode Date", "2026-10-01"), ("Broadcast Time", "20:30")):
        broadcast.click()
        save.click()
        expect(sheet.get_by_label(required)).to_be_focused()
        expect(field).to_have_value(value)
        sheet.get_by_label(required).fill(correction)
    save.click()
    expect(sheet).not_to_be_visible()
    page.reload()
    series_action(page, "Series Settings").click()
    broadcast.click()
    expect(field).to_have_value(saved)


def test_series_settings_reject_invalid_days_and_allow_clearing_a_broadcast(downstream, tmp_path, screen):
    config = configured(tmp_path)
    config["series"][900001]["broadcast"] = {
        "start": "2026-10-01",
        "time": "20:30",
        "days": [3],
        "from": "S02E03",
        "per_evening": 2,
        "gap": 45,
    }
    server = opened(downstream, tmp_path, screen, "/900001", config)
    series_action(screen, "Series Settings").click()
    sheet = screen.get_by_role("dialog")
    broadcast = sheet.get_by_text("Broadcast Schedule", exact=True)
    broadcast.click()
    days = sheet.get_by_label("Days (mon, tue...)")
    save = sheet.get_by_role("button", name="Save")
    for invalid in ("mon, 7", "monkey"):
        days.fill(invalid)
        broadcast.click()
        save.click()
        expect(days).to_be_focused()
        expect(days).to_have_value(invalid)
    for label in ("First Episode Date", "Broadcast Time", "Days (mon, tue...)"):
        sheet.get_by_label(label).fill("")
    save.click()
    expect(sheet).not_to_be_visible()
    saved = screen.request.get(f"{server.url}/api/ui/config", headers=HEADERS).json()["config"]
    assert "broadcast" not in saved["series"]["900001"]


def test_series_settings_reveal_a_rejected_broadcast_from_a_deep_override(downstream, tmp_path, screen):
    server = opened(downstream, tmp_path, screen, "/900001", rich(tmp_path))
    cases = [
        ("Broadcast Time", "8pm", "20:39"),
        ("First Episode Date", "2026-02-30", "20261001"),
        ("First Episode Code", "1x2", "s2e3"),
    ]
    for label, invalid, correction in cases:
        series_action(screen, "Series Settings").click()
        sheet = screen.get_by_role("dialog")
        broadcast = sheet.get_by_text("Broadcast Schedule", exact=True)
        broadcast.click()
        sheet.get_by_label("First Episode Date").fill("2026-10-01")
        sheet.get_by_label("Broadcast Time").fill("20:39")
        field = sheet.get_by_label(label, exact=True)
        field.fill(invalid)
        broadcast.click()
        sheet.get_by_text("Episode Numbering", exact=True).click()
        sheet.get_by_text("Service Overrides", exact=True).click()
        sheet.get_by_label("Service Options").fill("--region gb")
        save = sheet.get_by_role("button", name="Save")
        save.click()

        alert = sheet.get_by_role("alert")
        expect(alert).to_be_visible()
        expect(field).to_be_in_viewport(ratio=1)
        expect(field).to_be_focused()
        expect(field).to_have_value(invalid)
        expect(field).to_have_attribute("aria-invalid", "true")
        expect(field).to_have_accessible_description(alert.inner_text())
        expect(alert).to_be_in_viewport(ratio=1)
        field.fill(correction)
        expect(alert).to_have_count(0)
        expect(field).not_to_have_attribute("aria-invalid", "true")
        expect(field).to_have_accessible_description("")
        save.click()
        expect(sheet).not_to_be_visible()
        saved = screen.request.get(f"{server.url}/api/ui/config", headers=HEADERS).json()["config"]["series"]["900001"]
        assert saved["broadcast"]["start"] == "2026-10-01"
        assert saved["broadcast"]["time"] == "20:39"
        assert saved["broadcast"]["from"] == ("S2E3" if label == "First Episode Code" else "S01E01")
        assert saved["service_options"] == {"--region": "gb"}


def test_series_settings_reveal_an_empty_custom_priority(downstream, tmp_path, page):
    config = configured(tmp_path)
    flags = {"--quality": 720, "--tag": "New  York", "--sub-track-name-template": " {name} ", "--sub-format": ""}
    config["series"][900001]["options"] = flags
    server = opened(downstream, tmp_path, page, "/900001", config)
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog")
    options = sheet.get_by_text("Download Options", exact=True)
    options.click()
    sheet.get_by_label("Range Priority", exact=True).select_option("custom")
    options.click()
    sheet.get_by_role("button", name="Save").click()
    expect(sheet.get_by_role("alert")).to_contain_text("Range Priority needs a value")
    expect(sheet.get_by_label("Range Priority value")).to_be_focused()
    sheet.get_by_label("Range Priority", exact=True).select_option("clear")
    sheet.get_by_role("button", name="Save").click()
    expect(sheet).not_to_be_visible()
    saved = page.request.get(f"{server.url}/api/ui/config", headers=HEADERS).json()["config"]
    assert saved["series"]["900001"]["options"] == {**flags, "--range-priority": {"clear": True}}


def test_series_settings_do_not_shift_a_release_learned_while_editing_the_zone(downstream, tmp_path, page):
    server = opened(downstream, tmp_path, page, "/900001")
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog")
    sheet.get_by_text("Release Schedule", exact=True).click()
    sheet.get_by_label("Release Time Zone").fill("Europe/Paris")
    url = f"{server.url}/api/ui/config"
    series = page.request.get(url, headers=HEADERS).json()["config"]["series"]["900001"]
    learned = save_config(page, server.url, {"series:900001": {**series, "release_time": "14:00"}})
    assert learned.ok
    before = page.request.get(url, headers=HEADERS).json()["config"]["series"]["900001"]
    assert before["release_time"] == "14:00" and "release_zone" not in before
    with page.expect_response(url) as saved:
        sheet.get_by_role("button", name="Save").click()
    assert saved.value.status == 409
    expect(sheet.get_by_role("alert")).to_contain_text("changed elsewhere")
    assert page.request.get(url, headers=HEADERS).json()["config"]["series"]["900001"] == before


def test_series_settings_focuses_invalid_options_before_overrides(downstream, tmp_path, screen):
    opened(downstream, tmp_path, screen, "/900001")
    series_action(screen, "Series Settings").click()
    sheet = screen.get_by_role("dialog")
    save = sheet.get_by_role("button", name="Save")
    options = sheet.get_by_label("Download Options")
    priority = sheet.get_by_label("Range Priority", exact=True)
    value = sheet.get_by_label("Range Priority value")
    overrides = sheet.get_by_label("Service Options")
    broadcast = sheet.get_by_text("Broadcast Schedule", exact=True)
    broadcast.click()
    date = sheet.get_by_label("First Episode Date")
    date.fill("2026-10-01")
    broadcast.click()
    section = sheet.get_by_text("Download Options", exact=True)
    section.click()
    options.fill("--range-priority SDR")
    priority.select_option("custom")
    section.click()
    sheet.get_by_text("Service Overrides", exact=True).click()
    overrides.fill("missing-dashes")
    sheet.get_by_text("Service Overrides", exact=True).click()
    save.click()

    time = sheet.get_by_label("Broadcast Time")
    expect(time).to_be_focused()
    expect(time).to_have_accessible_description("Enter the broadcast time.")
    expect(options).to_be_visible()
    expect(overrides).to_be_visible()
    date.fill("")
    section.click()
    save.click()
    expect(time).not_to_have_attribute("aria-invalid", "true")
    message = "Use the Range Priority control instead of typing --range-priority here"
    expect(options).to_be_focused()
    expect(options).to_have_accessible_description(message)
    expect(on_screen(sheet, message)).to_be_in_viewport(ratio=1)
    expect(value).to_have_accessible_description("Range Priority needs a value, or choose Clear (empty)")
    expect(overrides).to_have_accessible_description("Use one distinct flag per line, starting with a dash.")
    options.fill("")
    expect(on_screen(sheet, message)).to_have_count(0)
    save.click()

    message = "Range Priority needs a value, or choose Clear (empty)"
    expect(value).to_be_focused()
    expect(value).to_have_accessible_description(message)
    expect(on_screen(sheet, message)).to_have_count(1)
    expect(on_screen(sheet, "Use one distinct flag per line, starting with a dash.")).to_have_count(1)
    expect(on_screen(sheet, message)).to_be_in_viewport(ratio=1)
    priority.select_option("inherit")
    expect(on_screen(sheet, message)).to_have_count(0)
    save.click()
    expect(overrides).to_be_focused()
    expect(overrides).to_have_value("missing-dashes")


def test_series_settings_keeps_edits_and_save_in_reach_after_a_server_failure(downstream, tmp_path, screen):
    opened(downstream, tmp_path, screen, "/900001")
    series_action(screen, "Series Settings").click()
    sheet = screen.get_by_role("dialog")
    release = sheet.get_by_label("Release Time", exact=True)
    sheet.get_by_text("Release Schedule", exact=True).click()
    release.fill("23:30")
    sheet.get_by_text("Service Overrides", exact=True).click()
    overrides = sheet.get_by_label("Service Options")
    overrides.fill("--region us")
    save = sheet.get_by_role("button", name="Save")
    errors = iter(["DownStream is restarting", "Try again shortly"])
    screen.route(
        "**/api/ui/config",
        lambda route: route.fulfill(status=502, content_type="text/plain", body=next(errors)),
        times=2,
    )
    with screen.expect_response("**/api/ui/config") as failed:
        sheet.get_by_label("Fallback Profiles").press("Enter")
    assert failed.value.status == 502

    alert = sheet.get_by_role("alert")
    expect(alert).to_have_text("DownStream is restarting")
    expect(alert).to_be_in_viewport(ratio=1)
    expect(save).to_be_in_viewport(ratio=1)
    expect(save).to_be_focused()
    expect(release).to_have_value("23:30")
    expect(overrides).to_have_value("--region us")

    save.click()
    expect(alert).to_have_text("Try again shortly")
    expect(alert).to_have_count(1)
    expect(save).to_be_focused()
    overrides.fill("")
    expect(alert).to_have_count(0)
    with screen.expect_response("**/api/ui/config") as retried:
        save.click()
    assert retried.value.ok
    expect(sheet).to_have_count(0)
    series_action(screen, "Series Settings").click()
    sheet.get_by_text("Release Schedule", exact=True).click()
    expect(release).to_have_value("23:30")
    expect(alert).to_have_count(0)


def test_series_settings_escape_then_continue_keeps_the_draft_and_focus(downstream, tmp_path, screen):
    opened(downstream, tmp_path, screen, "/900001")
    series_action(screen, "Series Settings").click()
    on_screen(screen, "Naming", exact=True).click()
    pattern = screen.get_by_label("File Name Pattern")
    pattern.fill("My draft")
    screen.keyboard.press("Escape")
    prompt = screen.get_by_role("dialog", name="Save Changes to Series Settings?")
    expect(prompt.get_by_role("button", name="Continue Editing")).to_be_focused()
    screen.keyboard.press("Enter")
    expect(pattern).to_have_value("My draft")
    expect(pattern).to_be_focused()
    naming = on_screen(screen, "Naming", exact=True)
    naming.click()
    expect(pattern).to_be_hidden()
    screen.get_by_role("button", name="Cancel", exact=True).click()
    prompt.get_by_role("button", name="Continue Editing").click()
    expect(naming).to_be_focused()
    naming.press("Enter")
    expect(pattern).to_have_value("My draft")


def test_series_settings_cancel_and_discard_leave_without_saving(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001")
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method == "PUT" or r.url.endswith("/api/hidden") else None)
    settings = page.get_by_role("button", name="Series actions")
    activate(series_action(page, "Series Settings"))
    hide = page.get_by_role("switch", name="Hide from Schedule")
    if is_webkit(page):
        hide.press("Space")
    else:
        hide.check()
    page.get_by_role("button", name="Cancel", exact=True).click()
    page.get_by_role("button", name="Continue Editing").click()
    expect(hide).to_be_focused()
    expect(hide).to_be_checked()
    page.get_by_role("button", name="Cancel", exact=True).click()
    page.get_by_role("button", name="Discard Changes").click()
    expect(settings).to_be_focused()
    series_action(page, "Series Settings").click()
    expect(hide).not_to_be_checked()
    assert writes == []


def series_settings_from_list(downstream, tmp_path, page: Page):
    opened(downstream, tmp_path, page)
    page.get_by_role("link", name=re.compile("^Harbor Lights")).click()
    settings = page.get_by_role("button", name="Series actions")
    activate(series_action(page, "Series Settings"))
    return settings


def held_series_saves(page: Page) -> list[Route]:
    saves: list[Route] = []
    page.route("**/api/ui/config", lambda r: saves.append(r) if r.request.method == "PUT" else r.fallback())
    return saves


def test_series_settings_back_can_be_interrupted_and_retried(downstream, tmp_path, page):
    series_settings_from_list(downstream, tmp_path, page)
    on_screen(page, "Naming", exact=True).click()
    pattern = page.get_by_label("File Name Pattern")
    pattern.fill("Back draft")
    page.go_back()
    prompt = page.get_by_role("dialog", name="Save Changes to Series Settings?")
    expect(prompt).to_be_visible()
    page.keyboard.press("Escape")
    expect(page).to_have_url(re.compile(r"#/series/900001$"))
    expect(pattern).to_have_value("Back draft")
    expect(pattern).to_be_focused()
    page.go_back()
    prompt.get_by_role("button", name="Discard Changes").click()
    expect(page).to_have_url(re.compile(r"#/series$"))
    expect(heading(page, "Library")).to_be_visible()
    page.go_forward()
    series_action(page, "Series Settings").click()
    expect(pattern).to_have_value("Harbor Lights")


def test_series_settings_save_before_back_writes_once_then_navigates(downstream, tmp_path, page):
    series_settings_from_list(downstream, tmp_path, page)
    on_screen(page, "Naming", exact=True).click()
    pattern = page.get_by_label("File Name Pattern")
    pattern.fill("Saved pattern")
    saves = held_series_saves(page)
    page.go_back()
    page.get_by_role("button", name="Save Changes").click()
    until(page, lambda: saves)
    expect(pattern).to_have_value("Saved pattern")
    pattern.press("Enter")
    page.keyboard.press("Escape")
    expect(heading(page, "Library")).not_to_be_visible()
    assert saves[0].request.post_data_json["series"]["900001"]["file_name"] == "Saved pattern"
    with page.expect_response("**/api/ui/config"):
        saves[0].continue_()
    expect(heading(page, "Library")).to_be_visible()
    expect(page).to_have_url(re.compile(r"#/series$"))
    assert len(saves) == 1
    page.go_forward()
    series_action(page, "Series Settings").click()
    expect(pattern).to_have_value("Saved pattern")


def test_series_settings_validation_keeps_the_draft_on_the_series(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001")
    series_action(page, "Series Settings").click()
    on_screen(page, "Service Overrides", exact=True).click()
    overrides = page.get_by_label("Service Options (--flag value)")
    overrides.fill("missing-dashes")
    on_screen(page, "Service Overrides", exact=True).click()
    page.evaluate("location.hash = '#/schedule'")
    page.get_by_role("button", name="Save Changes").click()
    message = "Use one distinct flag per line, starting with a dash."
    expect(on_screen(page, message)).to_be_visible()
    expect(overrides).to_have_accessible_description(message)
    expect(overrides).to_be_focused()
    expect(page).to_have_url(re.compile(r"#/series/900001$"))
    expect(overrides).to_have_value("missing-dashes")
    overrides.fill("")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)


def test_series_settings_back_waits_for_an_existing_save_and_keeps_a_failed_draft(downstream, tmp_path, page):
    series_settings_from_list(downstream, tmp_path, page)
    on_screen(page, "Naming", exact=True).click()
    pattern = page.get_by_label("File Name Pattern")
    pattern.fill("Retry me")
    saves = held_series_saves(page)
    page.get_by_role("button", name="Save", exact=True).click()
    until(page, lambda: saves)
    page.go_back()
    saves[0].abort()
    expect(page.get_by_role("alert")).to_contain_text("DownStream stopped answering")
    expect(page).to_have_url(re.compile(r"#/series/900001$"))
    expect(pattern).to_have_value("Retry me")
    expect(pattern).to_be_editable()
    page.go_back()
    page.get_by_role("button", name="Save Changes").click()
    until(page, lambda: len(saves) == 2)
    with page.expect_response("**/api/ui/config"):
        saves[1].continue_()
    expect(heading(page, "Library")).to_be_visible()
    assert len(saves) == 2


def test_series_settings_only_warn_on_unload_or_close_while_changed(downstream, tmp_path, page):
    settings = series_settings_from_list(downstream, tmp_path, page)
    on_screen(page, "Broadcast Schedule", exact=True).click()
    cadence = page.get_by_label("Cadence")
    expect(cadence).to_have_value("weekly")
    warnings = []

    def stay(dialog):
        warnings.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", stay)
    cadence.select_option("daily")
    with page.expect_event("dialog"):
        page.evaluate("location.reload()")
    expect(cadence).to_have_value("daily")
    cadence.select_option("weekly")
    page.get_by_role("button", name="Cancel", exact=True).click()
    expect(settings).to_be_focused()
    series_action(page, "Series Settings").click()
    expect(cadence).to_have_value("weekly")
    page.go_back()
    expect(heading(page, "Library")).to_be_visible()
    page.go_forward()
    series_action(page, "Series Settings").click()
    saves = held_series_saves(page)
    page.get_by_role("button", name="Save", exact=True).click()
    until(page, lambda: saves)
    page.evaluate("location.reload()")
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert warnings == ["beforeunload"]


def test_series_settings_partial_save_preserves_the_unsaved_schedule_choice(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001")
    series_action(page, "Series Settings").click()
    on_screen(page, "Naming", exact=True).click()
    pattern = page.get_by_label("File Name Pattern")
    pattern.fill("Saved before the schedule update")
    hide = page.get_by_role("switch", name="Hide from Schedule")
    hide.check()
    page.route("**/api/hidden", lambda r: r.abort(), times=1)
    page.evaluate("location.hash = '#/series'")
    page.get_by_role("button", name="Save Changes").click()
    expect(page.get_by_role("alert")).to_contain_text("Hide from Schedule failed")
    expect(page).to_have_url(re.compile(r"#/series/900001$"))
    expect(hide).to_be_checked()
    hide.uncheck()
    pattern.fill("Harbor Lights")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Continue Editing").click()
    hide.check()
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    series_action(page, "Series Settings").click()
    expect(hide).to_be_checked()


def test_series_settings_keeps_edits_made_while_the_save_is_pending(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001")
    suggestion = {"time": "06:00", "day": 1, "episodes": 3, "between": [None, None]}
    learned = {"suggestion": suggestion, "seen": 3}
    page.route("**/api/series/900001/release", lambda r: r.fulfill(json=learned))
    pending = held(page, r"series/900001/release\?zone=Europe%2FParis")
    series_action(page, "Series Settings").click()
    release = on_screen(page, "Release Schedule", exact=True)
    release.click()
    at = page.get_by_label("Release Time", exact=True)
    at.fill("12:00")
    page.get_by_label("Release Time Zone").fill("Europe/Paris")
    page.get_by_role("button", name="Apply", exact=True).click()
    until(page, lambda: pending)
    saves = held(page, "ui/config")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Save Changes").click()
    until(page, lambda: saves)
    pending[0].fulfill(json=learned)
    expect(at).to_have_value("06:00")
    page.on("dialog", lambda dialog: dialog.dismiss())
    with page.expect_event("dialog", timeout=3000) as warning:
        page.evaluate("location.reload()")
    assert warning.value.type == "beforeunload"
    with page.expect_response("**/api/ui/config"):
        saves[0].continue_()
    expect(page.get_by_role("button", name="Cancel", exact=True)).to_be_enabled()
    expect(at).to_have_value("06:00")
    at.focus()
    expect(at).to_be_focused()
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Discard Changes").click()
    series_action(page, "Series Settings").click()
    release.click()
    expect(at).to_have_value("12:00")


def test_series_settings_continue_preserves_forward_without_navigation_api(downstream, tmp_path, page):
    page.add_init_script("Object.defineProperty(window, 'navigation', {value: undefined})")
    opened(downstream, tmp_path, page, "/900001")
    page.get_by_role("navigation").get_by_role("link", name="Schedule").click()
    expect(heading(page, "Schedule")).to_be_visible()
    page.go_back()
    series_action(page, "Series Settings").click()
    on_screen(page, "Naming", exact=True).click()
    pattern = page.get_by_label("File Name Pattern")
    pattern.fill("Forward draft")
    page.go_forward()
    page.get_by_role("button", name="Continue Editing").click()
    expect(page).to_have_url(re.compile(r"#/series/900001$"))
    expect(pattern).to_have_value("Forward draft")
    page.go_forward()
    page.get_by_role("button", name="Discard Changes").click()
    expect(heading(page, "Schedule")).to_be_visible()


@pytest.mark.parametrize("start", ["#/services?return=%23%2Fseries", "#/series/900001"])
def test_series_settings_repeated_back_still_asks_once_and_restores_the_original_entry(
    downstream, tmp_path, page, start
):
    page.add_init_script("Object.defineProperty(window, 'navigation', {value: undefined})")
    server = signed_in(downstream, tmp_path, page)
    page.goto(f"{server.url}/{start}")
    first = f"{server.url}/{start.split('?')[0]}"
    expect(page).to_have_url(first)
    # A direct series URL already matches before the router has registered the initial history entry.
    expect(heading(page, "Harbor Lights" if start == "#/series/900001" else "Services")).to_be_visible()
    page.evaluate("location.hash = '#/settings/quality/9999'")
    expect(page).to_have_url(re.compile(r"#/settings/quality$"))
    page.evaluate("location.hash = '#/series/900001'")
    series_action(page, "Series Settings").click()
    on_screen(page, "Naming", exact=True).click()
    pattern = page.get_by_label("File Name Pattern")
    pattern.fill("Keep editing")
    page.go_back()
    prompt = page.get_by_role("dialog", name="Save Changes to Series Settings?")
    expect(prompt).to_be_visible()
    page.go_back()
    expect(page).to_have_url(first)
    with page.expect_event("framenavigated", timeout=3000):
        prompt.get_by_role("button", name="Continue Editing").click()
    page.evaluate("location.hash = '#/schedule'")
    prompt.get_by_role("button", name="Continue Editing").click()
    expect(page).to_have_url(re.compile(r"#/series/900001$"))
    expect(pattern).to_have_value("Keep editing")
    expect(pattern).to_be_focused()
    page.go_back()
    prompt.get_by_role("button", name="Discard Changes").click()
    expect(heading(page, "Quality")).to_be_visible()


def test_a_learned_release_time_applied_after_typing_a_zone_is_on_that_zone_clock(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001")
    asked = []

    def learned(route: Route):
        asked.append(route.request.url)
        paris = "zone=Europe%2FParis" in route.request.url  # 06:00 in Paris; 14:00 on this server's clock
        suggestion = {"time": "06:00" if paris else "14:00", "day": 1, "episodes": 3, "between": [None, None]}
        route.fulfill(json={"suggestion": suggestion, "seen": 3})

    page.route(re.compile(r"/api/series/900001/release(\?.*)?$"), learned)
    series_action(page, "Series Settings").click()
    on_screen(page, "Release Schedule", exact=True).click()
    apply, at = page.get_by_role("button", name="Apply", exact=True), page.get_by_label("Release Time", exact=True)
    apply.click()
    expect(at).to_have_value("14:00")
    page.get_by_label("Release Time Zone").fill(" Europe/Paris ")
    apply.click()
    expect(at).to_have_value("06:00")  # not the 14:00 learnt on the saved zone's clock, read as Paris time
    expect(page.get_by_label("Release Day Offset")).to_have_value("1")
    assert len(asked) == 2 and asked[1].endswith("?zone=Europe%2FParis")


def test_a_learned_release_time_answered_after_its_zone_changed_is_not_applied(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900001")
    held: list[Route] = []
    learned = lambda time: {"suggestion": {"time": time, "day": 1, "episodes": 3, "between": [None, None]}, "seen": 3}
    page.route(  # the saved zone's answered now, one typed held
        re.compile(r"/api/series/900001/release(\?.*)?$"),
        lambda r: held.append(r) if "zone=" in r.request.url else r.fulfill(json=learned("14:00")),
    )
    series_action(page, "Series Settings").click()
    on_screen(page, "Release Schedule", exact=True).click()
    apply, zone = page.get_by_role("button", name="Apply", exact=True), page.get_by_label("Release Time Zone")
    at = page.get_by_label("Release Time", exact=True)
    zone.fill("Europe/Paris")
    apply.click()
    zone.fill("America/New_York")
    apply.click()
    wait_until(lambda: page.evaluate("1") and len(held) == 2)
    held[1].fulfill(json=learned("15:00"))
    expect(at).to_have_value("15:00")
    with page.expect_response(lambda r: "Paris" in r.url):
        held[0].fulfill(json=learned("06:00"))  # Paris's answer, late: New York's field and time stay
    page.wait_for_timeout(300)
    expect(at).to_have_value("15:00")


@MELBOURNE
def test_tomorrow_is_tomorrow_across_the_new_year(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    page.clock.set_fixed_time(datetime(NOW.year, 12, 31, 10, tzinfo=MEL))
    changed(page, "state", airing(f"{NOW.year + 1}-01-01T09:00:00Z"))
    page.goto(f"{server.url}/#/series")
    expect(page.get_by_role("link", name=re.compile("^Harbor Lights"))).to_contain_text("Tomorrow 20:00")


def test_set_up_checks_without_saving_and_the_series_is_checked_once_managed(downstream, tmp_path, page):
    server = opened(downstream, tmp_path, page, "/900002")
    dialog = start_and_edit(page, server)
    dialog.get_by_label("Listing URL or ID", exact=True).fill(SERIES[1][3])
    dialog.locator("[data-match-check]").click()
    expect(dialog.locator(".m31-good")).to_be_visible()
    dialog.locator("[data-match-suggest]").click()
    assert "900002" not in server.web._read_service_lists()  # a preview
    save_match(page)
    expect(page.locator("[data-batch-missing]")).to_be_visible()
    expect(page.locator("[data-listing]")).to_contain_text(
        re.compile(r"· 4 episodes")
    )  # Detail checks it as now numbered


def test_an_error_goes_once_the_form_changes_or_its_action_succeeds(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["service_defaults"] = {"DSNP": {"service_options": {"--region": "us"}}}
    server = opened(downstream, tmp_path, page, "/900002", config)
    dialog = start_and_edit(page, server)
    dialog.get_by_label("Listing URL or ID", exact=True).fill("https://tv.apple.com/show/no-such-series")
    with page.expect_response(re.compile(r"/api/probe$")) as checked:
        dialog.locator("[data-match-check]").click()
    refusal = checked.value.text()
    expect(dialog.get_by_role("alert")).to_contain_text(refusal)
    dialog = switch_listing(page, "Disney+")
    expect(dialog.get_by_role("alert")).to_have_count(0)  # a refusal of the other service
    page.goto(f"{server.url}/#/series/900001")
    replace(page, "ui/download", 400, DOWN)
    download_missing_batch(page)
    expect(on_screen(page, DOWN)).to_be_visible()
    page.unroute(re.compile(r"/api/ui/download$"))
    download_missing_batch(page)
    expect(on_screen(page, DOWN)).to_have_count(0)


ILLEGIBLE_TILE_LABELS = """tile => {
  const bounds = tile.getBoundingClientRect();
  const labels = [...tile.querySelectorAll('.lib-tile-title, .lib-tile-sub, .lib-status-pill')];
  return labels.filter(el => {
    if (!el.checkVisibility({opacityProperty: true})) return true;
    const box = el.getBoundingClientRect();
    if (box.left < bounds.left - 1 || box.right > bounds.right + 1 || box.top < bounds.top - 1 || box.bottom > bounds.bottom + 1)
      return true;
    return labels.some(other => {
      const b = other.getBoundingClientRect();
      return other !== el && box.left < b.right - 1 && box.right > b.left + 1 && box.top < b.bottom - 1 && box.bottom > b.top + 1;
    });
  }).map(el => el.innerText);
}"""


@pytest.mark.parametrize("missing, badge", [(0, "Unmonitored"), (2, ""), (123, "Needs sign-in")])
def test_fallback_poster_keeps_the_year_title_and_badges_legible(downstream, tmp_path, page, missing, badge):
    config = configured(tmp_path)
    config["series"][900002] = {"service": "ATVP", "title": SERIES[1][3], "file_name": SERIES[1][2]}
    server = signed_in(downstream, tmp_path, page, config)

    title = (
        "Harbor Lights Beyond the Midnight Horizon and the Search for the Last Lighthouse on the Forgotten Coast"
        if badge == "Needs sign-in"
        else "Harbor Lights"
    )

    def posters(state):
        for series in state["series"]:
            series.update(missing=missing, year=2026, monitored=badge != "Unmonitored")
            if series["tvdbId"] == 900001:
                series.update(title=title, network="Australian Broadcasting Corporation" if badge else "")
            if series["tvdbId"] == 900002:
                series["poster"] = "/apple-touch-icon.png"
        if badge == "Needs sign-in":
            state["authentication"]["ATVP"] = {"needs_user_action": True}

    _with_state(page, server, posters)
    page.goto(f"{server.url}/#/series")
    fallback = page.locator('.lib-tile[data-item-key="900001"]')
    artwork = page.locator('.lib-tile[data-item-key="900002"]')
    image = artwork.locator(".lib-poster img")
    expect(image).to_have_js_property("complete", True)
    assert image.evaluate("img => img.naturalWidth > 0")
    expected_pill = badge or (f"{missing} missing" if missing else "Managed")

    for width in (390, 320, 1280):
        page.set_viewport_size({"width": width, "height": 844})
        for size in ("100%", "150%", "200%"):
            page.evaluate("size => document.documentElement.style.fontSize = size", size)
            expect(fallback.get_by_text(re.compile(r"\b2026\b"))).to_be_visible()
            expect(fallback.locator(".lib-tile-title")).to_have_text(title)
            expect(image).to_be_visible()
            expect(artwork.locator(".lib-tile-title")).to_have_text("The Long Field")
            for tile in (fallback, artwork):
                expect(tile.locator(".lib-status-pill")).to_have_text(expected_pill)
                assert tile.evaluate(ILLEGIBLE_TILE_LABELS) == [], (width, size, tile)
            fallback.scroll_into_view_if_needed()
            assert_accessible(page)


def test_a_check_counts_each_season_of_a_page_of_its_own(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    titles = [
        {"key": "S01E01", "part": 1, "name": "Episode 1"},
        {"key": "S01E01", "part": 1, "name": "Episode 1", "page": 2},
    ]
    replace(
        page,
        "probe",
        body=json.dumps(
            {
                "titles": titles,
                "series": "Harbor Lights",
                "count": 2,
                "seasons": [1],
                "season_map": {},
                "checked": iso(NOW),
            }
        ),
    )
    page.goto(f"{server.url}/#/series/900001")
    series_action(page, "Check Episodes").click()
    expect(page.locator("[data-listing]")).to_have_text("Service listing · Seasons 1–2 · 2 episodes")


@pytest.mark.parametrize(
    ("title", "action"), [("The Long Field", "Start Managing"), ("Harbor Lights", "Stop Managing")]
)
def test_library_opens_the_same_available_services_section(downstream, tmp_path, screen, title, action):
    opened(downstream, tmp_path, screen)
    screen.get_by_role("button", name=f"Choose download options for {title}").click()
    picker = screen.get_by_role("dialog", name=title)
    picker.get_by_role("link", name="Available Services").click()
    services = screen.get_by_role("region", name="Available Services")
    expect(services.get_by_role("heading", name="Available Services")).to_be_in_viewport()
    expect(screen.get_by_role("dialog")).to_have_count(0)
    expect(on_screen(screen, re.compile("Set up service|Series setup", re.I))).to_have_count(0)
    if action == "Stop Managing":
        expect(screen.get_by_role("button", name=action, exact=True)).to_have_count(0)
        expect(series_action(screen, action)).to_be_visible()
    else:
        expect(services.get_by_role("button", name=action, exact=True)).to_be_visible()
    expect(screen.get_by_role("button", name=action, exact=True)).to_have_count(1)


def test_listing_editor_reveals_invalid_episode_mapping(downstream, tmp_path, screen):
    server = opened(downstream, tmp_path, screen, "/900001/setup")
    panel = edit_listing(screen)
    field = panel.get_by_role("textbox", name="Episode map", exact=True)
    for bad in ("S01E01: bad", "missing-separator", "S01E01: S02E01\nS01E01: S02E02"):
        field.fill(bad)
        panel.get_by_role("button", name="Review changes").click()
        expect(field).to_be_focused()
        expect(field).to_have_attribute("aria-invalid", "true")
        expect(field).to_have_accessible_description(panel.get_by_role("alert").inner_text())
        expect(field).to_be_in_viewport()
        assert not server.config()["series"][900001].get("sources")
    field.fill("S01E01: S01E02")
    expect(panel.get_by_role("alert")).to_have_count(0)
    save_match(screen)
    wait_until(lambda: server.config()["series"][900001].get("sources"))
    assert server.config()["series"][900001]["sources"][0]["episode_map"] == {"S01E01": "S01E02"}


def test_availability_arriving_during_a_click_opens_the_updated_listing(downstream, tmp_path, page):
    availability = held(page, "series/900001/availability")
    server = signed_in(downstream, tmp_path, page)
    page.request.get(f"{server.url}/api/series/900001/availability")
    page.goto(f"{server.url}/#/series/900001/setup")
    apple = page.get_by_role("region", name="Apple TV+", exact=True)
    until(page, lambda: availability)
    response = availability[0].fetch()
    assert response.json()["services"][0]["listing_id"]

    apple.get_by_role("button", name="Edit match and numbering").hover()
    page.mouse.down()
    availability[0].fulfill(response=response)
    expect(apple.get_by_text(SERIES[0][3], exact=True)).to_have_count(0)
    page.mouse.up()

    panel = page.locator("dialog.match-panel[open]")
    expect(panel).to_be_visible()
    expect(panel).to_have_accessible_name("Apple TV+")
    expect(panel.get_by_label("Listing URL or ID")).to_have_value(SERIES[0][3])


def test_reordered_listings_keep_focus_on_the_saved_catalog(downstream, tmp_path, page):
    config = configured(tmp_path)
    primary = SERIES[0][3]
    alternate = f"{primary}-alt"
    config["series"][900001]["sources"] = [
        {"service": "ATVP", "title": primary, "episode_map": {"S01E01": "S01E02"}},
        {"service": "ATVP", "title": alternate, "episode_map": {"S01E01": "S01E04"}},
        {
            "service": "ATVP",
            "title": primary,
            "service_options": {"--catalog": "itunes"},
            "episode_map": {"S01E01": "S01E03"},
        },
    ]
    availability = held(page, "series/900001/availability")
    server = signed_in(downstream, tmp_path, page, config)
    page.request.get(f"{server.url}/api/series/900001/availability")
    page.goto(f"{server.url}/#/series/900001")
    until(page, lambda: availability)
    answer = availability[0].fetch().json()
    apple = page.get_by_role("region", name="Apple TV+", exact=True)
    itunes = page.get_by_role("region", name="iTunes", exact=True)
    apple_edits = apple.get_by_role("button", name="Edit match and numbering")
    expect(apple_edits).to_have_count(2)
    expect(itunes.get_by_role("button", name="Edit match and numbering")).to_have_count(1)
    apple_edits.first.focus()
    answer["services"].reverse()
    availability[0].fulfill(json=answer)
    expect(page.locator("section.series-service h3")).to_have_text(["Apple TV+", "iTunes"])
    expect(apple_edits.last).to_have_accessible_description(f"Apple TV+ · {primary}")
    expect(apple_edits.last).to_be_focused()
    page.keyboard.press("Enter")
    editor = page.get_by_role("dialog", name="Apple TV+")
    expect(editor.get_by_label("Episode map")).to_have_value("S01E01: S01E02")


def test_unmanaged_episode_points_to_available_services(downstream, tmp_path, page):
    opened(downstream, tmp_path, page, "/900002/episodes/2003")
    page.get_by_role("link", name="Available Services").click()
    available = page.get_by_role("region", name="Available Services")
    expect(available.get_by_role("heading", name="Available Services")).to_be_in_viewport()
    expect(available.get_by_role("button", name="Start Managing")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)


def test_loading_keeps_the_shape_of_what_loads(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    page.route(re.compile(r"/api/state$"), lambda route: None)  # still answering
    page.goto(f"{server.url}/#/series")
    expect(page.locator("main .sk").first).to_be_visible()
    page.unroute(re.compile(r"/api/state$"))
    page.route(re.compile(r"/api/series/1/episodes$"), lambda route: None)
    page.goto(f"{server.url}/#/series/900001")
    expect(page.locator("#episodes .sk").first).to_be_visible()
    page.goto(f"{server.url}/#/series/900001/episodes")
    page.wait_for_function(
        """() => { const ep = document.querySelector('.eplist .ep');
      const still = ep?.querySelector('.thumb.sk')?.getBoundingClientRect(), bars = [...ep?.querySelectorAll('i.sk') || []].map(e => e.getBoundingClientRect().width);
      return still?.height > still?.width / 2 && bars.length === 2 && Math.min(...bars) > 0 && bars[0] !== bars[1]; }"""
    )
    expect(page.locator(".eplist .sec .sk")).to_have_count(1)  # a season's heading


def test_detail_and_set_up_read_as_the_design(downstream, tmp_path, screen):
    server = opened(downstream, tmp_path, screen, "/900002")
    start = screen.get_by_role("button", name="Start Managing")
    expect(start).to_have_count(1)
    expect(on_screen(screen, "Set up service")).to_have_count(0)
    expect(on_screen(screen, "Series setup")).to_have_count(0)
    start.click()
    expect(series_action(screen, "Stop Managing")).to_be_visible()
    screen.keyboard.press("Escape")
    assert not server.config()["series"][900002].get("service")
    screen.goto(f"{server.url}/#/series/900002/setup")
    expect(screen.get_by_role("heading", name="Available Services")).to_be_in_viewport()
    expect(screen.get_by_role("dialog")).to_have_count(0)
    series_action(screen, "Stop Managing").click()
    screen.get_by_role("alertdialog").get_by_role("button", name="Stop Managing").click()
    expect(start).to_be_visible()
    assert server.config()["series"][900002]["managed"] is False
    expect(screen.get_by_role("link", name="TV Shows")).to_be_visible()


def test_more_opens_an_overview_cut_short(downstream, tmp_path, screen):
    server = signed_in(downstream, tmp_path, screen)
    changed(
        screen,
        "state",
        airing(
            None,
            overview=" ".join(["A harbour town keeps its lights on through the long winter."] * 12),
        ),
    )
    screen.goto(f"{server.url}/#/series/900001")
    expect(heading(screen, "Harbor Lights")).to_be_visible()
    head = screen.locator(".detail-head").bounding_box()
    assert head["height"] < 320  # compact TasteLab detail head stays concise even with a long overview
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)


def test_a_featured_series_without_art_is_a_quiet_card(downstream, tmp_path, screen):
    server = signed_in(downstream, tmp_path, screen)
    changed(
        screen,
        "state",
        airing(iso(NOW + timedelta(days=2)), clearlogo="/static/wordmark.svg"),
    )  # the fake Sonarr's series have no fanart
    screen.goto(f"{server.url}/#/")
    hero = screen.locator("[data-home-hero]")
    expect(hero).to_contain_text("S01E05 · Episode 5")  # drawn again once its next episode is read
    expect(hero.locator("#home-hero-h")).to_have_text("Harbor Lights")
    expect(hero.locator("#home-hero-h img")).to_have_count(0)
    expect(hero.locator(".home-hero-bg")).to_have_count(0)
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)


def test_combined_file_preview(downstream, tmp_path, screen):
    config = configured(tmp_path)
    config["series"][900001]["episode_map"] = {"S01E04": "S01E03", "S01E02": "S01E01.2"}
    opened(downstream, tmp_path, screen, "/900001/episodes", config)
    for episode_id in (1003, 1004):
        expect(screen.locator(f'[data-ep="{episode_id}"]')).to_contain_text("S01E03-E04")
    expect(on_screen(screen, "S01E01-E02")).to_have_count(0)
    assert_accessible(screen)


def test_the_library_is_as_it_was_left_when_back_from_a_series(downstream, tmp_path, screen):
    opened(downstream, tmp_path, screen)
    expect(screen.locator(".lib-status-pill").first).to_have_text(
        re.compile(r"^\d+ missing$")
    )  # a count says what it counts
    set_series_filter(screen, status="off")
    expect(screen.locator('.lib-tile[data-item-key="900001"]')).to_have_count(0)
    screen.get_by_role("button", name="List view").click()
    expect(screen.get_by_role("button", name="List view")).to_have_attribute("aria-pressed", "true")
    box = screen.get_by_role("searchbox", name="Filter TV Shows")
    box.fill("long")
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)
    screen.set_viewport_size({"width": screen.viewport_size["width"], "height": 300})  # short enough to scroll
    screen.evaluate("() => new Promise(requestAnimationFrame)")
    top = screen.locator(".scroll").evaluate("el => (el.scrollTop = 40, el.scrollTop)")
    assert top > 0
    screen.evaluate("location.hash = '#/series/900002'")  # as a tap does, with no scroll on the way
    expect(heading(screen, "The Long Field")).to_be_visible()
    screen.go_back()
    expect(screen.get_by_role("button", name="List view")).to_have_attribute("aria-pressed", "true")
    expect(box).to_have_value("long")  # in sight on a phone too
    expect(screen.locator('.lib-row[data-item-key="900002"]')).to_be_visible()
    expect(screen.locator('.lib-row[data-item-key="900001"]')).to_have_count(0)
    expect(screen.locator(".scroll")).to_have_js_property("scrollTop", top)
    box.fill("nothing like it")
    screen.get_by_role("button", name="Clear filters").click()  # clears the filter too: nothing applied unseen
    expect(screen.locator('.lib-row[data-item-key="900001"]')).to_be_visible()


def test_a_service_waiting_on_a_sign_in_leads_there_and_back(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    state = page.request.get(f"{server.url}/api/state").json()
    state["authentication"]["ATVP"] = {**state["authentication"].get("ATVP", {}), "needs_user_action": True}
    page.route(re.compile(r"/api/state$"), lambda route: route.fulfill(json=state))
    page.goto(f"{server.url}/#/series")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_contain_text("Needs sign-in")
    page.goto(f"{server.url}/#/")
    hero = page.locator("[data-home-hero]")
    expect(hero).to_contain_text("Sign-in required")  # before what downloads or airs next
    page.wait_for_function(SETTLED)
    assert_accessible(page)
    hero.click()
    expect(page).to_have_url(re.compile(r"#/services$"))
    expect(page.get_by_role("heading", name="Services", exact=True)).to_be_visible()
    sheet = page.locator("dialog.sheet[open]")
    sheet.get_by_label(SIGN_IN_PROMPT).fill("654321")  # the sign-in opens by itself
    sheet.get_by_role("button", name="Send").click()
    expect(page).to_have_url(re.compile(r"#/$"), timeout=5_000)
    expect(heading(page, "Home")).to_be_visible()


def test_series_reload_preserves_filter_and_narrow_clear_focuses_select(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{server.url}/#/series")
    set_series_filter(page, status="miss")
    page.get_by_role("button", name="List view").click()
    page.reload()
    expect(page.locator('.lib-row[data-item-key="900001"]')).to_be_visible()
    expect(page.locator('.lib-row[data-item-key="900002"]')).to_have_count(0)
    expect(page.get_by_role("button", name="List view")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".lib-list")).to_be_visible()
    set_series_filter(page, status="need")
    expect(page.get_by_role("button", name="Clear filters")).to_be_visible()
    page.get_by_role("button", name="Clear filters").click()
    expect(page.get_by_role("searchbox", name="Filter TV Shows")).to_be_focused()
    expect(page.locator('.lib-row[data-item-key="900001"]')).to_be_visible()
    expect(page.locator('.lib-row[data-item-key="900002"]')).to_be_visible()


def test_service_filter_counts_a_season_pages_service(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900001]["season_pages"] = {"2": {"url": "harbor-lights-2", "service": "DSNP"}}
    server = signed_in(downstream, tmp_path, page, config)
    page.goto(f"{server.url}/#/series")
    set_series_filter(page, service="DSNP")  # no series has it as its own service
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_be_visible()
    expect(page.locator('.lib-tile[data-item-key="900002"]')).to_have_count(0)


def test_needs_attention_updates_when_live_prompt_arrives(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    live_card = {
        "id": "run-prompt",
        "tvdbId": 900001,
        "series": "Harbor Lights",
        "sxxeyy": "S01E03",
        "prompt": {"id": "p1", "text": "Enter code", "service": "ATVP"},
    }
    held = []
    page.route(
        re.compile(r"/api/runs/live$"),
        lambda route: held.append(route),
    )
    page.goto(f"{server.url}/#/series")
    set_series_filter(page, status="need")
    expect(on_screen(page, "No Matching TV Shows")).to_be_visible()
    wait_until(lambda: bool(held))
    held.pop(0).fulfill(body=f"data: {json.dumps([live_card])}\n\n", content_type="text/event-stream")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_be_visible()


def test_malformed_series_session_state_falls_back_cleanly(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    page.add_init_script("sessionStorage.setItem('ds:series:state', '{bad json');")
    page.goto(f"{server.url}/#/series")
    expect(heading(page, "Library")).to_be_visible()
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_be_visible()


def _with_state(page, server, change):
    state = page.request.get(f"{server.url}/api/state").json()
    change(state)
    page.route(re.compile(r"/api/state$"), lambda route: route.fulfill(json=state))


def test_a_season_pages_service_waiting_on_a_sign_in_needs_attention(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900001]["season_pages"] = {"2": {"url": "harbor-lights-2", "service": "DSNP"}}
    server = signed_in(downstream, tmp_path, page, config)
    _with_state(page, server, lambda s: s["authentication"].update(DSNP={"needs_user_action": True}))
    page.goto(f"{server.url}/#/")
    hero = page.locator("[data-home-hero]")
    expect(hero).to_contain_text("Sign-in required")
    expect(hero).to_contain_text("Disney+")  # the season page's service, not the series' own
    expect(hero).to_have_attribute("href", re.compile(r"\?signin=DSNP&"))
    page.goto(f"{server.url}/#/series")
    set_series_filter(page, status="need")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_contain_text("Needs sign-in")


def test_a_worker_waiting_on_a_sign_in_says_where_to_sign_in(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    _with_state(page, server, lambda s: s["authentication"].update({"ATVP@alt": {"needs_user_action": True}}))
    starts = []
    page.on(
        "request", lambda r: r.method == "POST" and "/api/downloader/authentication/" in r.url and starts.append(r.url)
    )
    page.goto(f"{server.url}/#/")
    page.locator("[data-home-hero]").click()
    expect(page).to_have_url(re.compile(r"#/services$"))
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet).to_contain_text("Sign in to Apple TV+ on the alt worker")  # not a Services screen with nothing open
    page.wait_for_function(SETTLED)
    assert_accessible(page)
    assert not starts  # this server cannot sign a worker in, so it does not try
    sheet.get_by_role("button", name="Done").click()
    expect(sheet).to_have_count(0)
    expect(page.get_by_role("dialog", name="Settings", exact=True)).to_be_visible()


def test_a_failing_series_is_featured(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    _with_state(page, server, lambda s: s.update(health={"900001": {"failing": 3, "cause": "Licence refused"}}))
    page.goto(f"{server.url}/#/")
    hero = page.locator("[data-home-hero]")
    expect(hero).to_contain_text("Failing downloads")  # before what downloads or airs next
    expect(hero).to_contain_text("Licence refused")
    expect(hero).to_have_attribute("href", "#/series/900001")
    page.wait_for_function(SETTLED)
    assert_accessible(page)


@MELBOURNE
def test_a_broadcast_schedule_dates_the_tile_and_the_series_page(downstream, tmp_path, page):
    """#250: a series with its own schedule shows the evening the server releases it on, not Sonarr's date."""
    config = configured(tmp_path)
    config["settings"]["timezone"] = "Australia/Melbourne"
    evening = NOW.astimezone(MEL).date() + timedelta(days=2)  # Sonarr has S01E05 a week from now
    config["series"][900001]["broadcast"] = {
        "start": evening.isoformat(),
        "time": "20:30",
        "every": "daily",
        "from": "S01E05",
    }
    page.clock.set_fixed_time(NOW)
    server = opened(downstream, tmp_path, page, config=config)
    tile = page.locator('.lib-tile[data-item-key="900001"]')
    expect(tile).to_contain_text(f"{evening:%a} 20:30")
    page.goto(f"{server.url}/#/series/900001")
    ep5 = page.locator('[data-episode-row="1005"]')
    expect(ep5).to_contain_text(re.compile(rf"{evening.day} {evening:%b}.* 20:30"))
    sonarrs = (NOW + timedelta(days=7)).astimezone(MEL)
    expect(ep5).not_to_contain_text(f"{sonarrs.day} {sonarrs:%b}")


@MELBOURNE
def test_an_episode_aired_but_not_out_yet_is_next_not_missing(downstream, tmp_path, page):
    """#250: S01E05 airs at 07:00 but the service has it at 09:30: at 07:10 it is still the next one, not missing."""
    config = configured(tmp_path)
    config["settings"]["timezone"] = "Australia/Melbourne"
    evening = NOW.astimezone(MEL).date() + timedelta(days=2)
    config["series"][900001].update(
        release_time="09:30",
        broadcast={"start": evening.isoformat(), "time": "07:00", "every": "daily", "from": "S01E05"},
    )
    server = signed_in(downstream, tmp_path, page, config)
    page.clock.set_fixed_time(datetime(evening.year, evening.month, evening.day, 7, 10, tzinfo=MEL))
    page.goto(f"{server.url}/#/series/900001")
    ep5 = page.locator('[data-episode-row="1005"]')
    expect(ep5).to_contain_text("S01E05")
    expect(ep5).to_contain_text("09:30")
    expect(ep5).not_to_contain_text("Missing")
    expect(page.locator('[data-episode-row="1004"]')).to_contain_text("Missing")
    expect(page.locator("[data-batch-missing]")).to_have_text("Missing (2)")


def test_series_and_episodes_separate_service_samples_from_disk_and_omit_negative_labels(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    aired_s2 = (NOW - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    server.sonarr.added.append(
        {
            "id": 1021,
            "seriesId": 1,
            "seasonNumber": 2,
            "episodeNumber": 1,
            "title": "Season Two Opener",
            "airDateUtc": aired_s2,
            "airDate": aired_s2[:10],
            "hasFile": False,
            "monitored": True,
            "episodeFileId": 0,
        }
    )
    show = server.config()["series"][900001]
    server.web.keep_service_list(
        900001,
        show,
        {
            "available": {str(1000 + n): {"service": f"S01E0{n}"} for n in range(1, 5)},
            "titles": [{"key": f"S01E0{n}"} for n in range(1, 5)],
        },
        qualities={"1": {"video": "2160p HEVC DV", "audio": "EC3 5.1 Atmos"}, "2": {"video": "720p AVC SDR"}},
    )
    changed(
        page,
        "series/1/episodes",
        lambda rows: [
            {**r, "file": {"height": 720, "video": "H.264", "size": 1_200_000_000}} if r["id"] == 1001 else r
            for r in rows
        ],
    )
    page.goto(f"{server.url}/#/series/900001")
    expect(page.locator("main")).not_to_contain_text("Not on")
    page.locator('[data-season-tab="1"]').click()
    expect(page.locator('[data-episode-row="1001"]')).to_contain_text("720p")
    page.locator('[data-ep-pick="1001"]').click()
    dialog = page.locator("dialog.detail-dialog[open]")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("On disk · 720p")
    expect(dialog).to_contain_text("1080p")
    expect(dialog).not_to_contain_text("2160p")
    expect(dialog).not_to_contain_text("Not on")
    dialog.get_by_role("button", name="Replace").click()
    dialog.get_by_role("button", name="Review", exact=True).click()
    expect(dialog).to_contain_text("Replace preview")
    expect(dialog).to_contain_text("720p")
    expect(dialog).to_contain_text("1080p")
    expect(dialog).not_to_contain_text("2160p")
    dialog.get_by_role("button", name="Close").click()
    expect(dialog).to_be_hidden()
    page.wait_for_function(SETTLED)
    assert_accessible(page)

    page.goto(f"{server.url}/#/series/900001/episodes")
    expect(page.locator('[data-sq="1"] .qpill')).to_have_text(
        ["2160p", "H.265", "Dolby Vision", "Dolby Digital+", "5.1", "Atmos"]
    )
    expect(page.locator('[data-sq="2"]')).to_be_empty()
    # Only episode 1 has been checked. A season sample does not verify episode 3.
    third = page.locator('[data-ep="1003"] .qavail')
    expect(third.get_by_role("img", name="Apple TV+")).to_be_visible()
    expect(third).not_to_contain_text("2160p")
    expect(page.locator('[data-ep="1021"] .qavail')).to_have_count(0)
    page.locator('.tick[data-kind="disk"][value="1001"]').check()
    page.get_by_role("toolbar", name="Selection").get_by_role("button", name="Replace 1 Episode").click()
    ep_confirm = page.get_by_role("alertdialog", name="Replace 1 Episode?")
    expect(ep_confirm).to_contain_text("Replaces the file on disk of S01E01 Episode 1.")
    expect(ep_confirm).to_contain_text("On disk: 720p · H.264 · 1.2 GB")
    expect(ep_confirm).to_contain_text("Apple TV+ 1080p")
    expect(ep_confirm).not_to_contain_text("season sample")
    ep_confirm.get_by_role("button", name="Cancel").click()
    expect(page.get_by_role("alertdialog")).to_have_count(0)
    page.wait_for_function(SETTLED)
    assert_accessible(page)


def test_check_episodes_preserves_cached_qualities_then_updates_with_fresh_probe(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    show = server.config()["series"][900001]
    server.web.keep_service_list(
        900001,
        show,
        {
            "available": {str(1000 + n): {"service": f"S01E0{n}"} for n in range(1, 5)},
            "titles": [{"key": f"S01E0{n}"} for n in range(1, 5)],
        },
        qualities={"1": {"video": "720p AVC SDR", "audio": "AAC 2.0"}},
    )
    page.goto(f"{server.url}/#/series/900001/episodes")
    expect(page.locator('[data-sq="1"] .qpill').first).to_have_text("720p")
    q_routes = held(page, "probe/qualities")
    page.goto(f"{server.url}/#/series/900001")
    page.locator('[data-ep-pick="1003"]').click()
    dialog = page.locator("dialog.detail-dialog[open]")
    expect(dialog).to_contain_text("Available · Apple TV+ · 1080p")
    dialog.get_by_role("button", name="Close").click()

    stan = {"service": "STAN", "status": "found", "seasons": {"1": {"episode_numbers": [1]}}}
    replace(page, r"series/900001/availability(\?cached=1)?", body=json.dumps({"services": [stan]}))
    with (
        page.expect_response(re.compile(r"/api/probe$")),
        page.expect_response(re.compile(r"/api/series/900001/availability$")),
    ):
        series_action(page, "Check Episodes").click()
    until(page, lambda: bool(q_routes))
    checking = series_action(page, "Checking")
    expect(checking).to_be_disabled()
    expect(checking).to_have_attribute("aria-busy", "true")
    page.keyboard.press("Escape")
    # The episode check remains independent of the season sample being refreshed.
    page.locator('[data-ep-pick="1003"]').click()
    expect(dialog).to_contain_text("Available · Apple TV+ · 1080p")
    with page.expect_response(re.compile(r"/api/probe/qualities$")):
        q_routes.pop(0).continue_()
    expect(dialog).to_contain_text("Available · Apple TV+ · 1080p")
    dialog.get_by_role("button", name="Close").click()
    page.goto(f"{server.url}/#/series/900001/episodes")
    expect(page.locator('.ep-sec-head img[src="/services/STAN.png"]')).to_have_count(1)
    expect(page.locator('[data-sq="1"] .qpill').first).to_have_text("1080p")


def test_episodes_screen_preserves_selection_when_quality_arrives_and_skips_failed_season_page(
    downstream, tmp_path, page
):
    config = configured(tmp_path)
    config["series"][900001]["season_pages"] = {
        "1": {"service": "DSNP", "url": "https://www.disneyplus.com/s1"},
        "2": {"service": "ATVP", "url": "https://tv.apple.com/s2"},
    }
    server = signed_in(downstream, tmp_path, page, config)
    s2_ep = {
        "id": 1021,
        "seriesId": 1,
        "seasonNumber": 2,
        "episodeNumber": 1,
        "title": "Season Two Opener",
        "airDateUtc": (NOW - timedelta(days=5)).isoformat(),
        "monitored": True,
        "hasFile": False,
    }
    changed(page, "series/1/episodes", lambda eps: [*eps, s2_ep])
    q_routes = held(page, "probe/qualities")
    # Checking an unprobed series on All Episodes preserves checkboxes ticked while waiting.
    page.goto(f"{server.url}/#/series/900001/episodes")
    page.get_by_role("button", name="Check Episodes").click()
    until(page, lambda: bool(q_routes))
    box = page.locator('.tick[data-kind="disk"][value="1001"]')
    box.check()
    expect(box).to_be_checked()
    q_routes.pop(0).fulfill(
        json={
            "qualities": {
                "1": {"video": "2160p HEVC DV", "audio": "EC3 5.1 Atmos"},
                "2": {"video": "1080p AVC"},
            },
            "qualities_checked": NOW.isoformat(),
            "available": {"1001": {"service": "S01E01"}, "1021": {"service": "S02E01"}},
            "pages": {"1": {"count": 4}, "2": {"error": "offline"}},
        }
    )
    expect(page.locator('[data-sq="1"] .qpill')).to_have_text(
        ["2160p", "H.265", "Dolby Vision", "Dolby Digital+", "5.1", "Atmos"]
    )
    expect(page.locator('[data-ep="1001"]').get_by_role("img", name="Disney+")).to_be_visible()
    expect(page.locator('[data-ep="1002"] .qavail')).to_have_count(0)
    expect(box).to_be_checked()
    expect(page.locator('[data-sq="2"]')).to_be_empty()
    expect(page.locator('[data-ep="1021"] .qavail')).to_have_count(0)


SERVICE_CALLS = ("catalogue.search", "catalogue.list_titles", "catalogue.list_tracks")
UNCHECKED = "Not Checked Yet"
NOT_FOUND = "Not Found on Configured Services"


def service_calls(server) -> int:
    """How often the server has asked a streaming service for anything."""
    return sum(name in SERVICE_CALLS for name, *_ in server.downloader.engine.calls)


def quality_checks(page: Page) -> list[str]:
    """The page's requests that make the server ask a service, as it sends them."""
    sent: list[str] = []

    def note(request):
        if "/probe/qualities" in request.url or ("/availability" in request.url and "cached=1" not in request.url):
            sent.append(request.url.partition("/api/")[2])

    page.on("request", note)
    return sent


def drawn(page: Page) -> None:
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def managed_without_a_match(data) -> dict:
    config = configured(data)
    config["series"][900001] = {"managed": True}
    config["series"][900002] = {"service": "ATVP", "title": SERIES[1][3]}  # so Apple TV+ is a service in use
    return config


def open_episodes(server, page: Page, where: str = "900001/episodes") -> None:
    """Open it, and wait until every read it starts with is answered and drawn."""
    managed = where.startswith("900001")
    with page.expect_response(re.compile(r"/availability\?cached=1$")), page.expect_response(re.compile(r"/episodes$")):
        if managed:
            with page.expect_response(re.compile(r"/api/probe/900001$")):
                page.goto(f"{server.url}/#/series/{where}")
        else:
            page.goto(f"{server.url}/#/series/{where}")
    expect(page.locator("[data-ep], [data-found]").first).to_be_visible()
    drawn(page)


def save_listing(server, seasons=(1,), qualities=None, *, episodes=range(1, 5)) -> None:
    """Harbor Lights as its service listed it at the last check, with a quality for some of its seasons."""
    show = server.config()["series"][900001]
    server.web.keep_service_list(
        900001,
        show,
        {
            "pages": {str(n): {**page, "count": len(episodes)} for n, page in show.get("season_pages", {}).items()},
            "available": {
                str(1000 + (season - 1) * 20 + n): {"service": f"S{season:02}E0{n}"}
                for season in seasons
                for n in episodes
            },
            "titles": [{"key": f"S{season:02}E0{n}"} for season in seasons for n in episodes],
        },
        qualities=qualities,
    )


def second_season(server) -> None:
    server.sonarr.added.append(
        {
            "id": 1021,
            "seriesId": 1,
            "seasonNumber": 2,
            "episodeNumber": 1,
            "title": "Season Two Opener",
            "airDateUtc": iso(NOW - timedelta(days=2)),
            "airDate": iso(NOW - timedelta(days=2))[:10],
            "hasFile": False,
            "monitored": True,
            "episodeFileId": 0,
        }
    )


@pytest.mark.parametrize("listing", ["none", "lacks a season", "complete"])
def test_opening_an_episode_page_only_reads(downstream, tmp_path, page, listing):
    server = signed_in(downstream, tmp_path, page)
    second_season(server)
    if listing != "none":
        sampled = {"1": {"video": "720p AVC SDR"}}
        if listing == "complete":
            sampled["2"] = {"video": "720p AVC SDR"}
        save_listing(server, (1, 2), sampled)
    saved = server.web._read_service_list_entry(900001)
    sent, before = quality_checks(page), service_calls(server)
    for where in ("900001/episodes", "900001/episodes/1003"):
        open_episodes(server, page, where)
        assert sent == []
        assert service_calls(server) == before
        assert server.web._read_service_list_entry(900001) == saved
        assert server.web._read_availability_entry(server.web.COORDINATOR, "900001") is None


@pytest.mark.parametrize("listing", ["none", "lacks a season", "complete"])
def test_opening_and_reloading_a_managed_series_only_reads(downstream, tmp_path, page, listing):
    server = signed_in(downstream, tmp_path, page)
    if listing != "none":
        save_listing(server, qualities={"1": {"video": "720p AVC SDR"}} if listing == "complete" else None)
    sent, before = quality_checks(page), service_calls(server)
    for reload in (False, True):
        with (
            page.expect_response(re.compile(r"/api/series/900001/availability")) as availability,
            page.expect_response(re.compile(r"/api/probe/900001$")),
        ):
            if reload:
                page.reload()
            else:
                page.goto(f"{server.url}/#/series/900001")
        expect(page.locator('[data-season-tab="1"]')).to_be_visible()
        drawn(page)
        assert sent == []
        assert availability.value.url.endswith("?cached=1")
        assert service_calls(server) == before
        if listing == "complete":
            expect(page.locator('[data-sq="1"]')).to_contain_text("720p")
        else:
            expect(page.locator('[data-sq="1"]')).to_have_text(UNCHECKED)


@pytest.mark.parametrize("saved_match", [False, True])
def test_incompatible_saved_services_are_unchecked_on_open(downstream, tmp_path, page, saved_match):
    server = signed_in(downstream, tmp_path, page, managed_without_a_match(tmp_path))
    searchable_services(server)
    url = f"{server.url}/api/series/900001/availability"
    saved = page.request.get(url).json()
    assert saved["checked"] and saved["services"]
    config = server.config()
    config["service_defaults"] = {"ATVP": {"options": {"--profile": "alt"}}}
    if saved_match:
        config["series"][900001] = {"service": "DSNP", "title": "https://www.disneyplus.com/s1"}
    server.web.write_config(config)

    before = service_calls(server)
    with page.expect_response(re.compile(r"/availability\?cached=1$")) as cached:
        page.goto(f"{server.url}/#/series/900001")
    assert cached.value.json()["services"] == []
    services = page.get_by_role("region", name="Available Services")
    expect(services).to_contain_text(UNCHECKED)
    expect(page.locator('[data-sq="1"]')).to_have_text(UNCHECKED)
    if saved_match:
        expect(services.get_by_role("region", name="Disney+")).to_be_visible()
    assert service_calls(server) == before


def test_retrying_a_failed_cached_availability_read_refreshes_services(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page, managed_without_a_match(tmp_path))
    searchable_services(server)
    before = service_calls(server)
    replace(page, r"series/900001/availability\?cached=1", 502, DOWN)
    page.goto(f"{server.url}/#/series/900001")
    services = page.get_by_role("region", name="Available Services")
    expect(services.get_by_role("alert")).to_contain_text(DOWN)
    assert service_calls(server) == before
    with page.expect_request(re.compile(r"/api/series/900001/availability\?refresh=1$")):
        services.get_by_role("button", name="Try Again").click()
    expect(services.get_by_role("region", name="Apple TV+")).to_contain_text("1080p")
    assert service_calls(server) > before


def test_retrying_a_saved_listing_reads_it_without_asking_services(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    save_listing(server, qualities={"1": {"video": "720p AVC SDR"}})
    before = service_calls(server)
    replace(page, "probe/900001", 502, DOWN)
    page.goto(f"{server.url}/#/series/900001")
    header = page.get_by_role("region", name="Harbor Lights")
    expect(header.get_by_role("alert")).to_contain_text(DOWN)
    page.unroute(re.compile(r"/api/probe/900001$"))
    header.get_by_role("button", name="Try Again").click()
    expect(page.locator('[data-sq="1"]')).to_contain_text("720p")
    expect(header.get_by_role("alert")).to_have_count(0)
    assert service_calls(server) == before


def test_retrying_quality_checks_the_missing_season(downstream, tmp_path, page):
    config = configured(tmp_path)
    config["series"][900001]["season_pages"] = {"2": {"url": "harbor-lights-2", "service": "ATVP"}}
    server = signed_in(downstream, tmp_path, page, config)
    second_season(server)
    save_listing(server, (1, 2), {"1": {"video": "720p AVC SDR"}})
    sent = quality_checks(page)
    page.goto(f"{server.url}/#/series/900001")
    page.locator('[data-season-tab="2"]').click()
    season = page.locator('[data-sq="2"]')
    expect(season).to_have_text(UNCHECKED)
    replace(page, "probe/qualities", 502, "Apple TV+ didn't answer")
    header = page.get_by_role("region", name="Harbor Lights")
    series_action(page, "Check Episodes").click()
    expect(season).to_have_text("Check incomplete")
    expect(header.get_by_role("alert")).to_contain_text("Apple TV+ didn't answer")
    page.unroute(re.compile(r"/api/probe/qualities$"))
    header.get_by_role("button", name="Try Again").click()
    expect(season).to_contain_text("1080p")
    expect(header.get_by_role("alert")).to_have_count(0)
    assert sent == ["probe/qualities"] * 2


def test_series_checks_quality_on_request(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    save_listing(server)
    sent = quality_checks(page)
    page.goto(f"{server.url}/#/series/900001")
    season = page.locator('[data-sq="1"]')
    expect(season).to_have_text(UNCHECKED)
    assert sent == []
    replace(page, "probe/qualities", 502, "Apple TV+ didn't answer")
    series_action(page, "Check Episodes").click()
    expect(season).to_have_text("Check incomplete")
    expect(page.get_by_role("alert")).to_contain_text("Apple TV+ didn't answer")
    assert sent == ["probe/qualities"]
    page.unroute(re.compile(r"/api/probe/qualities$"))
    series_action(page, "Check Episodes").click()
    expect(season).to_contain_text("1080p")
    expect(series_action(page, "Check Episodes")).to_be_enabled()
    page.keyboard.press("Escape")
    page.reload()
    expect(season).to_contain_text("1080p")
    assert sorted(sent) == ["probe/qualities", "probe/qualities", "series/900001/availability"]


def test_retrying_an_incomplete_quality_check_updates_the_episode_listing(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    save_listing(server, episodes=(1, 2))
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3]] = {"error": "Apple TV+ is down"}
    sent = quality_checks(page)
    page.goto(f"{server.url}/#/series/900001")
    listing = page.locator("[data-listing]")
    season = page.locator('[data-sq="1"]')
    expect(listing).to_contain_text("2 episodes")
    expect(season).to_have_text(UNCHECKED)
    series_action(page, "Check Episodes").click()
    expect(season).to_have_text("Check incomplete")
    assert sent == ["probe/qualities"]

    series_action(page, "Check Episodes").click()
    expect(listing).to_contain_text("4 episodes")
    expect(series_action(page, "Check Episodes")).to_be_enabled()
    page.keyboard.press("Escape")
    expect(season).to_have_text("Check incomplete")
    page.reload()
    expect(listing).to_contain_text("4 episodes")


@pytest.mark.parametrize("action", ["Refresh", "Check Episodes"])
def test_managed_series_without_a_match_reads_saved_services_until_refresh(downstream, tmp_path, page, action):
    server = signed_in(downstream, tmp_path, page, managed_without_a_match(tmp_path))
    searchable_services(server)
    sent, before = quality_checks(page), service_calls(server)
    page.goto(f"{server.url}/#/series/900001")
    services = page.get_by_role("region", name="Available Services")
    expect(services).to_contain_text(UNCHECKED)
    expect(page.locator('[data-sq="1"]')).to_have_text(UNCHECKED)
    assert sent == [] and service_calls(server) == before
    if action == "Check Episodes":
        series_action(page, action).click()
    else:
        services.get_by_role("button", name=action, exact=True).click()
    apple = services.get_by_role("region", name="Apple TV+")
    expect(apple).to_contain_text("1080p")
    assert sent == ["series/900001/availability?refresh=1"]
    assert service_calls(server) > before
    after = service_calls(server)
    page.reload()
    expect(apple).to_contain_text("1080p")
    assert service_calls(server) == after
    assert sent == ["series/900001/availability?refresh=1"]


def test_the_episode_list_shows_an_unchecked_series_and_checks_it_on_request(downstream, tmp_path, screen):
    server = signed_in(downstream, tmp_path, screen)
    sent = quality_checks(screen)
    open_episodes(server, screen)
    season = screen.locator('[data-sq="1"]')
    check = screen.get_by_role("button", name="Check Episodes")
    expect(season).to_have_text(UNCHECKED)
    expect(check).to_be_in_viewport(ratio=1)
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)

    answers = held(screen, "probe/qualities")
    check.press("Enter")
    until(screen, lambda: bool(answers))
    expect(season).to_have_text("Checking quality…")
    busy = screen.get_by_role("button", name="Checking")
    expect(busy).to_have_attribute("aria-busy", "true")
    busy.press("Enter")  # one check at a time
    answers[0].continue_()
    expect(season.locator(".qpill").first).to_have_text("1080p")
    expect(screen.locator('[data-ep="1003"] .qavail').get_by_role("img", name="Apple TV+")).to_be_visible()
    expect(check).to_be_focused()
    assert sent == ["probe/qualities"]
    assert answers[0].request.post_data_json["tvdbId"] == 900001

    screen.reload()
    expect(season.locator(".qpill").first).to_have_text("1080p")
    expect(on_screen(screen, UNCHECKED)).to_have_count(0)
    expect(check).to_have_count(0)
    assert sent == ["probe/qualities"]


def test_the_episode_list_marks_only_the_season_its_listing_lacks(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    second_season(server)
    save_listing(server, (1, 2), {"1": {"video": "720p AVC SDR"}})
    open_episodes(server, page)
    expect(page.locator('[data-sq="1"] .qpill').first).to_have_text("720p")
    expect(page.locator('[data-sq="2"]')).to_have_text(UNCHECKED)
    page.get_by_role("button", name="Check Episodes").click()
    expect(page.locator('[data-sq="2"] .qpill').first).to_have_text("1080p")
    expect(page.locator('[data-sq="1"] .qpill').first).to_have_text("720p")  # it was checked already


def test_the_episode_list_says_unchecked_only_once_it_knows(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    save_listing(server, (1,), {"1": {"video": "720p AVC SDR"}})
    sent, listing = quality_checks(page), held(page, "probe/900001")
    with page.expect_response(re.compile(r"/availability\?cached=1$")):
        page.goto(f"{server.url}/#/series/900001/episodes")
    until(page, lambda: bool(listing))
    expect(page.locator('[data-ep="1003"]')).to_be_visible()
    expect(on_screen(page, UNCHECKED)).to_have_count(0)
    listing[0].continue_()
    expect(page.locator('[data-sq="1"] .qpill').first).to_have_text("720p")
    expect(on_screen(page, UNCHECKED)).to_have_count(0)

    replace(page, "probe/900001", 502, DOWN)
    page.goto(f"{server.url}/#/series")
    expect(page.locator("[data-ep]")).to_have_count(0)
    open_episodes(server, page)
    expect(on_screen(page, UNCHECKED)).to_have_count(0)  # an unread listing is not a missing one
    assert sent == []


@pytest.mark.parametrize("unread", ["probe/900001", "series/900001/availability?cached=1"])
def test_a_check_stays_at_hand_when_the_saved_answer_cant_be_read(downstream, tmp_path, page, unread):
    server = signed_in(downstream, tmp_path, page)
    save_listing(server, (1,), {"1": {"video": "720p AVC SDR"}})
    page.route(f"**/api/{unread}", lambda route: route.fulfill(status=502, body=DOWN))
    open_episodes(server, page)
    check = page.get_by_role("button", name="Check Episodes")
    expect(on_screen(page, UNCHECKED)).to_have_count(0)
    answers = held(page, "probe/qualities")
    check.press("Enter")
    until(page, lambda: bool(answers))
    expect(page.get_by_role("button", name="Checking")).to_be_focused()
    assert answers[0].request.post_data_json["refresh"] is True  # no season is known to lack an answer, so ask for all
    answers[0].continue_()
    expect(page.locator('[data-sq="1"] .qpill').first).to_have_text("1080p")
    expect(check).to_be_focused()


def test_a_listing_saved_while_the_episode_list_is_open_answers_the_manual_check(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    open_episodes(server, page)
    expect(page.locator('[data-sq="1"]')).to_have_text(UNCHECKED)
    save_listing(server, (1,), {"1": {"video": "720p AVC SDR"}})  # the background refresh got there first
    before = service_calls(server)
    page.get_by_role("button", name="Check Episodes").click()
    expect(page.locator('[data-sq="1"] .qpill').first).to_have_text("720p")
    assert service_calls(server) == before


def test_a_service_outage_during_the_manual_check_is_shown_and_can_be_retried(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    open_episodes(server, page)
    season = page.locator('[data-sq="1"]')
    check = page.get_by_role("button", name="Check Episodes")
    server.downloader.engine.fail_next("catalogue.list_titles", server.downloader.error(502, "Apple TV+ is down"))
    check.click()
    expect(page.get_by_role("alert")).to_have_text("Check Failed: Downloader: HTTP 502: Apple TV+ is down")
    expect(season).to_have_text("Check incomplete")
    page.wait_for_function(SETTLED)
    assert_accessible(page)

    # The listing answers now, but not the tracks of its episodes.
    source = ("ATVP", SERIES[0][3])
    server.downloader.tracks_payload_by_source[source] = {"error": "Apple TV+ is down"}
    with page.expect_response(re.compile(r"/api/probe/qualities$")):
        check.click()
    expect(season).to_have_text("Check incomplete")
    expect(page.get_by_role("alert")).to_have_count(0)

    del server.downloader.tracks_payload_by_source[source]
    check.click()
    expect(season.locator(".qpill").first).to_have_text("1080p")


def test_a_check_left_running_neither_repeats_nor_reports_on_the_next_visit(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    sent = quality_checks(page)
    open_episodes(server, page)
    answers = held(page, "probe/qualities")
    page.get_by_role("button", name="Check Episodes").click()
    until(page, lambda: bool(answers))
    page.evaluate("() => { location.hash = '#/settings/display'; }")
    expect(page.locator("[data-ep]")).to_have_count(0)
    with page.expect_response(re.compile(r"/api/probe/900001$")):
        page.evaluate("() => { location.hash = '#/series/900001/episodes'; }")
    expect(page.locator('[data-sq="1"]')).to_have_text(UNCHECKED)
    with page.expect_response(re.compile(r"/api/probe/qualities$")):
        answers[0].fulfill(status=502, body=DOWN, content_type="text/plain")
    expect(page.locator('[data-sq="1"]')).to_have_text(UNCHECKED)
    expect(page.get_by_role("alert")).to_have_count(0)
    assert sent == ["probe/qualities"]
    page.get_by_role("button", name="Check Episodes").click()
    expect(page.locator('[data-sq="1"] .qpill').first).to_have_text("1080p")
    assert sent == ["probe/qualities"] * 2 and not problems


def test_the_episode_list_of_a_series_managed_without_a_match_uses_the_manual_refresh(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page, managed_without_a_match(tmp_path))
    searchable_services(server)
    sent = quality_checks(page)
    open_episodes(server, page)
    season = page.locator('[data-sq="1"]')
    expect(season).to_have_text(UNCHECKED)
    assert sent == []
    refreshed = held(page, "series/900001/availability")
    page.get_by_role("button", name="Check Episodes").click()
    until(page, lambda: bool(refreshed))
    expect(season).to_have_text("Checking quality…")
    refreshed[0].continue_()
    expect(season.locator(".qpill").first).to_have_text("1080p")
    assert sent == ["series/900001/availability?refresh=1"]


def test_a_series_whose_last_check_failed_shows_it_incomplete(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    searchable_services(server)
    server.downloader.engine.fail_next("catalogue.list_titles", server.downloader.error(502, "Apple TV+ is down"))
    failed = page.request.get(f"{server.url}/api/series/900001/availability").json()
    assert [row["status"] for row in failed["services"] if row["service"] == "ATVP"] == ["error"]
    sent = quality_checks(page)
    open_episodes(server, page)
    expect(page.locator('[data-sq="1"]')).to_have_text("Check incomplete")
    assert sent == []
    page.get_by_role("button", name="Check Episodes").click()
    expect(page.locator('[data-sq="1"] .qpill').first).to_have_text("1080p")


def test_episodes_still_to_air_need_no_check(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    later = iso(NOW + timedelta(days=7))
    changed(page, "series/1/episodes", lambda rows: [{**row, "airDateUtc": later, "hasFile": False} for row in rows])
    sent = quality_checks(page)
    open_episodes(server, page)
    expect(page.locator('[data-sq="1"]')).to_be_empty()
    expect(page.get_by_role("button", name="Check Episodes")).to_have_count(0)
    assert sent == []


def test_an_episode_is_checked_when_asked(downstream, tmp_path, screen):
    server = signed_in(downstream, tmp_path, screen)
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3], "S01E03"] = {
        "audio": [{"language": "en", "codec": "EC3", "channels": "5.1", "atmos": True}],
        "subtitles": [{"language": "es"}],
    }
    sent = quality_checks(screen)
    open_episodes(server, screen, "900001/episodes/1003")
    found = screen.get_by_role("region", name="Available On")
    expect(found.get_by_role("heading", name=UNCHECKED)).to_be_visible()
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)
    found.get_by_role("button", name="Check Episode").click()
    expect(found).to_contain_text("Available · Apple TV+ · 1080p")
    expect(found.locator(".opt24-facts")).to_contain_text("Dolby Digital+ 5.1 Atmos · S01E03")
    calls = service_calls(server)
    found.get_by_text("Audio & subtitles").click()
    expect(found.get_by_text("Dolby Digital+ 5.1 Atmos: English")).to_be_visible()
    expect(found.get_by_text("Subtitles: Spanish")).to_be_visible()
    assert service_calls(server) == calls
    expect(found.get_by_text(UNCHECKED)).to_have_count(0)
    expect(found.get_by_role("button", name="Download from Apple TV+")).to_be_enabled()
    assert sent == ["series/900001/availability?episode=1003"]


def test_an_episode_page_shows_the_saved_listing_until_it_is_checked(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    save_listing(server, (1,), {"1": {"video": "720p AVC SDR"}})
    sent, listing = quality_checks(page), held(page, "probe/900001")
    with page.expect_response(re.compile(r"/availability\?cached=1$")):
        page.goto(f"{server.url}/#/series/900001/episodes/1003")
    until(page, lambda: bool(listing))
    found = page.get_by_role("region", name="Available On")
    expect(found.get_by_role("button", name="Check Episode")).to_be_visible()
    expect(on_screen(page, UNCHECKED)).to_have_count(0)  # not known yet
    listing[0].continue_()
    expect(found.get_by_role("img", name="Apple TV+")).to_be_visible()
    expect(found).to_contain_text("720p")
    expect(on_screen(page, UNCHECKED)).to_have_count(0)
    assert sent == []


@pytest.mark.parametrize("profile", [False, True])
def test_season_summary_omits_commentary_after_profile_estimation_and_reload(downstream, tmp_path, page, profile):
    from downstream.web.profiles import templates

    config = configured(tmp_path)
    if profile:
        config.update(templates())
        config["settings"]["quality_ladder"] = "1080p Quality HDR"
    server = downstream(config)
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3]] = {
        "video": [{"codec": "HEVC", "range": "HDR10", "height": 1080, "width": 1920, "bitrate": 5000000}],
        "audio": [
            {"language": "en", "codec": "EC3", "channels": "5.1", "bitrate": 384000, "name": "Director commentary"}
        ],
    }
    server.log_in(page)
    page.goto(f"{server.url}/#/series/900001")
    services = page.get_by_role("region", name="Available Services")

    def check_estimate(response):
        rows = response.value.json()["services"]
        quality = next(row for row in rows if row["service"] == "ATVP")["seasons"]["1"]["quality"]
        assert quality["audio"] == ""
        assert "Director commentary" not in str(quality)
        expect(services).to_contain_text("1080p")
        expect(services).not_to_contain_text("commentary")

    with page.expect_response(re.compile(r"/availability\?refresh=1$")) as fresh:
        services.get_by_role("button", name="Refresh", exact=True).click()
    check_estimate(fresh)
    with page.expect_response(re.compile(r"/availability\?cached=1$")) as cached:
        page.reload()
    check_estimate(cached)


def test_saved_episode_audio_comes_only_from_that_episodes_check(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3], "S01E01"] = {
        "audio": [{"language": "en", "codec": "EC3", "channels": "5.1", "atmos": True}],
    }
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3], "S01E03"] = {
        "audio": [{"language": "en", "codec": "AAC", "channels": "2.0"}],
    }
    response = page.request.get(f"{server.url}/api/series/900001/availability?episode=1003").json()
    assert response["episode"]["offers"][0]["audio_formats"] == [{"language": "en", "format": "AAC 2.0"}]
    before = service_calls(server)
    open_episodes(server, page, "900001/episodes/1003")
    found = page.get_by_role("region", name="Available On")
    expect(found.locator(".qavail")).to_have_text("1080p · AAC 2.0")
    assert service_calls(server) == before


def test_reopened_episode_keeps_each_mix_and_all_subtitles_without_rechecking(downstream, tmp_path, screen):
    server = signed_in(downstream, tmp_path, screen)
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3], "S01E03"] = {
        "audio": [
            {"language": "en", "codec": "AAC", "channels": "2.0"},
            {"language": "fr", "codec": "EC3", "channels": "5.1", "atmos": True},
            {"language": "nl"},
        ],
        "subtitles": [{"language": code} for code in ("en", "fr", "de", "pt", "es", "ja", "zh", "ko", "it", "nl")],
    }
    sent = quality_checks(screen)
    open_episodes(server, screen, "900001/episodes/1003")
    found = screen.get_by_role("region", name="Available On")
    found.get_by_role("button", name="Check Episode").click()
    expect(found.get_by_text("Audio & subtitles")).to_be_visible()
    before = service_calls(server)

    def check_details():
        found.get_by_text("Audio & subtitles").click()
        expect(found.locator(".offer-tracks p")).to_have_text(
            [
                "AAC 2.0: English",
                "Dolby Digital+ 5.1 Atmos: French",
                "Audio: Dutch",
                "Subtitles: German, English, Spanish, French, Italian, Japanese, Korean, Dutch, Portuguese, Chinese",
            ]
        )

    check_details()
    screen.reload()
    expect(found.locator(".qavail")).to_be_visible()
    check_details()
    expect(found.get_by_role("button", name="Check Episode")).to_be_enabled()
    open_episodes(server, screen)
    row = screen.locator('[data-ep="1003"]')
    expect(row.locator(".qavail")).to_have_text("1080p · AAC 2.0: English · Dolby Digital+ 5.1 Atmos: French")
    expect(row.locator(".qavail :is(button, a, details, summary)")).to_have_count(0)
    expect(screen.locator('[data-ep="1001"] .qavail')).to_have_text("")
    row.get_by_role("checkbox").check()
    expect(screen.get_by_role("button", name="Choose Tracks")).to_be_in_viewport()
    assert row.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert sent == ["series/900001/availability?episode=1003"]
    assert service_calls(server) == before


def test_episode_rows_show_only_the_checked_mix_for_each_offer(downstream, tmp_path, screen):
    server = signed_in(downstream, tmp_path, screen)
    services = []
    for tag, audio in [("ATVP", "EC3 5.1 Atmos (audio description)"), ("STAN", "AAC 2.0")]:
        season = {
            "access": {"S01E01": "eligible", "S01E03": "eligible"},
            "quality": {"video": "2160p", "audio": "AC3 5.1"},
            "verified": {"S01E03": "1080p AVC SDR"},
            "verified_audio": {"S01E03": audio},
        }
        services.append({"service": tag, "status": "found", "seasons": {"1": season}})
    replace(screen, r"series/900001/availability\?cached=1", body=json.dumps({"services": services}))
    before = service_calls(server)
    open_episodes(server, screen)
    row = screen.locator('[data-ep="1003"]')
    row.get_by_role("checkbox").check()
    offers = row.locator(".offer")
    expect(offers.filter(has=screen.get_by_role("img", name="Apple TV+"))).to_have_text(
        "1080p · Dolby Digital+ 5.1 Atmos (audio description)"
    )
    expect(offers.filter(has=screen.get_by_role("img", name="Stan"))).to_have_text("1080p · AAC 2.0")
    expect(screen.locator('[data-ep="1001"] .qavail')).to_have_text("")
    assert service_calls(server) == before
    if screen.viewport_size["width"] == 390:
        screen.set_viewport_size({"width": 320, "height": 844})
    assert row.evaluate("el => el.scrollWidth <= el.clientWidth")
    expect(screen.get_by_role("button", name="Choose Tracks")).to_be_in_viewport()


def test_an_unmanaged_series_is_not_checked_by_its_episode_page(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    sent, before = quality_checks(page), service_calls(server)
    open_episodes(server, page, "900002/episodes/2003")
    assert sent == [] and service_calls(server) == before
    expect(page.get_by_role("region", name="Available On")).to_contain_text(UNCHECKED)
    page.goto(f"{server.url}/#/series/900002/episodes")  # only a managed series has this list: the series page opens
    expect(page.get_by_role("button", name="Start Managing")).to_be_visible()
    assert "probe/qualities" not in sent


def test_a_failed_check_is_incomplete_for_a_series_managed_without_a_match(downstream, tmp_path, page, monkeypatch):
    server = signed_in(downstream, tmp_path, page, managed_without_a_match(tmp_path))
    searchable_services(server)
    season, check = page.locator('[data-sq="1"]'), page.get_by_role("button", name="Check Episodes")
    source, down = ("ATVP", SERIES[0][3]), "Apple TV+ is down"

    def failed_check() -> dict:
        row = page.request.get(f"{server.url}/api/series/900001/availability").json()["services"][0]
        assert row["status"] == "found" and row["probe_failed"]
        return row["seasons"]["1"]

    def checked_again() -> None:
        check.click()
        expect(season.locator(".qpill").first).to_have_text("1080p")
        page.reload()
        expect(season.locator(".qpill").first).to_have_text("1080p")
        expect(check).to_have_count(0)

    server.downloader.tracks_payload_by_source[source] = {"error": down}
    assert failed_check()["quality"] is None
    open_episodes(server, page)
    expect(season).to_have_text("Check incomplete")
    del server.downloader.tracks_payload_by_source[source]
    checked_again()

    # A month on, the same failure keeps the older quality, marked stale.
    monkeypatch.setattr(server.web.COORDINATOR, "now", lambda: datetime.now(timezone.utc) + timedelta(days=30))
    server.downloader.tracks_payload_by_source[source] = {"error": down}
    assert failed_check()["quality_stale"] is True
    page.reload()
    expect(season).to_have_text("Check incomplete")
    del server.downloader.tracks_payload_by_source[source]
    checked_again()

    # Another month on, the service can't list the series. Its last quality stands, and the check is at hand.
    monkeypatch.setattr(server.web.COORDINATOR, "now", lambda: datetime.now(timezone.utc) + timedelta(days=60))
    server.downloader.engine.fail_next("catalogue.list_titles", server.downloader.error(502, down))
    assert "quality_stale" not in failed_check()
    page.reload()
    expect(check).to_be_visible()
    expect(check).not_to_have_attribute("aria-busy", "true")
    expect(season.locator(".qpill").first).to_have_text("1080p")


def test_a_good_check_of_the_episode_list_clears_the_failed_one_on_every_page(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    searchable_services(server)
    second_season(server)
    server.downloader.engine.fail_next("catalogue.list_titles", server.downloader.error(502, "Apple TV+ is down"))
    page.request.get(f"{server.url}/api/series/900001/availability")
    sent = quality_checks(page)
    open_episodes(server, page)
    season = page.locator('[data-sq="1"]')
    expect(season).to_have_text("Check incomplete")
    page.get_by_role("button", name="Check Episodes").click()
    expect(season.locator(".qpill").first).to_have_text("1080p")
    expect(page.get_by_role("button", name="Check Episodes")).to_be_visible()  # both answers are in
    assert sorted(sent) == ["probe/qualities", "series/900001/availability?refresh=1&service=ATVP"]

    open_episodes(server, page, "900001/episodes/1021")  # Apple TV+ has the first season only
    expect(page.get_by_role("heading", name=NOT_FOUND)).to_be_visible()
    page.goto(f"{server.url}/#/series/900001")
    services = page.get_by_role("region", name="Available Services")
    expect(services).to_contain_text("Season 1 · 1080p")
    expect(services).not_to_contain_text("Check incomplete")


@pytest.mark.parametrize("read", [True, False], ids=["read", "unread"])
def test_an_older_read_of_the_listing_leaves_a_newer_check_alone(downstream, tmp_path, page, read):
    server = signed_in(downstream, tmp_path, page)
    save_listing(server, (1,), {"1": {"video": "720p AVC SDR"}})
    older = json.dumps(server.web._read_service_list_entry(900001))
    services, listing = held(page, r"series/900001/availability\?cached=1"), held(page, "probe/900001")
    page.goto(f"{server.url}/#/series/900001/episodes")
    until(page, lambda: services and listing)
    services[0].fulfill(status=502, body=DOWN)  # so the check is offered before the listing is in
    page.get_by_role("button", name="Check Episodes").click()
    quality = page.locator('[data-sq="1"] .qpill').first
    expect(quality).to_have_text("1080p")
    if not listing[0].request.failure:
        listing[0].fulfill(status=200 if read else 502, body=older if read else DOWN)
    settle_stale_read(page, listing[0])
    expect(quality).to_have_text("1080p")
    expect(page.get_by_role("alert")).to_have_count(0)


@pytest.mark.parametrize("unread", ["probe/900001", "series/900001/availability?cached=1"])
@pytest.mark.parametrize("where", ["900001/episodes", "900001/episodes/1003"])
def test_a_saved_answer_that_cant_be_read_says_why(downstream, tmp_path, page, where, unread):
    server = signed_in(downstream, tmp_path, page)
    replace(page, re.escape(unread), 502, DOWN)
    open_episodes(server, page, where)
    expect(page.get_by_role("alert")).to_have_text(DOWN)
    expect(page.locator("[data-check]")).to_be_visible()
    expect(page.locator("main .sk")).to_have_count(0)
    expect(on_screen(page, UNCHECKED)).to_have_count(0)
    page.unroute_all()
    page.locator("[data-check]").press("Enter")
    expect(page.locator('[data-sq="1"], [data-found]')).to_contain_text("1080p")
    expect(page.get_by_role("alert")).to_have_count(0)


def test_check_episode_stays_in_place_and_keeps_the_focus(downstream, tmp_path, screen):
    server = signed_in(downstream, tmp_path, screen)
    sent, listing = quality_checks(screen), held(screen, "probe/900001")
    screen.goto(f"{server.url}/#/series/900001/episodes/1003")
    until(screen, lambda: bool(listing))
    found = screen.get_by_role("region", name="Available On")
    check = found.locator("[data-check]")
    check.focus()
    listing[0].continue_()
    expect(found.get_by_role("heading", name=UNCHECKED)).to_be_visible()
    expect(check).to_be_focused()

    answers = held(screen, r"series/900001/availability\?episode=1003")
    check.press("Enter")
    until(screen, lambda: bool(answers))
    expect(found.get_by_role("status")).to_have_text("Checking episode access and quality")
    expect(check).to_be_focused()
    expect(check).to_have_attribute("aria-busy", "true")
    expect(check).to_have_accessible_name("Checking")
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)
    check.press("Enter")  # one check at a time
    answers[0].continue_()
    expect(found.get_by_role("button", name="Download from Apple TV+")).to_be_visible()
    expect(check).to_be_focused()
    expect(check).to_have_text("Check again")

    replace(screen, r"series/900001/availability\?episode=1003&refresh=1", 502, DOWN)
    check.press("Enter")
    expect(check).to_have_text("Retry")
    expect(check).to_be_focused()
    assert sent == ["series/900001/availability?episode=1003", "series/900001/availability?episode=1003&refresh=1"]


@pytest.mark.parametrize(
    "access, shown",
    [
        (None, NOT_FOUND),
        ("needs_confirmation", "Needs Confirmation"),
        ("payment_required", "Payment required"),
        ("denied", "Access denied"),
        ("ambiguous", "Needs Confirmation"),
    ],
)
def test_an_episode_page_says_what_the_last_check_found(downstream, tmp_path, page, access, shown):
    server = signed_in(downstream, tmp_path, page, managed_without_a_match(tmp_path))
    searchable_services(server)
    page.request.get(f"{server.url}/api/series/900001/availability")

    def without_the_episode(answer: dict) -> dict:
        episodes = answer["services"][0]["seasons"]["1"]["access"]
        assert episodes.pop("S01E03") == "eligible"
        if access == "ambiguous":  # another service has two series of that name
            answer["services"].append({"service": "STAN", "status": access, "eligibility": "needs_confirmation"})
        elif access:
            episodes["S01E03"] = access
        return answer

    changed(page, r"series/900001/availability\?cached=1", without_the_episode)
    open_episodes(server, page, "900001/episodes/1003")
    found = page.get_by_role("region", name="Available On")
    expect(found.get_by_role("heading", name=shown, exact=True)).to_be_visible()
    expect(found.get_by_text(UNCHECKED)).to_have_count(0)
    expect(found.get_by_role("button", name="Check Episode")).to_be_visible()


def test_service_logos_follow_episode_ids_and_exact_coverage_across_series_views(downstream, tmp_path, screen):
    server = signed_in(downstream, tmp_path, screen)
    listing = {
        "titles": [{"key": "S01E03"}],
        "checked": NOW.isoformat(),
        "available": {"1001": {"source": "ATVP"}, "1003": {"source": "ATVP"}},
        "sources": {
            "ATVP": {
                "service": "ATVP",
                "untrusted": True,
                "available": {
                    "1001": {"service": "S02E01"},
                    "1002": {"service": "S02E02", "match": "title"},
                    "1003": {"service": "S02E03", "match": "title", "same": True},
                },
            },
            "DSNP:first": {"service": "DSNP", "available": {"1003": {}}},
            "DSNP:second": {"service": "DSNP", "available": {"1003": {}}},
            "CONFLICT": {"available": {"1002": {}}, "number_conflicts": [1002]},
            "BAD": {"service": "BAD", "available": {"1002": {}}, "untrusted": True},
            "ERROR": {"service": "ERROR", "available": {"1002": {}}, "error": "offline"},
        },
        "qualities": {
            "1": {
                "service": "DSNP",
                "video": "2160p HEVC DV",
                "by_service": {"ATVP": {"video": "1080p AVC SDR"}, "DSNP": {"video": "2160p HEVC DV"}},
            }
        },
        "elsewhere": {
            "1": {"service": "NF", "count": 1, "episode_titles": {"NF": ["Episode 1"], "BINGE": ["Episode 1"]}}
        },
    }
    replace(screen, "probe/900001", body=json.dumps(listing))
    found = {
        "services": [
            {
                "service": "STAN",
                "status": "found",
                "seasons": {
                    "1": {
                        "episodes": 3,
                        "episode_titles": ["Episode 1", "Episode 4", "Episode 3"],
                        "sample_episode": "S01E04",
                        "quality": {"height": 720},
                    }
                },
            },
            {
                "service": "BINGE",
                "status": "found",
                "seasons": {"1": {"episodes": 4, "episode_numbers": [2], "episode_titles": ["Episode 2", "Episode 2"]}},
            },
            {"service": "HIDDEN", "status": "needs_auth", "seasons": {"1": {"episode_numbers": [2]}}},
        ]
    }
    replace(screen, r"series/900001/availability\?cached=1", body=json.dumps(found))

    def episode_offers(route: Route):
        from urllib.parse import parse_qs, urlsplit

        episode = parse_qs(urlsplit(route.request.url).query)["episode"][0]
        offers = {
            "1001": [("ATVP", "1080p"), ("NF", "1080p"), ("BINGE", "720p")],
            "1003": [("ATVP", "1080p"), ("DSNP", "2160p"), ("STAN", "720p")],
        }.get(episode, [])
        result = {
            "state": "Available" if offers else "Unavailable",
            "offers": [
                {"service": tag, "listing_id": tag, "catalog": "", "code": "S01E0" + episode[-1], "video": resolution}
                for tag, resolution in offers
            ],
            "failures": [],
        }
        route.fulfill(json={"episode": result})

    screen.route(re.compile(r"/api/series/900001/availability\?episode="), episode_offers)
    actions = []
    screen.on("request", lambda r: actions.append(r.url) if r.method == "POST" or "refresh=" in r.url else None)
    screen.goto(f"{server.url}/#/series/900001")
    dialog = screen.locator("dialog.detail-dialog[open]")

    screen.locator('[data-ep-pick="1001"]').click()
    expect(dialog.locator('img[src="/services/ATVP.png"]')).to_have_count(1)
    expect(dialog.locator('img[src="/services/NF.png"]')).to_have_count(1)
    expect(dialog.locator('img[src="/services/BINGE.png"]')).to_have_count(1)
    expect(dialog).to_contain_text("1080p")
    dialog.get_by_role("button", name="Close").click()

    screen.locator('[data-ep-pick="1003"]').click()
    for tag, resolution in (("ATVP", "1080p"), ("DSNP", "2160p"), ("STAN", "720p")):
        expect(dialog.locator(f'img[src="/services/{tag}.png"]')).to_have_count(1)
        expect(dialog).to_contain_text(resolution)
    expect(dialog).not_to_contain_text("AVC")
    dialog.get_by_role("button", name="Close").click()

    screen.locator('[data-ep-pick="1002"]').click()
    expect(dialog).to_contain_text("Unavailable")
    for bad_tag in ("CONFLICT", "BAD", "ERROR", "HIDDEN"):
        expect(dialog.locator(f'img[src="/services/{bad_tag}.png"]')).to_have_count(0)
    dialog.get_by_role("button", name="Close").click()

    screen.wait_for_function(SETTLED)
    assert_accessible(screen)
    screen.goto(f"{server.url}/#/series/900001/episodes")
    expect(screen.locator('[data-ep="1003"] .qavail .service-logo')).to_have_count(3)
    expect(screen.locator(".ep-sec-head .service-logo")).to_have_count(5)
    expect(screen.locator('[data-ep="1004"] .qavail')).to_have_text("720p")
    expect(screen.locator('[data-ep="1004"] .service-logo')).to_have_accessible_description(re.compile("S01E04"))
    screen.get_by_role("button", name="Available 3").click()
    expect(screen.locator('[data-ep="1002"]')).to_be_hidden()
    expect(screen.locator('[data-ep="1004"]')).to_be_visible()
    assert not actions
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)


def test_cached_series_setup_keeps_edits_when_state_refresh_fails(downstream, tmp_path, page: Page):
    opened(downstream, tmp_path, page)
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_be_visible()
    held: list[Route] = []
    page.route("**/api/state", lambda route: held.append(route), times=1)
    page.evaluate("() => { location.hash = '#/series/900001/setup'; }")
    dialog = edit_listing(page)
    series_input = dialog.get_by_label("Listing URL or ID", exact=True)
    expect(series_input).to_be_visible()
    series_input.fill("custom-locator-123")
    wait_until(lambda: bool(held))
    with page.expect_response("**/api/state"):
        held[0].fulfill(status=502, body=DOWN, content_type="text/plain")
    expect(series_input).to_be_visible()
    expect(series_input).to_have_value("custom-locator-123")
    expect(page.locator("#live")).to_contain_text(DOWN)


def test_feature_links_to_the_named_episode(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    changed(page, "state", airing(iso(NOW + timedelta(days=7))))
    page.goto(server.url)
    hero = page.locator("[data-home-hero]")
    expect(hero).to_contain_text("S01E05")
    expect(hero).to_have_attribute("href", "#/series/900001/episodes/1005")
    hero.click()
    expect(page).to_have_url(re.compile(r"/series/900001/episodes/1005$"))


def test_tv_grid_shows_premiere_and_disk_quality(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    changed(page, "state", airing(None, firstAired="2020-02-12T23:00:00Z", missing=0, diskHeights=[720, 1080]))
    page.goto(f"{server.url}/#/series")
    tile = page.locator(".lib-tile").filter(has_text="Harbor Lights")
    expect(tile).to_contain_text("12 Feb 2020")
    expect(tile.locator(".lib-status-pill")).to_have_text("720p–1080p")


def test_matching_does_not_repeat_order(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)
    changed(page, "state", airing(None, orders={"official": "Aired Order"}))
    page.goto(f"{server.url}/#/series/900001")
    dialog = edit_listing(page)
    expect(dialog).to_contain_text("Sonarr · aired order")
    expect(dialog).not_to_contain_text(re.compile("order order", re.I))


def test_library_reads_disk_quality_from_the_episode_cache(downstream, tmp_path, page, monkeypatch):
    server = signed_in(downstream, tmp_path, page)
    episodes = server.sonarr.episodes

    def with_resolution(sid):
        rows = episodes(sid)
        for row in rows:
            if row["hasFile"]:
                row["episodeFile"] = {"mediaInfo": {"resolution": "1920x1080"}}
        return rows

    monkeypatch.setattr(server.sonarr, "episodes", with_resolution)
    premiere = "2020-02-12T23:00:00Z"
    server.sonarr.changed[1] = {"firstAired": premiere}
    state = page.request.get(f"{server.url}/api/state").json()
    assert next(row for row in state["series"] if row["tvdbId"] == 900001)["firstAired"] == premiere
    response = page.request.get(f"{server.url}/api/series/1/episodes")
    assert response.json()[0]["file"]["height"] == 1080
    page.goto(f"{server.url}/#/series")
    expect(page.locator('.lib-tile[data-item-key="900001"]')).to_contain_text("1080p")


def test_premiere_keeps_failure_cause(downstream, tmp_path, page):
    server = signed_in(downstream, tmp_path, page)

    def failing(state):
        state["health"] = {"900001": {"cause": "Service unavailable"}}
        return airing(None, firstAired="2020-02-12T23:00:00Z")(state)

    changed(page, "state", failing)
    page.goto(f"{server.url}/#/series")
    tile = page.locator('.lib-tile[data-item-key="900001"]')
    expect(tile).to_contain_text("12 Feb 2020")
    expect(tile).to_contain_text("Service unavailable")


def test_episode_retries_availability_before_tracks_and_rejects_a_changed_file(downstream, tmp_path, page):
    page.route(
        re.compile(r"/api/series/900001/availability\?episode=1001$"),
        lambda route: route.fulfill(status=502, content_type="text/plain", body="Not available"),
        times=1,
    )
    server = opened(downstream, tmp_path, page, "/900001/episodes/1001")
    section = page.get_by_role("region", name="Available On")
    section.get_by_role("button", name="Check Episode").click()
    section.get_by_role("button", name="Retry", exact=True).click()
    section.get_by_role("button", name="Replace from Apple TV+").click()
    tracks = page.get_by_role("dialog", name="Choose tracks")
    tracks.get_by_label("Audio", exact=True).select_option("en")
    tracks.get_by_label("Subtitles", exact=True).select_option("off")
    tracks.get_by_role("button", name="Review", exact=True).click()
    dialog = page.get_by_role("dialog", name="Replace preview")
    expect(dialog).to_contain_text("English")
    expect(dialog).to_contain_text("Subtitles · Off")
    server.sonarr.files[1001] = 9101
    with page.expect_response("**/api/ui/download") as response:
        dialog.get_by_role("button", name="Queue replace").click()
    assert response.value.request.post_data_json["options"] == {"--a-lang": "en", "--no-subs": True}
    assert response.value.request.post_data_json["episodeFileIds"] == {"1001": 1501}
    assert response.value.status == 409
    assert not jobs_for(server, "S01E01")
    with (
        page.expect_response("**/episodes?refresh=1") as latest,
        page.expect_request("**/availability?episode=1001&refresh=1"),
    ):
        section.get_by_role("button", name="Review again").click()
    assert next(row["episodeFileId"] for row in latest.value.json() if row["id"] == 1001) == 9101


def test_series_eye_button_toggles_auto_downloads_without_touching_sonarr(downstream, tmp_path, screen):
    server = opened(downstream, tmp_path, screen, "/900001")
    eye = screen.get_by_role("button", name="Auto-downloads on", exact=True)
    eye.focus()
    expect(screen.get_by_role("tooltip")).to_have_text("Auto-downloads on")
    eye.click()

    off = screen.get_by_role("button", name="Auto-downloads off", exact=True)
    expect(off).to_have_attribute("aria-pressed", "false")
    expect(screen.get_by_role("button", name="Start Managing", exact=True)).to_be_visible()
    expect(on_screen(screen, "Not Monitored in Sonarr")).to_have_count(0)
    assert server.sonarr.series_edits == []
    assert server.sonarr.series(1)["monitored"] is True

    screen.reload()
    expect(off).to_be_visible()
    expect(on_screen(screen, "Not Monitored in Sonarr")).to_have_count(0)

    screen.route(
        "**/api/ui/config",
        lambda route: route.fulfill(status=502, content_type="text/plain", body="Config write failed"),
        times=1,
    )
    off.click()
    expect(screen.locator(".board-eye").get_by_role("alert")).to_contain_text("Config write failed")
    expect(off).to_have_attribute("aria-pressed", "false")

    off.click()
    expect(screen.get_by_role("button", name="Auto-downloads on", exact=True)).to_have_attribute("aria-pressed", "true")
    assert server.sonarr.series_edits == []
    assert server.sonarr.series(1)["monitored"] is True
