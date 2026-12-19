"""Which listed tracks a download job would keep, chosen by the code that the job itself runs."""

import copy
import logging
from dataclasses import dataclass
from typing import Any

from downstream.downloader.core.api.download_manager import plan_keys
from downstream.downloader.core.api.job_admission import job_spec
from downstream.downloader.core.api.key_policy import KeyPolicy
from downstream.downloader.core.config import config
from downstream.downloader.core.launch import load_service_config
from downstream.downloader.core.run_plan import api_plan, track_selection
from downstream.downloader.core.title_source import TitleSource
from downstream.downloader.core.titles import Title_T
from downstream.downloader.core.tracks import Tracks, Video
from downstream.downloader.core.tracks.priority import PRIORITY_CONFIG
from downstream.downloader.core.tracks.selection import Skip, TrackSelection
from downstream.downloader.core.utils.collections import ci_get
from downstream.downloader.core.utils.redact import no_credentials

log = logging.getLogger("api")

# These change the title language or the bitrates after the listing, so a listing cannot tell what the job keeps.
UNLISTED_INPUTS = ("enrich", "real_video_bitrate", "real_audio_bitrate")


@dataclass(frozen=True)
class JobPreview:
    """The track selection of one download job, applied to listed titles."""

    selection: TrackSelection
    audio_language_priority: list[str]

    def selected(self, title: Title_T, tracks: Tracks, service: TitleSource) -> dict[str, Any]:
        """The ``selected`` entry of a listed title, or nothing when the job would skip the title.

        ``video`` has the track that a file is made from first: for a hybrid, its base and not the Dolby Vision track.
        """
        job_title = copy.copy(title)
        job_title.tracks = Tracks()
        try:
            job_title.tracks.add(tracks, warn_only=True)
            self.selection.sort(job_title, self.audio_language_priority)
            outcome = self.selection.select(job_title, service.NO_SUBTITLES)
        except Exception as e:  # the tracks are listed even so
            log.warning(f"Could not tell which tracks of {title} a download keeps: {no_credentials(e)}")
            return {}
        if isinstance(outcome, Skip):
            return {}

        videos, hybrid = outcome.tracks.videos, Video.Range.HYBRID in outcome.ranges
        if hybrid:
            videos = sorted(
                videos,
                key=lambda v: v.native_hybrid or (v.hybrid_ingredient and v.range != Video.Range.DV),
                reverse=True,
            )
        return {
            "selected": {
                "video": [video.id for video in videos],
                "audio": [audio.id for audio in outcome.tracks.audio],
                # a hybrid that --generate-dv makes keeps the range the job names
                "hybrid": hybrid and not self.selection.generated_dv_bases,
            }
        }


def job_preview(job: dict[str, Any], service: str, title_id: str, policy: KeyPolicy | None) -> JobPreview | None:
    """The preview of the download job that ``POST /api/download`` would make of ``job``, under this server's config.

    None without a priority list, for a relayed job, for one that reads more than a listing has, and for one that
    this server would refuse.
    """
    from downstream.downloader.commands.dl import apply_default_language, apply_run_config, dl

    try:
        params = job_spec({**job, "service": service, "title_id": title_id}, None, policy).params
        ctx = api_plan(params, plan_keys(params)).context(dl.cli, service)
        apply_run_config(ctx, service, log)
        own = ci_get(config.services, service) or {}
        apply_default_language(ctx, load_service_config(service), own.get("dl") or {})
        if any(ctx.params.get(name) for name in ("remote", *UNLISTED_INPUTS)):
            return None
        # dl merges services.<TAG>.audio and .subtitle over audio and subtitle for its run
        own_audio, own_subtitle = own.get("audio"), own.get("subtitle")
        audio = {**config.audio, **(own_audio if isinstance(own_audio, dict) else {})}
        languages = audio.get("language_priority") or []
        if not languages and not any(ctx.params[name] for name in PRIORITY_CONFIG):
            return None
        if not ctx.params["sdh_mode"] and isinstance(own_subtitle, dict):
            ctx.params["sdh_mode"] = own_subtitle.get("sdh_mode")
        return JobPreview(track_selection(**ctx.params), languages)
    except Exception as e:  # the tracks are listed even so
        log.warning(f"Could not tell which tracks a {service} download keeps: {no_credentials(e)}")
        return None
