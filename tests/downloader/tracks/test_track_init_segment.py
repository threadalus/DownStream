"""Public seam tests for ``Track.get_init_segment`` byte-range validation and requests."""

from __future__ import annotations

import pytest
from requests import PreparedRequest, Response, Session
from requests.adapters import BaseAdapter

from downstream.downloader.core.tracks import Audio


class RecordingAdapter(BaseAdapter):
    def __init__(self, body: bytes = b"init-segment-bytes", status_code: int = 206) -> None:
        self.requests: list[PreparedRequest] = []
        self.body = body
        self.status_code = status_code

    def send(self, request: PreparedRequest, *args: object, **kwargs: object) -> Response:
        self.requests.append(request)
        response = Response()
        response.status_code = self.status_code
        response._content = self.body
        response.request = request
        response.url = request.url or ""
        return response

    def close(self) -> None:
        pass


def make_track(url: str = "https://cdn.example/init.mp4") -> Audio:
    return Audio(url=url, id_="a1", language="en", codec=Audio.Codec.AAC, bitrate=128000, channels=2.0)


def make_session(body: bytes = b"init-segment-bytes") -> tuple[Session, RecordingAdapter]:
    session = Session()
    adapter = RecordingAdapter(body=body)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session, adapter


@pytest.mark.parametrize("byte_range", ["0-0", "9-10", "20-100", "100-1000", "512-2047"])
def test_get_init_segment_accepts_valid_multi_digit_byte_ranges(byte_range: str) -> None:
    session, adapter = make_session(body=b"ftyp-init")
    track = make_track()

    result = track.get_init_segment(byte_range=byte_range, session=session)

    assert result == b"ftyp-init"
    assert len(adapter.requests) == 1
    assert adapter.requests[0].method == "GET"
    assert adapter.requests[0].headers["Range"] == f"bytes={byte_range}"


@pytest.mark.parametrize("byte_range", ["100-20", "10-9", "2-1", "1000-999"])
def test_get_init_segment_rejects_reversed_byte_ranges(byte_range: str) -> None:
    session, adapter = make_session()
    track = make_track()

    with pytest.raises(ValueError, match="start range cannot be greater than the end range"):
        track.get_init_segment(byte_range=byte_range, session=session)

    assert adapter.requests == []


@pytest.mark.parametrize(
    "byte_range",
    [
        "",
        "abc",
        "20",
        "20-",
        "-100",
        "20-100-200",
        "20 - 100",
        "20-100\n",
        "bytes=20-100",
    ],
)
def test_get_init_segment_rejects_malformed_byte_ranges(byte_range: str) -> None:
    session, adapter = make_session()
    track = make_track()

    with pytest.raises(ValueError, match="unrecognized"):
        track.get_init_segment(byte_range=byte_range, session=session)

    assert adapter.requests == []
