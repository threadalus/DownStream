"""Synthetic Stan sessions and browser cookies."""

from __future__ import annotations

import base64
import json
from http.cookiejar import Cookie, CookieJar


def encoded_session(expiry: int) -> str:
    def encode(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{encode({'alg': 'none'})}.{encode({'exp': expiry})}.signature"


def stan_cookie(name: str, value: str) -> Cookie:
    return Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=".stan.com.au",
        domain_specified=True,
        domain_initial_dot=True,
        path="/",
        path_specified=True,
        secure=True,
        expires=None,
        discard=False,
        comment=None,
        comment_url=None,
        rest={},
    )


def stan_cookies(session_value: str, *, device_id: str, profile_id: str) -> CookieJar:
    jar = CookieJar()
    jar.set_cookie(stan_cookie("streamco_token", session_value))
    jar.set_cookie(stan_cookie("streamco_device_id", device_id))
    jar.set_cookie(stan_cookie("streamco_profileid", profile_id))
    return jar
