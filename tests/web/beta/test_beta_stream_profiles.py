import pytest
from playwright.sync_api import expect

from beta_harness import HEADERS, SERIES, SETTLED, assert_accessible, configured, jobs_for, on_screen, wait_until
from downstream.web.profiles import templates
from downstream.web.sources import listing_id


@pytest.fixture(autouse=True)
def listed_ids(monkeypatch):
    from beta_harness import FakeDownloader
    from tests.web.test_off_range_selection import preview_part

    listing = FakeDownloader._list_tracks

    def with_ids(*args, **kwargs):
        reply = listing(*args, **kwargs)
        for part in reply.episodes:
            for kind in ("video", "audio", "subtitles"):
                part[kind] = [{"id": f"{kind}-{i}", **row} for i, row in enumerate(part[kind])]
            if "download_params" in (opts := kwargs.get("options") or {}):
                part.update(preview_part(part, args[1], args[2], opts["download_params"]))
        return reply

    monkeypatch.setattr(FakeDownloader, "_list_tracks", with_ids)


def second_listing(server, service):
    """A distinct Harbor Lights listing with explicit access to the episodes under review."""
    server.downloader.titles_by_source[service, "harbor"] = [
        {"type": "episode", "season": 1, "number": n, "availability": {"access": "granted"}} for n in (1, 2, 3)
    ]


def server_with_tracks(downstream, tmp_path, page, route, *, active=False):
    cfg = configured(tmp_path)
    if active:
        cfg.update(templates())
        cfg["settings"]["quality_ladder"] = "1080p Quality HDR"
    server = downstream(cfg)
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3]] = {
        "video": [{"codec": "HEVC", "range": "HDR10", "height": 1080, "width": 1920, "bitrate": 9000}],
        "audio": [
            {"language": "en", "is_original": True, "channels": "5.1", "atmos": True, "codec": "EC3", "bitrate": 768}
        ],
        "subtitles": [{"language": "en"}],
    }
    server.log_in(page)
    page.goto(f"{server.url}/#/{route}")
    return server


def test_download_profiles_from_settings(downstream, tmp_path, screen):
    page = screen
    server = server_with_tracks(downstream, tmp_path, page, "settings")
    main = page.get_by_role("main")
    rail = page.get_by_role("navigation", name="Settings sections")
    writes = []
    page.on("request", lambda r: writes.append(r.post_data_json) if r.method == "PUT" else None)
    rail.get_by_role("link", name="Automation").click()
    page.get_by_label("Late Warning (hours)").fill("37")
    expect(rail.get_by_role("link", name="Automation")).to_contain_text("Unsaved")
    rail.get_by_role("link", name="Download Profiles").click()
    expect(page).to_have_url(f"{server.url}/#/settings/profiles")
    presets = main.get_by_role("region", name="Presets")
    expect(presets.get_by_role("link")).to_have_text([p["name"] for p in templates()["quality_ladders"]])
    expect(on_screen(page, "No Saved Profiles")).to_be_visible()
    page.wait_for_function(SETTLED)
    assert_accessible(page)
    preset = presets.get_by_role("link", name="1080p Quality HDR")
    preset.click()
    name = page.get_by_label("Name", exact=True)
    expect(name).to_have_value("1080p Quality HDR")
    rail.get_by_role("link", name="Download Profiles").click()
    preset.click()
    name.fill("Living Room")
    assert not writes and not server.downloader.jobs
    page.get_by_role("button", name="Create", exact=True).click()
    saved = main.get_by_role("region", name="Saved Profiles")
    saved.get_by_role("link", name="Living Room").click()
    expect(name).to_have_value("Living Room")
    expect(page.get_by_role("button", name="Duplicate")).to_be_visible()
    assert len(writes) == 1 and set(writes[0]["changed"]) == {"quality_ladders", "scoring_rules"}
    assert server.config()["quality_ladders"][-1]["profile"] and not server.downloader.jobs
    rail.get_by_role("link", name="Download Profiles").click()
    rail.get_by_role("link", name="Automation").click()
    expect(page.get_by_label("Late Warning (hours)")).to_have_value("37")


def test_profile_actions_return_to_download_profiles(downstream, tmp_path, page):
    server_with_tracks(downstream, tmp_path, page, "settings/profiles", active=True)
    saved = page.get_by_role("region", name="Saved Profiles")
    saved.get_by_role("link", name="1080p Balanced").click()
    name = page.get_by_label("Name", exact=True)
    name.fill("TV")
    page.get_by_role("button", name="Save", exact=True).click()
    saved.get_by_role("link", name="TV").click()
    page.get_by_role("button", name="Duplicate").click()
    expect(name).to_have_value("TV Copy")
    page.get_by_role("button", name="Delete Profile").click()
    page.get_by_role("alertdialog").get_by_role("button", name="Delete").click()
    expect(saved.get_by_role("link", name="TV", exact=True)).to_be_visible()
    expect(saved.get_by_role("link", name="TV Copy")).to_have_count(0)
    page.get_by_role("link", name="Quality Assignments").click()
    expect(page.get_by_label("Default", exact=True)).to_have_value("1080p Quality HDR")


def test_legacy_conversion_stays_in_quality_until_saved(downstream, tmp_path, page):
    server = server_with_tracks(downstream, tmp_path, page, "settings/quality/0")
    page.get_by_role("button", name="Convert to Download Profile").click()
    expect(page.get_by_role("button", name="Test Profile", exact=True)).to_be_visible()
    page.get_by_role("link", name="Quality", exact=True).click()
    expect(page.get_by_role("link", name="New Quality Priority")).to_be_visible()
    assert not server.config().get("quality_ladders")


