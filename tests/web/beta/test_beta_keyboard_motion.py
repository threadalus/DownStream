"""Keyboard actions are immediate, even when alternating with mouse and touch in one session."""

import re

import pytest
from playwright.sync_api import Locator, Page, expect

from beta_harness import FILM, configured, is_webkit, tab_key, with_radarr


def open_screen(downstream, tmp_path, page: Page, preference="no-preference", path="series/900001") -> None:
    server = downstream(configured(tmp_path))
    server.log_in(page)
    page.emulate_media(reduced_motion=preference)
    page.goto(f"{server.url}/#/{path}")
    page.evaluate("""() => {
        window.motion = [];
        document.addEventListener('transitionrun', e => {
            if (e.target.matches('dialog')) motion.push('dialog-' + e.propertyName);
            else if (e.target.closest('dialog, [role=switch], button[aria-expanded]')) motion.push(e.propertyName);
        });
        document.addEventListener('animationstart', e => {
            if (e.pseudoElement.startsWith('::view-transition')) motion.push(e.pseudoElement);
        });
    }""")


def motion(page: Page) -> list[str]:
    # A transition can have finished before Playwright sees the new focus. Read the events after paint.
    return page.evaluate("""async () => {
        await new Promise(requestAnimationFrame);
        await new Promise(requestAnimationFrame);
        return motion.splice(0);
    }""")


def expect_visible_focus(target: Locator) -> None:
    expect(target).to_be_focused()
    assert target.evaluate("""el => {
        const style = getComputedStyle(el);
        const pen = document.createElement('canvas').getContext('2d');
        pen.fillStyle = style.outlineColor;
        pen.fillRect(0, 0, 1, 1);
        return el.matches(':focus-visible') && style.outlineWidth !== '0px' && pen.getImageData(0, 0, 1, 1).data[3] > 0;
    }""")


@pytest.mark.browser_context_args(has_touch=True)
@pytest.mark.parametrize("preference", ["no-preference", "reduce"])
def test_series_settings_skips_keyboard_motion_and_restores_pointer_feedback(downstream, tmp_path, page, preference):
    open_screen(downstream, tmp_path, page, preference)
    actions = page.get_by_role("button", name="Series actions")
    settings = page.get_by_role("button", name="Series Settings")
    sheet = page.get_by_role("dialog", name="Harbor Lights Settings")

    actions.press("Enter")
    settings.press("Enter")
    expect(sheet.get_by_role("heading", name="Harbor Lights Settings")).to_be_focused()
    assert motion(page) == []
    page.keyboard.press("Escape")
    expect_visible_focus(actions)
    assert motion(page) == []

    for open_menu, activate in ((actions.click, settings.click), (actions.tap, settings.tap)):
        open_menu()
        activate()
        expect(sheet).to_be_visible()
        opening = motion(page)
        assert ("dialog-opacity" in opening) == (preference == "no-preference")
        assert ("dialog-translate" in opening) == (preference == "no-preference")
        if is_webkit(page):  # Safari didn't focus the button it clicked, so open the sheet again from the keyboard
            page.keyboard.press("Escape")
            expect(sheet).to_be_hidden()
            actions.press("Enter")
            settings.press("Enter")
            expect(sheet).to_be_visible()
        page.keyboard.press("Escape")
        expect_visible_focus(actions)
        assert motion(page) == []


def test_space_changes_a_setting_and_save_announces_it_without_motion(downstream, tmp_path, page):
    open_screen(downstream, tmp_path, page)
    actions = page.get_by_role("button", name="Series actions")
    settings = page.get_by_role("button", name="Series Settings")
    sheet = page.get_by_role("dialog", name="Harbor Lights Settings")

    actions.press("Space")
    settings.press("Space")
    skip = sheet.get_by_role("switch", name="Skip Quality Upgrades")
    skip.press("Space")
    expect(skip).to_be_checked()
    assert motion(page) == []
    sheet.get_by_role("button", name="Save", exact=True).press("Enter")
    expect(page.get_by_role("status").filter(has_text="Saved")).to_be_visible()
    expect(sheet).to_be_hidden()
    assert motion(page) == []
    actions.press("Space")
    settings.press("Space")
    expect(skip).to_be_checked()


