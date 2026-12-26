"""The proxy provider catalogue cache."""

from __future__ import annotations

import pytest

from downstream.downloader.core.proxies import proxy
from downstream.downloader.core.proxies.proxy import cached_catalogue


def test_catalogue_is_fetched_once_until_it_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    @cached_catalogue
    def fetch() -> list[dict]:
        calls.append(1)
        return [{"country": "CA"}]

    assert fetch() == fetch() == [{"country": "CA"}]
    assert len(calls) == 1

    monkeypatch.setattr(proxy, "CATALOGUE_TTL", 0.0)
    fetch()
    assert len(calls) == 2


def test_empty_catalogue_is_not_kept() -> None:
    calls: list[int] = []

    @cached_catalogue
    def fetch() -> list[dict]:
        calls.append(1)
        return []

    fetch()
    fetch()
    assert len(calls) == 2


def test_login_bound_providers_fetch_once_across_builds(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from types import SimpleNamespace

    from downstream.downloader.core.proxies.expressvpn import ExpressVPN
    from downstream.downloader.core.proxies.proton import ProtonVPN

    requests_made: list[str] = []

    def express_request(self: ExpressVPN, method: str, url: str, **_: object) -> SimpleNamespace:
        requests_made.append("express")
        return SimpleNamespace(json=lambda: {"locations": [{"country_code": "ca"}]})

    def proton_api(self: ProtonVPN, method: str, path: str) -> SimpleNamespace:
        requests_made.append(path)
        body = {"LogicalServers": [{"ExitCountry": "CA"}]} if path.endswith("logicals") else {"VPN": {"MaxTier": 0}}
        return SimpleNamespace(json=lambda: body)

    monkeypatch.setattr(ExpressVPN, "get_srt", lambda self: "srt")
    monkeypatch.setattr(ExpressVPN, "request", express_request)
    monkeypatch.setattr(ProtonVPN, "api", proton_api)

    for _ in range(2):
        assert ExpressVPN(cache_path=str(tmp_path / "e.json")).get_locations() == [{"country_code": "ca"}]
        proton = ProtonVPN(cookie_path=str(tmp_path / "c.txt"), cache_path=str(tmp_path / "p.json"))
        assert proton.get_logicals() == [{"ExitCountry": "CA"}]
        assert proton.get_max_tier() == 0

    assert sorted(requests_made) == ["/vpn", "/vpn/v1/logicals", "express"]


def test_expressvpn_does_not_return_expired_connection_token_when_refresh_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import time

    import jwt

    from downstream.downloader.core.proxies.expressvpn import ExpressVPN

    expired = jwt.encode(
        {"exp": int(time.time()) - 300},
        "test-only-hmac-signing-key-32-bytes!",
        algorithm="HS256",
    )
    provider = ExpressVPN(
        connection_token=expired,
        cache_path=str(tmp_path / "express.json"),
        server_map={"us": "us-nyc.expressprovider.com"},
    )
    monkeypatch.setattr(provider, "get_srt", lambda: None)

    assert provider.get_connection_token() is None
    assert provider.get_proxy("us") is None
