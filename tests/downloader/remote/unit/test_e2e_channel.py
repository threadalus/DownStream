"""Exercise the live tests' title polling without a service account."""

import pytest
import requests
import responses

from tests.downloader.remote.e2e.channel import pick_target_title, wait_for_titles, wait_titles

pytestmark = pytest.mark.unit

SERVER = "https://example.invalid"
TITLES = SERVER + "/api/session/s1/titles"
BODY = {"titles": [{"id": "movie"}]}


@pytest.mark.parametrize(("poll", "expected"), [(wait_titles, BODY), (wait_for_titles, (200, BODY))])
@responses.activate
def test_title_polls_retry_during_login_and_keep_their_return_shapes(monkeypatch, poll, expected) -> None:
    monkeypatch.setattr("tests.downloader.remote.e2e.channel.sleep", lambda _: None)
    responses.add(responses.GET, TITLES, status=400, json={"details": {"auth_status": "authenticating"}})
    responses.add(responses.GET, TITLES, json=BODY)
    with requests.Session() as session:
        assert poll(session, SERVER, "s1") == expected


@responses.activate
def test_only_the_status_poll_reports_errors_and_timeouts() -> None:
    error = {"message": "unknown title"}
    responses.add(responses.GET, TITLES, status=400, json=error)
    with requests.Session() as session:
        assert wait_titles(session, SERVER, "s1") is None
        assert wait_for_titles(session, SERVER, "s1") == (400, error)
        responses.replace(responses.GET, TITLES, status=503)
        assert wait_for_titles(session, SERVER, "s1") == (503, {})
        assert wait_titles(session, SERVER, "s1", timeout=0) is None
        assert wait_for_titles(session, SERVER, "s1", timeout=0, timeout_message="auth timeout") == (
            408,
            {"message": "auth timeout"},
        )
        assert wait_for_titles(session, SERVER, "s1", timeout=0) == (408, {"message": "timeout waiting for auth"})


def test_target_episode_falls_back_to_first_title_or_none() -> None:
    movie = {"type": "movie"}
    episode = {"type": "episode", "season": 2, "number": 3}
    assert pick_target_title([movie, episode], season=2, episode=3) == episode
    assert pick_target_title([movie, episode]) == movie
    assert pick_target_title([]) is None