def test_space_cancels_a_confirmation_without_a_press_or_dismissal_animation(downstream, tmp_path, page):
    from beta_harness import seed_downloads

    seed_downloads(tmp_path)
    open_screen(downstream, tmp_path, page, path="downloads")
    clear_hist = page.get_by_role("button", name="Clear History")
    cancel = page.get_by_role("alertdialog").get_by_role("button", name="Cancel")
    clear_hist.evaluate("""button => button.addEventListener('transitionrun', e => {
        if (e.target === button && !e.pseudoElement) motion.push('button-' + e.propertyName);
    })""")

    clear_hist.press("Space")
    expect_visible_focus(cancel)
    assert motion(page) == []
    page.keyboard.down("Space")
    assert motion(page) == []
    page.keyboard.up("Space")
    expect_visible_focus(clear_hist)
    assert motion(page) == []

    clear_hist.hover()
    page.mouse.down()
    assert "button-scale" in motion(page)
    expect(clear_hist).to_have_css("scale", "0.96")
    page.mouse.up()
    expect(cancel).to_be_focused()
    assert "dialog-scale" in motion(page)


@pytest.mark.parametrize("preference", ["no-preference", "reduce"])
@pytest.mark.parametrize("click_during_load", [False, True])
def test_screen_changes_crossfade_only_for_pointer_navigation(
    downstream, tmp_path, screen, preference, click_during_load
):
    page = screen
    open_screen(downstream, tmp_path, page, preference)
    nav = page.get_by_role("navigation", name="DownStream")

    schedule = nav.get_by_role("link", name="Schedule")
    if click_during_load:
        from beta_harness import vite_asset

        schedule_chunk = vite_asset("schedule.js")
        held = []
        page.route(f"**{schedule_chunk}", lambda route: held.append(route))
        with page.expect_request(f"**{schedule_chunk}"):
            schedule.press("Enter")
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(50)
        assert len(held) == 1, f"Expected Playwright to hold the Schedule chunk {schedule_chunk}"
        page.get_by_role("heading", name="Harbor Lights", exact=True).click()
        held[0].continue_()
    else:
        schedule.press("Enter")
    expect(page.get_by_role("heading", name="Schedule", exact=True)).to_be_focused()
    assert page.url.endswith("/#/schedule")
    page.wait_for_function("() => !document.documentElement.matches(':active-view-transition')")
    assert motion(page) == []

    nav.get_by_role("link", name="Library").click()
    expect(page).to_have_title("Series – DownStream")
    page.wait_for_function("() => !document.documentElement.matches(':active-view-transition')")
    assert ("::view-transition-new(root)" in motion(page)) == (preference == "no-preference")


FADING = """() => document.getAnimations().some(a =>
    a.playState === 'paused' && a.effect.pseudoElement?.startsWith('::view-transition'))"""


def open_library(downstream, tmp_path, page: Page) -> None:
    """TV Shows, with every later fade held at its start: the page can't outrun the next click."""
    server = downstream(with_radarr(tmp_path))
    server.sonarr.radarr = [FILM]
    server.log_in(page)
    page.goto(f"{server.url}/#/series")
    expect(page.get_by_role("link", name=re.compile("^The Long Field"))).to_be_visible()
    page.evaluate("""() => document.addEventListener('animationstart', e => {
        if (!e.pseudoElement.startsWith('::view-transition')) return;
        for (const a of document.getAnimations()) {
            if (a.effect.pseudoElement?.startsWith('::view-transition') || a.effect.target.id === 'main') a.pause();
        }
    })""")


def test_a_click_reaches_the_new_screen_and_never_the_old_one_during_the_fade(downstream, tmp_path, screen):
    page = screen
    open_library(downstream, tmp_path, page)
    old = page.get_by_role("link", name=re.compile("^The Long Field")).bounding_box()  # nothing takes its place
    page.get_by_role("button", name="Movies", exact=True).click()
    page.wait_for_function(FADING)
    page.mouse.click(old["x"] + old["width"] / 2, old["y"] + old["height"] / 2)
    assert page.url.endswith("/#/movies")
    # Harbor Lights was here a moment ago.
    page.get_by_role("link", name=re.compile("^The Long Harbor")).click(timeout=2_000)
    expect(page).to_have_url(re.compile("#/movies/700001$"))


def test_quick_moves_each_land_during_the_fade_before(downstream, tmp_path, screen):
    page = screen
    open_library(downstream, tmp_path, page)
    nav = page.get_by_role("navigation", name="DownStream")
    for name in ("Schedule", "Downloads", "Settings", "Home", "Library"):
        link = nav.get_by_role("link", name=re.compile(f"^{name}"))
        link.click(timeout=2_000)
        expect(link).to_have_attribute("aria-current", "page")
        page.wait_for_function(FADING)
        if name == "Settings":
            page.keyboard.press("Escape")
            expect(link).to_be_focused()
    page.go_back()
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_focused()
    nav.get_by_role("link", name="Schedule").click(timeout=2_000)
    page.wait_for_function(FADING)
    page.evaluate("() => document.getAnimations().forEach(a => { if (a.playState === 'paused') a.finish(); })")
    page.wait_for_function("() => !document.documentElement.matches(':active-view-transition, [data-fading]')")
    nav.get_by_role("link", name="Home").click(timeout=2_000)
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_focused()


