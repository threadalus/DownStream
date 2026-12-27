"""The dl front door: one run plan from a dl click parse, a REST API job or a served service, and what the run gave back."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from click.core import ParameterSource

from downstream.downloader.core import providers
from downstream.downloader.core.dl_options import DL_OPTION_API_NAMES, FORWARDED_DL_PARAMS, cast_dl_params
from downstream.downloader.core.downloaders import parse_speed_limit
from downstream.downloader.core.providers.anilist import parse_anilist_ref
from downstream.downloader.core.providers.tvdb import SEASON_TYPES
from downstream.downloader.core.remote_protocol import APIErrorCode, SessionCreate
from downstream.downloader.core.utilities import (
    SDH_MODES,
    every_subtitle,
    inherited_exclusions,
    kind_only_conflict,
    partition_exclusions,
    profile_required_audio,
)

if TYPE_CHECKING:
    from downstream.downloader.core.tracks.selection import TrackSelection

ID_PROVIDER_KEYS = {"tmdb": "tmdb_api_key", "tvdb": "tvdb_api_key", "omdb": "omdb_api_key"}
PLAN_API_NAMES = {**DL_OPTION_API_NAMES, "cdm_name": "cdm", "server": "remote"}
SESSION_DL_KEYS = ("range_", "vcodec", "quality", "best_available", "generate_dv")


class PlanError(click.ClickException):
    """A dl option value or combination that dl refuses, in one line."""

    error_code = APIErrorCode.INVALID_PARAMETERS


class RunStopped(SystemExit):
    """A run that a missing track or language or a failed mux stopped, with the reason dl logged."""

    def __init__(self, reason: str) -> None:
        super().__init__(1)
        self.reason = reason


@dataclass
class RunOutcome:
    """What a dl run gave back: written files, skipped outputs, archive hits, skipped subtitles/titles, and any failure."""

    files: list[Path] = field(default_factory=list)
    skipped_subtitles: list[Any] = field(default_factory=list)
    error: BaseException | None = None
    skipped_files: list[Path] = field(default_factory=list)
    already_present: list[dict[str, Any]] = field(default_factory=list)
    skipped_titles: list[Any] = field(default_factory=list)


@dataclass(frozen=True)
class RunPlan:
    """The checked dl parameters of one run, by dl click name, with the source of each value."""

    params: dict[str, Any]
    sources: dict[str, ParameterSource]

    def context(self, cli: click.Command, service: str | None = None) -> click.Context:
        """A dl context for this plan, so dl and a service read the values and sources as on the CLI."""
        ctx = click.Context(cli)
        ctx.invoked_subcommand = service
        ctx.params = dict(self.params)
        for name, source in self.sources.items():
            ctx.set_parameter_source(name, source)
        return ctx


def validate_metadata_ids(
    tmdb_id: int | None,
    imdb_id: str | None,
    tvdb_id: int | None,
    anilist_id: int | str | None = None,
) -> None:
    """Reject ID flags that conflict, or that no configured metadata provider could ever find.

    --anilist stays outside the mutual exclusion: a western ID given with it wins over the
    IDs mapped from AniList.
    """
    if anilist_id and not parse_anilist_ref(anilist_id):
        raise PlanError("--anilist takes an AniList ID like 21, or a MyAnimeList ID like mal:21.")

    supplied = [
        (flag, value) for flag, value in (("--tmdb", tmdb_id), ("--imdb", imdb_id), ("--tvdb", tvdb_id)) if value
    ]
    if len(supplied) > 1:
        raise PlanError(f"{', '.join(flag for flag, _ in supplied)} cannot be used together; give one ID")
    if not supplied:
        return

    flag, _ = supplied[0]
    id_kind = flag.lstrip("-")
    ordered = {cls.NAME: cls for kind in ("tv", "movie") for cls in providers.provider_order(kind)}
    consumers = [cls for cls in ordered.values() if cls.ID_KIND == id_kind]
    if any(cls().is_available() for cls in consumers):
        return

    if consumers:
        keys = sorted({ID_PROVIDER_KEYS[cls.NAME] for cls in consumers if cls.NAME in ID_PROVIDER_KEYS})
        raise PlanError(f"{flag} needs the {consumers[0].NAME} provider: set {' or '.join(keys)} in your config")
    names = sorted({cls.NAME for cls in providers.REGISTRY.values() if cls.ID_KIND == id_kind})
    raise PlanError(f"{flag} needs the {' or '.join(names)} provider, which your metadata_providers config leaves out.")


def bitrate_range(value: str | None, flag: str, example: str) -> tuple[int, int] | None:
    """A ``MIN-MAX`` bitrate range as (low, high), in either order."""
    if not value:
        return None
    try:
        low, high = (int(part) for part in value.split("-"))
    except ValueError:
        raise PlanError(f"Invalid {flag}: expected MIN-MAX, such as {example}") from None
    return min(low, high), max(low, high)


def sdh_mode_of(flag: str | None) -> str:
    """The SDH mode a run uses: the flag, else ``subtitle.sdh_mode``, else in_addition; refused outside SDH_MODES."""
    from downstream.downloader.core.config import config

    sdh_mode = flag or config.subtitle.get("sdh_mode", "in_addition")
    if sdh_mode not in SDH_MODES:
        raise PlanError(f"subtitle.sdh_mode must be one of {', '.join(SDH_MODES)}, not {sdh_mode!r}")
    return sdh_mode


def language_choices(params: Mapping[str, Any]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """The languages that each dl language option asks for, and the ones it excludes with a leading '-', by dl name.

    With only exclusions, an option falls back to its own default. ``v_lang`` and ``a_lang`` have none and stay empty,
    because they fall back to ``lang``.
    """
    asked: dict[str, list[str]] = {}
    excluded: dict[str, list[str]] = {}
    for name in ("lang", "v_lang", "a_lang", "s_lang", "forced_s_lang"):
        asked[name], excluded[name] = partition_exclusions(params.get(name))
    for name, default in (("lang", "orig"), ("s_lang", "all")):
        if excluded[name] and not asked[name]:
            asked[name] = [default]
    return asked, excluded


def track_selection(**params: Any) -> "TrackSelection":
    """The track selection that dl makes of its cast ``params``, by dl click name. A name that it does not use is
    ignored. The dl run and the track listing that shows what a run would keep both build it here."""
    from downstream.downloader.core.tracks import Audio
    from downstream.downloader.core.tracks.priority import PRIORITY_CONFIG
    from downstream.downloader.core.tracks.selection import TrackSelection, generated_dv_ranges
    from downstream.downloader.core.utils.click_types import AUDIO_CODEC_LIST

    asked, excluded = language_choices(params)
    forced_s_lang = asked["forced_s_lang"]
    acodec = params["acodec"] or []
    if isinstance(acodec, Audio.Codec):
        acodec = [acodec]
    elif isinstance(acodec, str) or not all(isinstance(codec, Audio.Codec) for codec in acodec):
        acodec = AUDIO_CODEC_LIST.convert(acodec)
    vbitrate = bitrate_range(params["vbitrate_range"], "--vbitrate-range", "6000-7000") or (None, None)
    abitrate = bitrate_range(params["abitrate_range"], "--abitrate-range", "128-256") or (None, None)
    range_, generated_dv_bases = generated_dv_ranges(params["range_"], params["generate_dv"])
    run = {
        **{f.name: params[f.name] for f in fields(TrackSelection) if f.name in params},
        **{name: params.get(name) or [] for name in PRIORITY_CONFIG},
        "acodec": acodec,
        "vbitrate_min": vbitrate[0],
        "vbitrate_max": vbitrate[1],
        "abitrate_min": abitrate[0],
        "abitrate_max": abitrate[1],
        "range_": range_,
        "generated_dv_bases": generated_dv_bases,
        "lang": asked["lang"],
        "v_lang": asked["v_lang"],
        "a_lang": asked["a_lang"],
        "s_lang": asked["s_lang"],
        "video_excl": inherited_exclusions(asked["v_lang"], excluded["v_lang"], excluded["lang"]),
        "audio_excl": inherited_exclusions(asked["a_lang"], excluded["a_lang"], excluded["lang"]),
        "s_lang_excl": excluded["s_lang"],
        "fsl_excl": excluded["forced_s_lang"],
        "forced_s_lang": [] if any(map(every_subtitle, forced_s_lang)) else forced_s_lang,
        "forced_subs": bool(
            params["forced_subs"] or forced_s_lang or excluded["forced_s_lang"] or params["forced_subs_only"]
        ),
        "audio_description": params["audio_description"] or params["audio_description_only"],
        "sdh_mode": sdh_mode_of(params["sdh_mode"]),
    }
    return TrackSelection(**run)


def check_options(params: Mapping[str, Any]) -> None:
    """Refuse the dl option values and combinations that dl cannot run, from cast params by dl click name."""
    from downstream.downloader.core.config import config
    from downstream.downloader.core.tracks import Video
    from downstream.downloader.core.tracks.selection import generated_dv_ranges
    from downstream.downloader.core.tracks.subtitle_template import TemplateError, run_templates

    validate_metadata_ids(params.get("tmdb_id"), params.get("imdb_id"), params.get("tvdb_id"), params.get("anilist_id"))
    tvdb_order = (params.get("tvdb_order") or config.tvdb_order or "").lower()
    if tvdb_order and tvdb_order not in SEASON_TYPES:
        raise PlanError(f"tvdb_order must be one of {', '.join(SEASON_TYPES)}, not {tvdb_order!r}")
    try:
        run_templates(config.subtitle, params)
    except TemplateError as e:
        raise PlanError(str(e)) from None
    sdh_mode_of(params.get("sdh_mode"))
    if params.get("enrich") and not any(params.get(k) for k in ("tmdb_id", "imdb_id", "tvdb_id", "anilist_id")):
        raise PlanError("--enrich requires --tmdb, --imdb, --tvdb, or --anilist to provide a metadata source.")
    if params.get("sample") and params.get("include_sample"):
        raise PlanError("--sample and --include-sample cannot be used together.")

    included: dict[str, list[str]] = {}
    excluded: dict[str, list[str]] = {}
    for name, flag in (
        ("lang", "-l/--lang"),
        ("v_lang", "-vl/--v-lang"),
        ("a_lang", "-al/--a-lang"),
        ("s_lang", "-sl/--s-lang"),
        ("forced_s_lang", "-fsl/--forced-s-lang"),
    ):
        included[name], excluded[name] = partition_exclusions(params.get(name))
        if any(token.lower() == "all" for token in excluded[name]):
            raise PlanError(f"{flag}: 'all' cannot be excluded")
    for flag, key, own, fallback in (
        ("--require-audio", "require_audio", "a_lang", "lang"),
        ("--require-video", "require_video", "v_lang", "lang"),
        ("--require-subs", "require_subs", "s_lang", None),
    ):
        excludes = inherited_exclusions(included[own], excluded[own], excluded[fallback] if fallback else [])
        required, own_excl = partition_exclusions(params.get(key))
        clash = own_excl + [t for t in required if any(t.lower() == e.lower() for e in excludes)]
        if clash:
            raise PlanError(f"{flag}: {clash[0]} cannot be required and excluded at the same time.")

    for only, drop in (("subs_only", "no_subs"), ("audio_only", "no_audio")):
        if params.get(only) and params.get(drop):
            raise PlanError(f"--{only.replace('_', '-')} cannot be used with --{drop.replace('_', '-')}.")
    conflict = kind_only_conflict(params)
    if conflict:
        first, second = (f"--{name.replace('_', '-')}" for name in conflict)
        raise PlanError(f"{first} cannot be used with {second}: {second} drops the tracks that {first} selects.")
    for ids_key, own_only, drop in (
        ("video_ids", "video_only", "no_video"),
        ("audio_ids", "audio_only", "no_audio"),
        ("subtitle_ids", "subs_only", "no_subs"),
    ):
        if not params.get(ids_key):
            continue
        ids_flag = f"--{ids_key.replace('_', '-')}"
        if params.get(drop):
            drop_flag = f"--{drop.replace('_', '-')}"
            raise PlanError(f"{ids_flag} cannot be used with {drop_flag}: {drop_flag} drops those tracks.")
        if params.get(own_only):
            continue
        for other in ("video_only", "audio_only", "subs_only", "chapters_only"):
            if params.get(other):
                other_flag = f"--{other.replace('_', '-')}"
                raise PlanError(f"{ids_flag} cannot be used with {other_flag}: {other_flag} drops those tracks.")

    try:
        parse_speed_limit(params.get("speed_limit"))
    except ValueError as e:
        raise PlanError(str(e)) from None

    for kind, example in (("v", "6000-7000"), ("a", "128-256")):
        if params.get(f"{kind}bitrate_range"):
            if params.get(f"{kind}bitrate"):
                raise PlanError(f"Cannot use both --{kind}bitrate and --{kind}bitrate-range at the same time.")
            bitrate_range(params[f"{kind}bitrate_range"], f"--{kind}bitrate-range", example)

    if params.get("select_titles") and params.get("wanted"):
        raise PlanError("--select-titles and -w/--wanted cannot be used together")

    ranges, _ = generated_dv_ranges(params.get("range_") or [], bool(params.get("generate_dv")))
    if Video.Range.HYBRID in ranges:
        from downstream.downloader.core.binaries import DoviTool

        if not DoviTool:
            raise PlanError("Unable to run hybrid mode: dovi_tool not found")


def cast_plan(params: Mapping[str, Any], sent: Collection[str]) -> RunPlan:
    """The run plan of ``params`` by API name, cast by the dl click types but not checked by :func:`check_options`.

    A value counts as typed on the command line when its API name is in ``sent``.
    """
    from downstream.downloader.commands.dl import dl

    try:
        cast = cast_dl_params(dl.cli, dict(params))
    except click.BadParameter as e:
        raise PlanError(e.message) from None
    cast.update(cdm_name=params.get("cdm"), remote=bool(params.get("remote")), server=params.get("remote"))
    sources = {
        name: ParameterSource.COMMANDLINE if PLAN_API_NAMES.get(name, name) in sent else ParameterSource.DEFAULT
        for name in cast
    }
    originals = params.get("profile_original_audio")
    if originals is not None and cast["require_audio"] and cast["a_lang"]:
        required = profile_required_audio(cast["require_audio"], cast["a_lang"], originals)
        if required != cast["require_audio"]:
            cast["require_audio"] = required
            sources["require_audio"] = ParameterSource.COMMANDLINE
    return RunPlan(cast, sources)


def api_plan(params: Mapping[str, Any], client_keys: Collection[str] | None = None) -> RunPlan:
    """The checked run plan of a REST API job from its parameters, by API name.

    A value counts as typed on the command line when its API name is in ``client_keys`` (every parameter when None),
    so a service's ``dl`` config replaces only the values the client did not send.
    """
    from downstream.downloader.core.config import config

    plan = cast_plan(params, params.keys() if client_keys is None else client_keys)
    check_options(plan.params)
    for key in ("reviewed_video_ids", "reviewed_tracks", "profile_original_audio"):
        if params.get(key) is not None:
            plan.params[key] = params[key]
    # A serve: value is configured like a dl: value, so it counts as DEFAULT_MAP: a service dl override still
    # replaces it, and an AUTO range priority list does not.
    serve_keys = {key for key, value in (config.serve or {}).items() if value is not None}
    for name, source in plan.sources.items():
        if source is ParameterSource.DEFAULT and PLAN_API_NAMES.get(name, name) in serve_keys:
            plan.sources[name] = ParameterSource.DEFAULT_MAP
    return plan


def session_request(params: Mapping[str, Any], service_params: dict[str, Any]) -> SessionCreate:
    """The dl part of a remote session create body from dl ``params``: the pair of :func:`served_plan`.

    ``SESSION_DL_KEYS`` go flat, as an older server reads them. An empty list in ``dl_params`` is sent as-is,
    because only an absent key falls back to the dl default. ``service_params`` goes even empty: without it the
    server reads service options from the flat keys.
    """
    body: SessionCreate = {}
    if params.get("profile"):
        body["profile"] = params["profile"]
    if params.get("no_proxy"):
        body["no_proxy"] = True
    for key in SESSION_DL_KEYS:
        if value := params.get(key):
            body[key] = True if isinstance(value, bool) else [getattr(v, "name", v) for v in value]  # type: ignore[literal-required]
    if params.get("range_fallback"):
        body["range_fallback"] = True
    dl_params: dict[str, Any] = {}
    for key, option in FORWARDED_DL_PARAMS:
        if option.remote == "flag":
            if key in params:
                dl_params[key] = bool(params[key])
        elif params.get(key) is not None:
            dl_params[key] = [c.name if option.remote == "audio_codecs" else str(c) for c in params[key]]
    if dl_params:
        body["dl_params"] = dl_params
    body["service_params"] = service_params
    return body


def served_plan(
    data: Mapping[str, Any], proxy: str | None = None, profile: str | None = None, flat: Collection[str] = ()
) -> RunPlan:
    """The run plan of a served service from a request in the remote session wire form, with the server's ``proxy``.

    A flat ``SESSION_DL_KEYS`` key counts as :func:`service_options` reads it: with ``service_params``, or when in
    ``flat``. ``no_proxy`` counts by truth value, as the server's proxy gate reads it. :func:`check_options` does not
    run, because dl runs on the client.
    """
    forwarded = raw if isinstance(raw := data.get("dl_params"), dict) else {}
    params = {key: forwarded[key] for key, _ in FORWARDED_DL_PARAMS if key in forwarded}
    nested = isinstance(data.get("service_params"), dict)
    params.update(
        {DL_OPTION_API_NAMES.get(k, k): data[k] for k in SESSION_DL_KEYS if k in data and (nested or k in flat)}
    )
    if "no_proxy" in data:
        params["no_proxy"] = bool(data["no_proxy"])
    if proxy is not None:
        params["proxy"] = proxy
    if profile is not None:
        params["profile"] = profile
    plan = cast_plan(params, params.keys())
    # not a dl option: dl sets it from a range priority list, and the service skips a listed range the title lacks
    plan.params["range_fallback"] = data.get("range_fallback") is True
    if any(height <= 0 for height in plan.params["quality"]):
        raise PlanError(f"Invalid quality: every height must be above 0, not {data['quality']!r}")
    return plan
