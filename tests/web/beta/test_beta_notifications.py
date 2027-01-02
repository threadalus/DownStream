"""#168, each at 390px and 1280px: the installable app and its push-only service worker taking over from the retired
one, the Inbox (what waits first, Mark All Read, Clear), notification destinations edited while the page only sees them
masked, and this device's Web Push on, off and revoked. The browser's push service is faked in the page: Chromium
offline has none to subscribe to."""

import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from playwright.sync_api import Page, expect

from beta_harness import (
    FAILED_RUN,
    PASSWORD,
    SETTLED,
    assert_accessible,
    configured,
    fake_push_script,
    on_screen,
    wait_until,
)

TELEGRAM = "tgram://123456:AAH-secret-token/987654"
HOOK = "json://localhost/hook"
ENDPOINT = "https://push.example/this-device"


def bell_button(page: Page):
    return page.get_by_role("button", name=re.compile(r"^Notifications\b"))


def test_the_bell_keeps_notifications_until_a_successful_read(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    sync = server.web.sonarr_sync
    for i in range(5):
        sync.inbox_add("success", f"Harbor Lights S01E0{i + 1}", "Downloaded")
    server.log_in(screen)
    screen.goto(server.url)
    expect(bell_button(screen)).to_have_accessible_name("Notifications, 5 unread")
    bell_button(screen).click()
    bell = screen.get_by_role("dialog", name="Notifications")
    rows = bell.get_by_role("listitem")
    expect(rows).to_have_count(5)
    titles = rows.all_text_contents()
    screen.keyboard.press("Escape")
    with closing(sqlite3.connect(server.data / "state.db")) as db:
        db.execute("ALTER TABLE inbox_items RENAME TO unreadable")
        with screen.expect_response("**/api/inbox") as failed:
            bell_button(screen).click()
        assert failed.value.status == 503
        expect(bell.get_by_role("alert")).to_have_text("DownStream couldn’t read the inbox. Try again.")
        expect(rows).to_have_text(titles)
        expect(bell).not_to_contain_text("No notifications")
        with screen.expect_response("**/api/inbox") as failed:
            bell.get_by_role("button", name="Retry").click()
        assert failed.value.status == 503
        screen.wait_for_timeout(200)
        expect(bell.get_by_role("button", name="Retry")).to_be_focused()
        db.execute("ALTER TABLE unreadable RENAME TO inbox_items")
    bell.get_by_role("button", name="Retry").click()
    expect(bell.get_by_role("alert")).to_have_count(0)
    expect(bell.get_by_role("button", name="Close")).to_be_focused()
    expect(rows).to_have_text(titles)
    bell.get_by_role("button", name="Clear completed").click()
    expect(bell).to_contain_text("No notifications")


def test_a_successful_retry_leaves_moved_focus_alone(downstream, tmp_path, page):
    server = downstream(configured(tmp_path))
    server.web.sonarr_sync.inbox_add("success", "Harbor Lights", "Downloaded")
    server.log_in(page)
    page.goto(server.url)
    expect(bell_button(page)).to_have_accessible_name("Notifications, 1 unread")
    held = []
    answers = iter([lambda route: route.fulfill(status=503, body="Unreadable", content_type="text/plain"), held.append])
    page.route("**/api/inbox", lambda route: next(answers, lambda late: late.continue_())(route))
    bell_button(page).click()
    bell = page.get_by_role("dialog", name="Notifications")
    with page.expect_request("**/api/inbox"):
        bell.get_by_role("button", name="Retry").click()
    requests = bell.get_by_role("button", name=re.compile("^Requests"))
    requests.focus()
    held.pop().continue_()
    expect(bell.get_by_role("button", name=re.compile("^Updates"))).to_contain_text("1")
    page.wait_for_timeout(200)
    expect(requests).to_be_focused()


def test_a_failed_first_read_shows_on_updates_but_not_activity(downstream, tmp_path, page):
    server = downstream(configured(tmp_path))
    server.web.sonarr_sync.inbox_add("success", "Harbor Lights", "Downloaded")
    server.log_in(page)
    page.goto(server.url)
    expect(bell_button(page)).to_have_accessible_name("Notifications, 1 unread")
    with closing(sqlite3.connect(server.data / "state.db")) as db:
        db.execute("ALTER TABLE inbox_items RENAME TO unreadable")
        bell_button(page).click()
        bell = page.get_by_role("dialog")
        expect(bell.get_by_role("alert")).to_have_text("DownStream couldn’t read the inbox. Try again.")
        expect(bell).not_to_contain_text("Loading notifications")
        expect(bell).not_to_contain_text("No notifications")
        bell.get_by_role("button", name="Sync and app updates").click()
        expect(bell.get_by_role("button", name="Back", exact=True)).to_be_visible()
        expect(bell.get_by_role("button", name="Retry")).to_have_count(0)
        expect(bell.get_by_role("alert")).to_have_count(0)
        bell.get_by_role("button", name="Back", exact=True).click()
        db.execute("ALTER TABLE unreadable RENAME TO inbox_items")
    bell.get_by_role("button", name="Retry").click()
    bell.get_by_role("button", name=re.compile("^Updates")).click()
    expect(bell).to_contain_text("Harbor Lights")
    expect(bell.get_by_role("alert")).to_have_count(0)


@pytest.mark.parametrize("action", ["Mark all read", "Clear completed"])
def test_a_failed_bell_action_clears_after_the_next_good_read(downstream, tmp_path, page, action):
    server = downstream(configured(tmp_path))
    server.web.sonarr_sync.inbox_add("success", "Harbor Lights", "Downloaded")
    server.log_in(page)
    page.goto(server.url)
    bell_button(page).click()
    bell = page.get_by_role("dialog", name="Notifications")
    expect(bell.get_by_role("listitem")).to_have_count(1)
    with closing(sqlite3.connect(server.data / "state.db")) as db:
        db.execute("ALTER TABLE inbox_items RENAME TO unreadable")
        bell.get_by_role("button", name=action).click()
        expect(bell.get_by_role("alert")).to_have_text("DownStream couldn’t read the inbox. Try again.")
        page.keyboard.press("Escape")
        with page.expect_response("**/api/inbox"):
            bell_button(page).click()
        expect(bell.get_by_role("button", name="Retry")).to_be_visible()
        expect(bell.get_by_role("alert")).to_have_text("DownStream couldn’t read the inbox. Try again.")
        db.execute("ALTER TABLE unreadable RENAME TO inbox_items")
    bell.get_by_role("button", name="Retry").click()
    expect(bell.get_by_role("alert")).to_have_count(0)
    expect(bell.get_by_role("listitem")).to_have_count(1)


def test_bell_announcements_continue_after_closing(downstream, tmp_path, page):
    server = downstream(configured(tmp_path))
    server.web.sonarr_sync.inbox_add("success", "Harbor Lights", "Downloaded")
    server.log_in(page)
    page.goto(server.url)
    bell_button(page).click()
    bell = page.get_by_role("dialog", name="Notifications")
    bell.get_by_role("button", name="Mark all read").click()
    expect(bell.get_by_role("status")).to_have_text("All marked read")
    page.keyboard.press("Escape")
    expect(bell_button(page)).to_be_focused()
    bell_button(page).click()
    bell.get_by_role("button", name="Clear completed").click()
    expect(bell.get_by_role("status")).to_have_text("Completed updates cleared")
    bell.get_by_role("button", name="Close").click()
    expect(page.locator("#live")).to_be_attached()


def test_reopening_the_bell_chooses_updates_when_no_requests_wait(downstream, tmp_path, page):
    server = downstream(configured(tmp_path))
    server.web.sonarr_sync.inbox_add("success", "Harbor Lights", "Downloaded")
    server.log_in(page)
    page.goto(server.url)
    bell_button(page).click()
    bell = page.get_by_role("dialog", name="Notifications")
    expect(bell).to_contain_text("Harbor Lights")
    bell.get_by_role("button", name=re.compile("^Requests")).click()
    expect(bell).to_contain_text("No requests")
    page.keyboard.press("Escape")
    bell_button(page).click()
    expect(bell).to_contain_text("Harbor Lights")
    expect(bell.get_by_role("button", name=re.compile("^Updates"))).to_have_attribute("aria-pressed", "true")


def test_the_inbox_shows_what_waits_first_and_marks_read_and_clears(downstream, tmp_path, screen):
    server = downstream(configured(tmp_path))
    sync = server.web.sonarr_sync
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    sync.inbox_add(
        "warning",
        "ATVP already answered",
        "Done",
        action={"kind": "input", "id": "done1", "run": "20260410-120000-111-S01E01", "done": True},
    )
    sync.change_inbox(lambda box: (box["items"][0].__setitem__("at", past), box.update(read_at=past)))
    sync.inbox_add("success", "Downloaded: Harbor Lights S01E01", "Aired yesterday")
    sync.inbox_add(
        "warning", "ATVP asks you something", "Enter the code", action={"kind": "input", "id": "q1", "run": FAILED_RUN}
    )
    sync.inbox_add("warning", "Choose an audio language", "Pick track", action={"kind": "confirm-audio", "id": "a1"})
    sync.inbox_add("warning", "Relay needs sign in", "Sign in", action={"kind": "input", "id": "r2"})
    server.log_in(screen)
    screen.goto(server.url)
    expect(bell_button(screen)).to_have_accessible_name("Notifications, 4 unread")
    bell_button(screen).click()
    bell = screen.get_by_role("dialog", name="Notifications")
    expect(bell).to_be_visible()
    bell.evaluate("d => Promise.all(d.getAnimations({ subtree: true }).map(a => a.finished))")
    requests_tab = bell.get_by_role("button", name=re.compile(r"^Requests\b"))
    updates_tab = bell.get_by_role("button", name=re.compile(r"^Updates\b"))
    expect(requests_tab).to_have_attribute("aria-pressed", "true")
    expect(
        bell.locator(".bell-row", has_text="ATVP asks you something").get_by_role("link", name="Review")
    ).to_have_attribute("href", "#/downloads")
    expect(
        bell.locator(".bell-row", has_text="Choose an audio language").get_by_role("link", name="Choose")
    ).to_have_attribute("href", "#/downloads/languages")
    expect(
        bell.locator(".bell-row", has_text="Relay needs sign in").get_by_role("link", name="Sign in")
    ).to_have_attribute("href", "#/services")
    assert_accessible(screen)

    updates_tab.click()
    expect(updates_tab).to_have_attribute("aria-pressed", "true")
    expect(bell.get_by_text("Downloaded: Harbor Lights S01E01")).to_be_visible()
    expect(
        bell.locator(".bell-row", has_text="ATVP already answered").get_by_role("link", name="View")
    ).to_have_attribute("href", "#/downloads/log/20260410-120000-111-S01E01")
    assert_accessible(screen)

    bell.get_by_role("button", name="Mark all read").click()
    expect(bell.locator("[data-read]")).to_have_count(0)
    assert sync.read_inbox()["read_at"] > past

    bell.get_by_role("button", name="Clear completed").click()
    expect(screen.locator("#live")).to_have_text("Completed updates cleared")
    expect(bell.get_by_text("Downloaded: Harbor Lights S01E01")).to_have_count(0)
    expect(bell.get_by_text("ATVP already answered")).to_have_count(0)
    expect(bell.get_by_role("button", name="Clear completed")).to_have_count(0)
    assert [i["title"] for i in sync.read_inbox()["items"]] == [
        "Relay needs sign in",
        "Choose an audio language",
        "ATVP asks you something",
    ]
    assert_accessible(screen)

    requests_tab.click()
    expect(bell.get_by_text("ATVP asks you something")).to_be_visible()  # a question still waiting stays
    bell.locator(".bell-row", has_text="ATVP asks you something").get_by_role("link", name="Review").click()
    expect(bell).to_be_hidden()
    expect(bell_button(screen)).to_have_accessible_name("Notifications, 1 unread")  # pending audio question remains
    expect(screen).to_have_url(re.compile(r"#/downloads$"))


def test_destinations_are_edited_and_tested_while_the_page_sees_them_masked(downstream, tmp_path, screen, monkeypatch):
    server = downstream(
        {**configured(tmp_path), "notifications": {"targets": [{"url": TELEGRAM, "levels": ["error"]}]}}
    )
    sent = []
    monkeypatch.setattr(server.web.sonarr_sync, "send_to", lambda url, *a, **kw: sent.append(url) or "")
    saved = lambda: server.config()["notifications"]
    server.log_in(screen)
    screen.goto(f"{server.url}/#/settings/automation")
    screen.get_by_role("link", name="Notifications").click()
    expect(screen.get_by_role("heading", name="Notification delivery", level=1)).to_be_visible()
    destinations = screen.get_by_role("region", name="Destinations")
    expect(on_screen(destinations, "tgram://•••")).to_be_visible()
    assert "secret-token" not in screen.content()
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)

    destinations.get_by_role("button", name=re.compile(r"^tgram:")).click()
    sheet = screen.get_by_role("dialog", name="Destination")
    sheet.get_by_role("switch", name="Warnings").check()
    sheet.get_by_role("button", name="Save").click()
    wait_until(lambda: saved()["targets"] == [{"url": TELEGRAM, "levels": ["warning", "error"]}])

    destinations.get_by_role("button", name="Add Destination").click()
    sheet = screen.get_by_role("dialog", name="Add Destination")
    sheet.get_by_label("URL").fill(HOOK)
    sheet.get_by_role("button", name="Add").click()
    wait_until(lambda: [t["url"] for t in saved()["targets"]] == [TELEGRAM, HOOK])
    expect(sheet).to_be_hidden()

    destinations.get_by_role("button", name="Test").click()
    expect(on_screen(destinations, "Sent")).to_have_count(2)
    assert sorted(sent) == sorted([TELEGRAM, HOOK])  # sent side by side; the masked one as saved

    messages = screen.locator("form[data-messages]")
    messages.get_by_role("switch", name="Warnings").uncheck()
    messages.get_by_label("From").fill("23:00")
    messages.get_by_label("To").fill("07:00")
    messages.get_by_role("switch", name="Low Disk Space").uncheck()
    messages.get_by_role("button", name="Save").click()
    wait_until(lambda: saved()["quiet"] == {"from": "23:00", "to": "07:00"})
    assert (saved()["warning"], saved()["events"]["disk"], saved()["events"]["down"]) == (False, False, True)

    destinations.get_by_role("button", name=re.compile(r"^json:")).click()
    screen.get_by_role("button", name="Remove Destination").click()
    screen.get_by_role("alertdialog", name="Remove Destination?").get_by_role("button", name="Remove").click()
    wait_until(lambda: saved()["targets"] == [{"url": TELEGRAM, "levels": ["warning", "error"]}])
    assert "•••" not in (server.data / "config.yaml").read_text()  # never saved masked
    expect(sheet).to_be_hidden()
    assert_accessible(screen)


