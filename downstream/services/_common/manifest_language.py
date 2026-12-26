"""Apply a provider's choice of original language to manifest tracks."""

from langcodes import Language

from downstream.downloader.core.titles import Title_T
from downstream.downloader.core.tracks import Tracks
from downstream.downloader.core.utilities import is_close_match


def apply_manifest_language(title: Title_T, tracks: Tracks, manifest_language: Language) -> None:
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