def test_try_profile_and_save(downstream, tmp_path, screen):
    page = screen
    server = server_with_tracks(downstream, tmp_path, page, "settings/quality/new")
    page.get_by_label("Start from").select_option(label="1080p Quality HDR")
    expect(page.get_by_role("button", name="Test Profile", exact=True)).to_be_disabled()
    page.get_by_label("H.265 points", exact=True).fill("150")
    page.get_by_label("Test title").select_option(label="Harbor Lights")
    page.get_by_label("Test episode").select_option(value="1003")
    with page.expect_request("**/api/profiles/preview") as preview:
        page.get_by_role("button", name="Test Profile").click()
    assert preview.value.post_data_json["episodeIds"] == [1003]
    assert "sonarr" not in preview.value.post_data_json
    expect(on_screen(page, "1,650 points", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name="Test Profile", exact=True)).to_be_enabled()
    page.get_by_label("H.265 points", exact=True).fill("100")
    page.get_by_role("button", name="Test Profile", exact=True).click()
    expect(on_screen(page, "1,600 points", exact=False)).to_be_visible()
    assert not server.downloader.jobs and not server.config().get("scoring_rules")
    page.get_by_role("button", name="Create", exact=True).click()
    wait_until(lambda: bool(server.config().get("scoring_rules")))
    page.get_by_label("Movies", exact=True).select_option(label="1080p Quality HDR")
    page.get_by_role("button", name="Save", exact=True).click()
    wait_until(lambda: server.config()["settings"].get("movie_quality_ladder") == "1080p Quality HDR")


def test_editing_profile_points_preserves_the_exact_audio_codec(downstream, tmp_path, page):
    cfg = {**configured(tmp_path), **templates()}
    rule = next(r for r in cfg["scoring_rules"] if r["id"] == "plus")
    rule.update(name="Custom DD mix", value="E-AC-3")
    server = downstream(cfg)
    server.log_in(page)
    page.goto(f"{server.url}/#/settings/profiles")
    profile = page.get_by_role("region", name="Saved Profiles").get_by_role("link", name="1080p Balanced")
    profile.click()
    video = page.get_by_role("listitem").filter(has=page.get_by_label("H.265 points"))
    video.get_by_text("Shared rule settings").click()
    expect(video.get_by_label("Rule name")).to_have_value("H.265")
    row = page.get_by_role("listitem").filter(has=page.get_by_label("Custom DD mix points"))
    row.get_by_text("Shared rule settings").click()
    expect(row.get_by_label("Value", exact=True)).to_have_value("Dolby Digital+")
    row.get_by_label("Custom DD mix points").fill("250")
    page.get_by_role("button", name="Save", exact=True).click()
    wait_until(lambda: any(r["id"] == "plus" and r["points"] == 250 for r in server.config()["scoring_rules"]))
    assert next(r for r in server.config()["scoring_rules"] if r["id"] == "plus") == {**rule, "points": 250}
    assert next(r["name"] for r in server.config()["scoring_rules"] if r["id"] == "hevc") == "HEVC"

    profile.click()
    row.get_by_text("Shared rule settings").click()
    row.get_by_label("Value", exact=True).fill("Dolby Digital")
    row.get_by_label("Rule name").fill("Dolby Digital")
    page.get_by_role("button", name="Save", exact=True).click()
    wait_until(lambda: any(r["id"] == "plus" and r["value"] == "AC3" for r in server.config()["scoring_rules"]))
    assert next(r["name"] for r in server.config()["scoring_rules"] if r["id"] == "plus") == "Dolby Digital"


def test_preview_and_queue_agree(downstream, tmp_path, page):
    server = server_with_tracks(downstream, tmp_path, page, "series/900001/episodes", active=True)
    page.locator('.tick[value="1003"]').check()
    page.locator("[data-get]").click()
    dialog = page.get_by_role("dialog", name="Review Download")
    expect(dialog.get_by_text("1,600 points", exact=False)).to_be_visible()
    expect(dialog).to_contain_text("H.265")
    expect(dialog).to_contain_text("Dolby Digital+ 5.1 Atmos")
    expect(dialog).not_to_contain_text("EC3")
    expect(dialog).not_to_contain_text("HEVC")
    assert not server.downloader.jobs
    dialog.get_by_role("button", name="Download", exact=True).click()
    wait_until(lambda: jobs_for(server, "S01E03"), 15)
    job = server.downloader.job_options[jobs_for(server, "S01E03")[0]["job_id"]]
    assert job["vbitrate"] == 9000 and job["acodec"] == ["EC3"] and job["a_lang"] == ["en"]


@pytest.mark.parametrize("alternatives", ["", "different", "same"])
def test_same_tier_audio_upgrade_waits_for_approval(downstream, tmp_path, page, monkeypatch, alternatives):
    import beta_harness

    monkeypatch.setattr(
        beta_harness,
        "FILE_MEDIA",
        {
            "sourceService": "ATVP",
            "resolution": "1920x1080",
            "videoCodec": "HEVC",
            "videoDynamicRangeType": "HDR10",
            "videoBitrate": 9000000,
            "audioStreams": [{"language": "en", "codec": "EC3", "channels": "5.1", "isOriginal": True, "atmos": False}],
            "subtitleStreams": [{"language": "en"}],
        },
    )
    if alternatives:
        cfg = {**configured(tmp_path), **templates()}
        same = alternatives == "same"
        cfg["series"][900001]["sources"] = [
            {"service": "ATVP", "title": SERIES[0][3], "ladder": "1080p Balanced"},
            {"service": "ATVP" if same else "DSNP", "title": "harbor", "ladder": "1080p Quality HDR"},
        ]
        if same:
            for ladder in cfg["quality_ladders"]:
                ladder["profile"]["audio_upgrades"] = False
        server = downstream(cfg)
        second_listing(server, "ATVP" if same else "DSNP")
        for src in cfg["series"][900001]["sources"]:
            hdr = same and src["title"] == "harbor"
            server.downloader.tracks_payload_by_source[src["service"], src["title"]] = {
                "video": [
                    {
                        "codec": "HEVC",
                        "range": "HDR10P" if hdr else "HDR10",
                        "height": 1080,
                        "width": 1920,
                        "bitrate": 9000,
                    }
                ],
                "audio": [{"language": "en", "is_original": True, "channels": "5.1", "atmos": not hdr, "codec": "EC3"}],
                "subtitles": [{"language": "en"}],
            }
        server.log_in(page)
        page.goto(f"{server.url}/#/downloads/upgrades")
    else:
        server = server_with_tracks(downstream, tmp_path, page, "downloads/upgrades", active=True)
    server.web.UPGRADE_PAUSE = 0
    page.get_by_role("button", name="Check for Upgrades").click()
    gain = "Quality improvement · +300 points" if alternatives == "same" else "Audio improvement · +500 points"
    expect(on_screen(page, gain, exact=False).first).to_be_visible(timeout=6000)
    if alternatives == "same":
        expect(page.locator(".scard .sc-n").first).to_contain_text("1080p Quality HDR")
    assert not server.downloader.jobs
    page.locator(".tick").first.check()
    page.locator("[data-get]").click()
    page.get_by_role("dialog", name="Review selection").get_by_role("button", name="Queue 1").click()
    dialog = page.get_by_role("dialog", name="Review Redownload")
    expect(dialog.get_by_text("On disk", exact=False).first).to_be_visible()
    if alternatives == "different":
        dialog.get_by_label("Source").select_option(label="Disney+")
    if alternatives == "same":
        expect(dialog.get_by_text("Audio upgrades disabled", exact=False)).to_be_visible()
        expect(dialog.get_by_text("Recommended · Tier 1 · 1,400 points")).to_be_visible()
    assert not server.downloader.jobs
    with page.expect_request("**/api/ui/download") as sent:
        dialog.get_by_role("button", name="Redownload", exact=True).click()
    target = "DSNP" if alternatives == "different" else "ATVP"
    body = sent.value.post_data_json
    assert body["profile_upgrade"] is True and body["replace"] is True
    assert body["episodeFileIds"] == {"1001": 1501}
    assert body["service"] == target
    assert body["listing_id"] == listing_id({"service": target, "title": "harbor" if alternatives else SERIES[0][3]})
    wait_until(lambda: bool(server.downloader.jobs), 10)
    job_id = next(iter(server.downloader.jobs))
    assert server.downloader.jobs[job_id]["service"] == target
    if alternatives == "same":
        assert server.downloader.job_options[job_id]["range"] == ["HDR10P"]