@pytest.mark.browser_context_args(service_workers="allow")
def test_this_device_turns_push_on_and_off_and_sees_it_revoked(downstream, tmp_path, screen, monkeypatch):
    server = downstream(configured(tmp_path))
    push = server.web.sonarr_sync.PUSH
    monkeypatch.setattr(push, "send", lambda *a: 1)
    screen.add_init_script(fake_push_script(ENDPOINT))
    server.log_in(screen)
    screen.goto(f"{server.url}/#/settings/notifications")
    switch = screen.get_by_role("region", name="This Device").get_by_role("switch", name="Notifications")
    expect(switch).not_to_be_checked()
    assert_accessible(screen)

    switch.click()
    expect(switch).to_be_checked()
    wait_until(lambda: [s["endpoint"] for s in push.subscriptions()] == [ENDPOINT])
    screen.get_by_role("button", name="Send a Test").click()
    expect(screen.locator("#live")).to_have_text("Test sent to this device")
    switch.click()
    expect(switch).not_to_be_checked()
    expect(switch).to_be_enabled()
    wait_until(lambda: push.subscriptions() == [])

    for revoke, body in (
        ("/api/logout-others", {}),
        ("/api/password", {"current": PASSWORD, "new": f"{PASSWORD}-new"}),
    ):
        switch.click()
        wait_until(lambda: [s["endpoint"] for s in push.subscriptions()] == [ENDPOINT])  # its request landed first
        expect(switch).to_be_enabled()
        r = screen.request.post(f"{server.url}{revoke}", data=body, headers={"X-DownStream": "1"})
        assert r.ok, r.text()
        screen.evaluate("location.hash = '#/settings/automation'")
        screen.get_by_role("link", name="Notifications").click()
        expect(
            switch
        ).not_to_be_checked()  # this browser still holds its subscription; the server no longer sends to it
    assert push.subscriptions() == []

    screen.evaluate("window.__grant = 'denied'")
    switch.click()
    expect(on_screen(screen, "Notifications weren’t allowed in this browser.")).to_be_visible()
    expect(on_screen(screen.get_by_role("region", name="This Device"), "Blocked in Browser Settings")).to_be_visible()
    screen.wait_for_function(SETTLED)
    assert_accessible(screen)


