"""Shared manifest-derived language alignment for service adapters."""

from __future__ import annotations

from langcodes import Language

from downstream.downloader.core.titles import Title_T
from downstream.downloader.core.tracks import Tracks
from downstream.downloader.core.utilities import is_close_match


def align_title_language_from_manifest(
    title: Title_T,
    tracks: Tracks,
    *,
    only_when_inferred: bool,
) -> None:
    """Adopt the single manifest audio language when the title label should follow it."""
    languages = {str(track.language) for track in tracks.audio} - {"und", "unk"}
    if len(languages) != 1:
        return
    manifest_language = Language.get(languages.pop())
    if title.language is not None:
        if is_close_match(manifest_language, [title.language]):
            return
        if only_when_inferred:
            data = title.data if isinstance(title.data, dict) else {}
            if not data.get("language_inferred"):
                return
    previous = title.language
    title.language = manifest_language
    for video in tracks.videos:
        inherited = str(video.language) in {"und", "unk"} or (
            previous is not None and is_close_match(video.language, [previous])
        )
        if inherited:
            video.language = manifest_language
    for track in tracks:
        track.is_original_lang = is_close_match(track.language, [manifest_language])
