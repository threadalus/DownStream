import asyncio
from unittest.mock import Mock

from aiohttp.test_utils import TestClient, TestServer

from tests.web.web_helpers import _reload_web


def test_post_probe_uses_primary_source_when_top_level_listing_is_absent(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    show = {
        "service_priority": ["ATVP", "STAN"],
        "sources": [
            {"service": "STAN", "title": "listing-STAN"},
            {"service": "ATVP", "title": "listing-ATVP", "service_options": {"region": "au"}},
        ],
    }
    web.write_config(
        {
            **web.read_config(),
            "auth": {"password": web.hash_password("password"), "secret": "secret"},
            "series": {7: show},
        }
    )
    probe = Mock(return_value={"available": {}, "titles": []})
    monkeypatch.setattr(web, "probe_series", probe)

    async def check():
        app = web.build_app(register_loops=False)
        async with TestClient(TestServer(app)) as client:
            headers = {"X-DownStream": "1"}
            login = await client.post("/api/login", json={"password": "password"}, headers=headers)
            assert login.status == 200
            response = await client.post(
                "/api/probe",
                json={
                    "seriesId": 8,
                    "savedTvdbId": 7,
                    "title": "Test",
                    "show": show,
                },
                headers=headers,
            )
            return response.status, await response.text()

    status, body = asyncio.run(check())
    assert status == 200, body
    probe.assert_called_once()
    checked = probe.call_args.args[0]
    assert (checked["service"], checked["title"]) == ("ATVP", "listing-ATVP")
    assert checked["service_options"] == {"region": "au"}