def test_movie_manual_choice_rechecks_tracks(downstream, tmp_path, page):
    from beta_harness import FILM, FILM_PAGES, with_radarr

    cfg = {**with_radarr(tmp_path), **templates()}
    cfg["settings"]["movie_quality_ladder"] = "1080p Quality HDR"
    server = downstream(cfg)
    server.sonarr.radarr = [FILM]
    for tag, title in FILM_PAGES.items():
        server.downloader.films[tag] = [
            {"codec": "HEVC", "range": "HDR10", "width": 1920, "height": 1080, "bitrate": 5000}
        ]
        server.downloader.tracks_payload_by_source[tag, title] = {
            "audio": [{"language": "fr", "is_original": True, "channels": "5.1", "atmos": False, "codec": "EC3"}],
        }
    server.log_in(page)
    page.goto(f"{server.url}/#/movies/{FILM['tmdbId']}")
    page.get_by_role("button", name="Search Services").first.click()
    expect(on_screen(page, "Recommended · Tier 1 · 950 points")).to_be_visible()
    pick = page.get_by_role("button", name="Download from Disney+")
    server.downloader.films["DSNP"][0]["bitrate"] = 4200
    pick.click()
    page.get_by_role("button", name="Review", exact=True).click()
    page.locator("[data-confirm-download]").click()
    expect(on_screen(page, "Selected tracks changed", exact=False).first).to_be_visible()
    assert not server.downloader.jobs
    page.get_by_role("button", name="Check Again").click()
    expect(on_screen(page, "4200 kbps", exact=False)).to_be_visible()
    pick.click()
    page.get_by_role("button", name="Review", exact=True).click()
    page.locator("[data-confirm-download]").click()
    wait_until(lambda: bool(server.downloader.jobs))
    key = next(iter(server.downloader.jobs))
    assert server.downloader.jobs[key]["service"] == "DSNP"
    assert server.downloader.job_options[key]["vbitrate"] == 4200


@pytest.mark.parametrize(("second", "rate"), [("DSNP", 5000), ("ATVP", 4200), ("ATVP", 5000)])
def test_manual_episode_source_survives_revalidation(downstream, tmp_path, page, second, rate):
    cfg = {**configured(tmp_path), **templates()}
    cfg["settings"]["quality_ladder"] = "1080p Quality HDR"
    cfg["series"][900001]["sources"] = [
        {"service": "ATVP", "title": SERIES[0][3]},
        {"service": second, "title": "harbor"},
    ]
    server = downstream(cfg)
    second_listing(server, second)
    saved = server.config()["series"][900001]
    started = []
    start = server.downloader._start_job

    def record(service, title_id, **kwargs):
        started.append((service, title_id))
        return start(service, title_id, **kwargs)

    server.downloader.engine.on_call("jobs.start", record)
    for tag, title in (("ATVP", SERIES[0][3]), (second, "harbor")):
        server.downloader.tracks_payload_by_source[tag, title] = {
            "video": [
                {"codec": "HEVC", "range": "HDR10", "height": 1080, "bitrate": rate if title == "harbor" else 5000}
            ],
            "audio": [{"language": "en", "is_original": True, "channels": "5.1", "atmos": False, "codec": "EC3"}],
            "subtitles": [{"language": "en"}],
        }
    server.log_in(page)
    page.goto(f"{server.url}/#/series/900001/episodes")
    page.locator('.tick[value="1003"]').check()
    page.locator("[data-get]").click()
    dialog = page.get_by_role("dialog", name="Review Download")
    expect(dialog.get_by_text("Recommended · Tier 1 · 950 points")).to_be_visible()
    dialog.get_by_label("Source").select_option(label="Disney+" if second == "DSNP" else "Apple TV+ · Listing 2")
    with page.expect_request("**/api/ui/download") as sent:
        dialog.get_by_role("button", name="Download", exact=True).click()
    assert sent.value.post_data_json["service"] == second
    assert sent.value.post_data_json["listing_id"] == listing_id({"service": second, "title": "harbor"})
    wait_until(lambda: jobs_for(server, "S01E03"), 10)
    job = jobs_for(server, "S01E03")[0]
    assert job["service"] == second and started == [(second, "harbor")]
    assert server.downloader.job_options[job["job_id"]]["vbitrate"] == rate
    assert server.config()["series"][900001] == saved


