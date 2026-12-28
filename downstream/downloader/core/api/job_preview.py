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
from downstream.downloader.core.run_plan import api_plan, session_request, track_selection
from downstream.downloader.core.title_source import TitleSource
from downstream.downloader.core.titles import Title_T
from downstream.downloader.core.tracks import Tracks, Video
from downstream.downloader.core.tracks.priority import PRIORITY_CONFIG
from downstream.downloader.core.tracks.selection import Skip, TrackSelection
from downstream.downloader.core.utils.collections import ci_get
from downstream.downloader.core.utils.redact import no_credentials
from downstream.downloader.core.wire import reviewed_track_id

log = logging.getLogger("api")


def _video_options(params: dict[str, Any]) -> dict[str, Any]:
    return {
        "range": [r.name for r in params["range_"]],
        "range_priority": params["range_priority"],
        "range_fallback": params["range_fallback"],
        "vcodec_priority": params["vcodec_priority"],
    }


@dataclass(frozen=True)
class JobPreview:
    """The track selection of one download job, applied to listed titles."""

    selection: TrackSelection
    ranked: bool
    listing_filters: dict[str, Any]
    audio_language_priority: list[str]
    video_options: dict[str, Any]
    service_tag: str
    subtitle: dict[str, Any]

    def selected(self, title: Title_T, tracks: Tracks, service: TitleSource) -> dict[str, Any]:
        """The job's video IDs for review and, when a priority list applies, its picks for Choose Tracks.

        ``video`` has the track that a file is made from first: for a hybrid, its base and not the Dolby Vision track.
        """
        from downstream.downloader.commands.dl import prepare_subtitles, select_licensable

        settings: dict[str, Any] = {"video_options": self.video_options}
        job_title = copy.copy(title)
        job_title.tracks = Tracks()
        try:
            job_title.tracks.add(tracks, warn_only=True)
            if self.selection.chapters_only:
                job_title.tracks.chapters = service.get_chapters(job_title)
            prepare_subtitles(job_title.tracks, self.subtitle, self.selection.sdh_mode)
            self.selection.sort(job_title, self.audio_language_priority)
            outcome = select_licensable(self.selection, job_title, service, self.service_tag, log)
        except Exception as e:  # the tracks are listed even so
            log.warning(f"Could not tell which tracks of {title} a download keeps: {no_credentials(e)}")
            return settings
        if isinstance(outcome, Skip):
            return {**settings, "download_video_ids": []}

        videos, hybrid = outcome.tracks.videos, Video.Range.HYBRID in outcome.ranges
        if hybrid:
            videos = sorted(
                videos,
                key=lambda v: v.native_hybrid or (v.hybrid_ingredient and v.range != Video.Range.DV),
                reverse=True,
            )
        settings["download_video_ids"] = [str(video.id) for video in videos]
        settings["download_tracks"] = {
            "video": [reviewed_track_id(t) for t in videos],
            "audio": [reviewed_track_id(t) for t in outcome.tracks.audio],
            "subtitles": [reviewed_track_id(t) for t in outcome.tracks.subtitles],
        }
        if self.ranked:
            settings["selected"] = {
                "video": settings["download_video_ids"],
                "audio": [audio.id for audio in outcome.tracks.audio],
                # a hybrid that --generate-dv makes keeps the range the job names
                "hybrid": hybrid and not self.selection.generated_dv_bases,
            }
        return settings


def job_preview(job: dict[str, Any], service: str, title_id: str, policy: KeyPolicy | None) -> JobPreview | None:
    """The preview of the download job that ``POST /api/download`` would make of ``job``, under this server's config.

    None for a relayed job, for one that reads more than a listing has, and for one that
    this server would refuse.
    """
    from downstream.downloader.commands.dl import apply_default_language, apply_run_config, dl

    try:
        params = job_spec({**job, "service": service, "title_id": title_id}, None, policy).params
        ctx = api_plan(params, plan_keys(params)).context(dl.cli, service)
        apply_run_config(ctx, service, log)
        own = ci_get(config.services, service) or {}
        apply_default_language(ctx, load_service_config(service), own.get("dl") or {})
        # --enrich can change the title language after the listing
        if any(ctx.params.get(key) for key in ("remote", "enrich", "real_video_bitrate", "real_audio_bitrate")):
            return None
        # dl merges services.<TAG>.audio and .subtitle over audio and subtitle for its run
        own_audio, own_subtitle = own.get("audio"), own.get("subtitle")
        audio = {**config.audio, **(own_audio if isinstance(own_audio, dict) else {})}
        languages = audio.get("language_priority") or []
        ranked = languages or any(ctx.params[name] for name in PRIORITY_CONFIG)
        subtitle = {**config.subtitle, **(own_subtitle if isinstance(own_subtitle, dict) else {})}
        if not ctx.params["sdh_mode"]:
            ctx.params["sdh_mode"] = subtitle.get("sdh_mode")
        filters = session_request(ctx.params, {})
        return JobPreview(
            track_selection(**ctx.params),
            bool(ranked),
            {k: v for k, v in filters.items() if k not in ("service_params", "profile", "no_proxy")},
            languages,
            _video_options(ctx.params),
            service,
            subtitle,
        )
    except Exception as e:  # the tracks are listed even so
        log.warning(f"Could not tell which tracks a {service} download keeps: {no_credentials(e)}")
        return None
