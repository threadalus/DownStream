"""Decryption devices (#462): the core path at a phone's width and a desktop's, then each state and refusal as a person
sees it. A refusal shows in the server's own words, so each test asks the server for them."""

import base64
import re

import pytest
import yaml

from playwright.sync_api import Page, expect

from beta_harness import (
    HEADERS,
    PLAYREADY,
    REVOKED,
    WIDEVINE,
    assert_accessible,
    configured,
    device_file,
    devised,
    on_screen,
    wait_until,
)

YAML = "downloader/downstream.yaml"


def visit(downstream, tmp_path, page: Page, *, devices: bool = True, before=None):
    server = downstream(configured(tmp_path))
    server.log_in(page)
    if devices:
        devised(server)
    if before:
        before(server)
    page.goto(f"{server.url}/#/services/devices")
    expect(page.get_by_role("heading", name="Devices", level=1)).to_be_visible()
    return server


def card(page: Page, name: str):
    return page.get_by_role("region", name=name, exact=True)


def show(page: Page, which: str) -> None:
    """A phone shows the devices or what uses them, by its switch; wide, both are there."""
    expect(page.locator(".devcols")).to_be_attached()  # drawn, not still loading
    switch = page.get_by_role("radio", name=re.compile(rf"^{which}"))
    if switch.is_visible():
        switch.check()


def closed(page: Page) -> None:
    """The sheet or question has gone, not just begun to fade: what is checked next is the page."""
    expect(page.locator("dialog[open]")).to_have_count(0)
    page.wait_for_function("() => document.getAnimations().every(a => a.effect.getTiming().iterations === Infinity)")


def confirm(page: Page, action: str) -> None:
    page.get_by_role("alertdialog").get_by_role("button", name=action).click()
    closed(page)


def test_core_path_devices(downstream, tmp_path, screen: Page):
    page = screen
    server = visit(downstream, tmp_path, page)
    expect(card(page, WIDEVINE)).to_contain_text("Widevine · Android · L3 · Google Pixel 6")
    expect(card(page, WIDEVINE)).to_contain_text("Default")
    expect(card(page, PLAYREADY)).to_contain_text("Expires")
    assert_accessible(page)

    card(page, WIDEVINE).get_by_role("button", name=f"Test {WIDEVINE}").click()
    expect(card(page, WIDEVINE).get_by_text(re.compile(r"^Passed · .* · 4 keys$"))).to_be_visible()

    # Add a device file: read by the browser, sent once, then tested
    page.locator("input[data-add]").set_input_files(
        files=[
            {
                "name": f"{REVOKED}.wvd",
                "mimeType": "application/octet-stream",
                "buffer": device_file("Widevine"),
            }
        ]
    )
    expect(card(page, REVOKED)).to_be_visible()
    expect(on_screen(page, "Not Added")).to_have_count(0)
    assert (tmp_path / "downloader" / "WVDs" / f"{REVOKED}.wvd").read_bytes() == device_file("Widevine")
    card(page, REVOKED).get_by_role("button", name=f"Test {REVOKED}").click()
    expect(card(page, REVOKED).get_by_text("The device is revoked: the licence server refused it")).to_be_visible()

    # Which device a service uses; a device in use is not deleted
    show(page, "In Use")
    page.get_by_label("Widevine for Apple TV+").select_option(REVOKED)
    expect(page.get_by_label("Widevine for Apple TV+")).to_have_value(REVOKED)
    wait_until(lambda: f"ATVP: {REVOKED}" in (tmp_path / YAML).read_text())
    show(page, "Devices")
    card(page, REVOKED).get_by_role("button", name=f"Delete {REVOKED}").click()
    confirm(page, "Delete")
    expect(card(page, REVOKED).get_by_role("alert")).to_have_text(
        f"{REVOKED} is used by ATVP: pick another device for them first"
    )
    show(page, "In Use")
    page.get_by_label("Widevine for Apple TV+").select_option("")
    expect(page.get_by_label("Widevine for Apple TV+")).to_have_value("")
    wait_until(lambda: "ATVP" not in (tmp_path / YAML).read_text())
    show(page, "Devices")
    card(page, REVOKED).get_by_role("button", name=f"Delete {REVOKED}").click()
    confirm(page, "Delete")
    expect(card(page, REVOKED)).to_have_count(0)
    assert not (tmp_path / "downloader" / "WVDs" / f"{REVOKED}.wvd").exists()

    # Reprovision keeps the old file: its question is not a red one
    card(page, PLAYREADY).get_by_role("button", name=f"Reprovision {PLAYREADY}").click()
    expect(page.get_by_role("alertdialog").get_by_role("button", name="Reprovision")).not_to_have_class(
        re.compile("danger")
    )
    confirm(page, "Reprovision")
    expect(page.locator("#live")).to_have_text(f"{PLAYREADY} reprovisioned; the old file is kept")
    assert server.downloader.tested[-1] == f"reprovision {PLAYREADY}"

    # A remote device: its secret goes to the server and only shows as saved
    page.get_by_role("button", name="Add Remote").click()
    sheet = page.get_by_role("dialog", name="Remote Device")
    sheet.get_by_label("Name", exact=True).fill("labs")
    sheet.get_by_label("Secret").fill("remote-secret-0001")
    sheet.get_by_role("button", name="Save").click()
    closed(page)
    expect(card(page, "labs")).to_contain_text("Secret Saved")
    assert "remote-secret-0001" not in page.content()
    assert_accessible(page)


