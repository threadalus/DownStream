"""Shared Vite production-bundle smoke checks for container and wheel verification."""

from __future__ import annotations

import re
from collections.abc import Callable


def verify_vite_production_bundle(
    base_url: str,
    fetch: Callable[[str], tuple[int, bytes]],
) -> None:
    """Assert ``/`` serves a Vite build with assets and a 404 for a stale chunk path."""
    code, body = fetch(f"{base_url}/")
    assert code == 200 and b"DownStream" in body, f"Unexpected GET /: HTTP {code}"
    html_text = body.decode("utf-8")
    script_match = re.search(r'<script\b[^>]*\bsrc="(/assets/[^"]+\.js)"', html_text)
    assert script_match is not None, f"Missing Vite entry script in GET /: {html_text[:400]!r}"
    style_match = re.search(r'<link\b[^>]*rel="stylesheet"[^>]*\bhref="(/assets/[^"]+\.css)"', html_text)
    assert style_match is not None, f"Missing Vite entry stylesheet in GET /: {html_text[:400]!r}"
    code, js_body = fetch(f"{base_url}{script_match.group(1)}")
    assert code == 200 and len(js_body) > 500, f"Unexpected GET {script_match.group(1)}: HTTP {code}"
    code, css_body = fetch(f"{base_url}{style_match.group(1)}")
    assert code == 200 and len(css_body) > 100, f"Unexpected GET {style_match.group(1)}: HTTP {code}"
    stale_code, _ = fetch(f"{base_url}/assets/stale-nonexistent.js")
    assert stale_code == 404, f"Expected 404 for stale asset, got HTTP {stale_code}"