def test_manual_redownload_explains_unknown_disk_without_claiming_an_upgrade(downstream, tmp_path, page):
    import re

    server = server_with_tracks(downstream, tmp_path, page, "series/900001", active=True)
    page.locator("[data-ep-pick]").first.click()
    picker = page.get_by_role("dialog")
    picker.get_by_role("button", name=re.compile(r"^Replace")).click()
    picker.get_by_role("button", name="Review", exact=True).click()
    picker.locator("[data-quick-confirm]").click()
    dialog = page.get_by_role("dialog", name="Review Redownload")
    expect(dialog.get_by_text("On disk · Score unknown")).to_be_visible()
    expect(dialog.get_by_text("Insufficient evidence")).to_be_visible()
    assert not server.downloader.jobs
    dialog.get_by_role("button", name="Redownload", exact=True).click()
    wait_until(lambda: bool(server.downloader.jobs), 5)


def test_rename_moves_season_service_and_movie_references_together(downstream, tmp_path, page):
    cfg = {**configured(tmp_path), **templates()}
    old, new = "1080p Balanced", "Balanced TV"
    cfg["settings"].update(quality_ladder=old, movie_quality_ladder=old)
    cfg["movies"] = {777: {"ladder": old}}
    cfg["series"][900001].update(ladder=old, season_ladders={"1": old})
    cfg["service_defaults"] = {"ATVP": {"ladder": old}}
    server = downstream(cfg)
    server.log_in(page)
    page.goto(f"{server.url}/#/settings/quality/3")
    page.get_by_label("Name", exact=True).fill(new)
    page.get_by_role("button", name="Save", exact=True).click()
    wait_until(lambda: server.config()["settings"].get("quality_ladder") == new, 6)
    saved = server.config()
    assert saved["settings"]["movie_quality_ladder"] == new
    assert saved["movies"][777]["ladder"] == new
    assert saved["series"][900001]["season_ladders"]["1"] == new
    assert saved["series"][900001]["ladder"] == new
    assert saved["service_defaults"]["ATVP"]["ladder"] == new
    page.get_by_role("link", name="Balanced TV", exact=False).first.click()
    page.get_by_role("button", name="Duplicate").click()
    wait_until(lambda: server.config()["quality_ladders"][-1]["name"] == "Balanced TV Copy", 6)
    assert server.config()["settings"]["quality_ladder"] == new


def test_unsaved_movie_rule_does_not_change_the_saved_search(downstream, tmp_path, page):
    from beta_harness import FILM, FILM_PAGES, with_radarr

    server = downstream(with_radarr(tmp_path))
    server.sonarr.radarr = [FILM]
    for tag, title in FILM_PAGES.items():
        server.downloader.films[tag] = [
            {"codec": "HEVC", "range": "HDR10", "width": 1920, "height": 1080, "bitrate": 5000}
        ]
        server.downloader.tracks_payload_by_source[tag, title] = {
            "audio": [{"language": "fr", "is_original": True, "channels": "5.1", "atmos": False, "codec": "EC3"}],
        }
    server.log_in(page)
    page.goto(f"{server.url}/#/settings/quality/new")
    page.get_by_label("Start from").select_option(label="1080p Quality HDR")
    page.get_by_label("Apple TV+ points").fill("-300")
    page.get_by_label("Test title").select_option(label="The Long Harbor")
    page.get_by_role("button", name="Test Profile").click()
    expect(page.locator("[data-results] h3").first).to_have_text("Disney+")
    expect(page.get_by_role("button", name="Test Profile", exact=True)).to_be_enabled()
    page.get_by_label("Apple TV+ points", exact=True).fill("100")
    page.get_by_role("button", name="Test Profile", exact=True).click()
    expect(page.locator("[data-results] h3").first).to_have_text("Apple TV+")
    assert not server.downloader.jobs and not server.config().get("scoring_rules")
    page.goto(f"{server.url}/#/movies/{FILM['tmdbId']}")
    expect(page.get_by_role("button", name="Search Services")).to_be_visible()
    expect(page.get_by_role("heading", name="Not Checked Yet")).to_be_visible()
    expect(page.locator("[data-found] [role='listitem']")).to_have_count(0)


def test_incomplete_profile_check_is_distinct_from_no_match(downstream, tmp_path, page):
    server_with_tracks(downstream, tmp_path, page, "series/900001/episodes", active=True)
    page.route(
        "**/api/profiles/preview",
        lambda route: route.fulfill(
            json=[
                {
                    "id": 1003,
                    "code": "S01E03",
                    "matches": [],
                    "failures": [{"service": "ATVP", "reason": "Timeout"}],
                    "complete": False,
                }
            ]
        ),
    )
    page.locator('.tick[value="1003"]').check()
    page.locator("[data-get]").click()
    dialog = page.get_by_role("dialog", name="Review Download")
    expect(dialog.get_by_text("Check incomplete")).to_be_visible()
    expect(dialog.get_by_text("No eligible source")).to_have_count(0)


def test_changed_automatic_selection_requires_new_review(downstream, tmp_path, page):
    server = server_with_tracks(downstream, tmp_path, page, "series/900001/episodes", active=True)
    page.locator('.tick[value="1003"]').check()
    page.locator("[data-get]").click()
    dialog = page.get_by_role("dialog", name="Review Download")
    expect(dialog.get_by_text("1,600 points", exact=False)).to_be_visible()
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3]]["video"][0]["bitrate"] = 5000
    with page.expect_response("**/api/ui/download") as result:
        dialog.get_by_role("button", name="Download", exact=True).click()
    assert result.value.status == 409 and not server.downloader.jobs


def mixed_listing(downloader, service, title_id, **kwargs):
    from tests.web.test_off_range_selection import preview_part

    tracks = downloader._list_tracks(service, title_id, **kwargs)
    options = kwargs.get("options") or {}
    if service == "DSNP" and "download_params" in options:
        for part in tracks.episodes:
            ranges = options.get("range_") or ["SDR"]
            part["video"] = [video for video in part["video"] if video["range"] in ranges]
            part.update(preview_part(part, service, title_id, options["download_params"]))
    return tracks


