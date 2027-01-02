"""Services and Settings (#453): the states and refusals the core paths leave out, as a person sees them.

A refusal shows in the server's own words, so each test asks the server for them and looks for them on the page.
"""

import json
import re
import threading
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import Page, expect

from beta_harness import (
    series_action,
    API_KEY,
    HEADERS,
    PASSWORD,
    RADARR_KEY,
    RADARR_URL,
    SETTLED,
    SIGN_IN_PROMPT,
    SONARR_URL,
    assert_accessible,
    configured,
    on_screen,
    save_config,
    _until_route,
    wait_until,
    with_radarr,
)
from downstream.downloader.core.engine import APIErrorCode, EngineError
from downstream.web import offsite

MELBOURNE = ZoneInfo("Australia/Melbourne")
PAIRING = "Approve this device\nOpen: https://www.stan.com.au/activate\nCode: 7KQ2-X9"
FOLDERS = {
    "Cookies Folder": "/srv/cookies",
    "Cache Folder": "/srv/cache",
    "Config Folder": "/srv/downloader",
}


def visit(downstream, tmp_path, page: Page, path: str, config: dict | None = None):
    server = downstream(config or configured(tmp_path))
    server.log_in(page)
    page.goto(f"{server.url}/#/{path}")
    return server


def said(page: Page, path: str, body: dict) -> str:
    """What the server answers a refused request, word for word."""
    answer = page.request.post(page.url.split("#")[0].rstrip("/") + path, headers=HEADERS, data=body)
    assert not answer.ok, answer.status
    return answer.text()


def test_services_without_a_managed_series_can_be_connected(downstream, tmp_path, page: Page):
    checks = []
    page.on("request", lambda r: r.method == "POST" and r.url.endswith("/api/service-checks") and checks.append(r.url))
    visit(downstream, tmp_path, page, "services", {**configured(tmp_path), "series": {}})
    available, connected = (page.get_by_role("region", name=n) for n in ("Available Services", "Connected"))
    expect(available.get_by_role("region", name="Disney+")).to_be_visible()  # a fresh install: nothing connected yet
    expect(connected).to_have_count(0)
    expect(page.get_by_role("button", name="Check All")).to_have_attribute("aria-disabled", "true")
    page.get_by_role("button", name="Check All").click(force=True)
    assert not checks
    assert_accessible(page)
    available.get_by_role("region", name="Disney+").get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet.get_by_label(SIGN_IN_PROMPT)).to_be_visible()  # no series needed to sign in
    sheet.get_by_role("button", name="Cancel").click()
    expect(page.locator("dialog.sheet[open]")).to_have_count(0)
    available.get_by_role("region", name="Apple TV+").get_by_role("button", name="Add Cookies").click()
    page.locator("dialog.sheet[open]").get_by_label("Cookies").fill(
        ".tv.apple.com\tTRUE\t/\tTRUE\t2000000000\tsession\tbeta\n"
    )
    page.locator("dialog.sheet[open]").get_by_role("button", name="Save").click()
    expect(page.locator("dialog.sheet[open]")).to_have_count(0)
    expect(connected.get_by_role("region", name="Apple TV+")).to_be_visible()  # its cookies saved, it moves
    expect(connected.get_by_role("region", name="Apple TV+")).to_contain_text("Connected")
    expect(connected.get_by_role("region", name="Apple TV+")).not_to_contain_text("Not Checked")
    expect(page.get_by_role("button", name="Check All")).to_have_attribute("aria-disabled", "true")
    expect(available.get_by_role("region", name="Apple TV+")).to_have_count(0)
    assert_accessible(page)


def test_backend_service_key_and_unconnected_statuses(downstream, tmp_path, page: Page):
    page.route(
        re.compile(r"/api/status\?auth=1$"),
        lambda route: route.fulfill(
            json={
                "downloader": {"ok": True},
                "authentication": {
                    "DSNP@alt": {"needs_user_action": True},
                    "ATVP": {"state": "anonymous"},
                },
                "authentication_methods": {"DSNP@alt": ["credentials"], "ATVP": []},
            }
        ),
    )
    auth_calls = []

    def start_auth(route):
        auth_calls.append((route.request.url, route.request.post_data_json))
        route.fulfill(status=400, body="No credentials", content_type="text/plain")

    page.route(re.compile(r"/api/downloader/authentication/DSNP$"), start_auth)
    visit(downstream, tmp_path, page, "services", {**configured(tmp_path), "series": {}})
    available = page.get_by_role("region", name="Available Services")
    expect(available.get_by_role("region", name="Disney+ (alt)")).to_contain_text("Needs Sign-In")
    expect(available.get_by_role("region", name="Apple TV+")).to_contain_text("No sign-in needed")
    available.get_by_role("region", name="Disney+ (alt)").get_by_role("button", name="Sign In").click()
    expect(page.locator("dialog.sheet[open]")).to_contain_text("Sign in to Disney+ on the alt worker")
    assert not auth_calls  # the server refuses a backend's sign-in: none is sent


def test_a_sign_in_asked_by_address_explains_that_backend_once(downstream, tmp_path, page: Page):
    page.route(
        re.compile(r"/api/status\?auth=1$"),
        lambda route: route.fulfill(
            json={
                "downloader": {"ok": True},
                "authentication": {"DSNP": {"state": "validated"}, "DSNP@alt": {"needs_user_action": True}},
                "authentication_methods": {"DSNP": ["credentials"], "DSNP@alt": ["credentials"]},
            }
        ),
    )
    starts = []
    page.on(
        "request", lambda r: r.method == "POST" and "/api/downloader/authentication/" in r.url and starts.append(r.url)
    )
    visit(
        downstream, tmp_path, page, "services?signin=DSNP&return=%23%2Fseries", {**configured(tmp_path), "series": {}}
    )
    # the backend that needs it, not the first key: a worker's, so said where to sign in, not started here
    expect(page.locator("dialog.sheet[open]")).to_contain_text("Sign in to Disney+ on the alt worker")
    assert not starts
    expect(page).to_have_url(re.compile(r"#/services$"))  # asked once: a reload does not ask again
    expect(page.get_by_role("navigation").get_by_role("link", name="Settings").first).to_have_attribute(
        "aria-current", "page"
    )


def test_downloader_out_of_reach_is_the_screen(downstream, tmp_path, page: Page):
    error = "downloader serve is unreachable at http://downloader.test:8786: Connection refused"
    page.route(
        re.compile(r"/api/status\?auth=1$"),
        lambda route: route.fulfill(json={"downloader": {"ok": False, "error": error}}),
    )
    visit(downstream, tmp_path, page, "services")
    expect(page.get_by_role("heading", name="Can’t Reach Downloader")).to_be_visible()
    expect(on_screen(page, error)).to_be_visible()
    expect(page.get_by_role("button", name="Try Again")).to_be_visible()


def test_a_refused_cookie_file_keeps_the_sheet_open_with_the_reason(downstream, tmp_path, page: Page):
    pasted = "NetflixId=v%3D3%26ct%3DBgjHlOvc"
    visit(downstream, tmp_path, page, "services")
    page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Add Cookies").click()
    page.locator("dialog.sheet[open]").get_by_label("Cookies").fill(pasted)
    page.locator("dialog.sheet[open]").get_by_role("button", name="Save").click()
    expect(
        on_screen(
            page.locator("dialog.sheet[open]"),
            said(page, "/api/cookies", {"service": "ATVP", "profile": "", "text": pasted}),
        )
    ).to_be_visible()
    assert not list((tmp_path / "cookies").glob("*.txt"))


REMOTE_ERROR = (
    "DownStream couldn’t check sign-ins on the remote server. Check that the server is running, then try again."
)
LOCAL_ERROR = "DownStream couldn’t check this sign-in. Check that Downloader is running, then try again."
NO_SIGN_INS = {"running": 0, "queued": 0, "approvals": [], "authentication": [], "authentication_setups": []}


def test_services_keeps_remote_approvals_and_progress_across_failed_reads(downstream, tmp_path, page):
    busy = {
        **NO_SIGN_INS,
        "approvals": [{"service": "ATVP", "message": PAIRING}],
        "authentication": [{"service": "DSNP", "observation": {"state": "renewing"}}],
    }
    page.route(re.compile(r"/api/busy$"), lambda route: route.fulfill(json=busy))
    visit(downstream, tmp_path, page, "services")
    apple = page.get_by_role("region", name="Apple TV+")
    disney = page.get_by_role("region", name="Disney+")

    def revisit():
        page.evaluate("location.hash = '#/settings'")
        expect(page.get_by_role("heading", name="Display", exact=True)).to_be_visible()
        page.evaluate("location.hash = '#/services'")
        expect(apple).to_be_visible()

    expect(apple.get_by_text("Sign-in waiting for you")).to_be_visible()
    busy = {**NO_SIGN_INS, "remote_sign_in_error": REMOTE_ERROR}
    revisit()
    expect(apple.get_by_text("Sign-in waiting for you")).to_be_visible()
    expect(on_screen(page, REMOTE_ERROR)).to_be_visible()
    expect(disney.get_by_text("Signing in")).to_be_visible()
    busy = {
        **NO_SIGN_INS,
        "authentication": [{"service": "DSNP", "observation": {"state": "authenticated"}}],
    }
    revisit()
    expect(on_screen(page, REMOTE_ERROR)).to_have_count(0)
    expect(apple.get_by_text("Sign-in waiting for you")).to_have_count(0)
    expect(disney.get_by_text("Signing in")).to_have_count(0)


def test_a_failed_sign_in_lookup_keeps_the_open_prompt_and_accepts_the_next_result(downstream, tmp_path, page):
    starts = []
    page.on("request", lambda r: r.method == "POST" and r.url.endswith("/authentication/ATVP") and starts.append(r))
    visit(downstream, tmp_path, page, "services")
    apple = page.get_by_role("region", name="Apple TV+")
    apple.get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    field = sheet.get_by_label(SIGN_IN_PROMPT)
    field.fill("123456")

    page.route(
        "**/api/busy",
        lambda route: route.fulfill(json={**NO_SIGN_INS, "remote_sign_in_error": REMOTE_ERROR}),
        times=1,
    )
    expect(on_screen(sheet, REMOTE_ERROR)).to_be_visible(timeout=5_000)
    expect(field).to_have_value("123456")
    expect(on_screen(sheet, REMOTE_ERROR)).to_have_count(0, timeout=5_000)
    expect(field).to_have_value("123456")
    assert len(starts) == 1
    sheet.get_by_role("button", name="Cancel").click()
    expect(sheet).to_be_hidden()


def test_a_worker_connection_loss_keeps_the_sign_in_and_typed_code(downstream, tmp_path, page):
    server = visit(downstream, tmp_path, page, "services")
    page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    field = sheet.get_by_label(SIGN_IN_PROMPT)
    field.fill("123456")
    engine = server.downloader.engine
    engine.fail_next("auth.get_prompt", EngineError(APIErrorCode.NETWORK_ERROR, "unreachable", http_status=0))
    warning = on_screen(sheet, LOCAL_ERROR)
    expect(warning).to_be_visible(timeout=5_000)
    expect(field).to_have_value("123456")
    expect(warning).to_have_count(0, timeout=5_000)
    expect(field).to_have_value("123456")
    sheet.get_by_role("button", name="Send").click()
    expect(sheet).to_be_hidden(timeout=5_000)
    assert server.downloader.answers == ["123456"]
    assert len(engine.recorded("auth.create_session")) == 1


@pytest.mark.parametrize("cached", [False, True])
def test_a_sign_in_poll_keeps_an_inbox_warning_until_counts_recover(downstream, tmp_path, page, cached):
    error = "DownStream couldn’t read the inbox. Refresh the page to try again."
    base = {"running": 0, "queued": 0, "approvals": []}
    counts = {**base, "audio_questions": 0, "unread": 5} if cached else {**base, "inbox_error": error}
    page.route("**/api/counts", lambda route: route.fulfill(json=counts))
    visit(downstream, tmp_path, page, "services")
    bell = page.locator("[data-bell-trigger]")
    if cached:
        expect(bell).to_have_accessible_name("Notifications, 5 unread")
        counts = {**base, "inbox_error": error}
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    warning = on_screen(page.locator(".scroll"), error)
    expect(warning).to_be_visible()
    busy = {
        **NO_SIGN_INS,
        "inbox_error": error,
        "authentication_setups": [{"service": "ATVP", "state": "authenticating", "prompt": SIGN_IN_PROMPT}],
    }
    page.route("**/api/busy", lambda route: route.fulfill(json=busy))
    page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet.get_by_label(SIGN_IN_PROMPT)).to_be_visible()
    held = []
    page.route("**/api/counts", lambda route: held.append(route), times=1)
    with page.expect_request("**/api/counts", timeout=5_000):
        del busy["inbox_error"]
        busy["audio_questions"] = 0
    expect(warning).to_be_visible()
    expect(bell).to_have_accessible_name("Notifications, 5 unread" if cached else "Notifications")
    held[0].fulfill(json={**base, "audio_questions": 0, "unread": 0 if cached else 5})
    expect(warning).to_have_count(0)
    expect(bell).to_have_accessible_name("Notifications" if cached else "Notifications, 5 unread")
    sheet.get_by_role("button", name="Cancel").click()
    expect(sheet).to_be_hidden()


def test_services_reports_a_failed_first_remote_read(downstream, tmp_path, page):
    page.route("**/api/busy", lambda route: route.fulfill(json={**NO_SIGN_INS, "remote_sign_in_error": REMOTE_ERROR}))
    visit(downstream, tmp_path, page, "services")
    expect(on_screen(page, REMOTE_ERROR)).to_be_visible()
    expect(page.get_by_role("region", name="Apple TV+")).to_be_visible()


def test_services_reports_an_unavailable_setup_without_an_open_sign_in(downstream, tmp_path, page):
    busy = {**NO_SIGN_INS, "authentication_setups": [{"service": "ATVP", "backend": "", "state": "unavailable"}]}
    page.route("**/api/busy", lambda route: route.fulfill(json=busy))
    visit(downstream, tmp_path, page, "services")
    expect(on_screen(page, LOCAL_ERROR)).to_be_visible()
    expect(page.locator("dialog.sheet[open]")).to_have_count(0)


def test_apple_sign_in_ignores_a_disney_lookup_failure(downstream, tmp_path, page):
    visit(downstream, tmp_path, page, "services")
    page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet.get_by_label(SIGN_IN_PROMPT)).to_be_visible()
    busy = {
        **NO_SIGN_INS,
        "authentication_setups": [
            {"service": "DSNP", "backend": "", "state": "unavailable"},
            {"service": "ATVP", "backend": "", "state": "authenticating", "prompt": "Enter the new code"},
        ],
    }
    page.route("**/api/busy", lambda route: route.fulfill(json=busy))
    expect(sheet.get_by_label("Enter the new code")).to_be_visible(timeout=5_000)
    expect(on_screen(sheet, LOCAL_ERROR)).to_have_count(0)
    sheet.get_by_role("button", name="Cancel").click()
    expect(sheet).to_be_hidden()


def test_services_reports_a_failed_first_remote_read_without_known_services(downstream, tmp_path, page):
    page.route(
        re.compile(r"/api/status\?auth=1$"),
        lambda route: route.fulfill(
            json={"downloader": {"ok": True}, "authentication": {}, "authentication_methods": {}}
        ),
    )
    page.route("**/api/cookies", lambda route: route.fulfill(json={"used": [], "files": {}}))
    page.route("**/api/service-checks", lambda route: route.fulfill(json={"running": False, "services": {}}))
    page.route("**/api/busy", lambda route: route.fulfill(json={**NO_SIGN_INS, "remote_sign_in_error": REMOTE_ERROR}))
    visit(downstream, tmp_path, page, "services")
    expect(on_screen(page, REMOTE_ERROR)).to_be_visible()
    expect(page.get_by_role("heading", name="Services", exact=True)).to_be_visible()
    expect(on_screen(page, "No Services", exact=True)).to_have_count(0)


@pytest.mark.parametrize("ended", [False, True])
def test_a_remote_approval_cannot_replace_a_local_sign_in_result(downstream, tmp_path, page, ended):
    visit(downstream, tmp_path, page, "services")
    apple = page.get_by_role("region", name="Apple TV+")
    apple.get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet.get_by_label(SIGN_IN_PROMPT)).to_be_visible()
    reply = {**NO_SIGN_INS, "approvals": [{"service": "ATVP", "message": PAIRING}]}
    if ended:
        reply["approvals"] = []
        reply["remote_sign_in_error"] = REMOTE_ERROR
        reply["authentication_setups"] = [{"service": "ATVP", "state": "error", "failure": "authentication_rejected"}]
    page.route("**/api/busy", lambda route: route.fulfill(json=reply), times=1)
    if ended:
        expect(sheet.get_by_role("alert")).to_have_text("Authentication rejected")
    else:
        expect(sheet).to_be_hidden()
        expect(apple.get_by_role("button", name="Sign In")).to_be_focused()


def test_a_local_sign_in_shows_its_own_approval_when_the_same_service_waits_remotely(downstream, tmp_path, page):
    visit(downstream, tmp_path, page, "services")
    page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet.get_by_label(SIGN_IN_PROMPT)).to_be_visible()
    local = {"message": "Approve on the living room TV"}
    reply = {
        **NO_SIGN_INS,
        "approvals": [{"service": "ATVP", "message": PAIRING}, {"service": "ATVP", **local, "setup": True}],
        "authentication_setups": [{"service": "ATVP", "state": "authenticating", "approval": local}],
    }
    page.route("**/api/busy", lambda route: route.fulfill(json=reply))
    expect(on_screen(sheet, local["message"], exact=True)).to_be_visible()
    expect(on_screen(sheet, "7KQ2-X9", exact=True)).to_have_count(0)
    sheet.get_by_role("button", name="Cancel").click()
    expect(sheet).to_be_hidden()


def waiting_on(page: Page, message: str) -> None:
    """/api/busy as it is while downloader serve waits on a device approval: a service and no run. Answered here, not
    fetched: a poll after the test's server stopped would fail inside Playwright's route."""
    setups = [
        {
            "service": "ATVP",
            "backend": "",
            "state": "authenticating",
            "approval": {"message": message},
        }
    ]
    page.route(
        re.compile(r"/api/busy$"),
        lambda route: route.fulfill(
            json={
                **NO_SIGN_INS,
                "authentication_setups": setups,
                "approvals": [{"service": "ATVP", "message": message}],
            }
        ),
    )


def test_a_sign_in_waiting_on_a_device_shows_its_link_and_code(downstream, tmp_path, page: Page):
    waiting_on(page, PAIRING)
    server = visit(downstream, tmp_path, page, "services")
    apple = page.get_by_role("region", name="Apple TV+")
    expect(apple.get_by_text("Sign-in waiting for you")).to_be_visible()
    apple.get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet.get_by_role("link", name="www.stan.com.au/activate")).to_have_attribute(
        "href", "https://www.stan.com.au/activate"
    )
    expect(on_screen(sheet, "7KQ2-X9", exact=True)).to_be_visible()
    expect(on_screen(sheet, "7KQ2-X9", exact=True)).to_have_css(
        "font-variant-numeric", "tabular-nums"
    )  # digits in columns
    expect(on_screen(sheet, "Waiting for approval")).to_be_visible()
    page.wait_for_function(
        "() => document.getAnimations().every(a => a.effect.getTiming().iterations === Infinity)"
    )  # faded in
    assert_accessible(page)
    sheet.get_by_role("button", name="Cancel").click()
    wait_until(lambda: not server.downloader.sessions, 15)  # cancelled on the server too


