"""Unit tests for the unified secret redaction module and its log vs public presets."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import pytest

from downstream.downloader.core.utils import redact as core_redact
from downstream.downloader.core.utils.redact import (
    REDACTED,
    RedactionPreset,
    display_argument,
    mask_credentials,
    no_credentials,
    redact,
    redact_all,
    redact_query_params,
    redact_query_string,
    redact_secrets,
    redact_text,
)
from downstream.web import files as web_files

pytestmark = pytest.mark.unit


def _cpu_seconds_per_run(redact_fn: Callable[[str], str | None], text: str) -> tuple[float, str | None]:
    runs = 0
    start = time.process_time()
    while (seconds := time.process_time() - start) < 0.05:
        result = redact_fn(text)
        runs += 1
    return seconds / runs, result


def redact_in_linear_time(
    redact_fn: Callable[[str], str | None], line: Callable[[int], str], repeats: int
) -> str | None:
    """Return ``redact_fn(line(repeats))`` after checking that its CPU time grows linearly with ``repeats``.

    CPU time leaves out the time other pytest workers hold the processor, and comparing it with a sixteenth of the line
    leaves out the speed of the machine. Both lines repeat for at least 50 ms so their time per run is never too short
    to measure, and each gets three tries so one slow batch on a busy runner doesn't count. A linear pass takes 15 to
    17 times as long as the sixteenth; growth of n^1.5 takes 64 times as long, and a quadratic pass or a backtracking
    regular expression 256 times.
    """
    sixteenth = min(_cpu_seconds_per_run(redact_fn, line(repeats // 16))[0] for _ in range(3))
    text = line(repeats)
    for _ in range(3):
        seconds, result = _cpu_seconds_per_run(redact_fn, text)
        if seconds < 32 * sixteenth:
            return result
    pytest.fail(f"{seconds:.3f}s of CPU, {sixteenth:.4f}s for a sixteenth of the line")


def test_web_files_reexports_shared_redaction_primitives() -> None:
    assert web_files.redact is core_redact.redact
    assert web_files.RedactionPreset is core_redact.RedactionPreset
    assert web_files.mask_credentials is core_redact.mask_credentials
    assert web_files.no_credentials is core_redact.no_credentials
    assert web_files.display_argument is core_redact.display_argument
    assert web_files.strip_url_secrets is core_redact.strip_url_secrets


@pytest.mark.parametrize(
    ("raw", "leaked"),
    [
        ("Cookie: session=super-secret-cookie; theme=dark", "super-secret-cookie"),
        ("Set-Cookie: sid=set-cookie-val; Path=/; HttpOnly", "set-cookie-val"),
        ('{"Cookie": "sid=json-cookie-val", "ok": true}', "json-cookie-val"),
        ("{'Set-Cookie': 'sid=sq-cookie-val; Path=/'}", "sq-cookie-val"),
        ("X-Api-Key: header-api-key-val", "header-api-key-val"),
        ("X-Secret-Key: header-secret-key-val", "header-secret-key-val"),
        ("Api-Key: plain-api-key-val", "plain-api-key-val"),
        ("Authorization: Basic dTpw;2", "dTpw;2"),
        ("Bearer bare-bearer-token-999", "bare-bearer-token-999"),
        ("https://auth.example/pair?device_code=DC-SECRET-123&lang=en", "DC-SECRET-123"),
        ("https://auth.example/pair?device_id=DEV-SECRET-456&lang=en", "DEV-SECRET-456"),
        ("failure device_secret=DS-SECRET-789", "DS-SECRET-789"),
        ("http://admin:pa@ss@proxy.example:8080/path", "pa@ss"),
    ],
)
def test_log_and_public_presets_share_the_complete_secret_rule_set(raw: str, leaked: str) -> None:
    for fn in (
        lambda text: redact(text, preset=RedactionPreset.LOG),
        lambda text: redact(text, preset="log"),
        lambda text: redact(text, preset=RedactionPreset.PUBLIC),
        lambda text: redact(text, preset="public"),
        redact_text,
        redact_secrets,
        redact_all,
        mask_credentials,
        no_credentials,
    ):
        result = fn(raw)
        assert result is not None
        assert leaked not in result, f"{leaked!r} leaked via {result!r}"


def test_log_preset_preserves_non_secret_query_params_while_public_strips_all_queries_and_fragments() -> None:
    url = "https://cdn.example/manifest.mpd?language=en&token=secret-tok&page=2#hdnea=frag-tok"

    log_out = redact(url, preset="log")
    assert log_out == "https://cdn.example/manifest.mpd?language=en&token=***&page=2#hdnea=frag-tok"
    assert redact_text(url) == log_out
    assert mask_credentials(url) == log_out

    public_out = redact(url, preset="public")
    assert public_out == "https://cdn.example/manifest.mpd"
    assert no_credentials(url) == public_out


def test_public_preset_and_no_credentials_redact_local_filesystem_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    from downstream.downloader.core.config import config

    root = str(Path(core_redact.__file__).resolve().parents[4])
    home = str(Path.home())
    message = f"failed reading {root}/temp/out.mp4 and {home}/.config/auth.json?token=tok Bearer bare-tok"

    shown = no_credentials(message)
    assert root not in shown
    assert home not in shown
    assert "bare-tok" not in shown
    assert "token=tok" not in shown
    assert "<downstream>/temp/out.mp4" in shown
    assert "~/.config/auth.json" in shown
    assert f"Bearer {REDACTED}" in shown

    # Public errors still hide local paths even if operator disables log path redaction.
    monkeypatch.setattr(config, "redact_paths", False, raising=False)
    shown_opt_out = no_credentials(message)
    assert root not in shown_opt_out and home not in shown_opt_out
    assert "<downstream>/temp/out.mp4" in shown_opt_out


def test_json_cookie_redaction_preserves_valid_json_structure() -> None:
    raw = '{"Cookie": "sid=secret-1", "Set-Cookie": "s=secret-2; Path=/", "status": 200}'
    cleaned = redact_text(raw)
    assert json.loads(cleaned) == {"Cookie": "***", "Set-Cookie": "***", "status": 200}


def test_display_argument_hides_device_code_and_device_id_queries_and_masks_bare_bearer() -> None:
    assert display_argument("https://auth.example/pair?device_code=secret") == REDACTED
    assert display_argument("https://auth.example/pair?device_id=secret") == REDACTED
    assert display_argument("Bearer raw-secret-token") == f"Bearer {REDACTED}"
    assert display_argument("https://provider.example/show?language=en") == "https://provider.example/show?language=en"


def test_redact_handles_none_empty_and_invalid_preset() -> None:
    assert redact(None, preset="log") is None
    assert redact(None, preset="public") is None
    assert redact("", preset="public") == ""
    with pytest.raises(ValueError, match="Unknown redaction preset"):
        redact("hello", preset="invalid")  # type: ignore[arg-type]


def test_parameter_redaction_is_linear_and_handles_angle_brackets_and_comma_api_keys() -> None:
    assert redact_in_linear_time(redact_text, lambda n: "password" * n, 50_000) == "password" * 50_000
    assert (
        redact_in_linear_time(redact_text, lambda n: "password" * n + "=secret", 50_000)
        == "password" * 50_000 + f"={REDACTED}"
    )
    assert redact_in_linear_time(no_credentials, lambda n: "token-" * n, 50_000) == "token-" * 50_000
    assert (
        redact_in_linear_time(
            redact_text, lambda n: "<https://example.com/?" + "&".join(["token=a"] * n) + ">tail", 8_000
        )
        == "<https://example.com/?" + "&".join([f"token={REDACTED}"] * 8_000) + ">tail"
    )

    # Non-secret params before a semicolon must not swallow a following secret param.
    assert (
        redact_text("https://tv.example/?a=1;device_code=secret") == f"https://tv.example/?a=1;device_code={REDACTED}"
    )

    # Plaintext angle brackets inside secret values are masked in full; wrapping markup keeps closing '>' and prose.
    assert redact_text("failure password=a<b") == f"failure password={REDACTED}"
    assert redact_text("failure password=a<b>c") == f"failure password={REDACTED}"
    assert redact_text("failure password=<secret>") == f"failure password={REDACTED}"
    assert redact_text("<https://example.com/p?token=secret>") == f"<https://example.com/p?token={REDACTED}>"
    assert redact_text("<https://example.com/p?token=secret>prose") == f"<https://example.com/p?token={REDACTED}>prose"
    assert (
        redact_text("<https://example.com/p?token=first&secret=second>prose")
        == f"<https://example.com/p?token={REDACTED}&secret={REDACTED}>prose"
    )
    assert no_credentials("<https://example.com/p?token=first&secret=second>prose") == "<https://example.com/p>prose"

    # Apostrophes inside unquoted query secrets are masked; single-quoted URLs/dicts keep closing delimiters.
    assert mask_credentials("https://cdm.example/api?token=pa'ss") == f"https://cdm.example/api?token={REDACTED}"
    assert mask_credentials("https://host/?foo=a'b&token='SECRET") == f"https://host/?foo=a'b&token={REDACTED}"
    assert redact_text("'https://cdm.example/api?token=abc'") == f"'https://cdm.example/api?token={REDACTED}'"
    assert (
        redact_text("{'url': 'https://example.com/p?token=key'}")
        == f"{{'url': 'https://example.com/p?token={REDACTED}'}}"
    )

    # Comma-bearing and base64-padded raw Basic/Bearer tokens are masked whole while comma+space prose stays intact.
    assert redact_text("Authorization: Bearer part1,part2") == f"Authorization: Bearer {REDACTED}"
    assert redact_text("Authorization: Basic YTpiYw==,tail") == f"Authorization: Basic {REDACTED}"
    assert no_credentials("Authorization: Basic YTpiYw==,tail") == f"Authorization: Basic {REDACTED}"
    assert no_credentials("Authorization: Basic dTpw,2") == f"Authorization: Basic {REDACTED}"
    assert redact_text("Authorization: Bearer abc, then more") == f"Authorization: Bearer {REDACTED}, then more"

    # Parameterized Authorization schemes beyond Digest/OAuth (Token, Signature) stay masked.
    assert redact_text('Authorization: Token key="SECRET"') == f"Authorization: Token {REDACTED}"
    assert (
        redact_text('Authorization: Signature keyId="k1", algorithm="rsa-sha256", signature="s3cr3t"')
        == f"Authorization: Signature {REDACTED}"
    )

    # Opaque API keys containing commas are masked whole; mixed-quote dict/JSON headers stay intact.
    assert redact_text("X-Api-Key: part1,part2") == f"X-Api-Key: {REDACTED}"
    assert no_credentials("X-Api-Key: part1,part2") == f"X-Api-Key: {REDACTED}"
    cleaned_json = redact_text('{"X-Api-Key": "part1,part2", "ok": 1}')
    assert json.loads(cleaned_json) == {"X-Api-Key": REDACTED, "ok": 1}
    assert redact_text("{\"X-Api-Key\": 'part1,part2', 'ok': 1}") == f"{{\"X-Api-Key\": '{REDACTED}', 'ok': 1}}"
    assert redact_text("{'Cookie': \"sid=secret\"}") == f"{{'Cookie': \"{REDACTED}\"}}"


def test_gluetun_env_redaction_is_case_insensitive_and_masks_values() -> None:
    from downstream.downloader.core.proxies.gluetun import _redact_env_vars

    safe = _redact_env_vars(
        {
            "WIREGUARD_PRIVATE_KEY": "priv1",
            "api_token": "tok2",
            "custom_password": "pw3",
            "AUTH_HEADER": "hdr4",
            "HTTP_PROXY": "http://alice:hunter2@proxy.example:8080",
            "SERVER_COUNTRIES": "Australia",
        }
    )
    assert safe["WIREGUARD_PRIVATE_KEY"] == "***"
    assert safe["api_token"] == "***"
    assert safe["custom_password"] == "***"
    assert safe["AUTH_HEADER"] == "***"
    assert "hunter2" not in safe["HTTP_PROXY"]
    assert safe["SERVER_COUNTRIES"] == "Australia"


SIGNING_NAMES = ("sig", "Signature", "X-Amz-Signature", "hdnts", "hmac", "Policy", "Key-Pair-Id")
LINK = "https://c.example.com/a.mpd?x=1&NAME=EXAMPLE&y=2"


@pytest.mark.parametrize(
    "name", dict.fromkeys(form for name in SIGNING_NAMES for form in (name, name.lower(), name.upper()))
)
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(f"Refused {LINK} (403)", id="plain"),
        pytest.param("failed: NAME=EXAMPLE", id="no-link"),
        pytest.param("https://c.example.com/a.mpd?NAME=EXAMPLE&y=2", id="first"),
        pytest.param("https://c.example.com/a.mpd?x=1;NAME=EXAMPLE&y=2", id="semicolon"),
        pytest.param(LINK.replace("&", "&amp;"), id="html"),
        pytest.param("https://c.example.com/a.mpd?x=1#NAME=EXAMPLE&y=2", id="fragment"),
        pytest.param(f"{LINK}&NAME=EXAMPLE&z=3", id="repeated"),
        pytest.param("https://c.example.com/a.mpd?x=1&NAME=&y=2", id="empty"),
        pytest.param("https://c.example.com/a.mpd?x=1&NAME=EXAMPLE\nnext line", id="line-end"),
        pytest.param(json.dumps({"url": "https://c.example.com/a?NAME=EXAMPLE", "y": 2}), id="json"),
        pytest.param(json.dumps(json.dumps({"url": "https://c.example.com/a?NAME=EXAMPLE"})), id="json-escaped-quotes"),
        pytest.param(json.dumps({"url": LINK}).replace("&", "\\u0026"), id="json-escaped-ampersand"),
        pytest.param(repr({"url": "https://c.example.com/a?NAME=EXAMPLE", "y": 2}), id="repr"),
        pytest.param(quote(LINK, safe=""), id="encoded-once"),
        pytest.param(quote(quote(LINK, safe=""), safe=""), id="encoded-twice"),
        pytest.param(quote(LINK.replace("NAME=EXAMPLE", "NAME="), safe=""), id="encoded-empty"),
        pytest.param(quote("https://c.example.com/a#NAME=EXAMPLE", safe=""), id="encoded-fragment"),
        pytest.param(f"https://c.example.com/go?next={quote(LINK, safe='')}&z=3", id="encoded-in-a-link"),
        pytest.param(f"next%3D{quote(quote(LINK, safe=''), safe='')}%26z%3D3", id="encoded-twice-in-an-encoded-link"),
    ],
)
def test_signing_values_are_masked_and_the_rest_of_the_link_stays(name: str, text: str) -> None:
    raw = text.replace("NAME", name)
    assert redact_secrets(raw) == raw.replace("EXAMPLE", REDACTED)


def test_an_ampersand_encoded_more_often_than_its_parameter_is_masked_with_the_value() -> None:
    assert redact_secrets("/a?sig=EX%26AMPLE&y=2") == f"/a?sig={REDACTED}&y=2"
    assert redact_secrets("%2Fa%3Fsig%3DEX%2526AMPLE%26y%3D2") == f"%2Fa%3Fsig%3D{REDACTED}%26y%3D2"
    # A plain parameter after an encoded one: its own %26 is still part of its value.
    assert redact_secrets("/a%3Fsig%3DEX?token=AM%26PLE&y=2") == f"/a%3Fsig%3D{REDACTED}&y=2"


@pytest.mark.parametrize("name", ["design", "signal", "policyholder", "sigma", "assignee"])
def test_names_that_only_look_like_signing_names_stay(name: str) -> None:
    link = LINK.replace("NAME", name)
    for text in (link, json.dumps({"url": link}), quote(link, safe=""), quote(quote(link, safe=""), safe="")):
        assert redact_secrets(text) == text


@pytest.mark.parametrize("name", [*SIGNING_NAMES, "token", "key", "jwt", "session", "credential", "access_key"])
def test_every_text_helper_hides_the_same_parameters(name: str) -> None:
    link = LINK.replace("NAME", name)
    masked = link.replace("EXAMPLE", REDACTED)
    assert redact_secrets(link) == redact_text(link) == mask_credentials(link) == masked
    for amp in ("&", "&amp;"):
        raw, safe = (text.replace("&", amp).partition("?")[2] for text in (link, masked))
        assert redact_secrets(raw) == redact_query_string(raw) == safe
    assert redact_query_params({"x": "1", name: "EXAMPLE", "next": link}) == {"x": "1", name: REDACTED, "next": masked}
    assert display_argument(link) in (REDACTED, masked)


@pytest.mark.parametrize(
    ("line", "repeats"),
    [
        pytest.param(lambda n: "x" * n, 1_000_000, id="no-ampersand"),
        pytest.param(lambda n: "x=1&" * n, 250_000, id="ampersands"),
        pytest.param(lambda n: "design" * n + "=1", 160_000, id="one-long-name"),
        pytest.param(lambda n: "%" + "25" * n, 500_000, id="percent-signs"),
        pytest.param(lambda n: "x%3D1%26" * n, 125_000, id="encoded"),
        pytest.param(lambda n: "\\" * n, 1_000_000, id="backslashes"),
    ],
)
def test_a_one_megabyte_line_is_handled_in_linear_time(line: Callable[[int], str], repeats: int) -> None:
    assert redact_in_linear_time(redact_secrets, line, repeats) == line(repeats)
    assert (
        redact_in_linear_time(redact_secrets, lambda n: f"{line(n)} sig=EXAMPLE", repeats)
        == f"{line(repeats)} sig={REDACTED}"
    )


def test_a_one_megabyte_line_of_closed_values_is_handled_in_linear_time() -> None:
    assert redact_in_linear_time(redact_secrets, lambda n: "<sig=a>" * n, 140_000) == f"<sig={REDACTED}>" * 140_000