def mixed_series(downstream, tmp_path, page, ladder):
    cfg = {**configured(tmp_path), **templates()}
    cfg["quality_ladders"].append({"name": "HD", "steps": [{"codec": "", "range": "", "min": 1080, "max": 1080}]})
    cfg["service_defaults"] = {"ATVP": {"ladder": "1080p Quality HDR"}, "DSNP": {"ladder": ladder}}
    cfg["series"][900001]["sources"] = [
        {"service": "ATVP", "title": SERIES[0][3]},
        {"service": "DSNP", "title": "harbor"},
    ]
    server = downstream(cfg)
    second_listing(server, "DSNP")
    server.downloader.engine.on_call(
        "catalogue.list_tracks", lambda *a, **kw: mixed_listing(server.downloader, *a, **kw)
    )
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3]] = {
        "audio": [{"language": "en", "is_original": True, "channels": "5.1", "codec": "EC3"}],
    }
    server.log_in(page)
    page.goto(f"{server.url}/#/series/900001/episodes")
    return server


@pytest.mark.parametrize("ladder", ["HD", "off"])
def test_mixed_review_queues_the_only_eligible_listing(downstream, tmp_path, page, ladder):
    server = mixed_series(downstream, tmp_path, page, ladder)
    page.locator('.tick[value="1003"]').check()
    with page.expect_response("**/api/profiles/preview") as preview:
        page.locator("[data-get]").click()
    dialog = page.get_by_role("dialog", name="Review Download")
    report = preview.value.json()[0]
    assert [match["service"] for match in report["matches"]] == ["DSNP"]
    assert {"tier", "score", "comparison"}.isdisjoint(report["matches"][0])
    assert [failure["service"] for failure in report["failures"]] == ["ATVP"]
    expect(dialog).to_contain_text("Disney+")
    expect(dialog).to_contain_text("Not scored")
    expect(dialog).to_contain_text("1080p H.264 SDR")
    expect(dialog).not_to_contain_text("Tier ")
    expect(dialog).not_to_contain_text("Score breakdown")
    dialog.get_by_role("button", name="Download", exact=True).click()
    wait_until(lambda: jobs_for(server, "S01E03"), 10)
    assert [job["service"] for job in jobs_for(server, "S01E03")] == ["DSNP"]


@pytest.mark.parametrize("priority", [[], ["SDR", "HDR10"], ["HDR10", "SDR"]])
def test_off_review_shows_the_video_the_queued_job_selects(downstream, tmp_path, page, monkeypatch, caplog, priority):
    from downstream.downloader.core.config import config
    from tests.web.test_off_range_selection import HDR10, SDR, downloaded_result, manifest

    server = mixed_series(downstream, tmp_path, page, "off")
    monkeypatch.setattr(config.directories, "downloads", tmp_path / "downloads")
    monkeypatch.setattr(config, "video", {"range_priority": priority})
    listed = manifest(HDR10, SDR)
    server.downloader.tracks_payload_by_source["DSNP", "harbor"] = listed

    body = {"episodeIds": [1003], "service": "DSNP"}
    preview = f"{server.url}/api/profiles/preview"
    (choice,) = page.request.post(preview, headers=HEADERS, data=body).json()[0]["matches"]
    expected = HDR10 if priority == ["HDR10", "SDR"] else SDR
    assert choice["video"]["range"] == expected["range"]
    body["profile_stamps"] = {"1003": choice["stamp"]}
    download = f"{server.url}/api/ui/download"
    monkeypatch.setattr(config, "video", {"range_priority": ["SDR"]})
    assert page.request.post(download, headers=HEADERS, data=body).status == 409
    assert not server.downloader.jobs
    monkeypatch.setattr(config, "video", {"range_priority": priority})
    assert page.request.post(download, headers=HEADERS, data=body).ok
    wait_until(lambda: jobs_for(server, "S01E03"), 10)
    (job,) = jobs_for(server, "S01E03")
    options = server.downloader.job_options[job["job_id"]]
    kept = downloaded_result(monkeypatch, caplog, listed, {**options, "service": job["service"], "title_id": "harbor"})
    assert kept["video"] == [expected["id"]]


def test_malformed_off_video_is_isolated_on_preview(downstream, tmp_path, page):
    server = mixed_series(downstream, tmp_path, page, "off")
    downloader = server.downloader
    downloader.tracks_payload_by_source["ATVP", SERIES[0][3]]["video"] = [
        {"height": 1080, "codec": "HEVC", "range": "HDR10", "bitrate": 5000}
    ]
    current_videos: list = [None]

    def listed(service, title_id, **kwargs):
        result = mixed_listing(downloader, service, title_id, **kwargs)
        if service == "DSNP":
            result.episodes[0]["video"] = current_videos[0]
        return result

    downloader.engine.on_call("catalogue.list_tracks", listed)
    reason = "DownStream could not verify the requested video. Check your download settings or choose another source."
    for videos in ([None], [5], ["bad"], "bad", [{"id": "another-video"}]):
        current_videos[0] = videos
        preview = page.request.post(f"{server.url}/api/profiles/preview", headers=HEADERS, data={"episodeIds": [1003]})
        assert preview.ok
        report = preview.json()[0]
        assert [match["service"] for match in report["matches"]] == ["ATVP"]
        assert report["failures"] == [{"service": "DSNP", "reason": reason}]


@pytest.mark.parametrize(
    "videos",
    [[None], [{"id": "another-video"}]],
    ids=["null", "missing-id"],
)
def test_malformed_off_video_is_isolated(downstream, tmp_path, page, videos):
    server = mixed_series(downstream, tmp_path, page, "off")
    downloader = server.downloader
    downloader.tracks_payload_by_source["ATVP", SERIES[0][3]]["video"] = [
        {"height": 1080, "codec": "HEVC", "range": "HDR10", "bitrate": 5000}
    ]
    attempts = []

    def listed(service, title_id, **kwargs):
        result = mixed_listing(downloader, service, title_id, **kwargs)
        if service == "DSNP" and attempts:
            result.episodes[0]["video"] = videos
        return result

    def start(service, title_id, **kwargs):
        attempts.append(service)
        raise downloader.error(404, "Episode unavailable")

    downloader.engine.on_call("catalogue.list_tracks", listed)
    downloader.engine.on_call("jobs.start", start)
    body = {"episodeIds": [1003]}
    preview = page.request.post(f"{server.url}/api/profiles/preview", headers=HEADERS, data=body)
    assert preview.ok
    report = preview.json()[0]
    matches = [match["service"] for match in report["matches"]]
    reason = "DownStream could not verify the requested video. Check your download settings or choose another source."
    assert matches == ["ATVP", "DSNP"]
    body["profile_stamps"] = {"1003": [match["stamp"] for match in report["matches"]]}
    assert page.request.post(f"{server.url}/api/ui/download", headers=HEADERS, data=body).ok
    sync = server.web.sonarr_sync
    wait_until(lambda: attempts and not sync.EpisodeRun.active, 10)
    assert attempts == ["ATVP"]
    card = next(c for c in sync.list_run_cards() if c["episodeId"] == 1003)
    assert card["outcome"] == "failed"
    assert card["cause"] == reason