def test_a_remote_device_is_edited_without_its_secret(downstream, tmp_path, screen: Page):
    page = screen
    visit(downstream, tmp_path, page)
    page.get_by_role("button", name="Add Remote").click()
    sheet = page.get_by_role("dialog", name="Remote Device")
    sheet.get_by_label("Name", exact=True).fill("pywv")
    sheet.get_by_label("Kind").select_option("widevine")
    expect(sheet.get_by_role("button", name="Save")).to_have_attribute("aria-disabled", "true")  # Host first
    sheet.get_by_label("Host").fill("https://cdm.example.com")
    sheet.get_by_role("button", name="Save").click()
    expect(sheet.get_by_role("alert")).to_have_text("Its secret (API key)")  # the server's words, in the sheet
    sheet.get_by_label("Secret").fill("pywv-secret")
    sheet.get_by_role("button", name="Save").click()
    expect(card(page, "pywv")).to_contain_text("cdm.example.com")
    card(page, "pywv").get_by_role("button", name="Edit pywv").click()
    sheet = page.get_by_role("dialog", name="pywv")
    expect(sheet.get_by_label("Secret")).to_have_value("")
    expect(sheet.get_by_label("Secret")).to_have_attribute("placeholder", "••••••••••")
    sheet.get_by_label("Device Name").fill("pixel")
    sheet.get_by_role("button", name="Save").click()
    expect(card(page, "pywv")).to_contain_text("pixel")
    assert "pywv-secret" in (tmp_path / YAML).read_text()  # kept: an empty Secret leaves it as it was
    # Another kind: none of the old kind's fields go back with it
    card(page, "pywv").get_by_role("button", name="Edit pywv").click()
    sheet = page.get_by_role("dialog", name="pywv")
    sheet.get_by_label("Kind").select_option("playready")
    sheet.get_by_label("Host").fill("https://cdm.example.com/playready")
    sheet.get_by_label("Secret").fill("pr-secret")
    sheet.get_by_role("button", name="Save").click()
    closed(page)
    saved = yaml.safe_load((tmp_path / YAML).read_text())["remote_cdm"][0]
    assert (saved["device_type"], saved["security_level"]) == (
        "PLAYREADY",
        3000,
    ) and "system_id" not in saved
    # PlayReady servers such as UniDL mount without a /playready suffix
    card(page, "pywv").get_by_role("button", name="Edit pywv").click()
    sheet = page.get_by_role("dialog", name="pywv")
    sheet.get_by_label("Host").fill("https://cdm.example.com/cdm")
    sheet.get_by_label("Secret").fill("pr-secret-2")
    sheet.get_by_role("button", name="Save").click()
    closed(page)
    saved = yaml.safe_load((tmp_path / YAML).read_text())["remote_cdm"][0]
    assert saved["host"] == "https://cdm.example.com/cdm" and saved["secret"] == "pr-secret-2"


def test_no_devices_and_a_refused_file(downstream, tmp_path, screen: Page):
    page = screen
    server = visit(downstream, tmp_path, page, devices=False)
    expect(page.get_by_role("heading", name="No Decryption Devices")).to_be_visible()
    refusal = page.request.post(
        f"{server.url}/api/cdm/add",
        headers=HEADERS,
        data={"filename": "broken.wvd", "data": base64.b64encode(b"nope").decode()},
    ).text()
    page.locator("input[data-add]").set_input_files(
        files=[
            {
                "name": "broken.wvd",
                "mimeType": "application/octet-stream",
                "buffer": b"nope",
            }
        ]
    )
    expect(page.get_by_role("alert")).to_contain_text(refusal)
    expect(on_screen(page, "Not Added")).to_be_visible()
    assert_accessible(page)


