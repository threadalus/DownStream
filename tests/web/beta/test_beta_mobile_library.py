"""Home and Library with multiple services per title and more posters than fit on screen."""

import asyncio

import pytest
from playwright.sync_api import expect

from beta_harness import FILM, configured, series, vite_asset, with_radarr


def assert_logos_fit(page, selector):
    group = page.locator(selector).first
    expect(group.locator("img").first).to_be_visible()
    group.evaluate("el => Promise.all([...el.querySelectorAll('img')].map(img => img.decode()))")
    assert group.evaluate("""el => {
        const box = el.getBoundingClientRect();
        return [...el.querySelectorAll("img")].every(img => {
            const slot = img.parentElement.getBoundingClientRect();
            const rect = img.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0 && rect.width <= slot.width + 0.5 &&
                rect.height <= slot.height + 0.5 && rect.left >= box.left - 0.5 &&
                rect.right <= box.right + 0.5 && rect.top >= box.top - 0.5 && rect.bottom <= box.bottom + 0.5;
        });
    }""")


def assert_no_sideways_scroll(page):
    for selector in ("html", ".scroll"):
        assert page.locator(selector).evaluate("el => el.scrollWidth - el.clientWidth") == 0


def test_library_preloads_the_other_tab_without_fetching_its_data(downstream, tmp_path, page):
    server = downstream(with_radarr(tmp_path))
    server.sonarr.radarr = [FILM]
    server.log_in(page)
    requests = []
    page.on("request", lambda req: requests.append(req.url))
    script = server.url + vite_asset("movies.js")
    with page.expect_response(script, timeout=5000) as preloaded:
        page.goto(f"{server.url}/#/series")
    assert preloaded.value.ok
    expect(page.get_by_role("searchbox", name="Filter TV Shows")).to_be_visible()
    assert server.url + "/api/movies" not in requests
    page.get_by_role("button", name="Movies", exact=True).click()
    expect(page.get_by_role("link", name=FILM["title"])).to_be_visible()
    assert requests.count(script) == 1


@pytest.mark.parametrize("width", [320, 390, 670, 761, 1280])
def test_mobile_service_logos(downstream, tmp_path, page, width, monkeypatch):
    page.set_viewport_size({"width": width, "height": 800})
    config = configured(tmp_path)
    sources = [{"service": tag} for tag in ("ATVP", "DSNP", "NF", "STAN", "BINGE", "AMZN", "HMAX")]
    config["series"] = {900000 + i: {"sources": sources} for i in range(1, 41)}
    server = downstream(config)
    show = server.web.series_entry(series(1))
    shows = [dict(show, id=i, tvdbId=900000 + i, title=f"Show {i:03}") for i in range(1, 41)]
    monkeypatch.setattr(server.web, "sonarr_series", lambda: shows)
    server.log_in(page)
    page.goto(server.url)
    assert_logos_fit(page, ".home-svc-btn")
    assert_no_sideways_scroll(page)
    page.get_by_role("button", name="Search everything").click()
    page.locator(".gs-input").fill("Show 001")
    expect(page.locator(".gs-svcs .service-logo")).to_have_count(7)
    assert_logos_fit(page, ".gs-svcs")
    assert page.locator(".gs-copy").evaluate("el => el.clientWidth >= 90")
    page.get_by_role("dialog").get_by_role("button", name="Close", exact=True).click()
    page.get_by_role("navigation").get_by_role("link", name="Library").click()
    for selector in (".lib-meta", ".lib-row-logos"):
        if selector == ".lib-row-logos":
            page.get_by_role("button", name="List view").click()
        expect(page.locator(selector).first.locator(".service-logo")).to_have_count(7)
        assert_no_sideways_scroll(page)
        assert_logos_fit(page, selector)
        assert page.locator(".scroll").evaluate("el => { el.scrollTop = 100; return el.scrollTop > 0 }")
        page.locator(".scroll").evaluate("el => el.scrollTop = 0")


def add_large_library(server, monkeypatch):
    """359 series and 359 movies, each with a poster of its own."""
    show = server.web.series_entry(series(1))
    shows = []
    for i in range(1, 360):
        poster = f"/services/ATVP.png?poster={i}"
        shows.append(dict(show, id=i, tvdbId=900000 + i, title=f"Show {i:03}", poster=poster))
        server.sonarr.radarr.append(
            dict(
                FILM,
                id=i,
                tmdbId=700000 + i,
                title=f"Film {i:03}",
                images=[{"coverType": "poster", "remoteUrl": poster}],
            )
        )
    monkeypatch.setattr(server.web, "sonarr_series", lambda: shows)
    return shows