@pytest.mark.parametrize("mode", ["automatic", "manual", "changed fallback", "changed during attempt"])
def test_mixed_review_limits_fallback_to_reviewed_choices(downstream, tmp_path, page, mode):
    server = mixed_series(downstream, tmp_path, page, "off")
    server.downloader.tracks_payload_by_source["ATVP", SERIES[0][3]]["video"] = [
        {"height": 1080, "codec": "HEVC", "range": "HDR10", "bitrate": 5000}
    ]
    attempts = []

    def start(service, title_id, **kwargs):
        attempts.append(service)
        if service == "ATVP" and mode == "changed during attempt":
            server.downloader.tracks_payload_by_source["DSNP", "harbor"] = {"audio": [{"language": "fr"}]}
        if service == "ATVP" or mode == "manual":
            raise server.downloader.error(404, "Episode unavailable")
        return server.downloader._start_job(service, title_id, **kwargs)

    server.downloader.engine.on_call("jobs.start", start)
    page.locator('.tick[value="1003"]').check()
    with page.expect_response("**/api/profiles/preview") as preview:
        page.locator("[data-get]").click()
    matches = preview.value.json()[0]["matches"]
    assert [match["service"] for match in matches] == ["ATVP", "DSNP"]
    dialog = page.get_by_role("dialog", name="Review Download")
    if mode == "manual":
        dialog.get_by_label("Source").select_option(label="Disney+")
    if mode == "changed fallback":
        server.downloader.tracks_payload_by_source["DSNP", "harbor"] = {"audio": [{"language": "fr"}]}
    with page.expect_request("**/api/ui/download") as sent:
        dialog.get_by_role("button", name="Download", exact=True).click()
    body = sent.value.post_data_json
    if mode == "manual":
        assert body["service"] == "DSNP" and body["listing_id"] == listing_id({"service": "DSNP", "title": "harbor"})
        assert body["profile_stamps"]["1003"] == matches[1]["stamp"]
    else:
        assert body["profile_stamps"]["1003"] == [match["stamp"] for match in matches]
    if mode == "automatic":
        wait_until(lambda: jobs_for(server, "S01E03"), 10)
        assert attempts == ["ATVP", "DSNP"]
    else:
        wait_until(lambda: attempts and (len(attempts) > 1 or not server.web.sonarr_sync.EpisodeRun.active), 10)
        assert attempts == (["DSNP"] if mode == "manual" else ["ATVP"])


def test_explicit_legacy_review_expires_when_tracks_change_and_cannot_approve_an_upgrade(downstream, tmp_path, page):
    server = mixed_series(downstream, tmp_path, page, "HD")
    body = {"episodeIds": [1001], "service": "DSNP", "replace": True}
    preview = f"{server.url}/api/profiles/preview"
    report = page.request.post(preview, headers=HEADERS, data=body).json()[0]
    (match,) = report["matches"]
    assert match["service"] == "DSNP" and "comparison" not in match
    upgrade = page.request.post(preview, headers=HEADERS, data={**body, "profile_upgrade": True}).json()[0]
    assert not upgrade["matches"] and upgrade["failures"][0]["service"] == "DSNP"
    assert "Choose a source with a streaming profile" in upgrade["failures"][0]["reason"]
    body["profile_stamps"] = {"1001": match["stamp"]}
    download = f"{server.url}/api/ui/download"
    refused = page.request.post(download, headers=HEADERS, data={**body, "profile_upgrade": True})
    assert refused.status == 409 and "upgrade policy" in refused.text()
    server.downloader.tracks_payload_by_source["DSNP", "harbor"] = {"subtitles": [{"language": "en", "id": "new"}]}
    stale = page.request.post(download, headers=HEADERS, data=body)
    assert stale.status == 409 and "Review the download again" in stale.text()
    assert not server.downloader.jobs
    fresh = page.request.post(preview, headers=HEADERS, data=body).json()[0]
    body["profile_stamps"] = {"1001": fresh["matches"][0]["stamp"]}
    assert page.request.post(download, headers=HEADERS, data=body).ok
    wait_until(lambda: jobs_for(server, "S01E01"), 10)
    assert [job["service"] for job in jobs_for(server, "S01E01")] == ["DSNP"]


def test_unscored_upgrade_scan_skips_the_off_listing(downstream, tmp_path, page):
    from beta_harness import upgrades

    server = mixed_series(downstream, tmp_path, page, "off")
    server.web.UPGRADE_PAUSE = 0
    assert server.web.scan_upgrades({900001})
    result = upgrades(server, page)
    assert result["scan"]["done"] == 2
    assert result["items"] == []


def test_unscored_hls_review_survives_url_renewal(downstream, tmp_path, page):
    from downstream.downloader.core.manifests.hls import HLS
    from downstream.downloader.core.wire import serialize_tracks

    def tracks(version):
        master = (
            "#EXTM3U\n"
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="en",NAME="English",LANGUAGE="en",CHANNELS="2",'
            f'URI="audio.m3u8?v={version}"\n'
            '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="sub",NAME="English",LANGUAGE="en",'
            f'URI="subs.m3u8?v={version}"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,CODECS="avc1.640028,mp4a.40.2",'
            f'AUDIO="en",SUBTITLES="sub"\nvideo.m3u8?v={version}\n'
        )
        return serialize_tracks(HLS.from_text(master, "https://example.test/master.m3u8").to_tracks("en"), None)

    server = mixed_series(downstream, tmp_path, page, "off")
    payload = tracks(1)
    server.downloader.tracks_payload_by_source["DSNP", "harbor"] = payload
    body = {"episodeIds": [1003], "service": "DSNP"}
    preview = f"{server.url}/api/profiles/preview"
    (choice,) = page.request.post(preview, headers=HEADERS, data=body).json()[0]["matches"]
    body["profile_stamps"] = {"1003": choice["stamp"]}
    payload.update(tracks(2))
    download = f"{server.url}/api/ui/download"
    payload["video"][0]["height"] = 720
    assert page.request.post(download, headers=HEADERS, data=body).status == 409
    payload["video"][0]["height"] = 1080
    assert page.request.post(download, headers=HEADERS, data=body).ok
    wait_until(lambda: jobs_for(server, "S01E03"), 10)
    assert [job["service"] for job in jobs_for(server, "S01E03")] == ["DSNP"]


