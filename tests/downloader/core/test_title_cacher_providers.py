"""Regression tests for TitleCacher SIMKL kind caching and TMDB _enriched_ids round-trips."""

from __future__ import annotations

from pathlib import Path

import pytest

from downstream.downloader.core import cacher
from downstream.downloader.core.config import config
from downstream.downloader.core.providers import cached_to_result
from downstream.downloader.core.title_cacher import TitleCacher
from downstream.downloader.core.titles import Episode, Series


class _DummyService:
    pass


@pytest.fixture
def title_cacher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TitleCacher:
    monkeypatch.setattr(cacher.config.directories, "cache", tmp_path)
    monkeypatch.setattr(config, "title_cache_enabled", True, raising=False)
    tc = TitleCacher("TEST_SVC")
    series = Series([Episode(id_="ep-1", service=_DummyService, title="Show", season=1, number=1)])
    tc.get_cached_titles("title-1", lambda: series, region="us")
    return tc


def test_simkl_cache_stores_kind_and_hits_on_matching_kind(title_cacher: TitleCacher) -> None:
    payload = {"type": "episode", "show": {"title": "Show", "year": 2024, "ids": {"imdb": "tt1234567", "tmdb": 42}}}
    title_cacher.cache_provider("simkl", "title-1", payload, kind="tv", region="us")

    assert title_cacher.get_cached_provider("simkl", "title-1", kind="tv", region="us") == payload
    assert title_cacher.get_cached_provider("simkl", "title-1", kind="movie", region="us") is None


def test_tmdb_cache_preserves_enriched_ids_through_cached_to_result(title_cacher: TitleCacher) -> None:
    payload = {
        "detail": {"id": 1396, "name": "Breaking Bad", "first_air_date": "2008-01-20"},
        "external_ids": {"imdb_id": "tt0903747"},
        "_enriched_ids": {
            "tmdb_id": 1396,
            "tmdb_kind": "tv",
            "imdb_id": "tt0903747",
            "tvdb_id": 81189,
            "anilist_id": 21,
        },
    }
    title_cacher.cache_provider("tmdb", "title-1", payload, kind="tv", region="us")

    cached = title_cacher.get_cached_provider("tmdb", "title-1", kind="tv", region="us")
    assert cached is not None
    assert cached["_enriched_ids"] == payload["_enriched_ids"]

    result = cached_to_result(cached, "tmdb", "tv")
    assert result is not None
    assert result.external_ids.tmdb_id == 1396
    assert result.external_ids.imdb_id == "tt0903747"
    assert result.external_ids.tvdb_id == 81189
    assert result.external_ids.anilist_id == 21