@pytest.mark.parametrize("section", ["series", "movies"])
@pytest.mark.parametrize("view", ["Grid", "List"])
def test_large_library_defers_distant_posters_and_restores_position(
    downstream, tmp_path, page, monkeypatch, section, view
):
    page.set_viewport_size({"width": 670, "height": 820})
    server = downstream(with_radarr(tmp_path))
    add_large_library(server, monkeypatch)
    # Real posters are 2:3, like their placeholders. A square image would shrink its row as it loads.
    page.route(
        "**/services/ATVP.png?poster=*",
        lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="200" height="300"/>',
        ),
    )
    requested = set()
    page.on("request", lambda req: requested.add(req.url) if "?poster=" in req.url else None)
    server.log_in(page)
    page.goto(f"{server.url}/#/{section}")
    page.get_by_role("button", name=f"{view} view").click()
    first = page.locator(".lib-open img").first
    expect(first).to_be_in_viewport()
    first.evaluate("img => img.decode()")
    expect(page.locator(".lib-pos-text")).to_have_text("Title 1 of 359")
    links = page.locator(".lib-open")
    expect(links).to_have_count(48)
    assert server.url + "/services/ATVP.png?poster=359" not in requested

    search = page.get_by_role("searchbox")
    search.fill("358")
    expect(page.locator(".lib-open")).to_have_count(1)
    expect(page.locator(".lib-open")).to_contain_text("358")
    search.clear()
    expect(page.locator(".lib-pos-text")).to_have_text("Title 1 of 359")

    # Returning halfway through a batch must restore its depth without mounting the full catalogue.
    links.nth(47).evaluate("el => el.scrollIntoView({block: 'center'})")
    expect(links).to_have_count(96)
    links.nth(59).evaluate("el => el.scrollIntoView({block: 'center'})")
    scroll = page.locator(".scroll")

    def open_and_record_position(link):
        # Lazy posters can resize rows between scrollIntoView and the navigation click.
        position = link.evaluate_handle("""link => {
            const position = {};
            link.addEventListener("click", () => {
                position.top = document.querySelector(".scroll").scrollTop;
            }, {once: true});
            return position;
        }""")
        link.click()
        return position.json_value()["top"]

    home = page.get_by_role("navigation").get_by_role("link", name="Home")
    halfway = open_and_record_position(home)
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    page.go_back()
    expect(scroll).to_have_js_property("scrollTop", halfway)
    expect(links).to_have_count(96)

    last = page.locator('.lib-open img[src$="poster=359"]')
    page.wait_for_function("""() => {
        const sc = document.querySelector('.scroll');
        sc.scrollTop = sc.scrollHeight;
        return document.querySelector('.lib-open img[src$="poster=359"]')?.naturalWidth > 0;
    }""")
    expect(last).to_be_in_viewport()
    assert server.url + "/services/ATVP.png?poster=359" in requested
    top = open_and_record_position(home)
    assert top > 0
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    page.go_back()
    expect(scroll).to_have_js_property("scrollTop", top)
    expect(last).to_be_in_viewport()
    assert_no_sideways_scroll(page)
    if section == "movies":
        title = page.locator('[data-item-key="700162"] .lib-open')
        title.evaluate("el => el.closest('[data-item-key]').scrollIntoView({block: 'center'})")
        offset = open_and_record_position(title)
        expect(page.locator("main h1")).to_have_text("Film 162")
        page.go_back()
        expect(title).to_be_focused()
        expect(scroll).to_have_js_property("scrollTop", offset)


