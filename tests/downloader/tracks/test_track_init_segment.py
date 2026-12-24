"""Public seam tests for ``Track.get_init_segment`` byte-range validation and requests."""

from __future__ import annotations

import pytest
from requests import PreparedRequest, Response, Session
from requests.adapters import BaseAdapter

from downstream.downloader.core.tracks import Audio


class RecordingAdapter(BaseAdapter):
    def __init__(self, body: bytes = b"init-segment-bytes") -> None:
        self.requests: list[PreparedRequest] = []
        self.body = body

    def send(self, request: PreparedRequest, *args: object, **kwargs: object) -> Response:
        self.requests.append(request)
        res = Response()
        res.status_code, res._content, res.request, res.url = 206, self.body, request, request.url or ""
        return res

    def close(self) -> None:
        pass


def init_probe(body: bytes = b"init-segment-bytes") -> tuple[Audio, Session, RecordingAdapter]:
    session, adapter = Session(), RecordingAdapter(body=body)
    session.mount("https://", adapter)
    url = "https://cdn.example/init.mp4"
    return (
        Audio(url=url, id_="a1", language="en", codec=Audio.Codec.AAC, bitrate=128000, channels=2.0),
        session,
        adapter,
    )


@pytest.mark.parametrize("byte_range", ["0-0", "9-10", "20-100", "100-1000", "512-2047"])
def test_get_init_segment_accepts_valid_multi_digit_byte_ranges(byte_range: str) -> None:
    track, session, adapter = init_probe(body=b"ftyp-init")
    assert track.get_init_segment(byte_range=byte_range, session=session) == b"ftyp-init"
    assert [(r.method, r.headers["Range"]) for r in adapter.requests] == [("GET", f"bytes={byte_range}")]


@pytest.mark.parametrize("byte_range", ["100-20", "10-9", "2-1", "1000-999"])
def test_get_init_segment_rejects_reversed_byte_ranges(byte_range: str) -> None:
    track, session, adapter = init_probe()
    with pytest.raises(ValueError, match="start range cannot be greater than the end range"):
        track.get_init_segment(byte_range=byte_range, session=session)
    assert adapter.requests == []


@pytest.mark.parametrize(
    "byte_range", ["", "abc", "20", "20-", "-100", "20-100-200", "20 - 100", "20-100\n", "bytes=20-100", "٢٠-١٠٠"]
)
def test_get_init_segment_rejects_malformed_byte_ranges(byte_range: str) -> None:
    track, session, adapter = init_probe()
    with pytest.raises(ValueError, match="unrecognized"):
        track.get_init_segment(byte_range=byte_range, session=session)
    assert adapter.requests == []