def test_the_devices_cannot_be_read(downstream, tmp_path, screen: Page):
    from pathlib import Path
    from downstream.downloader.core.engine import EnginePaths

    page = screen

    def hide_config(s):
        s.web.sonarr_sync.SETTINGS.update(downloader_config_dir="")
        p = s.downloader.engine._system._paths
        s.downloader.engine._system._paths = EnginePaths(
            config=Path(""),
            cookies=p.cookies,
            cache=p.cache,
            wvds=p.wvds,
            prds=p.prds,
            downloads=p.downloads,
            temp=p.temp,
        )

    server = visit(
        downstream,
        tmp_path,
        page,
        devices=False,
        before=hide_config,
    )
    said = page.request.get(f"{server.url}/api/cdm").json()["error"]
    expect(page.get_by_role("heading", name="Can’t Read the Devices")).to_be_visible()
    expect(on_screen(page, said)).to_be_visible()
    assert_accessible(page)


def test_read_only_and_not_described(downstream, tmp_path, screen: Page):
    page = screen

    def broken(server):
        (server.data / YAML).write_text(f"cdm: {{default: {WIDEVINE}}}\n")  # a flow mapping: not edited in place
        server.downloader.described = None  # serve without the /api/cdm routes

    server = visit(downstream, tmp_path, page, before=broken)
    expect(on_screen(page, "Read Only")).to_be_visible()
    expect(page.get_by_role("link", name="Open Downloader")).to_have_attribute("href", "#/settings/downloader")
    expect(on_screen(page, page.request.get(f"{server.url}/api/cdm").json()["details_error"])).to_be_visible()
    expect(page.get_by_role("button", name="Add Remote")).to_be_disabled()
    expect(card(page, WIDEVINE).get_by_role("button", name=f"Delete {WIDEVINE}")).to_be_disabled()
    show(page, "In Use")
    expect(page.get_by_label("Widevine for Apple TV+")).to_be_disabled()
    assert_accessible(page)


def test_routes_as_downloader_yaml_writes_them(downstream, tmp_path, screen: Page):
    """No default yet, a service's key in another case, a dual-DRM route editable in GUI, and an advanced nested dict read-only."""
    page = screen

    def routes(server):
        (server.data / YAML).write_text(
            f"serve:\n  api_secret: x\ncdm:\n  atvp: {PLAYREADY}\n  DSNP:\n    widevine: {WIDEVINE}\n"
        )
        (server.data / "downloader" / "WVDs" / "none.wvd").write_bytes(
            device_file("Widevine")
        )  # its name is No Device's value
        (server.data / "downloader" / "WVDs" / "Café.wvd").write_bytes(device_file("Widevine"))  # a name cdm.NAME takes

    visit(downstream, tmp_path, page, before=routes)
    show(page, "In Use")
    expect(page.get_by_label("PlayReady for Apple TV+")).to_have_value(PLAYREADY)
    expect(page.get_by_label("No CDM for Apple TV+")).not_to_be_checked()
    expect(page.get_by_label("Widevine for Apple TV+").locator('option[value="Café"]')).to_have_count(1)
    show(page, "Devices")
    expect(card(page, PLAYREADY)).to_contain_text("Apple TV+")  # used by, as its name
    show(page, "In Use")
    expect(page.get_by_label("Widevine for Disney+")).to_have_value(WIDEVINE)
    default = page.get_by_label("Widevine for Default")
    expect(default).to_have_value("")
    default.select_option(WIDEVINE)
    wait_until(lambda: f"default: {WIDEVINE}" in (tmp_path / YAML).read_text())


def reads(server) -> tuple[int, int]:
    """How often the engine was asked for the device inventory, and for the service list."""
    engine = server.downloader.engine
    return len(engine.recorded("cdm.inventory")), len(engine.recorded("catalogue.list_services"))