def test_omitted_target_levels_and_numeric_quiet_hours_render_without_clearing(downstream, tmp_path, page: Page):
    server = downstream(configured(tmp_path))
    cfg = server.config()
    cfg["notifications"] = {"targets": [{"url": TELEGRAM}], "quiet": {"from": 1320, "to": 420}}
    server.web.write_config(cfg)
    server.log_in(page)
    page.goto(f"{server.url}/#/settings/notifications")
    destinations = page.get_by_role("region", name="Destinations")
    target_btn = destinations.get_by_role("button", name=re.compile(r"^tgram:"))
    expect(target_btn).to_contain_text("All")
    target_btn.click()
    sheet = page.get_by_role("dialog", name="Destination")
    for label in ("Downloaded", "Warnings", "Failures"):
        expect(sheet.get_by_role("switch", name=label)).to_be_checked()
    sheet.get_by_role("button", name="Cancel").click()
    expect(sheet).to_be_hidden()
    quiet_region = page.get_by_role("region", name="Quiet Hours")
    expect(quiet_region.get_by_label("From")).to_have_value("22:00")
    expect(quiet_region.get_by_label("To")).to_have_value("07:00")

    destinations.get_by_role("button", name="Add Destination").click()
    add_sheet = page.get_by_role("dialog", name="Add Destination")
    add_sheet.get_by_label("URL").fill(HOOK)
    add_sheet.get_by_role("button", name="Add").click()
    wait_until(lambda: [t["url"] for t in server.config()["notifications"]["targets"]] == [TELEGRAM, HOOK])
    expect(add_sheet).to_be_hidden()
    assert server.config()["notifications"].get("quiet") == {"from": "22:00", "to": "07:00"}

    messages = page.locator("form[data-messages]")
    messages.get_by_role("region", name="Alerts").get_by_role("switch", name="Low Disk Space").click()
    messages.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["notifications"].get("events", {}).get("disk") is False)
    assert server.config()["notifications"].get("quiet") == {"from": "22:00", "to": "07:00"}


