"""Events.emit walks a snapshot so a callback can unsubscribe a later subscriber."""

from __future__ import annotations

import pytest

from downstream.downloader.core.events import Events

pytestmark = pytest.mark.unit


def test_emit_still_calls_a_subscriber_unsubscribed_during_emit() -> None:
    subject = Events()
    calls: list[str] = []

    def second() -> None:
        calls.append("second")

    def first() -> None:
        calls.append("first")
        subject.unsubscribe(Events.Types.TRACK_DOWNLOADED, second)

    subject.subscribe(Events.Types.TRACK_DOWNLOADED, first)
    subject.subscribe(Events.Types.TRACK_DOWNLOADED, second)
    subject.emit(Events.Types.TRACK_DOWNLOADED)
    assert calls == ["first", "second"]