def counted(downstream, tmp_path, page: Page):
    """Signed in, where only the Devices screen asks the engine: /api/state, which every screen opens with and which also
    lists the services, is answered from a copy."""
    server = downstream(configured(tmp_path))
    server.log_in(page)
    devised(server)
    state = page.request.get(f"{server.url}/api/state").json()
    page.route("**/api/state", lambda route: route.fulfill(json=state))
    server.downloader.engine.calls.clear()
    return server


def opened(page: Page, server, hash: str, heading: str) -> None:
    page.goto(f"{server.url}/{hash}")
    expect(page.get_by_role("heading", name=heading, level=1)).to_be_visible()


def test_each_visit_reads_the_devices_and_services_once(downstream, tmp_path, page: Page):
    """One read for the devices, what uses them and the services, and a new one each visit (#570)."""
    server = counted(downstream, tmp_path, page)
    opened(page, server, "#/services/devices", "Devices")
    expect(card(page, WIDEVINE)).to_contain_text("Default")
    expect(card(page, PLAYREADY)).to_be_visible()
    expect(page.get_by_label("Widevine for Default")).to_have_value(WIDEVINE)
    expect(page.get_by_label("Widevine for Disney+")).to_have_value("")
    assert reads(server) == (1, 1)

    # Meanwhile a device arrives, another goes, a route changes and a service is removed
    opened(page, server, "#/downloads/stats", "Stats")
    folder = tmp_path / "downloader"
    (folder / "WVDs" / "new_l3.wvd").write_bytes(device_file("Widevine"))
    (folder / "PRDs" / f"{PLAYREADY}.prd").unlink()
    config = yaml.safe_load((tmp_path / YAML).read_text())
    (tmp_path / YAML).write_text(yaml.safe_dump({**config, "cdm": {"default": "new_l3", "ATVP": WIDEVINE}}))
    server.downloader.services = [s for s in server.downloader.services if s["tag"] != "DSNP"]
    opened(page, server, "#/services/devices", "Devices")
    expect(card(page, "new_l3")).to_contain_text("Default")
    expect(card(page, PLAYREADY)).to_have_count(0)
    expect(page.get_by_label("Widevine for Default")).to_have_value("new_l3")
    expect(page.get_by_label("Widevine for Apple TV+")).to_have_value(WIDEVINE)
    expect(page.get_by_label("Widevine for Disney+")).to_have_count(0)
    assert reads(server) == (2, 2)


@pytest.mark.parametrize("failed", ["inventory", "services", "inventory and services"])
def test_a_failed_read_leaves_the_rest_and_is_not_kept(downstream, tmp_path, page: Page, failed: str):
    server = counted(downstream, tmp_path, page)
    engine, refusal = server.downloader.engine, "The engine did not answer"
    if "inventory" in failed:
        engine.fail_next("cdm.inventory", server.downloader.error(503, refusal))
    if "services" in failed:
        engine.fail_next("catalogue.list_services", server.downloader.error(503, refusal))
    opened(page, server, "#/services/devices", "Devices")
    expect(card(page, WIDEVINE)).to_contain_text("Default")  # from the folders when the engine can't say
    expect(page.get_by_label("Widevine for Default")).to_have_value(WIDEVINE)
    expect(on_screen(page, refusal)).to_have_count(1 if "inventory" in failed else 0)
    expect(page.get_by_label("Widevine for Apple TV+")).to_have_count(0 if "services" in failed else 1)
    assert reads(server) == (1, 1)

    opened(page, server, "#/downloads/stats", "Stats")
    opened(page, server, "#/services/devices", "Devices")
    expect(card(page, WIDEVINE)).to_contain_text("Google Pixel 6")
    expect(page.get_by_label("Widevine for Apple TV+")).to_have_count(1)
    expect(on_screen(page, refusal)).to_have_count(0)
    assert reads(server) == (2, 2)


def test_try_again_reads_the_devices_and_services_once(downstream, tmp_path, page: Page):
    server = counted(downstream, tmp_path, page)
    page.route(re.compile(r"/api/cdm(/routes)?$"), lambda route: route.abort())
    page.goto(f"{server.url}/#/services/devices")
    expect(page.get_by_role("heading", name="Can’t Load Devices")).to_be_visible()
    assert reads(server) == (0, 0)
    page.unroute(re.compile(r"/api/cdm(/routes)?$"))
    page.get_by_role("button", name="Try Again").click()
    expect(card(page, WIDEVINE)).to_contain_text("Default")
    expect(page.get_by_label("Widevine for Default")).to_have_value(WIDEVINE)
    assert reads(server) == (1, 1)