class LongLibrary:
    """A long Library whose posters answer at once, or wait until released."""

    def __init__(self, downstream, tmp_path, page, monkeypatch, size, section="series", view="Grid"):
        self.page, self.size = page, size
        self.held = None  # a list while posters wait
        self.first_id = 900000 if section == "series" else 700000
        page.set_viewport_size({"width": 670, "height": 820})
        self.server = downstream(with_radarr(tmp_path))
        self.shows = add_large_library(self.server, monkeypatch)
        page.route("**/services/ATVP.png?poster=*", self.answer)
        self.server.log_in(page)
        page.goto(f"{self.server.url}/#/{section}")
        page.get_by_role("button", name=f"{view} view").click()
        expect(page.locator(".lib-open")).to_have_count(48)

    def answer(self, route):
        if self.held is None:
            self.fulfill(route)
        else:
            self.held.append(route)

    def fulfill(self, route):
        width, height = self.size
        route.fulfill(
            content_type="image/svg+xml",
            body=f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"/>',
        )

    def title(self, number):
        return self.page.locator(f'[data-item-key="{self.first_id + number}"]')

    def scroll_to(self, number, offset):
        """Scroll down so every poster on the way loads, and stop with that title's top this far into the view."""
        self.page.wait_for_function(
            """key => {
                if ([...document.querySelectorAll(".lib-open img")].some(img => {
                    const box = img.getBoundingClientRect();
                    return !img.complete && box.bottom > 0 && box.top < innerHeight;
                })) return false;
                if (document.querySelector(`[data-item-key="${key}"]`)?.getBoundingClientRect().top < innerHeight)
                    return true;
                document.querySelector(".scroll").scrollTop += 400;
            }""",
            arg=str(self.first_id + number),
            timeout=20_000,
        )
        self.title(number).evaluate(
            """(el, offset) => {
                const sc = document.querySelector(".scroll");
                sc.scrollTop += el.getBoundingClientRect().top - sc.getBoundingClientRect().top - offset;
            }""",
            offset,
        )
        self.settle()
        return self.place(number)

    def settle(self, srcs=()):
        """Wait for the posters in view, and any named, to load or fail."""
        self.page.wait_for_function(
            """srcs => [...document.querySelectorAll(".lib-open img")].every(img => {
                const box = img.getBoundingClientRect();
                return img.complete || !(srcs.includes(img.src) || box.bottom > 0 && box.top < innerHeight);
            })""",
            arg=list(srcs),
        )

    def place(self, number):
        """Where that title's top is in the view, once the page has drawn."""
        return self.title(number).evaluate("""async el => {
            await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
            return el.getBoundingClientRect().top - document.querySelector(".scroll").getBoundingClientRect().top;
        }""")

    def scroll_top(self):
        return self.page.locator(".scroll").evaluate("el => el.scrollTop")

    def sync(self):
        """Read what changed in Sonarr, as the hourly sync does."""
        shelf = self.server.web.app[self.server.web.catalogue.SHELVES]["tv"]
        asyncio.run_coroutine_threadsafe(shelf.read(refresh=True), shelf.loop).result(5)

    def leave(self):
        self.url = self.page.url
        self.page.goto("about:blank")

    def open(self):
        """Load the page again with every poster waiting, as on a slow connection."""
        self.held = []
        self.page.goto(self.url, wait_until="domcontentloaded")
        # The Library moves the keyboard to a title as the last step of returning to a position.
        expect(self.page.locator(".lib-open:focus")).to_be_in_viewport()

    def reload(self):
        self.leave()
        self.open()

    def release(self, fail=False):
        """Answer the waiting posters, and any the page asks for after them."""
        held, self.held = self.held, None
        assert held
        for route in held:
            route.abort() if fail else self.fulfill(route)
        self.settle(route.request.url for route in held)


SHORT = (1000, 1426)  # Fanart.tv's poster size, shorter than the 2:3 placeholder


@pytest.mark.parametrize("section", ["series", "movies"])
@pytest.mark.parametrize("view, size", [("Grid", (680, 1000)), ("Grid", SHORT), ("Grid", (780, 1170)), ("List", SHORT)])
def test_reload_returns_to_the_same_title(downstream, tmp_path, page, monkeypatch, section, view, size):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, size, section, view)
    # First with the title right at the top, then with a row above it cut off, so a resized poster there would move it.
    for offset in (6, 313):
        before = library.scroll_to(200, offset)

        library.reload()
        assert library.place(200) == pytest.approx(before, abs=3)
        library.release()
        assert library.place(200) == pytest.approx(before, abs=3)


def test_reload_returns_to_the_same_title_when_posters_fail(downstream, tmp_path, page, monkeypatch):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT)
    before = library.scroll_to(200, 313)

    library.reload()
    library.release(fail=True)
    assert library.place(200) == pytest.approx(before, abs=3)


@pytest.mark.parametrize("width", [390, 1280])
def test_reload_returns_to_the_same_title_at_another_width(downstream, tmp_path, page, monkeypatch, width):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT)
    before = library.scroll_to(197, 250)

    library.leave()
    page.set_viewport_size({"width": width, "height": 820})
    library.open()
    library.release()
    assert library.place(197) == pytest.approx(before, abs=3)


def test_reload_returns_to_a_title_taller_than_the_window(downstream, tmp_path, page, monkeypatch):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT)
    page.set_viewport_size({"width": 670, "height": 260})
    before = library.scroll_to(200, -60)

    library.reload()
    library.release()
    assert library.place(200) == pytest.approx(before, abs=3)