def test_unscored_review_requires_video_on_every_part(downstream, tmp_path, page):
    server = mixed_series(downstream, tmp_path, page, "off")
    downloader = server.downloader
    episode = downloader.titles_by_source["DSNP", "harbor"][-1]
    downloader.titles_by_source["DSNP", "harbor"] = [{**episode, "part": n} for n in (1, 2)]

    def listed(service, title_id, **kwargs):
        result = mixed_listing(downloader, service, title_id, **kwargs)
        if service == "DSNP":
            first = result.episodes[0]
            first["title"]["part"] = 1
            result.raw["episodes"].append(
                {**first, "title": {**first["title"], "part": 2}, "video": [], "download_video_ids": []}
            )
        return result

    downloader.engine.on_call("catalogue.list_tracks", listed)
    body = {"episodeIds": [1003], "service": "DSNP"}
    preview = f"{server.url}/api/profiles/preview"
    report = page.request.post(preview, headers=HEADERS, data=body).json()[0]
    assert not report["matches"]
    assert "no acceptable video" in report["failures"][0]["reason"]
    body["options"] = {"--audio-only": True}
    audio = page.request.post(preview, headers=HEADERS, data=body).json()[0]
    assert [choice["service"] for choice in audio["matches"]] == ["DSNP"], audio["failures"]


@pytest.mark.parametrize("remote", [True, False])
def test_unscored_review_explains_unavailable_sources(downstream, tmp_path, page, remote):
    server = mixed_series(downstream, tmp_path, page, "off")
    body = {"episodeIds": [1003], "service": "DSNP"}
    if remote:
        body["options"] = {"--remote": True}
    else:
        server.downloader.titles_by_source["DSNP", "harbor"] = []
    preview = f"{server.url}/api/profiles/preview"
    report = page.request.post(preview, headers=HEADERS, data=body).json()[0]
    assert not report["matches"]
    reason = report["failures"][0]["reason"]
    assert ("Update the worker" if remote else "Episode unavailable") in reason
    assert "choose another source" in reason.lower()


def test_mixed_review_explains_each_rejection(downstream, tmp_path, page):
    server = mixed_series(downstream, tmp_path, page, "HD")
    server.downloader.tracks_by_source["DSNP", "harbor"] = [{"height": 720, "codec": "AVC", "range": "SDR"}]
    page.locator('.tick[value="1003"]').check()
    page.locator("[data-get]").click()
    dialog = page.get_by_role("dialog", name="Review Download")
    expect(dialog).to_contain_text("No eligible source")
    expect(dialog).to_contain_text("Apple TV+ · No verified video")
    expect(dialog).to_contain_text("Disney+ · 720p · Below minimum")
    expect(dialog.get_by_role("button", name="Download", exact=True)).to_have_count(0)


@pytest.mark.parametrize("mode", ["automatic", "manual", "season"])
def test_saved_fallback_and_source_profiles_agree_with_review(downstream, tmp_path, page, mode):
    cfg = {**configured(tmp_path), **templates()}
    show = cfg["series"][900001]
    alt = {"service": "DSNP", "title": "harbor"}
    if mode.startswith("season"):
        cfg["settings"]["quality_ladder"] = "1080p Quality HDR"
        show["season_ladders"] = {"1": "1080p Quality HDR"}
        show["sources"] = [{"service": "ATVP", "title": SERIES[0][3]}, alt]
        next(l for l in cfg["quality_ladders"] if l["name"] == "1080p Balanced")["profile"]["require_subs"] = ["fr"]
        if mode == "season":
            show["sources"][0]["ladder"] = "1080p Balanced"
        else:
            cfg["service_defaults"] = {"ATVP": {"ladder": "1080p Balanced"}}
    elif mode == "distinct":
        show["sources"] = [{"service": "ATVP", "title": SERIES[0][3]}, alt]
        cfg["service_defaults"] = {"ATVP": {"ladder": "1080p Balanced"}, "DSNP": {"ladder": "1080p Quality HDR"}}
    else:
        cfg["settings"]["quality_ladder"] = "1080p Quality HDR"
        show["fallback"] = alt
    server = downstream(cfg)
    second_listing(server, "DSNP")
    for service, title in (("ATVP", SERIES[0][3]), ("DSNP", "harbor")):
        server.downloader.tracks_payload_by_source[service, title] = {
            "video": [{"codec": "HEVC", "range": "HDR10", "height": 1080, "bitrate": 5000}],
            "audio": [
                {
                    "language": "en",
                    "is_original": True,
                    "channels": "5.1",
                    "atmos": mode.startswith("season") or service == "DSNP",
                    "codec": "EC3",
                }
            ],
            "subtitles": [{"language": "en"}],
        }
    server.log_in(page)
    page.goto(f"{server.url}/#/series/900001/episodes")
    page.locator('.tick[value="1003"]').check()
    page.locator("[data-get]").click()
    dialog = page.get_by_role("dialog", name="Review Download")
    expect(dialog.get_by_text("Recommended · Tier 1 · 1,350 points")).to_be_visible()
    if mode.startswith("season"):
        expect(dialog.get_by_text("Required subtitles unavailable", exact=False)).to_be_visible()
    if mode == "manual":
        dialog.get_by_label("Source").select_option(label="Disney+")
    with page.expect_request("**/api/ui/download") as sent:
        dialog.get_by_role("button", name="Download", exact=True).click()
    body = sent.value.post_data_json
    if mode == "manual":
        assert body["service"] == "DSNP" and body["listing_id"] == listing_id(alt)
    else:
        assert "service" not in body and "listing_id" not in body
    wait_until(lambda: jobs_for(server, "S01E03"), 10)
    assert jobs_for(server, "S01E03")[0]["service"] == "DSNP"


