"""Press feedback on the Series and Movies shelves (#362)."""

import re

import pytest
from playwright.sync_api import Page, expect

from beta_harness import FILM, tab_key, with_radarr


@pytest.fixture(params=[("series", "Harbor Lights"), ("movies", "The Long Harbor")], ids=["series", "movies"])
def tile(request, downstream, tmp_path, page: Page):
    shelf, title = request.param
    server = downstream(with_radarr(tmp_path))
    server.sonarr.radarr = [FILM]
    server.log_in(page)
    page.goto(f"{server.url}/#/{shelf}")
    return page.get_by_role("link", name=re.compile(f"^{title}"))


def test_press_overrides_hover_until_release(page, tile):
    poster = tile.locator(".lib-poster")
    tile.evaluate("a => a.addEventListener('click', e => e.preventDefault(), {once: true})")  # stay on the shelf
    poster.hover()
    expect(poster).to_have_css("scale", "1.03")
    page.mouse.down()
    expect(poster).to_have_css("scale", "0.96")
    page.mouse.up()
    expect(poster).to_have_css("scale", "1.03")
    page.mouse.down()
    expect(poster).to_have_css("scale", "0.96")
    page.mouse.move(0, 0)
    page.mouse.up()
    expect(poster).to_have_css("scale", "none")


def test_keyboard_focus_outlines_the_tile_and_enter_opens_the_title(page, tile):
    destination = tile.evaluate("a => a.href")
    tile.focus()
    page.keyboard.press(f"Shift+{tab_key(page)}")
    page.keyboard.press(tab_key(page))
    expect(tile).to_be_focused()
    expect(tile).to_have_css("outline-style", "solid")
    page.keyboard.press("Enter")
    expect(page).to_have_url(destination)