def test_unchanged_inbox_refresh_keeps_focus_and_inflight_save_keeps_newer_edits(downstream, tmp_path, page: Page):
    server = downstream(configured(tmp_path))
    sync = server.web.sonarr_sync
    sync.inbox_add(
        "warning", "ATVP asks you something", "Enter code", action={"kind": "input", "id": "q1", "run": FAILED_RUN}
    )
    page.add_init_script(
        """(() => {
  const orig = window.setInterval;
  window.__inboxTicks = [];
  window.setInterval = (fn, ms, ...args) => {
    if (ms === 15000) window.__inboxTicks.push(fn);
    return orig(fn, ms, ...args);
  };
})();"""
    )
    server.log_in(page)
    page.goto(f"{server.url}/#/inbox")
    bell = page.get_by_role("dialog", name="Notifications")
    first_link = bell.locator(".bell-row", has_text="ATVP asks you something").get_by_role("link", name="Review")
    expect(first_link).to_be_visible()
    first_link.focus()
    assert page.evaluate("(window.__focused = document.activeElement) !== null")

    with page.expect_response(re.compile(r"/api/inbox$")):
        page.evaluate("window.__inboxTicks.at(-1)()")
    assert page.evaluate("document.activeElement === window.__focused")

    sync.inbox_add("success", "Downloaded: Another Episode", "Just finished")
    with page.expect_response(re.compile(r"/api/inbox$")):
        page.evaluate("window.__inboxTicks.at(-1)()")
    bell.get_by_role("button", name=re.compile(r"^Updates\b")).click()
    expect(bell.get_by_text("Downloaded: Another Episode")).to_be_visible()
    bell.get_by_role("button", name="Close").click()
    expect(bell).to_be_hidden()

    page.goto(f"{server.url}/#/settings/notifications")
    messages = page.locator("form[data-messages]")
    expect(messages).to_be_visible()
    page.evaluate(
        """(() => {
  const orig = window.fetch.bind(window);
  window.__holdNextPut = true;
  window.fetch = async (input, init) => {
    if (window.__holdNextPut && String(input).endsWith('/api/ui/config') && init?.method === 'PUT') {
      window.__holdNextPut = false;
      const responsePromise = orig(input, init);
      await new Promise(resolve => { window.__releasePut = resolve; });
      return responsePromise;
    }
    return orig(input, init);
  };
})();"""
    )
    messages.get_by_role("switch", name="Warnings").click()
    save_btn = messages.get_by_role("button", name="Save")
    expect(save_btn).to_be_enabled()
    save_btn.click()
    page.wait_for_function("() => typeof window.__releasePut === 'function'")

    messages.get_by_role("switch", name="Low Disk Space").click()
    page.evaluate("window.__releasePut()")
    save_again = messages.locator(".formfoot button")
    expect(save_again).to_be_enabled()
    expect(save_again).not_to_have_attribute("aria-busy", "true")
    expect(page.locator("#live")).not_to_have_text("Saved")

    save_again.click()
    expect(page.locator("#live")).to_have_text("Saved")
    expect(save_again).to_be_disabled()
    wait_until(
        lambda: (
            server.config()["notifications"].get("warning") is False
            and server.config()["notifications"].get("events", {}).get("disk") is False
        )
    )