def test_movie_replacement_requires_the_reviewed_file(downstream, tmp_path, page):
    from beta_harness import FILM, FILM_PAGES, with_radarr

    cfg = {**with_radarr(tmp_path), **templates()}
    cfg["settings"]["movie_quality_ladder"] = "1080p Quality HDR"
    server = downstream(cfg)
    server.sonarr.radarr = [{**FILM, "hasFile": True, "movieFile": {"id": 5}}]
    for tag, title in FILM_PAGES.items():
        server.downloader.films[tag] = [
            {"codec": "HEVC", "range": "HDR10", "width": 1920, "height": 1080, "bitrate": 5000}
        ]
        server.downloader.tracks_payload_by_source[tag, title] = {
            "audio": [{"language": "fr", "is_original": True, "channels": "5.1", "atmos": False, "codec": "EC3"}],
        }
    server.log_in(page)
    page.goto(f"{server.url}/#/movies/{FILM['tmdbId']}")
    page.get_by_role("button", name="Search Services").first.click()
    pick = page.get_by_role("button", name="Replace from Disney+")
    expect(pick).to_be_enabled()
    server.sonarr.radarr[0]["movieFile"] = {"id": 6}
    pick.click()
    with page.expect_response("**/download") as result:
        page.get_by_role("button", name="Review", exact=True).click()
        page.locator("[data-confirm-download]").click()
    assert result.value.status == 409 and not server.downloader.jobs
    with page.expect_response("**/api/movies"):
        page.get_by_role("button", name="Check Again").click()
    expect(pick).to_be_enabled()
    pick.click()
    page.get_by_role("button", name="Review", exact=True).click()
    page.locator("[data-confirm-download]").click()
    wait_until(lambda: bool(server.downloader.jobs))


@pytest.mark.parametrize("origin", ["movies", "upgrades"])
def test_movie_upgrade_uses_eligible_improvement_after_search(downstream, tmp_path, page, origin):
    from beta_harness import FILM, FILM_PAGES, with_radarr

    cfg = {**with_radarr(tmp_path), **templates()}
    cfg["settings"]["movie_quality_ladder"] = "1080p Quality HDR"
    cfg["quality_ladders"][2]["profile"]["audio_upgrades"] = False
    server = downstream(cfg)
    info = {
        "sourceService": "ATVP",
        "resolution": "1920x1080",
        "videoCodec": "HEVC",
        "videoDynamicRangeType": "HDR10",
        "videoBitrate": 5000000,
        "audioStreams": [{"language": "en", "codec": "EC3", "channels": "5.1", "atmos": False, "isOriginal": True}],
        "subtitleStreams": [{"language": "en"}],
    }
    server.sonarr.radarr = [{**FILM, "hasFile": True, "movieFile": {"id": 5, "mediaInfo": info}}]
    for tag, title in FILM_PAGES.items():
        server.downloader.films[tag] = [
            {
                "codec": "HEVC",
                "range": "HDR10P" if tag == "DSNP" else "HDR10",
                "width": 1920,
                "height": 1080,
                "bitrate": 5000,
            }
        ]
        server.downloader.tracks_payload_by_source[tag, title] = {
            "audio": [
                {"language": "en", "is_original": True, "channels": "5.1", "atmos": tag == "ATVP", "codec": "EC3"}
            ],
            "subtitles": [{"language": "en"}],
        }
    server.log_in(page)
    page.goto(f"{server.url}/#/movies/{FILM['tmdbId']}")
    page.get_by_role("button", name="Search Services").first.click()
    expect(on_screen(page, "Audio upgrades disabled", exact=False)).to_be_visible()
    expect(on_screen(page, "Recommended · Tier 1 · 1,150 points")).to_be_visible()
    assert not server.downloader.jobs
    if origin == "upgrades":
        page.goto(f"{server.url}/#/downloads/upgrades")
        page.get_by_role("checkbox", name="The Long Harbor", exact=False).check()
        page.get_by_role("button", name="Review 1").click()
        with page.expect_request("**/api/movies/*/download") as sent:
            page.get_by_role("dialog", name="Review selection").get_by_role("button", name="Queue 1").click()
        assert sent.value.post_data_json["profile_upgrade"] is True
        assert sent.value.post_data_json["movieFileId"] == 5
    else:
        page.get_by_role("button", name="Upgrade from Disney+", exact=True).click()
        page.get_by_role("button", name="Review", exact=True).click()
        page.locator("[data-confirm-download]").click()
    wait_until(lambda: bool(server.downloader.jobs))
    assert next(iter(server.downloader.jobs.values()))["service"] == "DSNP"


def test_off_queue_keeps_the_reviewed_id_when_equal_videos_change_order(
    downstream, tmp_path, page, monkeypatch, caplog
):
    from downstream.downloader.core.config import config
    from tests.web.test_off_range_selection import SDR, downloaded_result, manifest

    server = mixed_series(downstream, tmp_path, page, "off")
    monkeypatch.setattr(config.directories, "downloads", tmp_path / "downloads")
    first, second = SDR, {**SDR, "id": "second"}
    server.downloader.tracks_payload_by_source["DSNP", "harbor"] = manifest(first, second)
    body = {"episodeIds": [1003], "service": "DSNP"}
    report = page.request.post(f"{server.url}/api/profiles/preview", headers=HEADERS, data=body).json()[0]
    body["profile_stamps"] = {"1003": report["matches"][0]["stamp"]}
    assert page.request.post(f"{server.url}/api/ui/download", headers=HEADERS, data=body).ok
    wait_until(lambda: jobs_for(server, "S01E03"), 10)
    (job,) = jobs_for(server, "S01E03")
    options = server.downloader.job_options[job["job_id"]]
    request = {**options, "service": "DSNP", "title_id": "harbor"}
    assert downloaded_result(monkeypatch, caplog, manifest(second, first), request)["video"] == ["sdr"]