def test_the_new_screen_scrolls_and_opens_a_sheet_during_the_fade(downstream, tmp_path, screen):
    page = screen
    page.set_viewport_size({**page.viewport_size, "height": 400})
    open_library(downstream, tmp_path, page)
    page.get_by_role("navigation", name="DownStream").get_by_role("link", name="Settings").click()
    expect(page.get_by_role("heading", name="Display", exact=True)).to_be_focused()
    page.wait_for_function(FADING)
    rail = page.get_by_role("navigation", name="Settings sections")
    rail.hover(timeout=2_000)
    page.mouse.wheel(0, 120)
    page.wait_for_function("() => document.querySelector('.settings-rail').scrollTop > 0")
    rail.get_by_role("link", name="Account").click(timeout=2_000)
    page.wait_for_function(FADING)
    page.get_by_role("button", name=re.compile("^Password")).click(timeout=2_000)
    expect(page.get_by_role("heading", name="Change Password")).to_be_focused()


def test_the_old_screen_fades_off_exactly_as_the_new_one_fades_in(downstream, tmp_path, screen):
    page = screen
    open_library(downstream, tmp_path, page)
    page.get_by_role("button", name="Movies", exact=True).click()
    page.wait_for_function(FADING)
    frames = page.evaluate("""() => [0, 30, 60, 90, 125].map(at => {
        for (const a of document.getAnimations()) if (a.playState === 'paused') a.currentTime = at;
        const root = document.documentElement;
        const opacity = part => Number(getComputedStyle(root, `::view-transition-${part}(root)`).opacity);
        return [opacity('group') + opacity('new'), opacity('new'), opacity('old')];
    })""")
    assert [round(total, 3) for total, _, _ in frames] == [1] * 5
    assert frames[0][1:] == [0.45, 1] and frames[-1][1:] == [1, 0.45]
    # The navigation changes at once, so the old picture stops where the navigation starts.
    covered, free = page.evaluate("""() => {
        const clip = getComputedStyle(document.documentElement, '::view-transition-group(root)').clipPath;
        const [top, right = top, bottom = top, left = right] = clip.match(/[\\d.]+/g).map(Number);
        const nav = [...document.querySelectorAll('nav')].find(n => n.checkVisibility()).getBoundingClientRect();
        return [[left, innerHeight - bottom], nav.width < innerWidth ? [nav.right, innerHeight] : [0, nav.top]];
    }""")
    assert covered == free


def test_tab_stops_the_settings_entrance_and_reaches_the_first_control(downstream, tmp_path, screen):
    open_screen(downstream, tmp_path, screen, path="series")
    # Hold the entrance partway through so it can't finish on its own before Tab.
    screen.evaluate("""() => document.addEventListener('animationstart', e => {
        if (e.animationName !== 'settings-in') return;
        const entrance = e.target.getAnimations().find(a => a.animationName === e.animationName);
        entrance.pause();
        entrance.currentTime = entrance.effect.getComputedTiming().duration / 2;
    })""")
    screen.get_by_role("navigation", name="DownStream").get_by_role("link", name="Settings").click()
    dialog = screen.get_by_role("dialog", name="Settings", exact=True)
    expect(dialog.get_by_role("heading", name="Display", exact=True)).to_be_focused()
    screen.wait_for_function("""() => document.getAnimations().some(a =>
        a.animationName === 'settings-in' && a.playState === 'paused')""")
    assert dialog.evaluate("el => Number(getComputedStyle(el).opacity) < 1")
    screen.keyboard.press(tab_key(screen))
    assert dialog.evaluate("""el => getComputedStyle(el).opacity === '1' &&
        !el.getAnimations().some(a => a.animationName === 'settings-in')""")
    expect_visible_focus(dialog.get_by_role("button", name="Light", exact=True))


def test_first_pointer_press_after_keyboard_input_stays_on_the_settings_link(downstream, tmp_path, screen):
    open_screen(downstream, tmp_path, screen, path="series")
    screen.get_by_role("navigation", name="DownStream").get_by_role("link", name="Settings").press("Enter")
    expect(screen.get_by_role("heading", name="Display", exact=True)).to_be_focused()
    account = screen.get_by_role("navigation", name="Settings sections").get_by_role("link", name="Account")
    box = account.bounding_box()
    # Press and release over the same point across a paint, without locator.click() retrying a missed click.
    screen.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    screen.mouse.down()
    screen.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    screen.mouse.up()
    expect(screen.get_by_role("heading", name="Account", level=1)).to_be_focused()


