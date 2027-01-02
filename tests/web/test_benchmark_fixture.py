"""The offline fixture preserves the release schedule independently of its seed clock."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from tools.ci.benchmark_fixture import _snapshot, start_offline_server


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("2026-12-21T10:57:00Z", "2026-12-21T11:02:00Z"),
        ("2026-04-04T15:57:00Z", "2026-04-04T16:02:00Z"),
        ("2026-10-03T15:57:00Z", "2026-10-03T16:02:00Z"),
    ],
    ids=["midnight", "dst-end", "dst-start"],
)
def test_fingerprint_ignores_clock_origin_and_temporary_directory(tmp_path, before, after):
    fingerprints = []
    for seed in (before, after):
        origin = datetime.fromisoformat(seed)
        with TemporaryDirectory(dir=tmp_path) as directory:
            server, stop = start_offline_server(Path(directory), seeded_at=origin)
            stop()
            assert server.failed_run == f"{origin:%Y%m%d-%H%M%S}-000000-900001-S01E03"
            with closing(sqlite3.connect(server.data / "state.db")) as db:
                row = db.execute(
                    "SELECT payload_json FROM cache_entries WHERE store='catalogue.v1' AND key='tv'"
                ).fetchone()
                releases = json.loads(row[0])["data"]["schedule"]["900001"]["upcomingReleases"]
                assert releases[-1]["episodeId"] == 1020
            fingerprints.append(server.fingerprint)
    assert fingerprints[0] == fingerprints[1]


def test_fingerprint_detects_a_rescheduled_episode(tmp_path):
    with TemporaryDirectory(dir=tmp_path) as directory:
        server, stop = start_offline_server(Path(directory), seeded_at=datetime.fromisoformat("2026-12-21T10:57:00Z"))
        stop()
        assert _snapshot(server.data, server.failed_run, 1)["fingerprint"] == server.fingerprint
        with closing(sqlite3.connect(server.data / "state.db")) as db, db:
            row = db.execute(
                "SELECT payload_json FROM cache_entries WHERE store='catalogue.v1' AND key='tv'"
            ).fetchone()
            tv = json.loads(row[0])
            last = tv["data"]["schedule"]["900001"]["upcomingReleases"][-1]
            last["at"] = (datetime.fromisoformat(last["at"]) + timedelta(minutes=1)).isoformat()
            db.execute(
                "UPDATE cache_entries SET payload_json=? WHERE store='catalogue.v1' AND key='tv'", (json.dumps(tv),)
            )
        assert _snapshot(server.data, server.failed_run, 1)["fingerprint"] != server.fingerprint