def test_a_refused_connection_test_says_why_in_its_row(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings/connections")
    sonarr = page.get_by_role("region", name="Sonarr")
    sonarr.get_by_label("API Key").fill("a-wrong-key")
    sonarr.get_by_role("button", name="Test Sonarr").click()
    expect(
        sonarr.get_by_text(
            said(
                page,
                "/api/sonarr/test",
                {"sonarr_url": SONARR_URL, "sonarr_api_key": "a-wrong-key"},
            )
        )
    ).to_be_visible()
    expect(sonarr.get_by_text("Connected")).to_have_count(0)


def test_a_refused_save_keeps_the_edits_and_says_why(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")
    sonarr = page.get_by_role("region", name="Sonarr")
    sonarr.get_by_label("URL").fill("http://sonarr.elsewhere.test:8989")  # its key belongs to the old address
    page.get_by_role("button", name="Save").click()
    refusal = on_screen(page, "A new Sonarr URL needs its API key too")  # not the screen reader's copy
    expect(refusal).to_be_visible()
    assert server.config()["settings"]["sonarr_url"] == SONARR_URL
    expect(sonarr.get_by_label("URL")).to_have_value("http://sonarr.elsewhere.test:8989")
    sonarr.get_by_label("API Key").fill("the-new-sonarr-key")  # an edit takes the refusal back
    expect(refusal).to_be_hidden()
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"]["sonarr_url"] == "http://sonarr.elsewhere.test:8989")
    expect(sonarr.get_by_label("API Key")).to_have_value("")  # sent once, then masked, never shown


def test_every_folder_saves_and_each_mode_shows_its_own_fields(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")
    downloader = page.get_by_role("region", name="Downloader")
    for label, folder in FOLDERS.items():
        downloader.get_by_label(label).fill(folder)
    expect(downloader.get_by_label("Command")).to_be_visible()
    expect(downloader.get_by_label("URL")).to_be_hidden()
    downloader.get_by_text("Remote", exact=True).click()
    expect(downloader.get_by_label("Command")).to_be_hidden()
    downloader.get_by_label("Downloads Folder").fill("/srv/downloader-downloads")
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"].get("downloader_downloads") == "/srv/downloader-downloads")
    page.goto(f"{server.url}/#/settings/downloads")  # DownStream's own folder: a place of its own (#196)
    page.get_by_role("region", name="DownStream").get_by_label("Downloads Folder").fill("/srv/downloads")
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"]["downloads"] == "/srv/downloads")
    settings = server.config()["settings"]
    assert {
        k: settings[k]
        for k in (
            "cookies_dir",
            "cache_dir",
            "downloader_config_dir",
            "downloader_downloads",
        )
    } == {
        "cookies_dir": "/srv/cookies",
        "cache_dir": "/srv/cache",
        "downloader_config_dir": "/srv/downloader",
        "downloader_downloads": "/srv/downloader-downloads",
    }


def test_an_encrypted_backup_asks_for_its_passphrase(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/maintenance")
    backup = page.request.post(f"{server.url}/api/backup", headers=HEADERS, data={"password": PASSWORD}).json()
    sealed = tmp_path / "downstream.yaml.enc"
    sealed.write_text(offsite.encrypt(backup["text"], "a-beta-passphrase"))
    page.get_by_role("button", name="Restore From Backup").click()
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet.get_by_role("button", name="Restore")).to_have_attribute("aria-disabled", "true")  # no file yet
    with page.expect_file_chooser() as chooser:
        sheet.get_by_role("button", name="Choose File").click()
    chooser.value.set_files(sealed)
    expect(on_screen(sheet, "downstream.yaml.enc")).to_be_visible()
    sheet.get_by_label("Password").fill(PASSWORD)
    sheet.get_by_role("button", name="Restore").click()
    expect(on_screen(sheet, "This backup is encrypted: type its passphrase")).to_be_visible()
    sheet.get_by_label("Passphrase").fill("a-beta-passphrase")
    sheet.get_by_role("button", name="Restore").click()
    expect(sheet).to_be_hidden()


def live(page: Page):
    """What the screen reader was last told."""
    return page.locator("#live")


def test_a_save_keeps_what_another_tab_saved_meanwhile(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")
    downloader = page.get_by_role("region", name="Downloader")
    expect(downloader.get_by_label("Cache Folder")).to_have_value("")
    settings = page.request.get(f"{server.url}/api/state").json()["config"]["settings"]
    assert save_config(page, server.url, {"settings": {**settings, "cache_dir": "/srv/elsewhere"}}).ok  # another tab
    page.get_by_role("region", name="Sonarr").get_by_label("Downloads Folder").fill("/downloads-1")
    page.get_by_role("button", name="Save").click()
    expect(downloader.get_by_label("Cache Folder")).to_have_value("/srv/elsewhere")  # drawn from what the save answered
    downloader.get_by_label("Cookies Folder").fill("/srv/cookies-2")
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"]["cookies_dir"] == "/srv/cookies-2")
    assert server.config()["settings"]["cache_dir"] == "/srv/elsewhere"


def test_an_edit_made_while_saving_is_still_to_save(downstream, tmp_path, page: Page):
    held = []
    page.route(
        re.compile(r"/api/ui/config$"),
        lambda route: held.append(route) if route.request.method == "PUT" else route.fallback(),
    )
    server = visit(downstream, tmp_path, page, "settings/connections")
    downloader = page.get_by_role("region", name="Downloader")
    downloader.get_by_label("Cookies Folder").fill("/srv/cookies-1")
    save = page.get_by_role("button", name="Save")
    save.click()
    while not held:
        page.wait_for_timeout(20)
    downloader.get_by_label("Cache Folder").fill("/srv/cache-1")  # while the save is on its way
    page.unroute(re.compile(r"/api/ui/config$"))
    held[0].continue_()
    wait_until(lambda: server.config()["settings"]["cookies_dir"] == "/srv/cookies-1")
    expect(downloader.get_by_label("Cache Folder")).to_have_value("/srv/cache-1")
    expect(save).to_be_enabled()
    save.click()
    wait_until(lambda: server.config()["settings"].get("cache_dir") == "/srv/cache-1")
    expect(save).to_be_disabled()


def settings_rail(page: Page):
    return page.get_by_role("navigation", name="Settings sections")


def test_scheduler_saves_local_upgrade_time_and_links_to_other_schedules(downstream, tmp_path, screen):
    config = configured(tmp_path)
    config["settings"].update(
        timezone="Australia/Melbourne", sync_every_hours=4, tv_recheck_days=2, backup_every_days=3
    )
    server = visit(downstream, tmp_path, screen, "settings", config)
    link = settings_rail(screen).get_by_role("link", name=re.compile("^Scheduler"))
    link.click()
    main = screen.get_by_role("main")
    days = main.get_by_role("spinbutton", name=re.compile("Check Every"))
    start = main.get_by_label("Start Time", exact=False)
    expect(days).to_have_value("7")
    expect(start).to_have_value("")
    expect(main).to_contain_text("Australia/Melbourne")
    expect(main).to_contain_text("Due now")
    expect(main.get_by_role("link", name=re.compile("Availability"))).to_contain_text("TV Shows every 2")
    expect(main.get_by_role("link", name=re.compile("Backups"))).to_contain_text("Every 3 Days")
    days.fill("4")
    overnight = "02:15" if datetime.now(MELBOURNE).hour != 2 else "01:15"
    start.fill(overnight)
    main.get_by_role("link", name=re.compile("Sync.*4 Hours")).click()
    expect(link).to_contain_text("Unsaved")
    link.click()
    expect(start).to_have_value(overnight)
    save = main.get_by_role("button", name="Save")
    save.click()
    wait_until(lambda: server.config()["settings"].get("upgrade_check_time") == overnight)
    expect(main).to_contain_text(overnight)
    saved = server.config()["settings"]
    assert saved["upgrade_check_days"] == 4 and saved["upgrade_check_time"] == overnight
    server.web.upgrade_scan.update(running=True)
    screen.reload()
    expect(days).to_have_value("4")
    expect(start).to_have_value(overnight)
    upgrades = main.get_by_role("link", name=re.compile("Upgrades"))
    expect(upgrades).to_contain_text("Running")
    expect(upgrades).to_have_attribute("href", re.compile("#/downloads/upgrades$"))
    assert_accessible(screen)
    start.fill("")
    days.fill("0")
    save.click()
    wait_until(lambda: server.config()["settings"].get("upgrade_check_days") == 0)
    expect(on_screen(main, "Off", exact=True)).to_be_visible()
    assert server.config()["settings"]["upgrade_check_time"] == ""


def scheduler_trail(main, label: str):
    return main.locator(".cell").filter(has_text=label).locator(".trail")


def test_scheduler_refresh_uses_schedule_timezone_years_and_keeps_edits(downstream, tmp_path, page: Page):
    checked = "2026-11-30T16:10:00Z"  # 1 Dec 2026 03:10 Australia/Melbourne
    config = configured(tmp_path)
    config["settings"].update(
        timezone="Australia/Melbourne",
        upgrade_check_days=365,
        upgrade_check_time="03:10",
    )
    fixed = datetime(2026, 12, 15, 10, tzinfo=MELBOURNE)
    page.clock.install(time=fixed)
    server = visit(downstream, tmp_path, page, "settings/scheduler", config)
    server.web.UPGRADES_FILE.write_text(json.dumps({"checked": checked}), encoding="utf-8")
    page.reload()
    main = page.get_by_role("main")
    days = main.get_by_role("spinbutton", name=re.compile("Check Every"))
    expect(scheduler_trail(main, "Time Zone")).to_have_text("Australia/Melbourne")
    expect(scheduler_trail(main, "Last Full Check")).to_have_text("1 Dec 2026, 03:10")
    expect(scheduler_trail(main, "Next Full Check")).to_have_text("1 Dec 2027, 03:10")
    days.fill("99")
    change_settings_elsewhere(page, server, timezone="UTC")
    page.clock.fast_forward("00:15:01")
    expect(scheduler_trail(main, "Time Zone")).to_have_text("UTC")
    expect(scheduler_trail(main, "Last Full Check")).to_have_text("30 Nov 2026, 16:10")
    expect(scheduler_trail(main, "Next Full Check")).to_have_text("30 Nov 2027, 03:10")
    expect(days).to_have_value("99")


def elsewhere_in_settings(page: Page):
    """Settings left for another of its places, then Connections open again: no leave prompt within Settings."""
    settings_rail(page).get_by_role("link", name=re.compile(r"^Automation\b")).click()
    expect(page.get_by_role("heading", name="Automation", exact=True)).to_be_visible()
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()


def sign_out_from_account(page: Page):
    """Sign out from Settings › Account and confirm the dialog."""
    page.get_by_role("main").get_by_role("button", name="Sign Out", exact=True).click()
    page.get_by_role("alertdialog").get_by_role("button", name="Sign out", exact=True).click()


def test_a_draft_outlives_a_visit_to_another_settings_screen(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")
    sonarr = page.get_by_role("region", name="Sonarr")
    url = sonarr.get_by_label("URL")
    url.fill("http://sonarr.elsewhere.test:8989")  # its key belongs to the old address
    page.get_by_role("button", name="Save").click()
    refusal = on_screen(sonarr, "A new Sonarr URL needs its API key too")  # beside the field it is about
    expect(refusal).to_be_visible()
    expect(url).to_have_attribute("aria-invalid", "true")
    elsewhere_in_settings(page)
    expect(url).to_have_value("http://sonarr.elsewhere.test:8989")
    expect(refusal).to_be_visible()
    expect(url).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#set-sonarr")).to_have_attribute("data-edited", "")
    expect(page.locator("#set-downloader")).not_to_have_attribute("data-edited", "")
    expect(page.get_by_role("button", name="Save")).to_be_enabled()
    sonarr.get_by_label("API Key").fill("the-new-sonarr-key")
    expect(refusal).to_have_count(0)
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"]["sonarr_url"] == "http://sonarr.elsewhere.test:8989")
    expect(page.locator("#set-sonarr")).not_to_have_attribute("data-edited", "")


def test_leaving_settings_with_edits_not_yet_saved_asks_first(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "series")
    settings_place(page, "Connections")
    cache = page.get_by_role("region", name="Downloader").get_by_label("Cache Folder")
    unloading = "() => !dispatchEvent(new Event('beforeunload', { cancelable: true }))"  # true: the browser asks first
    assert not page.evaluate(unloading)
    cache.fill("/srv/cache-1")
    assert page.evaluate(unloading)
    sheet = page.locator("dialog.sheet[open]")
    page.get_by_role("button", name="Close settings").click()
    sheet.get_by_role("button", name="Continue Editing").click()
    expect(sheet).to_have_count(0)
    expect(page).to_have_url(re.compile(r"#/settings/connections$"))
    expect(cache).to_have_value("/srv/cache-1")
    page.get_by_role("button", name="Close settings").click()
    sheet.get_by_role("button", name="Discard Changes").click()
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    assert not page.evaluate(unloading)
    page.get_by_role("navigation").get_by_role("link", name=re.compile(r"^Settings\b")).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()
    expect(cache).to_have_value("")
    cache.fill("/srv/cache-2")
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()  # within Settings: nothing asked
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b"))).to_contain_text("Unsaved")
    page.get_by_role("button", name="Close settings").click()
    sheet.get_by_role("button", name="Save Changes").click()
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    assert server.config()["settings"]["cache_dir"] == "/srv/cache-2"
    assert not page.evaluate(unloading)


def test_an_option_typed_while_saving_is_still_to_save(downstream, tmp_path, page: Page):
    held = []
    page.route(
        re.compile(r"/api/ui/config$"),
        lambda route: held.append(route) if route.request.method == "PUT" else route.fallback(),
    )
    server = visit(downstream, tmp_path, page, "settings/options")
    defaults = page.get_by_role("region", name="Global Defaults").get_by_label(re.compile(r"^Download Options"))
    per_service = page.get_by_role("region", name="Per-Service Options")
    per_service.get_by_label("Service", exact=True).select_option("ATVP")
    service = per_service.get_by_label(re.compile(r"Download Options$"))
    defaults.fill("--quality 1080")
    save = page.get_by_role("button", name="Save")
    save.click()
    while not held:
        page.wait_for_timeout(20)
    defaults.fill("--quality 720")  # while the save is on its way
    service.fill("--quality 2160")
    page.unroute(re.compile(r"/api/ui/config$"))
    held[0].continue_()
    wait_until(lambda: server.config().get("defaults", {}).get("--quality") == "1080")
    expect(defaults).to_have_value("--quality 720")
    expect(service).to_have_value("--quality 2160")
    expect(service).to_be_focused()
    expect(save).to_be_enabled()
    save.click()
    wait_until(lambda: server.config()["defaults"].get("--quality") == "720")
    assert server.config()["service_defaults"]["ATVP"]["options"] == {"--quality": "2160"}
    expect(save).to_be_disabled()


def hold_saves(page: Page) -> list:
    """Each config save the page sends, held until the test answers it."""
    held = []
    page.route(
        re.compile(r"/api/ui/config$"),
        lambda route: held.append(route) if route.request.method == "PUT" else route.fallback(),
    )
    return held


def held_one(page: Page, held: list):
    while not held:
        page.wait_for_timeout(20)
    page.unroute(re.compile(r"/api/ui/config$"))  # the saves after it go through
    return held[0]


UNLOADING = "() => !dispatchEvent(new Event('beforeunload', { cancelable: true }))"  # true: the browser asks first


def test_a_save_refused_after_settings_was_left_comes_back_as_a_draft(downstream, tmp_path, page: Page):
    held = hold_saves(page)
    server = visit(downstream, tmp_path, page, "settings/connections")
    cache = page.get_by_role("region", name="Downloader").get_by_label("Cache Folder")
    cache.fill("/srv/cache-1")
    page.get_by_role("button", name="Save").click()
    sent = held_one(page, held)
    page.evaluate("location.hash = '#/series'")
    expect(
        page.get_by_role("heading", name="Library", exact=True)
    ).to_be_visible()  # left at once: a save on its way is not asked about
    assert not page.evaluate(UNLOADING)
    sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    wait_until(lambda: page.evaluate(UNLOADING))  # refused: still to save
    page.get_by_role("navigation").get_by_role("link", name=re.compile(r"^Settings\b")).click()
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b"))).to_contain_text("Unsaved")
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()
    expect(cache).to_have_value("/srv/cache-1")
    expect(on_screen(page, "DownStream is restarting")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"].get("cache_dir") == "/srv/cache-1")


def test_an_edit_undone_while_saving_is_asked_about_on_leaving(downstream, tmp_path, page: Page):
    held = hold_saves(page)
    server = visit(downstream, tmp_path, page, "settings/connections")
    cache = page.get_by_role("region", name="Downloader").get_by_label("Cache Folder")
    cache.fill("/srv/cache-1")
    page.get_by_role("button", name="Save").click()
    sent = held_one(page, held)
    cache.fill("")  # back to what is saved, while the save that sets it is on its way
    page.evaluate("location.hash = '#/series'")
    sheet = page.locator("dialog.sheet[open]")
    sheet.get_by_role("button", name="Save Changes").click()  # waits for the save on its way, then saves over it
    sent.continue_()
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    wait_until(lambda: not server.config()["settings"].get("cache_dir"))


def save_late_warning(page: Page):
    held = hold_saves(page)
    late = page.get_by_label("Late Warning (hours)")
    late.fill("37")
    page.get_by_role("button", name="Save", exact=True).click()
    return held_one(page, held)


def test_leaving_the_open_section_retries_the_current_form_after_a_failure(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = save_late_warning(page)
    page.get_by_label("Late Warning (hours)").fill("38")
    save_on_leaving_settings(page)
    sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    assert server.config()["settings"]["late_warning_hours"] == 38


def edit_late_warning_during_save(page: Page):
    sent = save_late_warning(page)
    page.get_by_label("Late Warning (hours)").fill("38")
    open_settings_link(page, "Display")
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Automation\b"))).to_contain_text("Unsaved")
    return sent


def save_on_leaving_settings(page: Page):
    page.get_by_role("button", name="Close settings").click()
    page.locator("dialog.sheet[open]").get_by_role("button", name="Save Changes").click()


@pytest.mark.parametrize("still_saving", [False, True])
def test_settings_dialog_saves_the_later_edit(downstream, tmp_path, page: Page, still_saving):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = edit_late_warning_during_save(page)
    events = []
    page.on("response", lambda r: r.request == sent.request and events.append("first answered"))
    page.on("request", lambda r: r.method == "PUT" and events.append("second sent"))
    if not still_saving:
        with page.expect_response(lambda r: r.request == sent.request):
            sent.continue_()
        assert server.config()["settings"]["late_warning_hours"] == 37
    with page.expect_response(lambda r: r.request.method == "PUT" and r.request != sent.request) as answer:
        save_on_leaving_settings(page)
        if still_saving:
            sent.continue_()
    assert answer.value.status == 200
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    assert events == ["first answered", "second sent"]
    assert server.config()["settings"]["late_warning_hours"] == 38


def edit_again_while_saving(page: Page, label: str, first: str, second: str):
    held = hold_saves(page)
    field = page.get_by_label(label)
    field.fill(first)
    page.get_by_role("button", name="Save", exact=True).click()
    sent = held_one(page, held)
    field.fill(second)
    return sent


def finish_save_on_display(page: Page, sent):
    open_settings_link(page, "Display")
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.continue_()
    response = sent.request.response()
    assert response.ok
    return response.json()


def expect_leave_conflict(page: Page, server, key: str, kept):
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert (answer.value.status, server.config()["settings"][key]) == (409, kept)
    expect(page.locator("dialog.sheet[open]")).to_contain_text("These settings were changed elsewhere")
    return answer.value.request.post_data_json


@pytest.mark.parametrize("reopen", [False, True])
@pytest.mark.parametrize(
    "section, label, key, first, second, other",
    [
        ("automation", "Late Warning (hours)", "late_warning_hours", "37", "38", 50),
        ("connections", "Cache Folder", "cache_dir", "/srv/cache/", "/srv/cache-2", "/srv/other"),
    ],
)
def test_settings_dialog_detects_a_save_whose_response_includes_another_write(
    downstream, tmp_path, page: Page, monkeypatch, section, label, key, first, second, other, reopen
):
    server = visit(downstream, tmp_path, page, f"settings/{section}")
    sent = edit_again_while_saving(page, label, first, second)
    open_settings_link(page, "Display")
    written, resume = threading.Event(), threading.Event()
    json_response = server.web.web.json_response
    paused = False

    def pause_before_reply(payload, *args, **kwargs):
        nonlocal paused
        if not paused and str((payload.get("settings") or {}).get(key, "")) == first.rstrip("/"):
            paused = True
            written.set()
            assert resume.wait(10)
        return json_response(payload, *args, **kwargs)

    monkeypatch.setattr(server.web.web, "json_response", pause_before_reply)
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.continue_()
        try:
            assert written.wait(5)
            assert str(server.config()["settings"][key]) == first.rstrip("/")
            current = server.web.read_config()
            server.web.write_config({**current, "settings": {**current["settings"], key: other}})
        finally:
            resume.set()
    response = sent.request.response()
    assert response.ok and str(response.json()["settings"][key]) == first.rstrip("/")
    if reopen:
        open_settings_link(page, section.title())
        expect(page.get_by_label(label)).to_have_value(second)
        expect(on_screen(page.get_by_role("main"), "Changed elsewhere since you typed this")).to_be_visible()
        assert server.config()["settings"][key] == other
        return
    followup = expect_leave_conflict(page, server, key, other)
    assert followup["base"]["settings"] == sent.request.post_data_json["base"]["settings"]


def test_fresh_edit_after_a_separate_save_uses_the_value_just_shown(downstream, tmp_path, page: Page):
    config = configured(tmp_path)
    config["settings"].update(history_days=30, late_warning_hours=24, sync_every_hours=4)
    server = visit(downstream, tmp_path, page, "settings/maintenance", config)
    page.get_by_label("History Days").fill("45")
    open_settings_link(page, "Automation")
    page.get_by_label("Sync Every (hours)").fill("7")
    with page.expect_response(lambda r: r.request.method == "PUT") as first:
        page.get_by_role("button", name="Save", exact=True).click()
    assert first.value.ok
    open_settings_link(page, "Display")
    change_settings_elsewhere(page, server, late_warning_hours=50)
    open_settings_link(page, "Automation")
    late = page.get_by_label("Late Warning (hours)")
    expect(late).to_have_value("50")
    late.fill("24")
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.ok
    saved = server.config()["settings"]
    assert (saved["history_days"], saved["sync_every_hours"], saved["late_warning_hours"]) == (45, 7, 24)


def test_settings_tab_survives_a_restart(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/automation")
    page.get_by_label("Late Warning (hours)").fill("37")
    server = downstream(replaces=server)
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        page.get_by_role("button", name="Save", exact=True).click()
    assert answer.value.status == 200
    assert server.config()["settings"]["late_warning_hours"] == 37


@pytest.mark.parametrize("second, other", [(10, None), (20, None), (20, "different-key")])
def test_key_typed_during_a_pending_disk_save(downstream, tmp_path, page: Page, second, other):
    config = configured(tmp_path)
    config["settings"]["tmdb_api_key"] = "first-key"
    server = visit(downstream, tmp_path, page, "settings/downloads", config)
    held = hold_saves(page)
    disk = page.get_by_label("Minimum Free Disk (GB)")
    disk.fill("10")
    page.get_by_role("button", name="Save", exact=True).click()
    sent = held_one(page, held)
    page.get_by_label("TMDB API Key").fill("queued-key")
    disk.fill(str(second))
    if other:
        change_settings_elsewhere(page, server, tmdb_api_key=other)
    finish_save_on_display(page, sent)
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == (409 if other else 200)
    saved = server.config()["settings"]
    assert (saved["tmdb_api_key"], saved["min_free_gb"]) == (other or "queued-key", 10 if other else second)


@pytest.mark.parametrize("case", ["stay_during_save", "reopen_section"])
def test_section_save_keeps_another_tabs_replaced_key(downstream, tmp_path, page: Page, case):
    config = with_radarr(tmp_path)
    config["settings"]["tmdb_api_key"] = "first-key"
    save = page.get_by_role("button", name="Save", exact=True)
    if case == "stay_during_save":
        key = "tmdb_api_key"
        server = visit(downstream, tmp_path, page, "settings/downloads", config)
        held = hold_saves(page)
        page.get_by_label("Minimum Free Disk (GB)").fill("10")
        save.click()
        sent = held_one(page, held)
        page.get_by_label("TMDB API Key").fill("queued-key")
        change_settings_elsewhere(page, server, tmdb_api_key="other-key")
        with page.expect_response(lambda r: r.request == sent.request) as first:
            sent.continue_()
        assert first.value.ok and server.config()["settings"]["min_free_gb"] == 10
    else:
        key = "radarr_api_key"
        server = visit(downstream, tmp_path, page, "settings/connections", config)
        page.get_by_label("Radarr API Key").fill("queued-key")
        open_settings_link(page, "Display")
        change_settings_elsewhere(page, server, radarr_api_key="other-key")
        open_settings_link(page, "Connections")
        expect(page.get_by_label("Radarr API Key")).to_have_value("queued-key")
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save.click()
    assert (answer.value.status, server.config()["settings"][key]) == (409, "other-key")


@pytest.mark.parametrize("edit_sync", [False, True])
def test_leaving_during_save_keeps_another_clients_edit(downstream, tmp_path, page: Page, edit_sync):
    config = configured(tmp_path)
    config["settings"].update(sync_every_hours=4, late_warning_hours=24)
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = save_late_warning(page)
    if edit_sync:
        page.get_by_label("Sync Every (hours)").fill("7")
    else:
        page.get_by_label("Late Warning (hours)").fill("38")
    save_on_leaving_settings(page)
    change_settings_elsewhere(page, server, sync_every_hours=9)
    with page.expect_response(lambda r: r.request.method == "PUT" and r.request != sent.request) as answer:
        sent.continue_()
    assert answer.value.status == (409 if edit_sync else 200)
    saved = server.config()["settings"]
    assert (saved["late_warning_hours"], saved["sync_every_hours"]) == (37 if edit_sync else 38, 9)
    if edit_sync:
        dialog = page.get_by_role("dialog", name="Save Changes to Settings?")
        expect(dialog).to_contain_text("These settings were changed elsewhere")
        dialog.get_by_role("button", name="Continue Editing").click()
        expect(page.get_by_label("Sync Every (hours)")).to_have_value("7")
        expect(on_screen(page.get_by_role("main"), "Changed elsewhere since you typed this")).to_be_visible()


@pytest.mark.parametrize("second", ["/srv/cache-2", ""])
def test_settings_dialog_accepts_a_normalized_cache_path(downstream, tmp_path, page: Page, second):
    server = visit(downstream, tmp_path, page, "settings/connections")
    sent = edit_again_while_saving(page, "Cache Folder", "/srv/cache/", second)
    saved = finish_save_on_display(page, sent)
    assert saved["settings"]["cache_dir"] == "/srv/cache"
    open_settings_link(page, "Connections")
    expect(page.get_by_label("Cache Folder")).to_have_value(second)
    expect(page.get_by_role("main")).not_to_contain_text("Changed elsewhere since you typed this")
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 200
    assert server.config()["settings"]["cache_dir"] == second


def test_settings_dialog_refuses_a_followup_after_normalizing_languages(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/downloads")
    sent = edit_again_while_saving(page, "Audio Languages", "en,fr", "en, de")
    saved = finish_save_on_display(page, sent)
    assert saved["settings"]["movie_audio"] == "en, fr"
    expect_leave_conflict(page, server, "movie_audio", "en, fr")


@pytest.mark.parametrize("reopen", [True, False])
def test_settings_dialog_accepts_a_followup_while_the_normalized_save_is_pending(
    downstream, tmp_path, page: Page, reopen
):
    server = visit(downstream, tmp_path, page, "settings/connections")
    sent = edit_again_while_saving(page, "Cache Folder", "/srv/cache/", "/srv/cache-2")
    open_settings_link(page, "Display")
    with page.expect_response(lambda r: r.request.method == "PUT" and r.request != sent.request) as answer:
        if reopen:
            open_settings_link(page, "Connections")
            expect(page.get_by_label("Cache Folder")).to_have_value("/srv/cache-2")
            with page.expect_request_finished(lambda r: r == sent.request):
                sent.continue_()
            page.get_by_role("button", name="Save", exact=True).click()
        else:
            save_on_leaving_settings(page)
            sent.continue_()
    assert answer.value.status == 200
    assert server.config()["settings"]["cache_dir"] == "/srv/cache-2"


@pytest.mark.parametrize("service", ["tmdb", "radarr"])
def test_settings_dialog_refuses_a_followup_after_a_save_that_hid_an_api_key(downstream, tmp_path, page: Page, service):
    if service == "tmdb":
        server = visit(downstream, tmp_path, page, "settings/downloads")
        page.get_by_label("TMDB API Key").fill("a-new-tmdb-key")
        sent = edit_again_while_saving(page, "Minimum Free Disk (GB)", "10", "20")
    else:
        server = visit(downstream, tmp_path, page, "settings/connections")
        page.get_by_label("Radarr URL").fill(RADARR_URL)
        page.get_by_label("Radarr API Key").fill(RADARR_KEY)
        sent = edit_again_while_saving(page, "Radarr Downloads Folder", "/srv/first", "/srv/second")
    saved = finish_save_on_display(page, sent)
    key = f"{service}_api_key"
    assert key not in saved["settings"] and saved["settings"][f"{key}_set"]
    followup = expect_leave_conflict(page, server, key, "a-new-tmdb-key" if service == "tmdb" else RADARR_KEY)
    assert key not in followup["settings"]
    field = "min_free_gb" if service == "tmdb" else "radarr_downloads"
    assert server.config()["settings"][field] == saved["settings"][field]


@pytest.mark.parametrize("service, exact", [("TMDB", True), ("Sonarr", False), ("Radarr", True)])
def test_settings_dialog_keeps_another_clients_replaced_key(downstream, tmp_path, page: Page, service, exact):
    section = "downloads" if service == "TMDB" else "connections"
    config = with_radarr(tmp_path)
    if exact and service == "TMDB":
        config["settings"]["tmdb_api_key"] = "first-key"
    server = visit(downstream, tmp_path, page, f"settings/{section}", config)
    field = page.get_by_label(f"{service} API Key")
    key = f"{service.lower()}_api_key"
    if not exact and service != "Sonarr":
        field.fill("first-key")
    if service == "TMDB":
        sent = edit_again_while_saving(page, "Minimum Free Disk (GB)", "10", "20")
    else:
        sent = edit_again_while_saving(page, "Cache Folder", "/srv/cache-1" if exact else "/srv/cache/", "/srv/cache-2")
    field.fill("queued-key")
    saved = finish_save_on_display(page, sent)
    assert key not in saved["settings"] and saved["settings"][f"{key}_set"]
    other = save_config(page, server.url, {"settings": {**saved["settings"], key: "other-key"}})
    assert other.ok and other.json()["versions"]["settings"] != saved["versions"]["settings"]
    assert server.config()["settings"][key] == "other-key"
    followup = expect_leave_conflict(page, server, key, "other-key")
    assert followup["settings"][key] == "queued-key"
    assert followup["base"]["settings"] == sent.request.post_data_json["base"]["settings"]


def test_leave_keeps_a_refusal_on_the_original_field(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")
    held = hold_saves(page)
    address = page.get_by_role("region", name="Sonarr").get_by_label("URL")
    address.fill("http://sonarr.elsewhere.test:8989")
    page.get_by_role("button", name="Save", exact=True).click()
    sent = held_one(page, held)
    folder = page.get_by_label("Cache Folder")
    folder.fill("/srv/cache")
    save_on_leaving_settings(page)
    sent.continue_()
    dialog = page.get_by_role("dialog", name="Save Changes to Settings?")
    expect(dialog).to_contain_text("A new Sonarr URL needs its API key too")
    dialog.get_by_role("button", name="Continue Editing").click()
    expect(address).to_have_attribute("aria-invalid", "true")
    expect(folder).not_to_have_attribute("aria-invalid", "true")
    expect(folder).to_have_value("/srv/cache")
    assert server.config()["settings"]["sonarr_url"] == SONARR_URL


@pytest.mark.parametrize("failure", ["before_close", "during_prompt", "reopened_prompt", "during_save"])
def test_settings_dialog_reports_the_failed_save_before_retry(downstream, tmp_path, page: Page, failure):
    server = visit(downstream, tmp_path, page, "settings/automation")
    original = server.config()["settings"].get("late_warning_hours")
    sent = edit_late_warning_during_save(page)
    dialog = page.locator("dialog.sheet[open]")
    if failure == "during_save":
        save_on_leaving_settings(page)
    elif failure in ("during_prompt", "reopened_prompt"):
        if failure == "reopened_prompt":
            open_settings_link(page, "Automation")
            expect(page.get_by_label("Late Warning (hours)")).to_have_value("38")
        page.get_by_role("button", name="Close settings").click()
        expect(dialog).to_be_visible()
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    if failure == "before_close":
        page.get_by_role("button", name="Close settings").click()
    expect(dialog).to_contain_text("DownStream is restarting")
    assert server.config()["settings"].get("late_warning_hours") == original
    dialog.get_by_role("button", name="Save Changes").click()
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    assert server.config()["settings"]["late_warning_hours"] == 38


def test_settings_dialog_refuses_a_conflict_after_its_own_save(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = edit_late_warning_during_save(page)
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    settings = page.request.get(f"{server.url}/api/state").json()["config"]["settings"]
    assert settings["late_warning_hours"] == 37
    assert save_config(page, server.url, {"settings": {**settings, "late_warning_hours": 50}}).ok
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 409
    expect(page.locator("dialog.sheet[open]")).to_contain_text("These settings were changed elsewhere")
    assert server.config()["settings"]["late_warning_hours"] == 50


@pytest.mark.parametrize("repeat", [False, True])
def test_settings_dialog_keeps_another_clients_undo_after_its_own_save(downstream, tmp_path, page: Page, repeat):
    config = configured(tmp_path)
    config["settings"]["late_warning_hours"] = 24
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = edit_late_warning_during_save(page)
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.continue_()
    assert server.config()["settings"]["late_warning_hours"] == 37
    change_settings_elsewhere(page, server, late_warning_hours=24)
    if repeat:
        change_settings_elsewhere(page, server, late_warning_hours=37)
    save_on_leaving_settings(page)
    expect(page.locator("dialog.sheet[open]")).to_contain_text("These settings were changed elsewhere")
    assert server.config()["settings"]["late_warning_hours"] == (37 if repeat else 24)


@pytest.mark.parametrize("edit_again, change_before_reopen", [(False, True), (True, True), (True, False)])
def test_reopened_failed_save_keeps_its_original_version(
    downstream, tmp_path, page: Page, edit_again, change_before_reopen
):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = save_late_warning(page)
    late = page.get_by_label("Late Warning (hours)")
    if edit_again:
        late.fill("38")
    open_settings_link(page, "Display")
    if change_before_reopen:
        change_settings_elsewhere(page, server, late_warning_hours=50)
    open_settings_link(page, "Automation")
    expect(late).to_have_value("38" if edit_again else "50")
    if not change_before_reopen:
        change_settings_elsewhere(page, server, late_warning_hours=50)
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    page.get_by_role("button", name="Close settings").click()
    dialog = page.get_by_role("dialog", name="Save Changes to Settings?")
    expect(dialog).to_contain_text("DownStream is restarting")
    with page.expect_response(lambda response: response.request.method == "PUT") as retry:
        dialog.get_by_role("button", name="Save Changes").click()
    assert retry.value.status == 409
    assert retry.value.request.post_data_json["base"]["settings"] == sent.request.post_data_json["base"]["settings"]
    expect(dialog).to_contain_text("These settings were changed elsewhere")
    expect(late).to_have_value("38" if edit_again else "37")
    assert server.config()["settings"]["late_warning_hours"] == 50


@pytest.mark.parametrize("where", ["display", "Connections", "Maintenance"])
def test_settings_dialog_saves_the_later_worker_route(downstream, tmp_path, page: Page, where):
    config = configured(tmp_path)
    config["series"] = {}
    config["settings"]["workers"] = [{"name": "eu-worker", "url": "http://eu-worker.test:8788", "enabled": True}]
    server = visit(downstream, tmp_path, page, "settings/connections", config)
    held = hold_saves(page)
    route = page.get_by_role("region", name="Service Routing").get_by_label("Apple TV+")
    route.select_option("eu-worker")
    page.get_by_role("button", name="Save", exact=True).click()
    sent = held_one(page, held)
    route.select_option("")
    settings_place(page, "Display")
    main = page.get_by_role("main")
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b"))).to_contain_text("Unsaved")
    if where != "display":
        settings_place(page, where)
        if where == "Connections":
            expect(route).to_have_value("")
        else:
            main.get_by_label("History Days").fill("45")
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    assert server.config()["service_defaults"]["ATVP"]["worker"] == "eu-worker"
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 200
    assert not server.config().get("service_defaults", {}).get("ATVP", {}).get("worker")


@pytest.mark.parametrize("edit_late_again", [False, True])
def test_settings_dialog_refuses_another_tab_edit_in_the_same_section(
    downstream, tmp_path, page: Page, edit_late_again
):
    config = configured(tmp_path)
    config["settings"]["sync_every_hours"] = 4
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = save_late_warning(page)
    page.get_by_label("Sync Every (hours)").fill("7")
    if edit_late_again:
        page.get_by_label("Late Warning (hours)").fill("38")
    settings_place(page, "Display")
    settings = page.request.get(f"{server.url}/api/state").json()["config"]["settings"]
    assert save_config(page, server.url, {"settings": {**settings, "sync_every_hours": 9}}).ok
    with page.expect_response(lambda r: r.request == sent.request) as first:
        sent.continue_()
    assert first.value.status == 200
    assert server.config()["settings"]["late_warning_hours"] == 37
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 409
    expect(page.locator("dialog.sheet[open]")).to_contain_text("These settings were changed elsewhere")
    assert server.config()["settings"]["sync_every_hours"] == 9
    assert server.config()["settings"]["late_warning_hours"] == 37


def test_settings_dialog_refuses_another_tabs_worker_route(downstream, tmp_path, page: Page):
    config = configured(tmp_path)
    config["series"] = {}
    config["settings"]["workers"] = [
        {"name": name, "url": f"http://{name}.test:8788", "enabled": True} for name in ("eu-worker", "us-worker")
    ]
    server = visit(downstream, tmp_path, page, "settings/connections", config)
    held = hold_saves(page)
    page.get_by_label("Cache Folder").fill("/srv/cache-1")
    page.get_by_role("button", name="Save", exact=True).click()
    sent = held_one(page, held)
    page.get_by_role("region", name="Service Routing").get_by_label("Apple TV+").select_option("eu-worker")
    settings_place(page, "Display")
    assert save_config(page, server.url, {"service_defaults": {"ATVP": {"worker": "us-worker"}}}).ok
    with page.expect_response(lambda r: r.request == sent.request) as first:
        sent.continue_()
    assert first.value.status == 200
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 409
    expect(page.locator("dialog.sheet[open]")).to_contain_text("These settings were changed elsewhere")
    assert server.config()["service_defaults"]["ATVP"]["worker"] == "us-worker"


def test_settings_dialog_refuses_another_tab_edit_from_a_different_section(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/maintenance")
    page.get_by_label("History Days").fill("55")
    settings_place(page, "Display")
    settings = page.request.get(f"{server.url}/api/state").json()["config"]["settings"]
    assert save_config(page, server.url, {"settings": {**settings, "history_days": 77}}).ok
    settings_place(page, "Automation")
    sent = edit_late_warning_during_save(page)
    with page.expect_response(lambda r: r.request == sent.request) as first:
        sent.continue_()
    assert first.value.status == 200
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 409
    expect(page.locator("dialog.sheet[open]")).to_contain_text("These settings were changed elsewhere")
    assert server.config()["settings"]["history_days"] == 77


@pytest.mark.parametrize("back_to_display", [False, True])
@pytest.mark.parametrize("save_maintenance", [False, True])
def test_settings_dialog_keeps_the_pending_save_across_sections(
    downstream, tmp_path, page: Page, back_to_display, save_maintenance
):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = edit_late_warning_during_save(page)
    main = page.get_by_role("main")
    settings_place(page, "Maintenance")
    main.get_by_label("History Days").fill("45")
    if back_to_display and not save_maintenance:
        settings_place(page, "Display")
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    if save_maintenance:
        with page.expect_response(lambda r: r.request.method == "PUT") as other:
            page.get_by_role("button", name="Save", exact=True).click()
        assert other.value.status == 200
        assert server.config()["settings"]["late_warning_hours"] == 37
        assert server.config()["settings"]["history_days"] == 45
        if back_to_display:
            settings_place(page, "Display")
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 200
    assert server.config()["settings"]["late_warning_hours"] == 38
    assert server.config()["settings"]["history_days"] == 45


def test_settings_dialog_refuses_two_section_save_after_another_tab_undo(downstream, tmp_path, page: Page):
    config = configured(tmp_path)
    config["settings"].update(late_warning_hours=24, history_days=30, auto_days=30)
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = edit_late_warning_during_save(page)
    settings_place(page, "Maintenance")
    page.get_by_label("History Days").fill("45")
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.continue_()
    assert server.config()["settings"]["late_warning_hours"] == 37
    change_settings_elsewhere(page, server, late_warning_hours=24, auto_days=51)
    with page.expect_response(lambda response: response.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 409
    assert server.config()["settings"]["late_warning_hours"] == 24
    assert server.config()["settings"]["history_days"] == 30


@pytest.mark.parametrize("undo", [True, False], ids=["external-undo", "disjoint"])
def test_settings_dialog_opens_maintenance_after_another_tab_saves(downstream, tmp_path, page: Page, undo):
    config = configured(tmp_path)
    config["settings"].update(late_warning_hours=24, history_days=30, auto_days=30)
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = edit_late_warning_during_save(page)
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.continue_()
    assert server.config()["settings"]["late_warning_hours"] == 37
    changes = {"late_warning_hours": 24} if undo else {}
    change_settings_elsewhere(page, server, auto_days=51, **changes)
    open_settings_link(page, "Maintenance")
    page.get_by_label("History Days").fill("45")
    with page.expect_response(lambda response: response.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    saved = server.config()["settings"]
    assert (answer.value.status, saved["late_warning_hours"], saved["auto_days"], saved["history_days"]) == (
        (409, 24, 51, 30) if undo else (200, 38, 51, 45)
    )


@pytest.mark.parametrize("failed, stay", [(False, False), (True, False), (True, True)])
def test_settings_dialog_ignores_a_save_from_before_a_restore(downstream, tmp_path, page: Page, failed, stay):
    server = visit(downstream, tmp_path, page, "settings/maintenance")
    backup = tmp_path / "backup.yaml"
    restored = configured(tmp_path)
    restored["settings"]["history_days"] = 10
    backup.write_text(server.web.backup_text(restored))
    held = hold_saves(page)
    history = page.get_by_label("History Days")
    history.fill("40")
    page.get_by_role("button", name="Save", exact=True).click()
    sent = held_one(page, held)
    response = sent.fetch()
    assert server.config()["settings"]["history_days"] == 40
    restore_from_maintenance(page, backup)
    expect(history).to_have_value("10")
    if not failed:
        history.fill("50")
    if not stay:
        settings_place(page, "Display")
    if failed:
        with page.expect_request_finished(lambda request: request == sent.request):
            sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
        main = page.get_by_role("main")
        expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Maintenance\b"))).not_to_contain_text(
            "Unsaved"
        )
        if stay:
            expect(history).to_have_value("10")
        expect(main).not_to_contain_text("DownStream is restarting")
        assert server.config()["settings"]["history_days"] == 10
        return
    answer_late(page, sent, response)
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 200
    assert server.config()["settings"]["history_days"] == 50


def test_settings_dialog_keeps_a_failure_while_loading(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = save_late_warning(page)
    page.get_by_label("Late Warning (hours)").fill("38")
    reads = []
    page.route("**/api/ui/config", lambda route: reads.append(route))
    settings_place(page, "Display")
    wait_until(lambda: page.evaluate("true") and reads)
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    page.unroute("**/api/ui/config")
    reads[0].continue_()
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Automation\b"))).to_contain_text("Unsaved")
    page.get_by_role("button", name="Close settings").click()
    dialog = page.locator("dialog.sheet[open]")
    expect(dialog).to_contain_text("DownStream is restarting")
    dialog.get_by_role("button", name="Save Changes").click()
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    assert server.config()["settings"]["late_warning_hours"] == 38


def reopen_saving_automation(downstream, tmp_path, page: Page, with_history):
    server = visit(downstream, tmp_path, page, "settings/maintenance" if with_history else "settings/automation")
    if with_history:
        page.get_by_label("History Days").fill("45")
        settings_place(page, "Automation")
    sent = edit_late_warning_during_save(page)
    settings_place(page, "Automation")
    expect(page.get_by_label("Late Warning (hours)")).to_have_value("38")
    return server, sent


@pytest.mark.parametrize(
    ("with_history", "where"),
    [(False, "section"), (True, "leave"), (False, "display"), (True, "display")],
)
def test_reopened_section_uses_its_own_save(downstream, tmp_path, page: Page, with_history, where):
    server, sent = reopen_saving_automation(downstream, tmp_path, page, with_history)
    expect(page.get_by_role("main")).not_to_contain_text("Changed elsewhere since you typed this")
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    assert server.config()["settings"]["late_warning_hours"] == 37
    if where == "display":
        settings_place(page, "Display")
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        if where == "section":
            page.get_by_role("button", name="Save", exact=True).click()
        else:
            save_on_leaving_settings(page)
    assert answer.value.status == 200
    assert server.config()["settings"]["late_warning_hours"] == 38
    if with_history and where != "section":
        assert server.config()["settings"]["history_days"] == 45


def test_leaving_settings_saves_beside_another_clients_change_to_a_different_field(downstream, tmp_path, page: Page):
    server, sent = reopen_saving_automation(downstream, tmp_path, page, with_history=True)
    settings_place(page, "Display")
    change_settings_elsewhere(page, server, sync_every_hours=9)
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 200
    settings = server.config()["settings"]
    assert {k: settings[k] for k in ("late_warning_hours", "history_days", "sync_every_hours")} == {
        "late_warning_hours": 38,
        "history_days": 45,
        "sync_every_hours": 9,
    }


def hold_reopened_settings_read(page: Page, section: str):
    reads = []
    page.route("**/api/ui/config", lambda route: reads.append(route), times=1)
    settings_place(page, section)
    _until_route(page, lambda: bool(reads))
    return reads[0]


@pytest.mark.parametrize("reply_pending", [False, True])
@pytest.mark.parametrize("other_client", [False, True])
def test_reopened_section_recognizes_its_own_save_during_load(
    downstream, tmp_path, page: Page, reply_pending, other_client
):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = edit_late_warning_during_save(page)
    main = page.get_by_role("main")
    read = hold_reopened_settings_read(page, "Automation")
    if reply_pending:
        reply = sent.fetch()
        assert reply.ok
    else:
        with page.expect_request_finished(lambda request: request == sent.request):
            sent.continue_()
    assert server.config()["settings"]["late_warning_hours"] == 37
    if other_client:
        change_settings_elsewhere(page, server, late_warning_hours=50)
    read.continue_()
    expect(main.get_by_label("Late Warning (hours)")).to_have_value("38")
    expect(on_screen(main, "Changed elsewhere since you typed this")).to_be_visible(visible=other_client)
    if reply_pending:
        answer_late(page, sent, reply)


@pytest.mark.parametrize("stale", [False, True], ids=["external-change", "stale-read"])
def test_reopened_scheduler_checks_for_changes_after_its_own_save(downstream, tmp_path, page: Page, stale):
    server = visit(downstream, tmp_path, page, "settings/scheduler")
    label = "Check Every (days, 0 for off)"
    sent = edit_again_while_saving(page, label, "4", "5")
    open_settings_link(page, "Display")
    read = hold_reopened_settings_read(page, "Scheduler")
    before = read.fetch() if stale else None
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.continue_()
    assert server.config()["settings"]["upgrade_check_days"] == 4
    if before:
        read.fulfill(response=before)
    else:
        change_settings_elsewhere(page, server, upgrade_check_days=6, sync_every_hours=9)
        read.continue_()
    main = page.get_by_role("main")
    expect(main.get_by_label(label)).to_have_value("5")
    expect(on_screen(main, "Changed elsewhere since you typed this")).to_be_visible(visible=not stale)
    if not stale:
        automation = settings_rail(page).get_by_role("link", name="Automation")
        expect(automation).to_have_attribute("aria-description", "Sync Every 9 Hours")


@pytest.mark.parametrize("save_section_first", [False, True])
def test_reopened_section_can_retry_a_failed_save_with_another_draft(
    downstream, tmp_path, page: Page, save_section_first
):
    server, sent = reopen_saving_automation(downstream, tmp_path, page, with_history=True)
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    expect(page.get_by_role("main")).to_contain_text("DownStream is restarting")
    if save_section_first:
        with page.expect_response(lambda r: r.request.method == "PUT") as answer:
            page.get_by_role("button", name="Save", exact=True).click()
        assert answer.value.status == 200
    save_on_leaving_settings(page)
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    assert server.config()["settings"]["late_warning_hours"] == 38
    assert server.config()["settings"]["history_days"] == 45


def test_another_section_can_retry_a_save_that_failed_while_loading(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = edit_late_warning_during_save(page)
    reads = []
    page.route("**/api/ui/config", lambda route: reads.append(route))
    settings_place(page, "Maintenance")
    wait_until(lambda: page.evaluate("true") and reads)
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    page.unroute("**/api/ui/config")
    reads[0].continue_()
    page.get_by_label("History Days").fill("45")
    save_on_leaving_settings(page)
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    assert server.config()["settings"]["late_warning_hours"] == 38
    assert server.config()["settings"]["history_days"] == 45


def change_settings_elsewhere(page: Page, server, **changes):
    settings = page.request.get(f"{server.url}/api/state").json()["config"]["settings"]
    assert save_config(page, server.url, {"settings": {**settings, **changes}}).ok


@pytest.mark.parametrize(
    "section, outcome",
    [
        ("Maintenance", "conflict"),
        ("Maintenance", "failed"),
        ("Maintenance", "changed"),
        ("Connections", "pending"),
        ("Connections", "completed"),
    ],
)
def test_an_unrelated_save_keeps_late_warning(downstream, tmp_path, page: Page, section, outcome):
    config = configured(tmp_path)
    config["settings"].update(late_warning_hours=24, history_days=30)
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = edit_late_warning_during_save(page)
    if outcome in ("completed", "changed"):
        with page.expect_request_finished(lambda r: r == sent.request):
            sent.continue_()
    if outcome == "changed":
        change_settings_elsewhere(page, server, late_warning_hours=50, history_days=40)
    if outcome == "conflict":
        change_settings_elsewhere(page, server, late_warning_hours=50)
    main = page.get_by_role("main")
    settings_place(page, section)
    if section == "Maintenance":
        expect(main.get_by_label("History Days")).to_have_value("40" if outcome == "changed" else "30")
    else:
        expect(main.get_by_role("button", name="Add Worker")).to_be_visible()
    if outcome == "conflict":
        sent.continue_()
        expect(main).to_contain_text("These settings were changed elsewhere")
    if outcome == "failed":
        sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
        expect(main).to_contain_text("DownStream is restarting")
    expected = {"changed": 50, "conflict": 50, "completed": 37}.get(outcome, 24)
    assert server.config()["settings"]["late_warning_hours"] == expected
    if section == "Maintenance":
        main.get_by_label("History Days").fill("45")
        save = main.get_by_role("button", name="Save", exact=True)
    else:
        main.get_by_role("button", name="Add Worker").click()
        dialog = page.get_by_role("dialog", name="Add Worker")
        dialog.get_by_label("Name").fill("us-worker")
        dialog.get_by_label("URL").fill("http://us-worker.test:8788")
        save = dialog.get_by_role("button", name="Save", exact=True)
    with page.expect_response(lambda r: r.request.method == "PUT" and r.request != sent.request) as answer:
        save.click()
    assert answer.value.status == 200
    assert server.config()["settings"]["late_warning_hours"] == expected
    if section == "Maintenance":
        assert server.config()["settings"]["history_days"] == 45
    else:
        assert server.config()["settings"]["workers"][0]["name"] == "us-worker"
    if outcome == "pending":
        sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    if outcome == "completed":
        expect(page.get_by_role("dialog", name="Add Worker")).to_be_hidden()
        with page.expect_response(lambda r: r.request.method == "PUT") as followup:
            save_on_leaving_settings(page)
        assert followup.value.status == 200
        assert server.config()["settings"]["late_warning_hours"] == 38
        assert server.config()["settings"]["workers"][0]["name"] == "us-worker"


def test_settings_dialog_refuses_mixed_edits_when_both_fields_changed_elsewhere(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = edit_late_warning_during_save(page)
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    change_settings_elsewhere(page, server, late_warning_hours=50, history_days=40)
    main = page.get_by_role("main")
    settings_place(page, "Maintenance")
    history = main.get_by_label("History Days")
    expect(history).to_have_value("40")
    history.fill("45")
    save_on_leaving_settings(page)
    expect(page.locator("dialog.sheet[open]")).to_contain_text("These settings were changed elsewhere")
    assert server.config()["settings"]["late_warning_hours"] == 50
    assert server.config()["settings"]["history_days"] == 40


def test_reopened_section_can_retype_the_failed_value(downstream, tmp_path, page: Page):
    server, sent = reopen_saving_automation(downstream, tmp_path, page, with_history=False)
    sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    expect(page.get_by_role("main")).to_contain_text("DownStream is restarting")
    page.get_by_label("Late Warning (hours)").fill("37")
    expect(page.get_by_role("button", name="Save", exact=True)).to_be_enabled()
    save_on_leaving_settings(page)
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    assert server.config()["settings"]["late_warning_hours"] == 37


@pytest.mark.parametrize("other", [50, 24])
def test_reopened_section_warns_when_another_tab_changed_the_saved_field(downstream, tmp_path, page: Page, other):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = edit_late_warning_during_save(page)
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    change_settings_elsewhere(page, server, late_warning_hours=other, sync_every_hours=9)
    main = page.get_by_role("main")
    settings_place(page, "Automation")
    expect(main.get_by_label("Late Warning (hours)")).to_have_value("38")
    expect(main.get_by_label("Sync Every (hours)")).to_have_value("9")
    expect(on_screen(main, "Changed elsewhere since you typed this")).to_be_visible()
    assert server.config()["settings"]["late_warning_hours"] == other


def edit_sync_during_save(downstream, tmp_path, page: Page):
    config = configured(tmp_path)
    config["settings"]["sync_every_hours"] = 4
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = save_late_warning(page)
    page.get_by_label("Sync Every (hours)").fill("7")
    open_settings_link(page, "Display")
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Automation\b"))).to_contain_text("Unsaved")
    return server, sent


@pytest.mark.parametrize("other", [50, 24])
@pytest.mark.parametrize("changed_again", [False, True])
def test_reopened_section_saves_against_the_value_shown(downstream, tmp_path, page: Page, changed_again, other):
    server, sent = edit_sync_during_save(downstream, tmp_path, page)
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    change_settings_elsewhere(page, server, late_warning_hours=other)
    main = page.get_by_role("main")
    settings_place(page, "Automation")
    expect(main.get_by_label("Late Warning (hours)")).to_have_value(str(other))
    main.get_by_label("Late Warning (hours)").fill("38")
    if changed_again:
        change_settings_elsewhere(page, server, late_warning_hours=37)
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        main.get_by_role("button", name="Save", exact=True).click()
    assert answer.value.status == (409 if changed_again else 200)
    if changed_again:
        expect(main).to_contain_text("These settings were changed elsewhere")
    settings = server.config()["settings"]
    assert settings["late_warning_hours"] == (37 if changed_again else 38)
    assert settings["sync_every_hours"] == (4 if changed_again else 7)


def test_settings_dialog_does_not_report_an_undo_that_the_server_would_skip(downstream, tmp_path, page: Page):
    config = configured(tmp_path)
    config["settings"].update(late_warning_hours=24, sync_every_hours=4)
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = save_late_warning(page)
    page.get_by_label("Late Warning (hours)").fill("24")
    page.get_by_label("Sync Every (hours)").fill("7")
    settings_place(page, "Display")
    change_settings_elsewhere(page, server, sync_every_hours=7)
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    assert server.config()["settings"]["late_warning_hours"] == 37
    save_on_leaving_settings(page)
    expect(page.locator("dialog.sheet[open]")).to_contain_text("These settings were changed elsewhere")
    assert server.config()["settings"]["sync_every_hours"] == 7


def test_settings_dialog_keeps_the_original_base_when_another_tab_saved_the_same_value(
    downstream, tmp_path, page: Page
):
    server, sent = edit_sync_during_save(downstream, tmp_path, page)
    change_settings_elsewhere(page, server, sync_every_hours=7)
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    assert server.config()["settings"]["sync_every_hours"] == 7
    change_settings_elsewhere(page, server, sync_every_hours=9)
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 409
    expect(page.locator("dialog.sheet[open]")).to_contain_text("These settings were changed elsewhere")
    assert server.config()["settings"]["sync_every_hours"] == 9


@pytest.mark.parametrize("where", ["section", "leave", "worker"])
def test_undo_after_a_followup_save(downstream, tmp_path, page: Page, where):
    main = page.get_by_role("main")
    save = main.get_by_role("button", name="Save", exact=True)
    if where == "worker":
        config = configured(tmp_path)
        config["series"] = {}
        config["settings"]["workers"] = [{"name": "eu-worker", "url": "http://eu-worker.test:8788", "enabled": True}]
        server = visit(downstream, tmp_path, page, "settings/connections", config)
        held = hold_saves(page)
        main.get_by_label("Cache Folder").fill("/srv/cache-1")
        save.click()
        sent = held_one(page, held)
        route = main.get_by_role("region", name="Service Routing").get_by_label("Apple TV+")
        route.select_option("eu-worker")
        settings_place(page, "Display")
    else:
        server, sent = edit_sync_during_save(downstream, tmp_path, page)
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    section = "Connections" if where == "worker" else "Automation"
    settings_place(page, section)
    save.click()
    expect(save).to_be_disabled()
    if where == "worker":
        assert server.config()["service_defaults"]["ATVP"]["worker"] == "eu-worker"
        route.select_option("")
    else:
        assert server.config()["settings"]["sync_every_hours"] == 7
        main.get_by_label("Sync Every (hours)").fill("4")
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        if where == "section":
            save.click()
        else:
            save_on_leaving_settings(page)
    assert answer.value.status == 200
    if where == "worker":
        assert not server.config().get("service_defaults", {}).get("ATVP", {}).get("worker")
    else:
        assert server.config()["settings"]["sync_every_hours"] == 4


def open_settings_link(page: Page, name: str):
    with page.expect_response(lambda r: r.request.method == "GET" and r.url.endswith("/api/ui/config")) as read:
        settings_place(page, name)
    return read.value.json()["config"]["versions"]


@pytest.mark.parametrize(
    ("sent_sync", "with_sync", "other"),
    [
        (4, False, "none"),
        (4, True, "undo"),
        (6, True, "undo"),
        (4, False, "undo_then_update"),
        (6, True, "undo_then_update"),
    ],
)
def test_reopened_section_starts_a_new_edit_while_saving(downstream, tmp_path, page: Page, sent_sync, with_sync, other):
    config = configured(tmp_path)
    config["settings"].update(late_warning_hours=24, sync_every_hours=4)
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sync = page.get_by_label("Sync Every (hours)")
    sync.fill(str(sent_sync))
    sent = save_late_warning(page)
    reply = sent.fetch() if other != "none" else None
    if with_sync:
        sync.fill("7")
    if reply:
        assert reply.ok and server.config()["settings"]["late_warning_hours"] == 37
        change_settings_elsewhere(page, server, late_warning_hours=24, sync_every_hours=4)
    main = page.get_by_role("main")
    open_settings_link(page, "Display")
    observed = open_settings_link(page, "Automation")
    if other == "none":
        assert observed["settings"] == sent.request.post_data_json["base"]["settings"]
    else:
        assert observed["settings"] != sent.request.post_data_json["base"]["settings"]
    late = page.get_by_label("Late Warning (hours)")
    expect(late).to_have_value("24")
    expect(sync).to_have_value("7" if with_sync else "4")
    late.fill("38")
    if other == "undo_then_update":
        change_settings_elsewhere(page, server, late_warning_hours=37, sync_every_hours=sent_sync)
    if reply:
        answer_late(page, sent, reply)
    else:
        with page.expect_request_finished(lambda r: r == sent.request):
            sent.continue_()
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        page.get_by_role("button", name="Save", exact=True).click()
    settings = server.config()["settings"]
    if other == "undo":
        assert answer.value.status == 200
        assert settings["late_warning_hours"] == 38
        assert settings["sync_every_hours"] == (7 if with_sync else 4)
    else:
        assert answer.value.status == 409
        expect(main).to_contain_text("These settings were changed elsewhere since this page was loaded.")
        assert settings["late_warning_hours"] == 37
        assert settings["sync_every_hours"] == sent_sync


def test_settings_dialog_allows_undoing_a_later_maintenance_save(downstream, tmp_path, page: Page):
    config = configured(tmp_path)
    config["settings"].update(history_days=30, debug=False)
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = edit_late_warning_during_save(page)
    with page.expect_response(lambda r: r.request == sent.request):
        sent.continue_()
    main = page.get_by_role("main")
    settings_place(page, "Maintenance")
    for days, debug in [(45, True), (30, False)]:
        main.get_by_label("History Days").fill(str(days))
        main.get_by_label("Debug Mode").set_checked(debug)
        with page.expect_response(lambda r: r.request.method == "PUT") as answer:
            main.get_by_role("button", name="Save", exact=True).click()
        assert answer.value.status == 200
        expect(main.get_by_role("button", name="Save", exact=True)).to_be_disabled()
        settings = server.config()["settings"]
        assert settings["history_days"] == days
        assert settings["debug"] is debug


@pytest.mark.parametrize(
    ("draft", "changed_again"),
    [("none", False), ("none", True), ("sync", False), ("worker", True)],
)
def test_delayed_save_uses_the_later_automation_read(downstream, tmp_path, page: Page, draft, changed_again):
    config = configured(tmp_path)
    config["settings"].update(late_warning_hours=24, sync_every_hours=4)
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    sent = save_late_warning(page)
    reply = sent.fetch()
    assert reply.ok and server.config()["settings"]["late_warning_hours"] == 37
    main = page.get_by_role("main")
    if draft == "sync":
        main.get_by_label("Sync Every (hours)").fill("7")
    if draft == "worker":
        settings_place(page, "Connections")
        main.get_by_role("button", name="Add Worker").click()
        dialog = page.get_by_role("dialog", name="Add Worker")
        dialog.get_by_label("Name").fill("new-worker")
        dialog.get_by_label("URL").fill("http://new-worker.test:8788")
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(dialog).to_be_hidden()
        assert server.config()["settings"]["workers"][0]["name"] == "new-worker"
    open_settings_link(page, "Display")
    change_settings_elsewhere(page, server, late_warning_hours=24, auto_days=51)
    observed = open_settings_link(page, "Automation")
    expect(main.get_by_label("Auto-Download Window (days)")).to_have_value("51")
    late = main.get_by_label("Late Warning (hours)")
    expect(late).to_have_value("24")
    late.fill("38")
    if changed_again:
        change_settings_elsewhere(page, server, late_warning_hours=37)
    answer_late(page, sent, reply)
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        main.get_by_role("button", name="Save", exact=True).click()
    assert answer.value.request.post_data_json["base"]["settings"] == observed["settings"]
    assert answer.value.status == (409 if changed_again else 200)
    if changed_again:
        expect(main).to_contain_text("These settings were changed elsewhere")
    settings = server.config()["settings"]
    assert settings["late_warning_hours"] == (37 if changed_again else 38)
    assert settings["sync_every_hours"] == (7 if draft == "sync" and not changed_again else 4)


def worker_settings(downstream, tmp_path, page: Page):
    config = configured(tmp_path)
    config["series"] = {}
    config["settings"]["workers"] = [
        {"name": name, "url": f"http://{name}.test:8788", "enabled": True} for name in ("east", "west", "north")
    ]
    config["service_defaults"] = {"ATVP": {"worker": "east"}}
    server = visit(downstream, tmp_path, page, "settings/connections", config)
    route = page.get_by_role("region", name="Service Routing").get_by_label("Apple TV+")
    expect(route).to_have_value("east")
    return server, route


@pytest.mark.parametrize("changed_again", [False, True])
def test_delayed_save_uses_the_later_worker_read(downstream, tmp_path, page: Page, changed_again):
    server, route = worker_settings(downstream, tmp_path, page)
    held = hold_saves(page)
    route.select_option("west")
    save = page.get_by_role("button", name="Save", exact=True)
    save.click()
    sent = held_one(page, held)
    reply = sent.fetch()
    assert reply.ok and server.config()["service_defaults"]["ATVP"]["worker"] == "west"
    page.get_by_label("Cache Folder").fill("/srv/cache-new")
    main = page.get_by_role("main")
    open_settings_link(page, "Display")
    routes = {"ATVP": {"worker": "east"}, "DSNP": {"worker": "north"}}
    assert save_config(page, server.url, {"service_defaults": routes}).ok
    observed = open_settings_link(page, "Connections")
    assert observed["service_defaults"] != reply.json()["versions"]["service_defaults"]
    expect(route).to_have_value("east")
    route.select_option("north")
    if changed_again:
        routes["ATVP"]["worker"] = "west"
        assert save_config(page, server.url, {"service_defaults": routes}).ok
    answer_late(page, sent, reply)
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save.click()
    assert answer.value.request.post_data_json["base"]["service_defaults"] == observed["service_defaults"]
    assert answer.value.status == (409 if changed_again else 200)
    if changed_again:
        expect(main).to_contain_text("These settings were changed elsewhere")
    assert server.config()["service_defaults"]["ATVP"]["worker"] == ("west" if changed_again else "north")


def test_reopened_section_warns_about_a_moved_worker_route(downstream, tmp_path, page: Page):
    server, route = worker_settings(downstream, tmp_path, page)
    route.select_option("north")
    routing = page.get_by_role("region", name="Service Routing")
    open_settings_link(page, "Display")
    assert save_config(page, server.url, {"service_defaults": {"ATVP": {"worker": "west"}}}).ok
    observed = open_settings_link(page, "Connections")
    expect(route).to_have_value("north")
    expect(on_screen(routing, "Changed elsewhere since you typed this")).to_be_visible()
    open_settings_link(page, "Display")
    reopened = open_settings_link(page, "Connections")
    assert reopened["service_defaults"] == observed["service_defaults"]
    expect(route).to_have_value("north")
    expect(on_screen(routing, "Changed elsewhere since you typed this")).to_be_visible()
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 409
    assert server.config()["service_defaults"]["ATVP"]["worker"] == "west"


def test_reopened_connections_keeps_the_later_route_after_a_stale_read(downstream, tmp_path, page: Page):
    server, route = worker_settings(downstream, tmp_path, page)
    change_settings_elsewhere(page, server, sync_every_hours=4)
    page.reload()
    expect(route).to_have_value("east")
    held = hold_saves(page)
    route.select_option("west")
    save = page.get_by_role("button", name="Save", exact=True)
    save.click()
    sent = held_one(page, held)
    route.select_option("north")
    open_settings_link(page, "Display")
    read = hold_reopened_settings_read(page, "Connections")
    before = read.fetch()
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.continue_()
    assert server.config()["service_defaults"]["ATVP"]["worker"] == "west"
    assert before.json()["config"]["versions"]["settings"] == sent.request.response().json()["versions"]["settings"]
    read.fulfill(response=before)
    expect(route).to_have_value("north")
    routing = page.get_by_role("region", name="Service Routing")
    expect(on_screen(routing, "Changed elsewhere since you typed this")).to_have_count(0)
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save.click()
    assert answer.value.status == 200
    assert server.config()["service_defaults"]["ATVP"]["worker"] == "north"


def test_reopened_section_warns_when_another_client_undoes_a_saved_route(downstream, tmp_path, page: Page):
    server, route = worker_settings(downstream, tmp_path, page)
    held = hold_saves(page)
    route.select_option("west")
    page.get_by_role("button", name="Save", exact=True).click()
    sent = held_one(page, held)
    route.select_option("north")
    open_settings_link(page, "Display")
    with page.expect_request_finished(lambda request: request == sent.request):
        sent.continue_()
    assert server.config()["service_defaults"]["ATVP"]["worker"] == "west"
    assert save_config(page, server.url, {"service_defaults": {"ATVP": {"worker": "east"}}}).ok
    open_settings_link(page, "Connections")
    expect(route).to_have_value("north")
    routing = page.get_by_role("region", name="Service Routing")
    expect(on_screen(routing, "Changed elsewhere since you typed this")).to_be_visible()


@pytest.mark.parametrize("edit_again", [False, True])
def test_independent_maintenance_save_preserves_failed_automation(downstream, tmp_path, page: Page, edit_again):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = save_late_warning(page)
    if edit_again:
        page.get_by_label("Late Warning (hours)").fill("38")
    settings_place(page, "Maintenance")
    held = hold_saves(page)
    main = page.get_by_role("main")
    main.get_by_label("History Days").fill("45")
    save = main.get_by_role("button", name="Save", exact=True)
    with page.expect_request(lambda r: r.method == "PUT", timeout=4000):
        save.click()
    history = held_one(page, held)
    sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    expect(main).to_contain_text("DownStream is restarting")
    history.continue_()
    expect(save).to_be_disabled()
    assert server.config()["settings"]["history_days"] == 45
    settings_place(page, "Display")
    automation = settings_rail(page).get_by_role("link", name=re.compile(r"^Automation\b"))
    expect(automation).to_contain_text("Unsaved")
    automation.click()
    expect(main.get_by_label("Late Warning (hours)")).to_have_value("38" if edit_again else "37")


def queue_late_warning_undo(downstream, tmp_path, page: Page, queued: str):
    config = configured(tmp_path)
    config["settings"]["late_warning_hours"] = 24
    server = visit(downstream, tmp_path, page, "settings/automation", config)
    first = edit_again_while_saving(page, "Late Warning (hours)", "37", queued)
    open_settings_link(page, "Display")
    open_settings_link(page, "Automation")
    late = page.get_by_label("Late Warning (hours)")
    expect(late).to_have_value(queued)
    held = hold_saves(page)
    page.get_by_role("button", name="Save", exact=True).click()
    if queued != "24":
        late.fill("24")
    return server, first, held


def fail_queued_save(page: Page, server, first, held, queued: str):
    assert not held
    with page.expect_request_finished(lambda r: r == first.request):
        first.continue_()
    second = held_one(page, held)
    version = first.request.response().json()["versions"]["settings"]
    assert second.request.post_data_json["base"]["settings"] == version
    assert second.request.post_data_json["settings"]["late_warning_hours"] == int(queued)
    assert server.config()["settings"]["late_warning_hours"] == 37
    with page.expect_request_finished(lambda r: r == second.request):
        second.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    return version


@pytest.mark.parametrize("changed_elsewhere", [False, True])
@pytest.mark.parametrize("queued", ["24", "39"])
def test_reopened_section_retries_a_queued_undo_after_leaving(
    downstream, tmp_path, page: Page, changed_elsewhere, queued
):
    server, first, held = queue_late_warning_undo(downstream, tmp_path, page, queued)
    open_settings_link(page, "Display")
    version = fail_queued_save(page, server, first, held, queued)
    if changed_elsewhere:
        change_settings_elsewhere(page, server, late_warning_hours=50)
    page.get_by_role("button", name="Close settings").click()
    dialog = page.locator("dialog.sheet[open]")
    expect(dialog).to_contain_text("DownStream is restarting")
    with page.expect_response(lambda r: r.request.method == "PUT") as retry:
        dialog.get_by_role("button", name="Save Changes").click()
    assert (retry.value.status, server.config()["settings"]["late_warning_hours"]) == (
        (409, 50) if changed_elsewhere else (200, 24)
    )
    assert retry.value.request.post_data_json["base"]["settings"] == version
    if changed_elsewhere:
        expect(dialog).to_contain_text("These settings were changed elsewhere")


@pytest.mark.parametrize("closed", [False, True])
def test_queued_undo_survives_a_failure_outside_automation(downstream, tmp_path, page: Page, closed):
    server, first, held = queue_late_warning_undo(downstream, tmp_path, page, "24")
    if closed:
        page.get_by_role("button", name="Close settings").click()
        expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    else:
        settings_place(page, "Maintenance")
        page.get_by_label("History Days").fill("45")
    version = fail_queued_save(page, server, first, held, "24")
    if closed:
        page.get_by_role("navigation", name="DownStream").get_by_role("link", name="Settings").click()
    else:
        expect(page.get_by_role("main")).to_contain_text("DownStream is restarting")
    expect(settings_rail(page).get_by_role("link", name="Automation")).to_contain_text("Unsaved")
    with page.expect_response(lambda r: r.request.method == "PUT") as retry:
        save_on_leaving_settings(page)
    assert retry.value.request.post_data_json["base"]["settings"] == version
    assert retry.value.status == 200
    assert server.config()["settings"]["late_warning_hours"] == 24
    if not closed:
        assert server.config()["settings"]["history_days"] == 45


@pytest.mark.parametrize("with_history", [False, True])
@pytest.mark.parametrize("changed_again", [False, True])
def test_reopened_section_retries_from_the_failed_requests_version(
    downstream, tmp_path, page: Page, with_history, changed_again
):
    server, first = reopen_saving_automation(downstream, tmp_path, page, with_history)
    with page.expect_request_finished(lambda r: r == first.request):
        first.continue_()
    held = hold_saves(page)
    late = page.get_by_label("Late Warning (hours)")
    late.fill("39")
    page.get_by_role("button", name="Save", exact=True).click()
    second = held_one(page, held)
    late.fill("40")
    settings_place(page, "Display")
    with page.expect_request_finished(lambda r: r == second.request):
        second.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    if changed_again:
        change_settings_elsewhere(page, server, late_warning_hours=24)
    page.get_by_role("button", name="Close settings").click()
    dialog = page.locator("dialog.sheet[open]")
    expect(dialog).to_contain_text("DownStream is restarting")
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        dialog.get_by_role("button", name="Save Changes").click()
    assert answer.value.request.post_data_json["base"]["settings"] == second.request.post_data_json["base"]["settings"]
    assert answer.value.status == (409 if changed_again else 200)
    if changed_again:
        expect(dialog).to_contain_text("These settings were changed elsewhere")
    assert server.config()["settings"]["late_warning_hours"] == (24 if changed_again else 40)


def test_a_draft_typed_over_a_value_changed_elsewhere_says_so(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")
    downloader = page.get_by_role("region", name="Downloader")
    cache = downloader.get_by_label("Cache Folder")
    cache.fill("/srv/cache-1")
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b"))).to_contain_text("Unsaved")
    settings = page.request.get(f"{server.url}/api/state").json()["config"]["settings"]
    assert save_config(page, server.url, {"settings": {**settings, "cache_dir": "/srv/elsewhere"}}).ok  # another tab
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()
    expect(cache).to_have_value("/srv/cache-1")
    expect(on_screen(downloader, "Changed elsewhere since you typed this")).to_be_visible()
    expect(cache).to_have_attribute("aria-invalid", "true")


def test_a_leave_prompt_save_on_its_way_is_answered_before_another_prompt(downstream, tmp_path, page: Page):
    held = hold_saves(page)
    server = visit(downstream, tmp_path, page, "settings/connections")
    page.get_by_role("region", name="Downloader").get_by_label("Cache Folder").fill("/srv/cache-1")
    page.evaluate("location.hash = '#/series'")
    page.locator("dialog.sheet[open]").get_by_role("button", name="Save Changes").click()
    sent = held_one(page, held)
    page.evaluate(
        "location.hash = '#/downloads'"
    )  # a second place asked for while the first prompt's save is on its way
    page.wait_for_timeout(200)
    expect(page.locator("dialog.sheet[open]")).to_have_count(1)
    sent.continue_()
    expect(page.get_by_role("heading", name="Downloads", exact=True)).to_be_visible()
    expect(page.locator("dialog.sheet[open]")).to_have_count(0)
    assert server.config()["settings"]["cache_dir"] == "/srv/cache-1"
    assert not page.evaluate(UNLOADING)


def test_service_routing_and_worker_saves_keep_the_draft(downstream, tmp_path, page: Page):
    config = configured(tmp_path)
    config["settings"]["workers"] = [{"name": "eu-worker", "url": "http://eu-worker.test:8788", "enabled": True}]
    server = visit(downstream, tmp_path, page, "settings/connections", config)
    cache = page.get_by_role("region", name="Downloader").get_by_label("Cache Folder")
    route = page.get_by_role("region", name="Service Routing").get_by_label("Apple TV+")
    route.select_option("eu-worker")
    expect(page.locator("#set-wk-svc")).to_have_attribute("data-edited", "")
    expect(page.get_by_role("button", name="Save")).to_be_enabled()
    cache.fill("/srv/cache-1")
    page.get_by_role("region", name="Workers").get_by_role("button", name="Add Worker").click()
    sheet = page.get_by_role("dialog", name="Add Worker")
    sheet.get_by_label("Name").fill("us-worker")
    sheet.get_by_label("URL").fill("http://us-worker.test:8788")
    sheet.get_by_role("button", name="Save").click()
    expect(sheet).to_have_count(0)
    expect(
        page.get_by_role("region", name="Workers").get_by_role("button", name=re.compile("us-worker"))
    ).to_be_visible()
    expect(cache).to_have_value("/srv/cache-1")
    expect(route).to_have_value("eu-worker")
    elsewhere_in_settings(page)
    expect(route).to_have_value("eu-worker")
    page.evaluate("location.hash = '#/series'")
    page.locator("dialog.sheet[open]").get_by_role("button", name="Save Changes").click()
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    assert server.config()["service_defaults"]["ATVP"]["worker"] == "eu-worker"
    assert server.config()["settings"]["cache_dir"] == "/srv/cache-1"


def saving_then_back(page: Page):
    """Settings saving the Cache Folder typed, left for another of its places and open again before the save is answered."""
    held = hold_saves(page)
    cache = page.get_by_role("region", name="Downloader").get_by_label("Cache Folder")
    cache.fill("/srv/cache-1")
    page.get_by_role("button", name="Save").click()
    sent = held_one(page, held)
    elsewhere_in_settings(page)
    expect(cache).to_have_value("")  # drawn again from what is saved: the save on its way is not answered yet
    return cache, sent


def test_a_save_refused_once_settings_is_open_again_comes_back_into_its_form(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")
    cache, sent = saving_then_back(page)
    sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    expect(cache).to_have_value("/srv/cache-1")
    expect(on_screen(page, "DownStream is restarting")).to_be_visible()
    expect(page.locator("#set-downloader")).to_have_attribute("data-edited", "")
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"].get("cache_dir") == "/srv/cache-1")


def test_a_save_refused_after_signing_out_is_not_kept(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings/connections")
    cache, sent = saving_then_back(page)
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Account\b")).click()
    sign_out_from_account(page)
    expect(page.get_by_role("button", name="Sign In")).to_be_visible()
    sent.fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
    page.wait_for_timeout(200)
    assert not page.evaluate(UNLOADING)
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign In").click()
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()
    expect(cache).to_have_value("")
    expect(page.get_by_role("button", name="Save")).to_be_disabled()


def test_places_change_after_a_leave_prompt_save_found_the_session_over(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings/connections")
    cache = page.get_by_role("region", name="Downloader").get_by_label("Cache Folder")
    cache.fill("/srv/cache-1")
    page.route(
        re.compile(r"/api/ui/config$"),
        lambda route: route.fulfill(status=401) if route.request.method == "PUT" else route.fallback(),
    )
    page.evaluate("location.hash = '#/series'")
    page.locator("dialog.sheet[open]").get_by_role("button", name="Save Changes").click()
    expect(page.get_by_role("button", name="Sign In")).to_be_visible()
    page.unroute(re.compile(r"/api/ui/config$"))
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign In").click()
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name=re.compile(r"^Settings\b")).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()
    expect(cache).to_have_value("")
    page.evaluate("location.hash = '#/series'")
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()


DRAWN_BEFORE = "document.querySelector('main').dataset.before = ''"  # a mark the screen loses when drawn again


def test_series_settings_show_the_saved_time_once_settings_was_visited(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")
    expect(page.get_by_role("region", name="Downloader").get_by_label("Cache Folder")).to_be_visible()
    page.evaluate("location.hash = '#/series/900001'")
    services = page.get_by_role("region", name="Available Services")
    expect(services).to_contain_text("Not Checked Yet")
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog", name="Harbor Lights Settings")
    schedule = sheet.get_by_text("Release Schedule", exact=True)
    release_time = sheet.get_by_label("Release Time", exact=True)
    schedule.click()
    release_time.fill("23:30")
    page.evaluate(DRAWN_BEFORE)
    sheet.get_by_role("button", name="Save").click()
    expect(sheet).to_have_count(0)
    expect(services).to_contain_text("Season 1 · 1080p")
    expect(page.locator("main[data-before]")).to_be_visible()
    assert server.config()["series"][900001]["release_time"] == "23:30"
    series_action(page, "Series Settings").click()
    schedule.click()
    expect(release_time).to_have_value("23:30")
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()


def test_back_to_settings_before_the_next_screen_is_drawn_draws_settings_again(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")
    cache = page.get_by_role("region", name="Downloader").get_by_label("Cache Folder")
    cache.fill("/srv/cache-1")
    # the next change of screen is left before its transition draws it: Back comes first
    page.evaluate(
        "() => { document.startViewTransition = update => { if (window.late) window.late = false; else update(); }; }"
    )
    page.evaluate(f"window.late = true; {DRAWN_BEFORE}")
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    page.wait_for_function("() => !window.late")
    page.evaluate("history.back()")
    expect(page.locator("main[data-before]")).to_have_count(0)
    expect(cache).to_have_value("/srv/cache-1")
    cache.fill("/srv/cache-2")
    page.evaluate("location.hash = '#/series'")
    page.locator("dialog.sheet[open]").get_by_role("button", name="Save Changes").click()
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    assert server.config()["settings"]["cache_dir"] == "/srv/cache-2"


def test_a_worker_renamed_or_removed_takes_its_routing_choice_with_it(downstream, tmp_path, page: Page):
    config = configured(tmp_path)
    config["settings"]["workers"] = [
        {"name": name, "url": f"http://{name}.test:8788", "enabled": True} for name in ("eu-worker", "us-worker")
    ]
    server = visit(downstream, tmp_path, page, "settings/connections", config)
    route = page.get_by_role("region", name="Service Routing").get_by_label("Apple TV+")
    workers, sheet = page.get_by_role("region", name="Workers"), page.locator("dialog.sheet[open]")
    route.select_option("eu-worker")
    workers.get_by_role("button", name=re.compile("eu-worker")).click()
    sheet.get_by_label("Name").fill("de-worker")
    sheet.get_by_role("button", name="Save").click()
    expect(sheet).to_have_count(0)
    expect(route).to_have_value("de-worker")
    workers.get_by_role("button", name=re.compile("de-worker")).click()
    sheet.get_by_role("button", name="Remove Worker").click()
    page.get_by_role("alertdialog").get_by_role("button", name="Remove").click()
    expect(sheet).to_have_count(0)
    expect(route).to_have_value("")
    page.get_by_role("region", name="Downloader").get_by_label("Cache Folder").fill("/srv/cache-1")
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"].get("cache_dir") == "/srv/cache-1")
    assert not server.config().get("service_defaults", {}).get("ATVP", {}).get("worker")


def test_service_hints_arriving_before_typing_keep_download_options_focused(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings/options")
    per_service = page.get_by_role("region", name="Per-Service Options")
    service = per_service.get_by_label(re.compile(r"Download Options$"))
    held = []
    page.route("**/api/profiles/ATVP", lambda route: held.append(route))
    with page.expect_request("**/api/profiles/ATVP"):
        per_service.get_by_label("Service", exact=True).select_option("ATVP")
    service.focus()
    held[0].fulfill(json={"profiles": ["Cinema"]})
    expect(per_service.get_by_text("Profiles: Cinema")).to_be_visible()
    expect(service).to_be_focused()
    page.keyboard.insert_text("--quality 2160")
    expect(service).to_have_value("--quality 2160")
    expect(page.get_by_role("button", name="Save")).to_be_enabled()


def test_options_saved_with_an_edit_on_its_way_show_defaults_another_tab_saved(downstream, tmp_path, page: Page):
    held = hold_saves(page)
    server = visit(downstream, tmp_path, page, "settings/options")
    defaults = page.get_by_role("region", name="Global Defaults").get_by_label(re.compile(r"^Download Options"))
    per_service = page.get_by_role("region", name="Per-Service Options")
    per_service.get_by_label("Service", exact=True).select_option("ATVP")
    service = per_service.get_by_label(re.compile(r"Download Options$"))
    service.fill("--quality 2160")
    page.get_by_role("button", name="Save").click()
    sent = held_one(page, held)
    assert save_config(page, server.url, {"defaults": {"--quality": "480"}}).ok  # another tab
    service.fill("--quality 1440")  # while the save is on its way
    sent.continue_()
    expect(defaults).to_have_value("--quality 480")
    expect(service).to_have_value("--quality 1440")
    expect(service).to_be_focused()
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["service_defaults"]["ATVP"]["options"] == {"--quality": "1440"})
    assert server.config()["defaults"] == {"--quality": "480"}


def test_settings_open_while_sonarr_is_down(downstream, tmp_path, page: Page):
    page.set_viewport_size({"width": 1280, "height": 480})
    page.route(
        re.compile(r"/api/state$"),
        lambda route: route.fulfill(status=502, content_type="text/plain", body="Sonarr is unreachable"),
    )
    server = visit(downstream, tmp_path, page, "settings/connections")
    expect(page.get_by_role("region", name="Sonarr").get_by_label("URL")).to_have_value(SONARR_URL)
    expect(page.get_by_role("region", name="Downloader")).to_be_visible()
    radarr = page.get_by_role("region", name="Radarr")
    radarr.get_by_label("URL").fill(RADARR_URL)
    radarr.get_by_label("API Key").fill(RADARR_KEY)
    save = page.get_by_role("button", name="Save", exact=True)
    save.click()
    expect(save).to_be_disabled()
    wait_until(lambda: server.config()["settings"].get("radarr_url") == RADARR_URL)
    nav = page.get_by_role("navigation", name="DownStream")
    expect(nav.get_by_role("link", name="Settings")).to_be_in_viewport(ratio=1)


def test_an_edit_takes_back_what_a_test_said(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings/connections")
    sonarr = page.get_by_role("region", name="Sonarr")
    sonarr.get_by_role("button", name="Test Sonarr").click()
    expect(sonarr.get_by_text("Connected · 5.0.0")).to_be_visible()
    sonarr.get_by_label("URL").fill("http://sonarr.elsewhere.test:8989")
    expect(sonarr.get_by_text("Connected")).to_have_count(0)


def test_testing_downloader_in_each_mode(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings/connections")
    downloader = page.get_by_role("region", name="Downloader")
    downloader.get_by_role("button", name="Test Downloader").click()
    expect(downloader.get_by_text("Connected · 2 services")).to_be_visible()
    downloader.get_by_label("Command").fill("/opt/downloader/bin/downloader")
    with page.expect_request(re.compile(r"/api/downloader/test$")) as asked:
        downloader.get_by_role("button", name="Test Downloader").click()
    tested = asked.value.post_data_json
    assert (tested["downloader_mode"], tested["downloader_command"]) == (
        "local",
        "/opt/downloader/bin/downloader",
    )
    expect(downloader.get_by_text("Connected · 2 services")).to_be_visible()


def test_a_password_sheet_waits_for_its_password(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/account")
    sheet = page.locator("dialog.sheet[open]")
    for part, row, action, fields in (
        ("account", "^Password", "Save", ("Current Password", "New Password")),
        ("account", "^New API Key", "Create", ("Password",)),
        ("maintenance", "^Download Backup", "Download", ("Password",)),
    ):
        page.goto(f"{server.url}/#/settings/{part}")
        page.get_by_role("button", name=re.compile(row)).click()
        for name in fields:
            expect(sheet.get_by_role("button", name=action)).to_have_attribute(
                "aria-disabled", "true"
            )  # each try counts toward the lockout
            sheet.get_by_label(name).fill("x")
        expect(sheet.get_by_role("button", name=action)).not_to_have_attribute("aria-disabled", "true")
        sheet.get_by_role("button", name="Cancel").click()
        expect(sheet).to_be_hidden()


def test_a_changed_account_shows_before_the_session_is_read_again(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/account")
    expect(page.get_by_role("region", name="Account")).to_be_visible()
    page.route(
        re.compile(r"/api/session$"),
        lambda route: route.fulfill(status=503, content_type="text/plain", body="DownStream is restarting"),
    )
    page.get_by_role("button", name="New API Key").click()
    sheet = page.locator("dialog.sheet[open]")
    sheet.get_by_label("Password").fill(PASSWORD)
    sheet.get_by_role("button", name="Create").click()
    expect(sheet.get_by_role("textbox")).to_have_value(API_KEY)  # the key, shown once, whatever follows
    sheet.get_by_role("button", name="Done").click()
    expect(page.get_by_role("main").get_by_role("alert")).to_have_text("DownStream is restarting")
    page.get_by_role("button", name=re.compile("^Password")).click()
    sheet.get_by_label("Current Password").fill(PASSWORD)
    sheet.get_by_label("New Password").fill("a-new-beta-password")
    sheet.get_by_role("button", name="Save").click()
    expect(sheet).to_be_hidden()  # changed: the sheet's work is done
    assert server.web.password_ok("a-new-beta-password", server.config()["auth"]["password"])
    page.unroute(re.compile(r"/api/session$"))
    page.get_by_role("button", name="New API Key").click()
    sheet.get_by_label("Password").fill("a-new-beta-password")
    sheet.get_by_role("button", name="Create").click()
    sheet.get_by_role("button", name="Done").click()
    expect(page.get_by_role("main").get_by_role("alert")).to_have_text("")  # read again: what went wrong before is over


def test_account_changes_are_heard_and_focus_returns(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings/account")
    sheet = page.locator("dialog.sheet[open]")
    page.get_by_role("button", name=re.compile("^Password")).click()
    sheet.get_by_label("Current Password").fill(PASSWORD)
    sheet.get_by_label("New Password").fill("a-new-beta-password")
    sheet.get_by_role("button", name="Save").click()
    expect(live(page)).to_have_text("Password changed")
    expect(page.get_by_role("button", name=re.compile("^Password"))).to_be_focused()
    page.get_by_role("button", name="New API Key").click()
    sheet.get_by_label("Password").fill("a-new-beta-password")
    sheet.get_by_role("button", name="Create").click()
    sheet.get_by_role("button", name="Done").click()
    expect(page.get_by_role("button", name="New API Key")).to_be_focused()
    page.get_by_role("button", name="Delete API Key").click()
    page.get_by_role("alertdialog").get_by_role("button", name="Delete").click()
    expect(live(page)).to_have_text("API key deleted")
    expect(page.get_by_role("heading", name="Account", level=1)).to_be_focused()  # its row is gone


def test_signing_out_other_devices_keeps_this_one(downstream, tmp_path, page: Page, new_context):
    server = visit(downstream, tmp_path, page, "settings/account")
    other = new_context()
    elsewhere = other.new_page()
    server.log_in(elsewhere)
    signed_in = lambda where: where.request.get(f"{server.url}/api/session", headers=HEADERS).json()["logged_in"]
    page.get_by_role("button", name="Sign Out Other Devices").click()
    confirm = page.get_by_role("alertdialog")
    expect(confirm).to_contain_text("Every other browser signed in to DownStream has to sign in again.")
    confirm.get_by_role("button", name="Cancel").click()
    assert signed_in(elsewhere)  # cancelled: nobody signed out
    page.get_by_role("button", name="Sign Out Other Devices").click()
    confirm.get_by_role("button", name="Sign Out").click()
    expect(live(page)).to_have_text("Other devices signed out")
    assert not signed_in(elsewhere)
    assert signed_in(page)  # this one stays signed in
    other.close()


def test_the_rail_describes_each_place_and_keeps_what_was_typed(downstream, tmp_path, page: Page):
    page.set_viewport_size({"width": 375, "height": 812})
    server = visit(downstream, tmp_path, page, "settings")
    place = lambda name: settings_rail(page).get_by_role("link", name=re.compile(rf"^{name}\b"))
    expect(place("Connections")).to_have_accessible_description(
        re.compile(r"Sonarr (Connected|Not Connected|Not Checked) · Downloader ")
    )
    expect(place("Automation")).to_have_accessible_description(re.compile(r"Sync Every \d+ Hours?"))
    expect(place("Maintenance")).to_have_accessible_description(re.compile("Automatic Backups"))
    for hub_item in ("Account", "Devices", "Languages", "Services", "Statistics"):
        expect(place(hub_item)).to_be_visible()
    place("Automation").click()
    page.get_by_label("Late Warning (hours)").fill("37")
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()  # left unsaved
    expect(place("Automation")).to_contain_text("Unsaved")
    expect(place("Connections")).not_to_contain_text("Unsaved")
    place("Automation").click()
    expect(page.get_by_label("Late Warning (hours)")).to_have_value("37")  # put back
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"].get("late_warning_hours") == 37)
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    expect(place("Automation")).not_to_contain_text("Unsaved")
    page.wait_for_function(SETTLED)
    assert_accessible(page)


def test_signing_out_forgets_what_was_typed_and_not_saved(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings/connections")
    main = page.get_by_role("main")
    main.get_by_label("Sonarr API Key").fill("typed-by-the-last-user")
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    connections = settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b"))
    expect(connections).to_contain_text("Unsaved")
    settings_rail(page).get_by_role("link", name=re.compile(r"^Account\b")).click()
    sign_out_from_account(page)
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in", exact=True).click()
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    expect(connections).not_to_contain_text("Unsaved")
    connections.click()
    expect(main.get_by_label("Sonarr API Key")).to_have_value("")


def test_a_sign_out_the_server_could_not_keep_lands_on_sign_in_and_says_so(downstream, tmp_path, page: Page):
    not_kept = "Signed out of this browser, but DownStream couldn’t save the sign-out."
    page.route(
        re.compile(r"/api/logout$"),
        lambda route: route.fulfill(status=503, content_type="text/plain", body=not_kept),
    )
    visit(downstream, tmp_path, page, "settings/account")
    sign_out_from_account(page)
    expect(page.get_by_role("button", name="Sign in", exact=True)).to_be_visible()
    password = page.get_by_label("Password")
    expect(password).to_have_accessible_description(not_kept)  # a note on the screen, not a wrong password
    expect(password).not_to_have_attribute("aria-invalid", "true")
    page.wait_for_function("() => document.getAnimations().every(a => a.effect.getTiming().iterations === Infinity)")
    assert_accessible(page)


def test_a_save_answered_after_leaving_leaves_nothing_unsaved(downstream, tmp_path, page: Page):
    held = []
    page.route(
        re.compile(r"/api/ui/config$"),
        lambda route: held.append(route) if route.request.method == "PUT" else route.fallback(),
    )
    server = visit(downstream, tmp_path, page, "settings/connections")
    main = page.get_by_role("main")
    main.get_by_label("Cache Folder").fill("/srv/cache-1")
    page.get_by_role("button", name="Save").click()
    while not held:
        page.wait_for_timeout(20)
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()  # left while the save is on its way
    connections = settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b"))
    expect(connections).to_be_visible()
    expect(connections).not_to_contain_text("Unsaved")  # a save on its way counts as made (#145)
    held[0].continue_()
    wait_until(lambda: server.config()["settings"].get("cache_dir") == "/srv/cache-1")
    page.evaluate("location.hash = '#/series'")
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name=re.compile(r"^Settings\b")).click()
    expect(connections).not_to_contain_text("Unsaved")
    connections.click()
    expect(main.get_by_label("Cache Folder")).to_have_value("/srv/cache-1")
    expect(page.get_by_role("button", name="Save")).to_be_disabled()


def test_a_key_saved_after_leaving_downloads_leaves_nothing_unsaved(downstream, tmp_path, page: Page):
    held = []
    page.route(
        re.compile(r"/api/ui/config$"),
        lambda route: held.append(route) if route.request.method == "PUT" else route.fallback(),
    )
    server = visit(downstream, tmp_path, page, "settings/downloads")
    main = page.get_by_role("main")
    main.get_by_label("TMDB API Key").fill("a-new-tmdb-key")
    page.get_by_role("button", name="Save").click()
    while not held:
        page.wait_for_timeout(20)
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()  # left while the key is on its way
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b"))).to_be_visible()
    held[0].continue_()
    wait_until(lambda: server.config()["settings"].get("tmdb_api_key") == "a-new-tmdb-key")
    page.evaluate("location.hash = '#/series'")  # no leave prompt
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    page.goto(f"{server.url}/#/settings/downloads")
    expect(main.get_by_label("TMDB API Key")).to_have_value("")  # saved: the key is not typed back in
    expect(page.get_by_role("button", name="Save")).to_be_disabled()


def test_a_restore_answered_after_going_back_leaves_no_draft(downstream, tmp_path, page: Page):
    held = []
    page.route(re.compile(r"/api/restore$"), lambda route: held.append(route))
    server = visit(downstream, tmp_path, page, "settings/connections")
    text = page.request.post(f"{server.url}/api/backup", headers=HEADERS, data={"password": PASSWORD}).json()["text"]
    (tmp_path / "plain.yaml").write_text(text)
    main = page.get_by_role("main")
    main.get_by_label("Cache Folder").fill("/srv/cache-before-restore")
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Maintenance\b")).click()
    page.get_by_role("button", name="Restore From Backup").click()
    sheet = page.locator("dialog.sheet[open]")
    with page.expect_file_chooser() as chooser:
        sheet.get_by_role("button", name="Choose File").click()
    chooser.value.set_files(tmp_path / "plain.yaml")
    expect(sheet.locator("[data-file]")).to_contain_text(" KB")
    sheet.get_by_label("Password").fill(PASSWORD)
    sheet.get_by_role("button", name="Restore").click()
    while not held:
        page.wait_for_timeout(20)
    page.go_back()  # Back to the index while the restore is on its way
    connections = settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b"))
    expect(connections).to_contain_text("Unsaved")
    held[0].continue_()
    expect(connections).not_to_contain_text("Unsaved")  # typed over the config the backup replaced
    connections.click()
    expect(main.get_by_label("Cache Folder")).not_to_have_value("/srv/cache-before-restore")
    expect(page.get_by_role("button", name="Save")).to_be_disabled()


def hold_restore(page: Page, server, tmp_path):
    restored = configured(tmp_path)
    restored["settings"].update(history_days=30, late_warning_hours=42)
    backup = tmp_path / "plain.yaml"
    backup.write_text(server.web.backup_text(restored))
    held = []
    page.route("**/api/restore", lambda route: held.append(route))
    start_restore(page, backup)
    _until_route(page, lambda: bool(held))
    return held[0]


def finish_restore_and_hold_reads(page: Page, restore):
    reads = []
    page.route(
        "**/api/ui/config", lambda route: reads.append(route) if route.request.method == "GET" else route.fallback()
    )
    with page.expect_response(lambda r: r.request == restore.request) as response:
        restore.continue_()
    assert response.value.ok
    _until_route(page, lambda: bool(reads))
    return reads


def test_the_restore_sheet_stays_closed_when_maintenance_reloads(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/maintenance")
    restore = hold_restore(page, server, tmp_path)
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet).to_be_visible()
    reads = finish_restore_and_hold_reads(page, restore)
    expect(sheet).to_have_count(0)
    reads[0].continue_()
    expect(page.get_by_label("History Days")).to_have_value("30")
    expect(sheet).to_have_count(0)


@pytest.mark.parametrize("failed", [False, True], ids=["reload", "failed-reload"])
def test_a_restore_reload_does_not_capture_the_old_form_while_it_is_pending(downstream, tmp_path, page: Page, failed):
    server = visit(downstream, tmp_path, page, "settings/maintenance")
    page.get_by_label("History Days").fill("45")
    restore = hold_restore(page, server, tmp_path)
    reads = finish_restore_and_hold_reads(page, restore)
    if failed:
        reads[0].fulfill(status=502, content_type="text/plain", body="DownStream is restarting")
        expect(page.get_by_role("main")).to_contain_text("DownStream is restarting")
        expect(page.get_by_label("History Days")).to_have_count(0)
    page.evaluate("location.hash = '#/settings/automation'")
    _until_route(page, lambda: len(reads) == 2)
    late = page.get_by_label("Late Warning (hours)")
    expect(page.get_by_role("main")).to_contain_text("Loading settings")
    expect(late).to_have_count(0)
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Maintenance\b"))).not_to_contain_text("Unsaved")
    page.unroute("**/api/ui/config")
    reads[1].continue_()
    expect(late).to_have_value("42")
    if not failed:
        reads[0].continue_()
    page.get_by_role("button", name="Close settings").click()
    expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
    settings_place(page, "Maintenance")
    expect(page.get_by_label("History Days")).to_have_value("30")
    expect(page.get_by_role("button", name="Save", exact=True)).to_be_disabled()


@pytest.mark.parametrize("later", ["38", "24"], ids=["follow-up", "undo"])
def test_a_revisited_draft_advances_after_its_own_save(downstream, tmp_path, page: Page, later):
    server = visit(downstream, tmp_path, page, "settings/automation")
    sent = edit_again_while_saving(page, "Late Warning (hours)", "37", later)
    saved = finish_save_on_display(page, sent)
    assert saved["settings"]["late_warning_hours"] == 37
    open_settings_link(page, "Automation")
    expect(page.get_by_label("Late Warning (hours)")).to_have_value(later)
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save_on_leaving_settings(page)
    assert answer.value.status == 200
    assert server.config()["settings"]["late_warning_hours"] == int(later)


def test_a_restore_invalidates_a_captured_leave_prompt(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/maintenance")
    page.get_by_label("History Days").fill("45")
    restore = hold_restore(page, server, tmp_path)
    page.evaluate("location.hash = '#/series'")
    leave = page.get_by_role("dialog", name="Save Changes to Settings?")
    expect(leave).to_be_visible()
    reads = finish_restore_and_hold_reads(page, restore)
    expect(leave).to_have_count(0)
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    reads[0].continue_()
    assert server.config()["settings"]["history_days"] == 30


def test_a_restore_disables_direct_save_until_the_fresh_form_draws(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/automation")
    late = page.get_by_label("Late Warning (hours)")
    late.fill("37")
    settings_place(page, "Maintenance")
    restore = hold_restore(page, server, tmp_path)
    page.go_back()
    expect(late).to_have_value("37")
    save = page.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_enabled()
    reads = finish_restore_and_hold_reads(page, restore)
    expect(page.locator("dialog.sheet[open]")).to_have_count(0)
    expect(page.get_by_role("main")).to_contain_text("Loading settings")
    expect(save).to_have_count(0)
    expect(late).to_have_count(0)
    page.unroute("**/api/ui/config")
    reads[0].continue_()
    expect(late).to_have_value("42")
    expect(save).to_be_disabled()
    late.fill("43")
    with page.expect_response(lambda r: r.request.method == "PUT") as answer:
        save.click()
    assert answer.value.ok
    assert server.config()["settings"]["late_warning_hours"] == 43
    assert server.config()["settings"]["history_days"] == 30


def test_a_kept_draft_says_what_was_changed_elsewhere_before_it_is_saved(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/automation")
    main = page.get_by_role("main")
    main.get_by_label("Late Warning (hours)").fill("37")
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings = page.request.get(f"{server.url}/api/state").json()["config"]["settings"]
    assert save_config(page, server.url, {"settings": {**settings, "late_warning_hours": 50}}).ok  # another tab
    settings_rail(page).get_by_role("link", name=re.compile(r"^Automation\b")).click()
    late = main.get_by_label("Late Warning (hours)")
    expect(late).to_have_value("37")
    expect(on_screen(main, "Changed elsewhere since you typed this")).to_be_visible()  # not put over it unseen
    expect(late).to_have_attribute("aria-invalid", "true")
    assert server.config()["settings"]["late_warning_hours"] == 50
    page.get_by_role("button", name="Save").click()  # seen: Save puts it in place
    wait_until(lambda: server.config()["settings"]["late_warning_hours"] == 37)


@pytest.mark.parametrize("leave_from", ["Automation", "Maintenance"])
def test_a_revisited_draft_refuses_a_conflict_from_the_leave_prompt(downstream, tmp_path, page: Page, leave_from):
    server = visit(downstream, tmp_path, page, "settings/automation")
    late = page.get_by_label("Late Warning (hours)")
    late.fill("37")
    open_settings_link(page, "Display")
    change_settings_elsewhere(page, server, late_warning_hours=50)
    open_settings_link(page, "Automation")
    expect(late).to_have_value("37")
    if leave_from == "Maintenance":
        open_settings_link(page, "Maintenance")
    expect_leave_conflict(page, server, "late_warning_hours", 50)


def test_a_kept_draft_keeps_what_it_was_typed_over_through_another_place(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/automation")
    main = page.get_by_role("main")
    main.get_by_label("Late Warning (hours)").fill("37")
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings = page.request.get(f"{server.url}/api/state").json()["config"]["settings"]
    assert save_config(page, server.url, {"settings": {**settings, "late_warning_hours": 50}}).ok  # another tab
    settings_rail(page).get_by_role("link", name=re.compile(r"^Maintenance\b")).click()  # loaded after that change
    main.get_by_label("History Days").fill("45")
    page.evaluate("location.hash = '#/series'")
    dialog = page.locator("dialog.sheet[open]")
    with page.expect_response(lambda r: r.url.endswith("/api/ui/config") and r.request.method == "PUT") as answer:
        dialog.get_by_role("button", name="Save Changes").click()
    assert answer.value.status == 409  # refused, not put over the other tab's change
    assert server.config()["settings"]["late_warning_hours"] == 50
    dialog.get_by_role("button", name="Continue Editing").click()
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Automation\b")).click()
    expect(main.get_by_label("Late Warning (hours)")).to_have_value("37")
    expect(on_screen(main, "Changed elsewhere since you typed this")).to_be_visible()


def test_restoring_another_file_starts_afresh(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/maintenance")
    text = page.request.post(f"{server.url}/api/backup", headers=HEADERS, data={"password": PASSWORD}).json()["text"]
    (tmp_path / "sealed.yaml.enc").write_text(offsite.encrypt(text, "a-beta-passphrase"))
    (tmp_path / "plain.yaml").write_text(text)
    page.get_by_role("button", name="Restore From Backup").click()
    sheet = page.locator("dialog.sheet[open]")
    page.wait_for_function(
        "() => document.getAnimations().every(a => a.effect.getTiming().iterations === Infinity)"
    )  # opened
    groups = sheet.locator(".group")
    first, second = groups.nth(0).bounding_box(), groups.nth(1).bounding_box()
    assert round(second["y"] - (first["y"] + first["height"])) == 16  # two cards, apart as the design has them
    page.evaluate(
        "() => { File.prototype.text = () => Promise.reject(new DOMException('gone', 'NotReadableError')); }"
    )  # moved meanwhile
    with page.expect_file_chooser() as chooser:
        sheet.get_by_role("button", name="Choose File").click()
    chooser.value.set_files(tmp_path / "plain.yaml")
    expect(on_screen(sheet, "This file can’t be read")).to_be_visible()
    expect(sheet.get_by_role("button", name="Restore")).to_have_attribute("aria-disabled", "true")
    page.evaluate("delete File.prototype.text")  # Blob's own again
    with page.expect_file_chooser() as chooser:
        sheet.get_by_role("button", name="Choose File").click()
    chooser.value.set_files(tmp_path / "sealed.yaml.enc")
    sheet.get_by_label("Password").fill(PASSWORD)
    sheet.get_by_role("button", name="Restore").click()
    expect(on_screen(sheet, "This backup is encrypted: type its passphrase")).to_be_visible()
    with page.expect_file_chooser() as chooser:
        sheet.get_by_role("button", name="Choose File").click()
    chooser.value.set_files(tmp_path / "plain.yaml")
    expect(on_screen(sheet, "This backup is encrypted: type its passphrase")).to_have_count(0)
    expect(sheet.get_by_label("Passphrase")).to_have_count(0)
    sheet.get_by_role("button", name="Restore").click()
    expect(sheet).to_be_hidden()
    expect(live(page)).to_have_text("Backup restored")


def test_a_slow_file_does_not_take_the_place_of_the_one_chosen_after_it(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/maintenance")
    text = page.request.post(f"{server.url}/api/backup", headers=HEADERS, data={"password": PASSWORD}).json()["text"]
    (tmp_path / "slow.yaml").write_text("an: older backup\n")
    (tmp_path / "plain.yaml").write_text(text)
    page.get_by_role("button", name="Restore From Backup").click()
    sheet = page.locator("dialog.sheet[open]")
    page.evaluate("""() => { const read = File.prototype.text; window.slow = [];  // slow.yaml is on a drive that stalls
      File.prototype.text = function () { return this.name === 'slow.yaml' ? new Promise(go => window.slow.push(go)).then(() => read.call(this)) : read.call(this); }; }""")
    for name in ("slow.yaml", "plain.yaml"):
        with page.expect_file_chooser() as chooser:
            sheet.get_by_role("button", name="Choose File").click()
        chooser.value.set_files(tmp_path / name)
    expect(on_screen(sheet, "plain.yaml")).to_be_visible()
    page.evaluate("window.slow.forEach(go => go())")  # the stalled read ends last
    page.wait_for_timeout(200)
    expect(on_screen(sheet, "plain.yaml")).to_be_visible()
    sheet.get_by_label("Password").fill(PASSWORD)
    with page.expect_request(re.compile(r"/api/restore$")) as sent:
        sheet.get_by_role("button", name="Restore").click()
    assert sent.value.post_data_json["text"] == text  # the file the sheet names is the one restored


def with_fallback(tmp_path) -> dict:
    """Harbor Lights on Apple TV+, falling back to Disney+, which no series has as its own."""
    config = configured(tmp_path)
    config["series"][900001]["fallback"] = {
        "service": "DSNP",
        "title": "https://www.disneyplus.com/series/harbor-lights",
    }
    return config


def test_a_service_used_only_as_a_fallback_has_its_card(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "services", with_fallback(tmp_path))
    expect(page.get_by_role("region", name="Disney+").get_by_role("button", name="Sign In")).to_be_visible()


def test_services_show_while_the_cookies_folder_is_unseen(downstream, tmp_path, page: Page):
    """When the cookies folder cannot be resolved, the rest of the Services screen still works."""
    from downstream.downloader.core.api.errors import EngineError
    from downstream.downloader.core.remote_protocol import APIErrorCode

    config = configured(tmp_path)
    del config["settings"]["cookies_dir"], config["settings"]["downloader_config_dir"]
    server = downstream(config)
    server.web.cookies_folder = lambda: (_ for _ in ()).throw(
        EngineError(APIErrorCode.SERVICE_UNAVAILABLE, "Cookies folder is not mounted")
    )
    server.log_in(page)
    page.goto(f"{server.url}/#/services")
    apple = page.get_by_role("region", name="Apple TV+")
    expect(apple.get_by_role("button", name="Sign In")).to_be_visible()
    expect(page.get_by_role("button", name="Check All")).not_to_have_attribute("aria-disabled", "true")
    apple.get_by_role("button", name="Add Cookies").click()
    unseen = page.request.get(f"{server.url}/api/cookies").json()["error"]
    expect(on_screen(page.locator("dialog.sheet[open]"), unseen)).to_be_visible()


def test_a_cookie_file_that_cannot_be_read_is_shown_as_such(downstream, tmp_path, page: Page):
    unreadable = {
        "profile": "",
        "count": 0,
        "updated": None,
        "expires": None,
        "session": 0,
        "expired": False,
        "unreadable": True,
    }
    page.route(
        re.compile(r"/api/cookies$"),
        lambda route: route.fulfill(
            json={
                "folder": str(tmp_path / "cookies"),
                "files": {"ATVP": [unreadable]},
                "used": ["ATVP"],
                "wants": ["ATVP"],
                "unwritable": [],
            }
        ),
    )
    visit(downstream, tmp_path, page, "services")
    apple = page.get_by_role("region", name="Apple TV+")
    expect(apple.locator(".ck .s.bad")).to_have_text("Unreadable")


def test_check_all_holds_from_the_press_and_shows_what_it_found(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "services")
    started = []
    page.on(
        "request",
        lambda r: started.append(r) if r.method == "POST" and r.url.endswith("/api/service-checks") else None,
    )
    check = page.get_by_role("button", name="Check All")
    check.dblclick()
    server.downloader.proxy_refused = datetime.now(timezone.utc).isoformat()  # found by the check
    expect(page.get_by_role("region", name="Apple TV+").get_by_text("Passed")).to_be_visible(timeout=10_000)
    expect(on_screen(page, "Downloader Refused Its Proxies")).to_be_visible()
    assert len(started) == 1
    expect(page.get_by_role("main").get_by_role("alert")).to_have_text("")


def test_a_failed_poll_keeps_the_check_running(downstream, tmp_path, page: Page):
    gets = []

    def checks(route):
        if route.request.method == "POST":
            return route.fulfill(json={"running": True, "services": {}})
        gets.append(route)
        if len(gets) == 2:
            return route.fulfill(status=503, content_type="text/plain", body="DownStream is restarting")
        route.fulfill(json={"running": len(gets) == 3, "services": {}})

    page.route(re.compile(r"/api/service-checks$"), checks)
    visit(downstream, tmp_path, page, "services")
    page.get_by_role("button", name="Check All").click()
    for _ in range(80):  # the failed poll, then the one after it
        if len(gets) >= 3:
            break
        page.wait_for_timeout(100)
    expect(page.get_by_role("button", name="Checking")).to_have_attribute("aria-busy", "true")
    expect(page.get_by_role("button", name="Check All")).not_to_have_attribute(
        "aria-disabled", "true", timeout=5_000
    )  # ended


def answered_with(server, authentication: dict) -> None:
    """The fake Downloader's sign-in, its answer leading to this state of its session."""
    server.downloader.session_answer_override = authentication


@pytest.mark.parametrize(
    "failure, message",
    [
        ("authentication_rejected", "Authentication rejected"),
        ("network", "DownStream couldn’t reach Apple TV+ to sign you in. Check your connection, then try again."),
    ],
)
def test_a_sign_in_that_fails_says_why(downstream, tmp_path, page: Page, failure, message):
    server = visit(downstream, tmp_path, page, "services")
    answered_with(
        server,
        {
            "authentication": {
                "state": "error",
                "failure": failure,
                "method": "credentials",
            }
        },
    )
    apple = page.get_by_role("region", name="Apple TV+")
    apple.get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    sheet.get_by_label(SIGN_IN_PROMPT).fill("000000")
    sheet.get_by_role("button", name="Send").click()
    expect(sheet.get_by_role("alert")).to_have_text(message, timeout=5_000)  # the server's reason
    sheet.get_by_role("button", name="Done").click()
    expect(sheet).to_be_hidden()
    expect(apple.get_by_role("button", name="Sign In")).to_be_focused()


def test_a_sign_in_that_fails_says_why_on_a_poll_that_crossed_the_answer(downstream, tmp_path, page: Page):
    held = []
    page.route(
        re.compile(r"/api/busy$"),
        lambda route: held.append(route) if held == [None] else route.continue_(),
    )
    server = visit(downstream, tmp_path, page, "services")
    answered_with(
        server,
        {
            "authentication": {
                "state": "error",
                "failure": "authentication_rejected",
                "method": "credentials",
            }
        },
    )
    page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    sheet.get_by_label(SIGN_IN_PROMPT).fill("000000")
    held.append(None)  # the next poll is asked before the answer and answered after it
    for _ in range(50):
        if len(held) == 2:
            break
        page.wait_for_timeout(100)
    with page.expect_response(re.compile(r"/authentication/ATVP/input$")):
        sheet.get_by_role("button", name="Send").click()
    held.pop().continue_()
    held.clear()
    expect(sheet.get_by_role("alert")).to_have_text("Authentication rejected", timeout=5_000)  # the server says it once


def test_a_sign_in_that_goes_on_after_an_answer_can_still_be_cancelled(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "services")
    answered_with(
        server, {"authentication": {"state": "authenticating", "method": "credentials"}}
    )  # accepted: now it signs in
    apple = page.get_by_role("region", name="Apple TV+")
    apple.get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    sheet.get_by_label(SIGN_IN_PROMPT).fill("000000")
    sheet.get_by_role("button", name="Send").click()
    expect(on_screen(sheet, "Signing in")).to_be_visible(timeout=5_000)
    expect(sheet.get_by_label(SIGN_IN_PROMPT)).to_have_count(0)
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    wait_until(lambda: not server.downloader.sessions, 15)  # Esc ended it on the server too
    expect(apple.get_by_role("button", name="Sign In")).to_be_focused()


def test_the_same_question_again_can_be_answered_again_or_cancelled(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "services")
    answered_with(
        server,
        {
            "prompt": SIGN_IN_PROMPT,
            "authentication": {"state": "waiting", "method": "credentials"},
        },
    )  # a wrong code
    apple = page.get_by_role("region", name="Apple TV+")
    apple.get_by_role("button", name="Sign In").click()
    sheet = page.locator("dialog.sheet[open]")
    sheet.get_by_label(SIGN_IN_PROMPT).fill("000000")
    sheet.get_by_role("button", name="Send").click()
    wait_until(lambda: server.downloader.answers == ["000000"])
    expect(sheet.get_by_label(SIGN_IN_PROMPT)).to_have_value("", timeout=5_000)  # asked again
    expect(sheet.get_by_role("button", name="Send")).not_to_have_attribute("aria-busy", "true")
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    wait_until(lambda: not server.downloader.sessions, 15)  # Esc ended it on the server too
    expect(apple.get_by_role("button", name="Sign In")).to_be_focused()


def test_one_sign_in_at_a_time(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "services", with_fallback(tmp_path))
    disney = page.get_by_role("region", name="Disney+").get_by_role("button", name="Sign In")
    expect(disney).not_to_have_attribute("aria-disabled", "true")
    page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Sign In").click()
    expect(disney).to_have_attribute("aria-disabled", "true")
    page.locator("dialog.sheet[open]").get_by_role("button", name="Cancel").click()
    wait_until(lambda: not server.downloader.sessions, 15)
    expect(disney).not_to_have_attribute("aria-disabled", "true")


def test_an_ended_sign_in_is_not_waiting(downstream, tmp_path, page: Page):
    page.route(
        re.compile(r"/api/busy$"),
        lambda route: route.fulfill(
            json={
                **NO_SIGN_INS,
                "authentication_setups": [{"service": "ATVP", "backend": "", "state": "authenticated"}],
                "approvals": [],
            }
        ),
    )
    visit(downstream, tmp_path, page, "services")
    expect(page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Sign In")).to_be_visible()
    expect(on_screen(page, "Sign-in waiting for you")).to_have_count(0)


def test_a_redraw_keeps_focus_on_the_screen_and_leaves_it_elsewhere(downstream, tmp_path, page: Page):
    running = []
    page.route(
        re.compile(r"/api/service-checks$"),
        lambda route: route.fulfill(
            json={
                "running": route.request.method == "POST" or bool(running),
                "services": {},
            }
        ),
    )
    visit(downstream, tmp_path, page, "services")
    add = page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Add Cookies")
    rail_link = settings_rail(page).get_by_role("link", name="Account")
    expect(add).to_be_visible()  # loaded, with no check running
    # a button the redraw takes away leaves focus on the heading; a link outside the screen keeps it
    for focused, kept in (
        (add, page.get_by_role("heading", name="Services", exact=True)),
        (rail_link, rail_link),
    ):
        running.append(True)
        with page.expect_request(
            lambda r: r.method == "GET" and r.url.endswith("/api/service-checks")
        ):  # the first poll
            page.get_by_role("button", name="Check All").click()
        focused.focus()
        running.clear()
        expect(page.locator("[data-checkall]")).to_have_text("Check All", timeout=5_000)  # drawn again
        expect(kept).to_be_focused()


def test_leaving_the_screen_ends_its_sign_in_and_loads_nothing_more(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "services")
    errors = []
    page.on("pageerror", lambda error: errors.append(error))
    page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Sign In").click()
    expect(page.locator("dialog.sheet[open]").get_by_label(SIGN_IN_PROMPT)).to_be_visible()
    after = []
    page.evaluate(
        "() => { location.hash = '#/settings/connections'; }"
    )  # Back, or an address typed: the open sheet holds the page
    heading = page.get_by_role("heading", name="Connections")
    expect(heading).to_be_visible()  # Services has been left
    page.on(
        "request",
        lambda r: after.append(r.url) if re.search(r"/api/(cookies|service-checks|busy|status\?auth)", r.url) else None,
    )
    expect(page.locator("form.settings")).to_be_visible()
    heading.focus()  # where a person is when the sign-in they left ends
    wait_until(lambda: not server.downloader.sessions, 15)
    page.wait_for_timeout(1500)  # a poll's wait and more
    assert after == [] and errors == []
    expect(heading).to_be_focused()


def test_a_refused_cancel_says_why(downstream, tmp_path, page: Page):
    page.route(
        re.compile(r"/api/downloader/authentication/ATVP$"),
        lambda route: (
            route.fulfill(status=502, content_type="text/plain", body="Downloader did not answer")
            if route.request.method == "DELETE"
            else route.fallback()
        ),
    )
    server = visit(downstream, tmp_path, page, "services")
    page.get_by_role("region", name="Apple TV+").get_by_role("button", name="Sign In").click()
    expect(page.locator("dialog.sheet[open]").get_by_label(SIGN_IN_PROMPT)).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("main").get_by_role("alert")).to_have_text("Downloader did not answer")
    page.unroute(re.compile(r"/api/downloader/authentication/ATVP$"))
    page.request.delete(f"{server.url}/api/downloader/authentication/ATVP", headers=HEADERS)


def test_what_services_did_is_heard_and_focus_returns(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "services")
    page.reload()
    apple = page.get_by_role("region", name="Apple TV+")
    apple.get_by_role("button", name="Add Cookies").click()
    page.locator("dialog.sheet[open]").get_by_label("Cookies").fill(
        ".tv.apple.com\tTRUE\t/\tTRUE\t2000000000\tsession\tbeta\n"
    )
    page.locator("dialog.sheet[open]").get_by_role("button", name="Save").click()
    expect(live(page)).to_have_text("Cookies saved")
    expect(apple.get_by_role("button", name="Add Cookies")).to_be_focused()
    apple.get_by_role("button", name=re.compile("Delete Cookies")).click()
    page.get_by_role("alertdialog").get_by_role("button", name="Delete").click()
    expect(live(page)).to_have_text("Cookies deleted")
    expect(page.get_by_role("heading", name="Services", exact=True)).to_be_focused()  # its row is gone
    apple.get_by_role("button", name="Sign In").click()
    page.locator("dialog.sheet[open]").get_by_label(SIGN_IN_PROMPT).fill("654321")
    page.locator("dialog.sheet[open]").get_by_role("button", name="Send").click()
    expect(live(page)).to_have_text("Signed in", timeout=5_000)
    expect(apple.get_by_role("button", name="Sign In")).to_be_focused()


def test_download_options_explicit_empty_controls_and_legacy_blank_strings(downstream, tmp_path, page: Page):
    cfg = configured(tmp_path)
    cfg["defaults"] = {
        "--quality": "1080",
        "--range-priority": "",  # legacy blank string must display as inherit, not explicit clear
        "--vcodec-priority": "hevc,avc,other",
        "--acodec-priority": " , ",  # legacy comma-only priority must initialize as explicit clear
    }
    server = visit(downstream, tmp_path, page, "settings/options", cfg)
    global_sec = page.get_by_role("region", name="Global Defaults")
    svc_sec = page.get_by_role("region", name="Per-Service Options")

    expect(global_sec.get_by_label("Range Priority", exact=True)).to_have_value("inherit")
    expect(global_sec.get_by_label("Range Priority value")).to_be_hidden()
    expect(global_sec.get_by_label("Video Codec Priority value")).to_have_value("H.265, H.264, Other")
    expect(global_sec.get_by_label("Audio Codec Priority", exact=True)).to_have_value("clear")
    expect(global_sec.get_by_label("Download Options (--flag value, one per line)")).to_have_value("--quality 1080")
    assert_accessible(page)

    # Custom mode with an empty or comma-only value refuses save cleanly instead of clearing inherited defaults.
    global_sec.get_by_label("Subtitle Track Template", exact=True).select_option("custom")
    expect(global_sec.get_by_label("Subtitle Track Template value")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_role("alert")).to_contain_text("Subtitle Track Template needs a value")
    global_sec.get_by_label("Subtitle Track Template", exact=True).select_option("inherit")
    global_sec.get_by_label("Range Priority", exact=True).select_option("custom")
    global_sec.get_by_label("Range Priority value").fill(" , ")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_role("alert")).to_contain_text("Range Priority needs a value")
    global_sec.get_by_label("Range Priority", exact=True).select_option("inherit")

    # Pasting a managed flag into the freeform textarea is refused with guidance toward its dedicated control.
    global_sec.get_by_label("Subtitle Track Template", exact=True).select_option("inherit")
    global_sec.get_by_label("Download Options (--flag value, one per line)").fill(
        "--quality 1080\n--range-priority DV,SDR"
    )
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_role("alert")).to_contain_text(
        "Use the Range Priority control instead of typing --range-priority"
    )
    global_sec.get_by_label("Download Options (--flag value, one per line)").fill("--quality 1080")
    global_sec.get_by_label("Subtitle Track Template", exact=True).select_option("custom")

    # Save explicit clear + custom across global defaults and per-service options.
    global_sec.get_by_label("Range Priority", exact=True).select_option("clear")
    global_sec.get_by_label("Subtitle Track Template value").fill("{name} [{variant}]")
    svc_sec.get_by_label("Service", exact=True).select_option("ATVP")
    expect(svc_sec.get_by_label("Subtitle Track Template", exact=True)).to_have_value("inherit")
    svc_sec.get_by_label("Subtitle Track Template", exact=True).select_option("clear")
    svc_sec.get_by_label("Video Codec Priority", exact=True).select_option("custom")
    video_priority = svc_sec.get_by_label("Video Codec Priority value")
    expect(video_priority).to_have_attribute("placeholder", "H.265, H.264, Other")
    video_priority.fill("H.265, H.264")
    svc_sec.get_by_label("Audio Codec Priority", exact=True).select_option("custom")
    audio_priority = svc_sec.get_by_label("Audio Codec Priority value")
    expect(audio_priority).to_have_attribute("placeholder", "Atmos, Dolby Digital+, Dolby Digital, AAC")
    audio_priority.fill("Atmos, Dolby Digital+, Dolby Digital, AAC")
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["defaults"].get("--range-priority") == {"clear": True})

    saved = server.config()
    assert saved["defaults"] == {
        "--quality": "1080",
        "--vcodec-priority": "HEVC,AVC,OTHER",
        "--acodec-priority": {"clear": True},
        "--range-priority": {"clear": True},
        "--sub-track-name-template": "{name} [{variant}]",
    }
    assert saved["service_defaults"]["ATVP"]["options"] == {
        "--sub-track-name-template": {"clear": True},
        "--vcodec-priority": "HEVC,AVC",
        "--acodec-priority": "ATMOS,EC3,AC3,AAC",
    }

    # Reload confirms explicit clear round-trips cleanly without leaking [object Object] into the textarea.
    page.reload()
    expect(global_sec.get_by_label("Range Priority", exact=True)).to_have_value("clear")
    expect(global_sec.get_by_label("Subtitle Track Template", exact=True)).to_have_value("custom")
    expect(global_sec.get_by_label("Subtitle Track Template value")).to_have_value("{name} [{variant}]")
    expect(global_sec.get_by_label("Download Options (--flag value, one per line)")).to_have_value("--quality 1080")
    svc_sec.get_by_label("Service", exact=True).select_option("ATVP")
    expect(svc_sec.get_by_label("Subtitle Track Template", exact=True)).to_have_value("clear")
    expect(svc_sec.get_by_label("Video Codec Priority", exact=True)).to_have_value("custom")
    expect(video_priority).to_have_value("H.265, H.264")
    expect(audio_priority).to_have_value("Atmos, Dolby Digital+, Dolby Digital, AAC")
    assert_accessible(page)

    # Switching back to Inherit default removes the override on save.
    global_sec.get_by_label("Range Priority", exact=True).select_option("inherit")
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: "--range-priority" not in server.config()["defaults"])

    # Per-series Settings sheet also supports explicit clear and round-trips cleanly.
    page.goto(f"{server.url}/#/series/900001")
    series_action(page, "Series Settings").click()
    sheet = page.get_by_role("dialog", name="Harbor Lights Settings")
    sheet.get_by_text("Download Options", exact=True).click()
    expect(sheet.get_by_label("Audio Codec Priority value")).to_have_attribute(
        "placeholder", "Atmos, Dolby Digital+, Dolby Digital, AAC"
    )
    expect(sheet.get_by_label("Range Priority", exact=True)).to_have_value("inherit")
    sheet.get_by_label("Range Priority", exact=True).select_option("clear")
    sheet.get_by_role("button", name="Save").click()
    expect(sheet).to_be_hidden()
    wait_until(lambda: server.config()["series"][900001]["options"].get("--range-priority") == {"clear": True})
    series_action(page, "Series Settings").click()
    sheet.get_by_text("Download Options", exact=True).click()
    expect(sheet.get_by_label("Range Priority", exact=True)).to_have_value("clear")
    expect(sheet.get_by_label("Download Options (--flag value)")).to_have_value("")
    page.wait_for_function(
        "() => document.getAnimations().every(a => a.effect.getTiming().iterations === Infinity)"
    )  # faded in
    assert_accessible(page)


def test_job_options_blocks_editing_when_option_metadata_fails(downstream, tmp_path, page: Page):
    import json

    server = downstream(configured(tmp_path))
    server.log_in(page)
    live_card = {
        "id": "20261205-100000-000000-900001-S01E03",
        "series": "Harbor Lights",
        "tvdbId": 900001,
        "sxxeyy": "S01E03",
        "title": "Episode 3",
        "service": "ATVP",
        "episodeId": 1003,
        "batch": "job-ee",
        "outcome": "running",
        "step": "downloading",
        "started": datetime.now(timezone.utc).isoformat(),
    }
    page.route(
        re.compile(r"/api/runs/live$"),
        lambda route: route.fulfill(body=f"data: {json.dumps([live_card])}\n\n", content_type="text/event-stream"),
    )
    page.route(re.compile(r"/api/runs(\?.*)?$"), lambda route: route.fulfill(json=[live_card]))
    page.route(re.compile(r"/api/leftovers$"), lambda route: route.fulfill(json={"items": [], "days": 7}))
    page.route(re.compile(r"/api/log$"), lambda route: route.fulfill(json={"running": False, "updated": None}))
    saved_job_opts = []
    page.route(
        re.compile(r"/api/jobs/job-ee/options$"),
        lambda route: (
            (saved_job_opts.append(route.request.post_data_json), route.fulfill(json=route.request.post_data_json))
            if route.request.method == "POST"
            else route.fulfill(json={"options": {"--range-priority": {"clear": True}}, "service_options": {}})
        ),
    )
    page.route(
        re.compile(r"/api/ui/config$"),
        lambda route: route.fulfill(status=500, content_type="text/plain", body="config down"),
    )
    page.route(
        re.compile(r"/api/state$"),
        lambda route: route.fulfill(status=500, content_type="text/plain", body="state down"),
    )
    page.goto(f"{server.url}/#/downloads")
    page.get_by_role("button", name=re.compile(r"^Options")).first.click()
    expect(on_screen(page, "Can’t load download option definitions. Try again.")).to_be_visible()
    expect(page.locator("dialog.sheet[open]")).to_have_count(0)

    # Once option metadata recovers, retrying Options clears the stale error, opens with the saved clear,
    # and submits explicit-empty controls through collectOpts.
    page.unroute(re.compile(r"/api/ui/config$"))
    page.get_by_role("button", name=re.compile(r"^Options")).first.click()
    sheet = page.locator("dialog.sheet[open]")
    expect(sheet.get_by_label("Range Priority", exact=True)).to_have_value("clear")
    sheet.get_by_label("Subtitle Track Template", exact=True).select_option("custom")
    sheet.get_by_label("Subtitle Track Template value").fill("{name}")
    sheet.get_by_role("button", name="Save").click()
    expect(sheet).to_be_hidden()
    expect(on_screen(page, "Can’t load download option definitions. Try again.")).to_have_count(0)
    assert saved_job_opts == [
        {
            "service": "ATVP",
            "options": {
                "--range-priority": {"clear": True},
                "--sub-track-name-template": "{name}",
            },
            "service_options": {},
        }
    ]


def test_sonarr_instant_updates_sends_only_the_downstream_address(downstream, tmp_path, screen):
    screen.route(re.compile(r"/api/sonarr/connect$"), lambda route: route.fulfill(json={"ok": True}))
    visit(downstream, tmp_path, screen, "settings/connections")
    sonarr = screen.get_by_role("region", name="Sonarr")
    expect(sonarr.get_by_label("Sonarr URL", exact=True)).to_be_visible()
    expect(sonarr.get_by_label("Instance Name")).to_have_count(0)
    expect(screen.get_by_role("button", name="Add Sonarr Instance")).to_have_count(0)
    screen.get_by_role("button", name="Set Up Instant Updates").click()
    dialog = screen.locator("dialog.sheet[open]")
    expect(dialog.get_by_role("combobox")).to_have_count(0)
    dialog.get_by_label("DownStream Address").fill("https://downloads.example.test")
    dialog.evaluate("d => Promise.all(d.getAnimations({ subtree: true }).map(a => a.finished))")
    assert_accessible(screen)
    with screen.expect_request(re.compile(r"/api/sonarr/connect$")) as sent:
        dialog.get_by_role("button", name="Connect", exact=True).click()
    assert sent.value.post_data_json == {"url": "https://downloads.example.test"}
    expect(dialog).to_have_count(0)


def test_movies_follows_the_last_saved_radarr_url_in_settings(downstream, tmp_path, page: Page):
    page.set_viewport_size({"width": 1280, "height": 480})
    visit(downstream, tmp_path, page, "series")
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    nav = page.get_by_role("navigation", name="DownStream")
    settings = nav.get_by_role("link", name="Settings")
    movies_tab = page.get_by_role("button", name="Movies", exact=True)
    expect(movies_tab).to_be_hidden()
    settings.click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()
    radarr = page.get_by_role("region", name="Radarr")
    url = radarr.get_by_label("URL")
    save = page.get_by_role("button", name="Save", exact=True)
    url.fill(RADARR_URL)
    radarr.get_by_label("API Key").fill(RADARR_KEY)
    radarr.get_by_role("button", name="Test").click()
    expect(radarr.get_by_text("Connected · 5.14.0")).to_be_visible()
    visits = []
    page.on("framenavigated", lambda frame: visits.append(frame.url))

    save.click()
    expect(save).to_be_disabled()
    expect(settings).to_have_attribute("aria-current", "page")
    expect(settings).to_be_in_viewport(ratio=1)
    assert not visits
    page.evaluate("location.hash = '#/series'")
    expect(movies_tab).to_be_visible()

    settings.click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()
    visits.clear()
    url.fill("")
    sonarr = page.get_by_role("region", name="Sonarr").get_by_label("URL")
    sonarr.fill("http://sonarr.elsewhere.test:8989")
    save.click()
    expect(on_screen(page, "A new Sonarr URL needs its API key too")).to_be_visible()
    expect(settings).to_be_in_viewport(ratio=1)

    sonarr.fill(SONARR_URL)
    save.click()
    expect(save).to_be_disabled()
    expect(settings).to_be_in_viewport(ratio=1)
    assert not visits
    page.evaluate("location.hash = '#/series'")
    expect(movies_tab).to_be_hidden()


def test_movies_stays_visible_when_series_answers_after_the_radarr_save(downstream, tmp_path, page: Page):
    page.set_viewport_size({"width": 1280, "height": 480})
    held = []
    page.route("**/api/state", lambda route: held.append((route, route.fetch())))
    visit(downstream, tmp_path, page, "settings/connections")
    radarr = page.get_by_role("region", name="Radarr")
    radarr.get_by_label("URL").fill(RADARR_URL)
    radarr.get_by_label("API Key").fill(RADARR_KEY)
    save = page.get_by_role("button", name="Save", exact=True)
    save.click()
    expect(save).to_be_disabled()
    nav = page.get_by_role("navigation", name="DownStream")

    route, response = held[0]
    route.fulfill(response=response)
    page.unroute("**/api/state")
    page.evaluate("location.hash = '#/series'")
    expect(page.get_by_role("button", name="Movies", exact=True)).to_be_visible()
    expect(nav.get_by_role("link", name="Settings")).to_be_in_viewport(ratio=1)


def test_saving_a_radarr_draft_from_display_shows_movies(downstream, tmp_path, page: Page):
    page.set_viewport_size({"width": 1280, "height": 480})
    visit(downstream, tmp_path, page, "series")
    settings_place(page, "Connections")
    radarr = page.get_by_role("region", name="Radarr")
    radarr.get_by_label("URL").fill(RADARR_URL)
    radarr.get_by_label("API Key").fill(RADARR_KEY)
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    expect(page.get_by_role("heading", name="Display", level=1)).to_be_visible()
    expect(settings_rail(page).get_by_role("link", name=re.compile(r"^Connections"))).to_contain_text("Unsaved")
    page.get_by_role("button", name="Close settings").click()
    page.locator("dialog.sheet[open]").get_by_role("button", name="Save Changes").click()
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Movies", exact=True)).to_be_visible()


def test_a_late_save_does_not_bring_movies_back_after_removing_radarr(downstream, tmp_path, page: Page):
    page.set_viewport_size({"width": 1280, "height": 480})
    held = hold_saves(page)
    visit(downstream, tmp_path, page, "settings/connections")
    main = page.get_by_role("main")
    radarr = main.get_by_role("region", name="Radarr")
    url = radarr.get_by_label("URL")
    url.fill(RADARR_URL)
    radarr.get_by_label("API Key").fill(RADARR_KEY)
    save = page.get_by_role("button", name="Save", exact=True)
    save.click()
    first = held_one(page, held)
    response = first.fetch()

    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections")).click()
    expect(url).to_have_value(RADARR_URL)
    url.fill("")
    save.click()
    expect(save).to_be_disabled()
    with page.expect_request_finished(lambda request: request == first.request):
        first.fulfill(response=response)
    expect(url).to_have_value("")
    page.evaluate("location.hash = '#/series'")
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Movies", exact=True)).to_be_hidden()


LIBRARY_LINK = {True: "#/movies", False: "#/series"}  # with Radarr and without, once Movies was the last tab open
BACKUPS = pytest.mark.parametrize("backed_up", [True, False], ids=["backup-with-radarr", "backup-without-radarr"])


def visit_movies(downstream, tmp_path, page: Page, *, radarr: bool):
    """Movies opened with Radarr set up or not: the server, and the sidebar's Library link."""
    page.set_viewport_size({"width": 1280, "height": 800})
    server = visit(downstream, tmp_path, page, "movies", (with_radarr if radarr else configured)(tmp_path))
    library = page.get_by_role("navigation", name="DownStream").get_by_role("link", name="Library")
    expect(library).to_have_attribute("href", LIBRARY_LINK[radarr])
    page.evaluate("window.sameDocument = true")  # gone after a reload
    return server, library


def settings_place(page: Page, name: str):
    """Settings, then one of its places, from anywhere in the app."""
    if "/#/settings" not in page.url:
        page.get_by_role("navigation", name="DownStream").get_by_role("link", name="Settings").click()
    settings_rail(page).get_by_role("link", name=re.compile(rf"^{name}\b")).click()


def save_radarr(page: Page, *, radarr: bool):
    """Radarr's address typed or cleared in Connections, and Save pressed."""
    settings_place(page, "Connections")
    region = page.get_by_role("region", name="Radarr")
    region.get_by_label("URL").fill(RADARR_URL if radarr else "")
    if radarr:
        region.get_by_label("API Key").fill(RADARR_KEY)
    page.get_by_role("button", name="Save", exact=True).click()


def restore_backup(page: Page, server, backup, *, radarr: bool):
    """A backup with Radarr or without it, restored from Maintenance."""
    backup.write_text(server.web.backup_text((with_radarr if radarr else configured)(backup.parent)))
    settings_place(page, "Maintenance")
    restore_from_maintenance(page, backup)
    assert bool(server.config()["settings"].get("radarr_url")) is radarr


def start_restore(page: Page, backup):
    page.get_by_role("button", name="Restore From Backup").click()
    sheet = page.locator("dialog.sheet[open]")
    with page.expect_file_chooser() as chooser:
        sheet.get_by_role("button", name="Choose File").click()
    chooser.value.set_files(backup)
    sheet.get_by_label("Password").fill(PASSWORD)
    sheet.get_by_role("button", name="Restore").click()


def restore_from_maintenance(page: Page, backup):
    start_restore(page, backup)
    expect(page.locator("dialog.sheet[open]")).to_be_hidden()


def state_requests(page: Page) -> tuple[list, list]:
    """The state requests asked from here on, and the ones that ended."""
    asked, ended = [], []
    for event, seen in (("request", asked), ("requestfinished", ended), ("requestfailed", ended)):
        page.on(event, lambda request, seen=seen: request.url.endswith("/api/state") and seen.append(request))
    return asked, ended


def hold_first_state(page: Page, asked: list, ended: list) -> list:
    """The next state answer, as the server gives it now, held until the test lets it go. Later ones go through.

    A screen joins a state request still running instead of asking its own, so the earlier ones end first."""
    held = []
    page.route("**/api/state", lambda route: route.fallback() if held else held.append((route, route.fetch())))
    for _ in range(250):
        if held or (ended and len(ended) == len(asked)):
            break
        page.wait_for_timeout(20)
    assert held or (ended and len(ended) == len(asked)), "an earlier state request is still running"
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    return held


def answer_late(page: Page, route, response):
    """A held answer let go, and the page given the time to draw it. A request the page gave up on has no answer."""
    ended = []
    for event in ("requestfinished", "requestfailed"):
        page.on(event, lambda request: ended.append(request))
    route.fulfill(response=response)
    for _ in range(250):
        if route.request.failure or route.request in ended:
            break
        page.wait_for_timeout(20)
    assert route.request.failure or route.request in ended
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def expect_library(page: Page, library, *, radarr: bool):
    """The Library link, then the Movies tab it leads to, in the document the test started with."""
    page.get_by_role("button", name="Close settings").click()
    expect(library).to_have_attribute("href", LIBRARY_LINK[radarr])
    library.click()
    expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Movies", exact=True)).to_be_visible(visible=radarr)
    assert page.evaluate("window.sameDocument")


@BACKUPS
def test_movies_follows_a_restored_backup_without_a_reload(downstream, tmp_path, page: Page, backed_up):
    server, library = visit_movies(downstream, tmp_path, page, radarr=backed_up)
    save_radarr(page, radarr=not backed_up)
    expect(library).to_have_attribute("href", LIBRARY_LINK[not backed_up])
    restore_backup(page, server, tmp_path / "backup.yaml", radarr=backed_up)
    expect_library(page, library, radarr=backed_up)


@BACKUPS
@pytest.mark.parametrize("asked", ["before-the-save", "before-the-restore"])
def test_a_state_answer_from_before_a_restore_does_not_undo_it(downstream, tmp_path, page: Page, backed_up, asked):
    """The late answer says the opposite of the backup. A save between the two says the same as the backup."""
    asked_state, ended_state = state_requests(page)
    server, library = visit_movies(downstream, tmp_path, page, radarr=backed_up != (asked == "before-the-save"))
    if asked == "before-the-restore":
        save_radarr(page, radarr=not backed_up)
        expect(library).to_have_attribute("href", LIBRARY_LINK[not backed_up])
        page.evaluate("location.hash = '#/schedule'")
        expect(page.get_by_role("heading", name="Schedule", level=1)).to_be_visible()
    held = hold_first_state(page, asked_state, ended_state)
    settings_place(page, "Maintenance")
    for _ in range(250):
        if held:
            break
        page.wait_for_timeout(20)
    assert held
    assert bool(held[0][1].json()["config"]["settings"].get("radarr_url")) is not backed_up
    if asked == "before-the-save":
        save_radarr(page, radarr=backed_up)
        expect(library).to_have_attribute("href", LIBRARY_LINK[backed_up])
    restore_backup(page, server, tmp_path / "backup.yaml", radarr=backed_up)
    expect(library).to_have_attribute("href", LIBRARY_LINK[backed_up])
    answer_late(page, *held[0])
    expect_library(page, library, radarr=backed_up)


@BACKUPS
def test_a_save_answered_after_a_restore_does_not_undo_it(downstream, tmp_path, page: Page, backed_up):
    server, library = visit_movies(downstream, tmp_path, page, radarr=backed_up)
    held = hold_saves(page)
    save_radarr(page, radarr=not backed_up)
    save = held_one(page, held)
    response = save.fetch()  # saved before the restore, its answer still on the way
    restore_backup(page, server, tmp_path / "backup.yaml", radarr=backed_up)
    answer_late(page, save, response)
    expect_library(page, library, radarr=backed_up)


def test_radarr_is_tested_and_saved_in_settings_without_its_key_coming_back(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "settings/connections")  # beside Sonarr (#196)
    radarr = page.get_by_role("region", name="Radarr")
    radarr.get_by_label("URL").fill("http://radarr-down.test:7878")
    radarr.get_by_label("API Key").fill(RADARR_KEY)
    radarr.get_by_role("button", name="Test").click()
    expect(radarr.get_by_text("Can't reach Radarr")).to_be_visible()  # no answer at that address
    radarr.get_by_label("URL").fill(RADARR_URL)
    radarr.get_by_label("API Key").fill("not-the-radarr-key")
    radarr.get_by_role("button", name="Test").click()
    expect(radarr.get_by_text("Radarr refused the API key")).to_be_visible()
    radarr.get_by_label("API Key").fill(RADARR_KEY)
    radarr.get_by_role("button", name="Test").click()
    expect(radarr.get_by_text("Connected · 5.14.0")).to_be_visible()
    radarr.get_by_label("Downloads Folder").fill("/movies/downloads")
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: server.config()["settings"].get("radarr_api_key") == RADARR_KEY)
    saved = server.config()["settings"]
    assert (saved["radarr_url"], saved["radarr_downloads"]) == (RADARR_URL, "/movies/downloads")
    shown = page.request.get(f"{server.url}/api/ui/config", headers=HEADERS)
    assert RADARR_KEY not in shown.text() and shown.json()["config"]["settings"]["radarr_api_key_set"] is True
    page.reload()
    radarr = page.get_by_role("region", name="Radarr")
    expect(radarr.get_by_label("URL")).to_have_value(RADARR_URL)
    expect(radarr.get_by_label("API Key")).to_have_value("")  # saved: the field shows only that a key is set
    expect(radarr.get_by_label("API Key")).to_have_attribute("placeholder", "••••••••••")
    radarr.get_by_role("button", name="Test").click()  # the saved key, for the address it was saved with
    expect(radarr.get_by_text("Connected · 5.14.0")).to_be_visible()
    radarr.get_by_label("URL").fill("http://radarr-elsewhere.test:7878")
    radarr.get_by_role("button", name="Test").click()  # never the saved key to another address
    expect(radarr.get_by_text("Enter the API key to test this Radarr")).to_be_visible()
    assert_accessible(page)


def test_leaving_settings_hub_keeps_wrong_password_off_the_proxy_draft(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings")
    settings_rail(page).get_by_role("link", name="Account").click()
    page.get_by_label("Reverse-Proxy Auth Header").fill("X-Auth-User")
    page.get_by_label("Trusted Proxy CIDRs").fill("127.0.0.1/32")
    page.go_back()
    expect(page.get_by_role("heading", name="Display", exact=True)).to_be_visible()

    close = page.get_by_role("button", name="Close settings")
    close.click()
    dialog = page.locator("dialog.sheet[open]")
    dialog.get_by_label("Password").fill("wrong-password")
    with page.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/api/ui/config")) as response:
        dialog.get_by_role("button", name="Save Changes").click()
    assert response.value.status == 403
    expect(on_screen(dialog, "Wrong password")).to_be_visible()
    dialog.get_by_role("button", name="Continue Editing").click()
    expect(dialog).to_have_count(0)

    # A fresh sheet still sees the draft and would show any error stored on it.
    close.click()
    expect(dialog.get_by_label("Password")).to_be_visible()
    expect(on_screen(dialog, "Wrong password")).to_have_count(0)


def test_leaving_settings_with_proxy_auth_asks_password_and_error_keeps_anchor(downstream, tmp_path, page: Page):
    server = visit(downstream, tmp_path, page, "series")
    settings_place(page, "Account")
    page.get_by_label("Reverse-Proxy Auth Header").fill("X-Auth-User")
    page.get_by_label("Trusted Proxy CIDRs").fill("127.0.0.1/32")
    page.get_by_role("button", name="Close settings").click()
    dialog = page.locator("dialog.sheet[open]")
    expect(dialog.get_by_label("Password")).to_be_visible()
    expect(dialog.get_by_role("button", name="Save Changes")).to_be_disabled()
    dialog.get_by_label("Password").fill("wrong-password")
    dialog.get_by_role("button", name="Save Changes").click()
    expect(on_screen(dialog, "Wrong password")).to_be_visible()
    dialog.get_by_role("button", name="Continue Editing").click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("main").get_by_text("Wrong password")).to_have_count(0)

    expect(page).to_have_url(re.compile(r"#/settings/account$"))
    # A second non-Settings hash change while the leave prompt is open keeps Save Changes/Discard working
    page.evaluate("location.hash = '#/series'")
    page.evaluate("location.hash = '#/downloads'")
    expect(dialog.get_by_label("Password")).to_be_visible()
    dialog.get_by_label("Password").fill(PASSWORD)
    dialog.get_by_role("button", name="Save Changes").click()
    expect(page.get_by_role("heading", name="Downloads", exact=True)).to_be_visible()
    assert server.config()["settings"]["proxy_auth_header"] == "X-Auth-User"

    # A 400 validation failure from the leave sheet anchors the refusal on the field when returning to edit
    page.get_by_role("navigation").get_by_role("link", name=re.compile(r"^Settings\b")).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()
    url = page.get_by_role("region", name="Sonarr").get_by_label("URL")
    url.fill("http://sonarr.elsewhere.test:8989")
    page.get_by_role("button", name="Close settings").click()
    dialog.get_by_role("button", name="Save Changes").click()
    expect(on_screen(dialog, "A new Sonarr URL needs its API key too")).to_be_visible()
    dialog.get_by_role("button", name="Continue Editing").click()
    expect(dialog).to_have_count(0)
    expect(url).to_have_attribute("aria-invalid", "true")
    expect(
        on_screen(page.get_by_role("region", name="Sonarr"), "A new Sonarr URL needs its API key too")
    ).to_be_visible()

    # Signing out clears unsaved drafts and beforeunload so the next login starts clean
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Account\b")).click()
    sign_out_from_account(page)
    expect(page.get_by_role("button", name="Sign In")).to_be_visible()
    assert page.evaluate("() => dispatchEvent(new Event('beforeunload', { cancelable: true }))")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign In").click()
    settings_rail(page).get_by_role("link", name="Display", exact=True).click()
    settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b")).click()
    expect(page.get_by_role("region", name="Sonarr").get_by_label("URL")).to_have_value(SONARR_URL)
    expect(page.get_by_role("button", name="Save")).to_be_disabled()


def test_cached_settings_keep_the_shell_and_edits_during_refresh(downstream, tmp_path, page: Page):
    visit(downstream, tmp_path, page, "settings")
    connections = settings_rail(page).get_by_role("link", name=re.compile(r"^Connections\b"))
    expect(connections).to_be_visible()
    shell = page.evaluate_handle("() => [...document.querySelectorAll('.side, .top-utils, .tabbar, .scroll')]")
    main = page.locator("main").element_handle()
    held = []
    page.route("**/api/ui/config", lambda route: held.append(route), times=1)
    with page.expect_request("**/api/ui/config"):
        connections.click()
    route = held_one(page, held)
    cache = page.get_by_role("region", name="Downloader").get_by_label("Cache Folder")
    cache.fill("/srv/mine")
    assert page.evaluate("nodes => nodes.length === 4 && nodes.every(node => node.isConnected)", shell)
    assert not main.evaluate("element => element.isConnected")
    answer = route.fetch().json()
    answer["config"]["settings"]["cache_dir"] = "/srv/elsewhere"
    with page.expect_response("**/api/ui/config"):
        route.fulfill(json=answer)
    page.wait_for_timeout(200)
    expect(cache).to_have_value("/srv/mine")
    expect(cache).to_be_focused()


@pytest.mark.parametrize("width,height", [(1280, 800), (390, 844)])
def test_settings_rail_opens_every_real_page_and_returns_to_library(downstream, tmp_path, page: Page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    visit(downstream, tmp_path, page, "series")
    opener = page.get_by_role("navigation", name="DownStream").get_by_role("link", name="Settings")
    expect(page.locator('[data-item-key="900001"]')).to_be_visible()
    offset = page.locator(".scroll").evaluate("el => { el.scrollTop = 150; return el.scrollTop }")
    opener.press("Enter")
    panel = page.get_by_role("dialog", name="Settings", exact=True)
    rail = panel.get_by_role("navigation", name="Settings sections")
    expect(panel).to_be_visible()
    expect(panel.get_by_role("heading", name="Display", exact=True)).to_be_focused()
    expect(panel.get_by_role("group", name="Appearance").get_by_role("button")).to_have_count(3)
    groups = {
        "Personal": [
            ("Account", "settings/account"),
            ("Display", "settings/display"),
            ("Notification delivery", "settings/notifications"),
        ],
        "Library": [
            ("Audio preferences", "settings/audio"),
            ("Availability", "settings/availability"),
            ("Languages", "downloads/languages"),
            ("Services", "services"),
        ],
        "Downloads": [
            ("Automation", "settings/automation"),
            ("Scheduler", "settings/scheduler"),
            ("Download Profiles", "settings/profiles"),
            ("Downloader", "settings/downloader"),
            ("Statistics", "downloads/stats"),
        ],
        "System": [
            ("Backups", "settings/backups"),
            ("Connections", "settings/connections"),
            ("Devices", "services/devices"),
            ("Maintenance", "settings/maintenance"),
        ],
    }
    expect(rail.get_by_role("link")).to_have_count(sum(map(len, groups.values())))
    for i, (group, items) in enumerate(groups.items()):
        section = rail.get_by_role("group").nth(i)
        expect(section).to_have_accessible_name(group)
        for j, (label, path) in enumerate(items):
            link = section.get_by_role("link").nth(j)
            expect(link).to_have_accessible_name(label)
            expect(link).to_have_attribute("href", f"#/{path}")
            link.click()
            expect(page).to_have_url(re.compile(rf"#/{path}$"))
            expect(rail.locator('[aria-current="page"]')).to_have_accessible_name(label)
            expect(rail.locator('[aria-current="true"]')).to_have_accessible_name(group)
            expect(panel.get_by_role("heading", level=1, name=label, exact=True)).to_be_visible()
            expect(panel.get_by_role("button", name="Close settings")).to_be_in_viewport(ratio=1)
            expect(link).to_be_in_viewport(ratio=1)
            assert panel.evaluate(
                "el => [...el.querySelectorAll('nav, .scroll')].every(n => n.scrollWidth <= n.clientWidth)"
            )
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(page).to_have_url(re.compile(r"#/series$"))
    expect(opener).to_be_focused()
    expect(page.locator(".scroll")).to_have_js_property("scrollTop", offset)


def test_settings_rail_selects_one_downloads_page_for_legacy_and_nested_links(downstream, tmp_path, screen: Page):
    server = visit(downstream, tmp_path, screen, "settings")
    rail = screen.get_by_role("navigation", name="Settings sections")
    for path, title, item in (
        ("quality", "Quality", "Download Profiles"),
        ("quality/new", "New Quality Priority", "Download Profiles"),
        ("downloads", "Downloads", "Downloader"),
        ("options", "Download Options", "Downloader"),
    ):
        screen.goto(f"{server.url}/#/settings/{path}")
        expect(screen).to_have_url(f"{server.url}/#/settings/{path}")
        expect(screen.get_by_role("heading", level=1, name=title, exact=True)).to_be_visible()
        expect(rail.locator('[aria-current="page"]')).to_have_count(1)
        expect(rail.locator('[aria-current="page"]')).to_have_accessible_name(item)
        expect(rail.locator('[aria-current="true"]')).to_have_accessible_name("Downloads")


def test_settings_close_and_browser_back_protect_edits(downstream, tmp_path, screen: Page):
    visit(downstream, tmp_path, screen, "downloads")
    opener = screen.get_by_role("navigation", name="DownStream").get_by_role("link", name="Settings")
    opener.click()
    panel = screen.get_by_role("dialog", name="Settings", exact=True)
    rail = panel.get_by_role("navigation", name="Settings sections")
    rail.get_by_role("link", name="Connections").click()
    cache = panel.get_by_label("Cache Folder")
    cache.fill("/srv/keep")
    prompt = screen.get_by_role("dialog", name="Save Changes to Settings?")
    for dismiss in (
        lambda: panel.get_by_role("button", name="Close settings").click(),
        lambda: screen.mouse.click(4, 4),
        lambda: screen.keyboard.press("Escape"),
    ):
        dismiss()
        prompt.get_by_role("button", name="Continue Editing").click()
        expect(cache).to_have_value("/srv/keep")
        expect(screen).to_have_url(re.compile(r"#/settings/connections$"))
    rail.get_by_role("link", name="Services").click()
    prompt.get_by_role("button", name="Continue Editing").click()
    expect(cache).to_have_value("/srv/keep")
    expect(screen).to_have_url(re.compile(r"#/settings/connections$"))
    rail.get_by_role("link", name="Download Profiles").click()
    expect(panel.get_by_role("heading", name="Download Profiles", exact=True)).to_be_visible()
    expect(rail.get_by_role("link", name="Connections")).to_contain_text("Unsaved")
    screen.keyboard.press("Escape")
    prompt.get_by_role("button", name="Continue Editing").click()
    rail.get_by_role("link", name="Connections").click()
    expect(cache).to_have_value("/srv/keep")
    screen.go_back()
    expect(panel.get_by_role("heading", name="Download Profiles", exact=True)).to_be_visible()
    screen.go_back()
    expect(cache).to_have_value("/srv/keep")
    screen.go_back()
    expect(panel.get_by_role("heading", name="Display", exact=True)).to_be_visible()
    screen.go_back()
    prompt.get_by_role("button", name="Continue Editing").click()
    expect(screen).to_have_url(re.compile(r"#/settings$"))
    expect(rail.get_by_role("link", name="Connections")).to_contain_text("Unsaved")
    screen.go_back()
    prompt.get_by_role("button", name="Discard Changes").click()
    expect(opener).to_be_focused()
    expect(screen).to_have_url(re.compile(r"#/downloads$"))


def test_settings_scrolls_independently_and_closes_a_direct_link(downstream, tmp_path, screen: Page):
    screen.set_viewport_size({**screen.viewport_size, "height": 390})
    screen.emulate_media(reduced_motion="reduce")
    visit(downstream, tmp_path, screen, "settings/connections")
    panel = screen.get_by_role("dialog", name="Settings", exact=True)
    rail = panel.get_by_role("navigation", name="Settings sections")
    content = panel.locator(".scroll")
    title = panel.get_by_role("heading", name="Connections", level=1)
    close = panel.get_by_role("button", name="Close settings")
    expect(panel.get_by_label("Cache Folder")).to_be_visible()
    expect(title).to_be_focused()
    expect(rail.get_by_role("link", name="Connections")).to_be_in_viewport(ratio=1)
    heading_box, close_box = title.bounding_box(), close.bounding_box()
    assert heading_box["x"] + heading_box["width"] <= close_box["x"]
    offset = rail.evaluate("el => el.scrollTop")
    assert offset > 0
    content.evaluate("el => el.scrollTop = el.scrollHeight")
    scrolled = content.evaluate("el => el.scrollTop")
    assert scrolled > 0
    assert rail.evaluate("el => el.scrollTop") == offset
    rail.evaluate("el => el.scrollTop = 0")
    assert content.evaluate("el => el.scrollTop") == scrolled
    assert (title.bounding_box(), close.bounding_box()) == (heading_box, close_box)
    rail.get_by_role("link", name="Account").click()
    expect(panel.get_by_role("heading", name="Account", level=1)).to_be_focused()
    expect(content).to_have_js_property("scrollTop", 0)
    panel.get_by_role("button", name=re.compile("^Password")).click()
    expect(screen.get_by_label("Current Password")).to_be_visible()
    screen.keyboard.press("Escape")
    expect(screen.get_by_label("Current Password")).to_be_hidden()
    expect(panel.get_by_role("button", name=re.compile("^Password"))).to_be_focused()
    close.click()
    expect(panel).to_be_hidden()
    expect(screen.get_by_role("heading", name="Home", level=1)).to_be_focused()


@pytest.mark.parametrize("entry,destination", [("Stats", "Statistics"), ("Languages", "Languages")])
def test_settings_returns_focus_to_the_downloads_link(downstream, tmp_path, page: Page, entry, destination):
    page.set_viewport_size({"width": 390, "height": 480})
    visit(downstream, tmp_path, page, "downloads")
    link = page.get_by_role("navigation", name="More downloads").get_by_role("link", name=entry)
    link.press("Enter")
    rail = page.get_by_role("navigation", name="Settings sections")
    expect(rail.locator('[aria-current="page"]')).to_have_accessible_name(destination)
    rail.get_by_role("link", name="Devices").click()
    expect(page.get_by_role("heading", name="Devices", level=1)).to_be_visible()
    page.get_by_role("button", name="Close settings").click()
    expect(page).to_have_url(re.compile(r"#/downloads$"))
    expect(link).to_be_focused()