def test_a_title_low_in_the_window_moves_up_when_the_window_shrinks(downstream, tmp_path, page, monkeypatch):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT)
    library.scroll_to(197, 600)
    library.title(197).locator(".lib-open").evaluate("el => el.focus({preventScroll: true})")  # the title to keep
    page.set_viewport_size({"width": 670, "height": 700})
    assert 0 < library.place(197) < 350  # it would still fit at 600, but only just


def test_reload_at_the_top_and_the_bottom_stays_there(downstream, tmp_path, page, monkeypatch):
    # Taller than the placeholder, so the bottom can't be reached until the posters load.
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, (1000, 1700))
    page.reload()
    expect(page.locator(".lib-open")).to_have_count(48)
    library.settle()
    library.place(1)
    assert library.scroll_top() == 0

    before = library.scroll_to(359, 0)
    library.reload()
    library.release()
    assert library.place(359) == pytest.approx(before, abs=3)


@pytest.mark.parametrize("name", ["Show 010 b", "Show 300 b"], ids=["up", "past the rendered batches"])
def test_reload_follows_a_title_that_sorting_moved(downstream, tmp_path, page, monkeypatch, name):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT)
    before = library.scroll_to(197, 250)

    library.leave()
    library.shows[196]["title"] = name
    library.sync()
    library.open()
    library.release()
    assert library.place(197) == pytest.approx(before, abs=3)


@pytest.mark.parametrize("change", ["gone", "filtered out", "saved before titles were"])
def test_reload_without_the_title_returns_to_the_pixel_position(downstream, tmp_path, page, monkeypatch, change):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT)
    page.get_by_role("searchbox").fill("Show")
    library.scroll_to(197, 250)
    before = library.scroll_top()

    library.leave()
    if change == "gone":
        del library.shows[196]
    elif change == "filtered out":
        library.shows[196]["title"] = "Renamed"
    else:
        page.add_init_script("""
            const state = JSON.parse(sessionStorage.getItem("ds:series:state") || "{}");
            delete state.anchor;
            sessionStorage.setItem("ds:series:state", JSON.stringify(state));
        """)
    library.sync()
    library.open()
    assert library.scroll_top() == pytest.approx(before, abs=1)


def test_scrolling_before_the_posters_load_is_not_undone(downstream, tmp_path, page, monkeypatch):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT)
    library.scroll_to(200, 313)
    library.reload()
    restored = library.scroll_top()

    page.locator(".scroll").hover()
    page.mouse.wheel(0, -1500)
    expect(library.title(200)).not_to_be_in_viewport()
    library.place(200)
    library.release()
    library.place(200)
    assert library.scroll_top() < restored - 1000


def test_filtering_before_the_posters_load_stays_at_the_filter(downstream, tmp_path, page, monkeypatch):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT)
    library.scroll_to(200, 313)
    library.reload()

    search = page.get_by_role("searchbox")
    search.fill("Show 1")
    expect(library.title(200)).to_have_count(0)
    library.place(100)
    expect(search).to_be_in_viewport()


def test_a_refresh_before_the_posters_load_does_not_move_the_list(downstream, tmp_path, page, monkeypatch):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT, section="movies")
    library.scroll_to(197, 313)
    library.reload()
    restored = library.scroll_top()

    # An import that ends makes the open page ask for the movies again. This one has moved up the list.
    web, film = library.server.web, library.server.sonarr.radarr[196]
    film["title"] = "Film 010 b"
    monkeypatch.setattr(web.movies, "import_movie", lambda *args: False)
    web.movies.import_and_tell(film, tmp_path, "", "", web.sonarr_sync.COORDINATOR)
    expect(library.title(197)).not_to_be_in_viewport()
    shown = library.place(198)
    assert library.scroll_top() == pytest.approx(restored, abs=1)
    library.release()
    assert library.place(198) == pytest.approx(shown, abs=20)  # the browser's own anchoring, as after any scroll


def test_back_after_a_reload_returns_to_the_same_title(downstream, tmp_path, page, monkeypatch):
    library = LongLibrary(downstream, tmp_path, page, monkeypatch, SHORT)
    before = library.scroll_to(200, 313)
    library.reload()
    page.get_by_role("navigation").get_by_role("link", name="Home").click()
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    expect(page.locator(".scroll")).to_have_css("overflow-anchor", "auto")
    library.release()

    page.go_back()
    expect(page.locator(".lib-open:focus")).to_be_in_viewport()
    library.settle()
    assert library.place(200) == pytest.approx(before, abs=3)