def test_bell_shows_both_sync_times_before_visiting_schedule(downstream, tmp_path, screen, monkeypatch):
    server = downstream(configured(tmp_path))
    server.log_in(screen)
    now = datetime(2026, 12, 18, 5, tzinfo=timezone.utc)
    screen.clock.set_fixed_time(now)
    monkeypatch.setattr(server.web.COORDINATOR, "last_sync", now - timedelta(minutes=12))
    monkeypatch.setattr(server.web, "next_sync", lambda _: now + timedelta(minutes=12))
    screen.goto(server.url)
    bell_button(screen).click()
    footer = screen.locator(".bell-sync-footer")
    expect(footer).to_contain_text("Last sync 12 min ago · Next sync in 12 min")
    assert footer.evaluate("el => el.scrollWidth <= el.clientWidth")
    footer.click()
    expect(screen.get_by_role("heading", name="Sync and app updates")).to_be_visible()


@pytest.mark.parametrize("newer", ["refresh", "mark_read"])
def test_late_inbox_cannot_replace_newer_sync_times(downstream, tmp_path, page, newer):
    server = downstream(configured(tmp_path))
    server.log_in(page)
    now = datetime(2026, 12, 18, 5, tzinfo=timezone.utc)
    page.clock.install(time=now)
    page.goto(server.url)
    requests = []

    def hold(route):
        requests.append(route)
        page.evaluate("n => document.body.dataset.heldInbox = n", len(requests))

    page.route("**/api/inbox", hold)
    with page.expect_request("**/api/inbox"):
        bell_button(page).click()
    expect(page.locator("body")).to_have_attribute("data-held-inbox", "1")
    footer = page.locator(".bell-sync-footer")

    def payload(minutes):
        return {"items": [], "lastSync": (now - timedelta(minutes=minutes)).isoformat()}

    if newer == "refresh":
        page.locator(".bell-close").click()
        bell_button(page).click()
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(page.locator("body")).to_have_attribute("data-held-inbox", "1")
        requests[0].fulfill(json=payload(3))
        expect(footer).to_contain_text("Last sync 3 min ago")
        return

    requests[0].fulfill(json={**payload(12), "unread": 1})
    expect(footer).to_contain_text("Last sync 12 min ago")
    page.locator(".bell-close").click()
    bell_button(page).click()
    expect(page.locator("body")).to_have_attribute("data-held-inbox", "2")
    now += timedelta(minutes=10)
    page.clock.pause_at(now)
    reads = []
    page.route("**/api/inbox/read", lambda route: reads.append(route))
    with page.expect_request("**/api/inbox/read"):
        page.get_by_role("button", name="Mark all read").click()
    page.clock.fast_forward(15_000)
    expect(page.locator("body")).to_have_attribute("data-held-inbox", "3")
    now += timedelta(seconds=15)
    page.clock.resume()
    reads[0].fulfill(json=payload(3))
    expect(footer).to_contain_text("Last sync 3 min ago")
    # Signal-aware cancelQueries aborts both pre-POST and mid-POST /api/inbox fetches outright.
    for stale in (requests[1], requests[2]):
        wait_until(lambda r=stale: r.request.failure is not None)
        assert "abort" in stale.request.failure.lower() or "cancel" in stale.request.failure.lower()
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    expect(footer).to_contain_text("Last sync 3 min ago")
