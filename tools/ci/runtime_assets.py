"""Check the Vite entry points served by an installed DownStream artifact."""

import re
import urllib.error
from collections.abc import Callable
from typing import Literal


def verify_runtime_assets(
    base_url: str,
    get: Callable[[str], tuple[int, bytes]],
    *,
    artifact: Literal["wheel", "container"],
) -> None:
    wheel = artifact == "wheel"
    code, body = get(f"{base_url}/")
    assert code == 200 and b"DownStream" in body, (
        f"Unexpected / response ({code})" if wheel else f"Unexpected GET /: HTTP {code}"
    )
    html = body.decode("utf-8")
    page = "/" if wheel else "GET /"
    script = re.search(r'<script\b[^>]*\bsrc="(/assets/[^"]+\.js)"', html)
    assert script is not None, f"Missing Vite entry script in {page}: {html[:400]!r}"
    style = re.search(r'<link\b[^>]*rel="stylesheet"[^>]*\bhref="(/assets/[^"]+\.css)"', html)
    assert style is not None, f"Missing Vite entry stylesheet in {page}: {html[:400]!r}"

    js_path, css_path = script.group(1), style.group(1)
    code, js = get(f"{base_url}{js_path}")
    assert code == 200 and len(js) > 500, (
        f"Unexpected {js_path} response ({code}, {len(js)} bytes)"
        if wheel
        else f"Unexpected GET {js_path}: HTTP {code}"
    )
    code, css = get(f"{base_url}{css_path}")
    assert code == 200 and len(css) > 100, (
        f"Unexpected {css_path} response ({code})" if wheel else f"Unexpected GET {css_path}: HTTP {code}"
    )
    try:
        code, _ = get(f"{base_url}/assets/stale-nonexistent.js")
    except urllib.error.HTTPError as exc:
        code = exc.code
    assert code == 404, (
        f"Expected 404 for stale chunk, got {code}" if wheel else f"Expected 404 for stale asset, got HTTP {code}"
    )