def test_clicking_discard_keeps_the_keyboard_destination_immediate(downstream, tmp_path, page):
    open_screen(downstream, tmp_path, page, path="schedule")
    opener = page.get_by_role("navigation", name="DownStream").get_by_role("link", name="Settings")
    opener.press("Enter")
    page.get_by_role("link", name="Connections").press("Enter")
    page.get_by_role("region", name="Downloader").get_by_label("Cache Folder").fill("/srv/cache-1")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Discard Changes").click()
    expect(page.get_by_role("heading", name="Schedule", exact=True)).to_be_visible()
    expect(opener).to_be_focused()
    page.wait_for_function("() => !document.documentElement.matches(':active-view-transition')")
    assert not any(event.startswith("::view-transition") for event in motion(page))


def test_space_toggles_a_settings_switch_immediately_and_click_animates_it(downstream, tmp_path, page):
    open_screen(downstream, tmp_path, page, path="settings/downloader")
    switch = page.get_by_role("switch", name="Include Group Tag in Name")
    initial = switch.is_checked()
    switch.press("Space")
    assert switch.is_checked() != initial
    assert motion(page) == []
    switch.click()
    assert switch.is_checked() == initial
    assert "translate" in motion(page)


def test_episode_season_collapses_immediately_by_keyboard_and_animates_on_click(downstream, tmp_path, page):
    open_screen(downstream, tmp_path, page, path="series/900001/episodes")
    collapse = page.get_by_role("button", name="Collapse Season 1")
    expand = page.get_by_role("button", name="Expand Season 1")
    collapse.press("Space")
    expect_visible_focus(expand)
    assert motion(page) == []
    expand.click()
    expect(collapse).to_be_visible()
    assert "rotate" in motion(page)


@pytest.mark.parametrize("move_focus", [None, "module", "data", "connections"])
def test_downloader_keeps_keyboard_focus_as_the_page_loads(downstream, tmp_path, screen, move_focus):
    from beta_harness import vite_asset

    page = screen
    open_screen(downstream, tmp_path, page, path="series")
    page.get_by_role("navigation", name="DownStream").get_by_role("link", name="Settings").press("Enter")
    rail = page.get_by_role("navigation", name="Settings sections")
    expect(page.get_by_role("heading", name="Display", exact=True)).to_be_focused()
    page.evaluate("""() => {
        window.focusedHeadings = [];
        document.addEventListener("focusin", e => {
            if (e.target.matches("h1")) focusedHeadings.push(e.target.textContent);
        });
    }""")

    def held_request(requests):
        for _ in range(100):
            if requests:
                return requests[0]
            page.wait_for_timeout(30)
        raise AssertionError("Expected the page to request the next part of Downloader")

    chunk, settings = [], []
    page.route(f"**{vite_asset('downloader.js')}", lambda route: chunk.append(route))
    page.route("**/api/downloader/settings", lambda route: settings.append(route))
    rail.get_by_role("link", name="Downloader", exact=True).press("Enter")
    close = page.get_by_role("button", name="Close settings")
    module = held_request(chunk)
    if move_focus == "module":
        close.focus()
    module.continue_()

    data = held_request(settings)
    heading = page.get_by_role("heading", name="Downloader", level=1)
    expect(heading).to_be_visible()
    expect(close if move_focus == "module" else heading).to_be_focused()
    connections = page.get_by_role("main").get_by_role("link", name="Connections")
    if move_focus == "data":
        close.focus()
        expect(close).to_be_focused()
    elif move_focus == "connections":
        page.keyboard.press(f"Shift+{tab_key(page)}")
        expect(connections).to_be_focused()
    data.continue_()
    restart = page.get_by_role("button", name="Restart", exact=True)
    expect(restart).to_be_visible()
    target = connections if move_focus == "connections" else close if move_focus else heading
    expect(target).to_be_focused()
    expected = [] if move_focus == "module" else ["Downloader"]
    assert page.evaluate("focusedHeadings") == expected
    if move_focus == "connections":
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", name="Connections", level=1)).to_be_visible()
        expect(page).to_have_url(re.compile(r"#/settings/connections$"))
    elif not move_focus:
        page.keyboard.press(tab_key(page))
        expect(restart).to_be_focused()
