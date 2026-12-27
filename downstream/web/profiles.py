from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from downstream.downloader.core.run_plan import bitrate_range
from downstream.downloader.core.tracks import Audio, Tracks
from downstream.downloader.core.tracks.selection import filter_audio, select_best_audio
from downstream.downloader.core.utilities import every_subtitle
from downstream.downloader.core.wire import deserialize_audio, enum_get, reviewed_track_id

from . import quality

Row = Mapping[str, Any]

AUDIO_REPLACED = (
    "This service lists another audio track that the download would take instead of the one this profile chose. "
    "Choose fewer audio languages or another service."
)

EXAMPLES = (
    ("hevc", "HEVC", "codec", "HEVC", 100),
    ("hdr10plus", "HDR10+", "range", "HDR10P", 300),
    ("high", "Above 8 Mbps", "above_kbps", 8000, 150),
    ("low", "Below 3 Mbps", "below_kbps", 3000, -250),
    ("atmos", "Dolby Atmos", "atmos", True, 500),
    ("plus", "Dolby Digital Plus", "audio_codec", "EC3", 200),
    ("surround", "5.1 or better", "min_channels", 5.1, 150),
    ("stereo", "Stereo", "channels", 2, -200),
    ("original", "Original audio", "original", True, 300),
    ("en", "English subtitles", "subtitles", "en", 100),
    ("netflix", "Netflix", "service", "NF", 50),
    ("prime", "Amazon", "service", "AMZN", 75),
    ("apple", "Apple TV+", "service", "ATVP", 100),
)


def templates() -> dict:
    rules = [dict(id=k, name=n, field=f, value=v, points=p) for k, n, f, v, p in EXAMPLES]
    presets = []
    for name, heights, ranges in (
        ("Maximum Quality", [2160, 1080, 720], [""]),
        ("4K HDR", [2160], ["DV", "HDR10P", "HDR10"]),
        ("1080p Quality HDR", [1080], ["HDR10P", "HDR10", "DV"]),
        ("1080p Balanced", [1080, 720], [""]),
        ("1080p Compatibility", [1080, 720], ["SDR"]),
    ):
        compatible = name.endswith("Compatibility")
        steps = [
            dict(tier=i, min=h, max=h, codec="AVC" if compatible else "", range=r)
            for i, h in enumerate(heights, 1)
            for r in ranges
        ]
        policy = dict(
            rules=[r["id"] for r in rules],
            order="quality",
            min_score=0,
            upgrades=True,
            min_gain=1,
            audio_upgrades=True,
            service_upgrades=False,
            dv_fallback=compatible,
        )
        presets.append(dict(name=name, steps=steps, profile=policy))
    return {"quality_ladders": presets, "scoring_rules": rules}


def resolve(ladder: dict | None, config: Row) -> dict | None:
    if not ladder or "profile" not in ladder:
        return ladder
    rules = {r["id"]: dict(r) for r in config.get("scoring_rules", ())}
    try:
        return {**ladder, "_rules": [rules[k] for k in ladder["profile"]["rules"]]}
    except KeyError as e:
        raise ValueError(f"Unknown scoring rule {e}") from None


@dataclass
class Decision:
    service: str
    tier: int | None = None
    score: int | None = None
    contributions: list[dict] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    parts: list[dict] = field(default_factory=list)
    options: dict = field(default_factory=dict)
    score_first: bool = False
    track_ids: dict[str, dict[str, list[str]]] = field(default_factory=dict)

    def public(self, listing: object = "") -> dict:
        result = deepcopy(vars(self))
        ids = result.pop("track_ids")
        evidence = [str(listing), result]
        if listing and ids:
            evidence.append(ids)
        result["stamp"] = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
        return result


def rank(decision: Row | None) -> tuple[int, ...]:
    if not decision or decision.get("reasons"):
        return (1,)
    tier = decision["tier"]
    score = decision.get("score")
    cost = (int(score is None), -score if score is not None else 0)
    return (0, *cost, tier) if decision["score_first"] else (0, tier, *cost)


@lru_cache(maxsize=128)
def _channel_count(value: str) -> int:
    return sum(quality.audio_layout(value))


def _channels(track: Row) -> float | None:
    return _channel_count(str(track.get("channels") or 0)) or None


def _matches(rule: Row, part: Row, service: str) -> bool | None:
    video, audio = part["video"], part["audio"]
    key, value = rule["field"], rule["value"]
    if rule.get("height") or key == "height":
        height = quality.eq_height(video)
        if rule.get("height") and height != rule["height"]:
            return False if height else None
    if rule.get("codec") and video.get("codec") != rule["codec"]:
        return False if video.get("codec") else None
    if key in ("above_kbps", "below_kbps"):
        rate = video.get("bitrate")
        if not rate:
            return None
        return rate > value if key == "above_kbps" else rate < value
    if key == "height":
        return height == value if height else None
    if key in ("codec", "range"):
        return video[key] == value if video.get(key) else None
    if key == "service":
        return service == value if service else None
    if key == "subtitles":
        tracks = part.get("subtitles")
        if tracks is None or part.get("unlisted_subtitles"):
            return None
        if any(lang(t, value) for t in tracks if not t.get("forced")):
            return True
        return None if any(not t.get("language") for t in tracks) else False
    if not audio:
        return None
    if key in ("min_channels", "channels"):
        count = _channels(audio)
        needed = _channel_count(str(value or 0))
        if not count:
            return None
        return count >= needed if key == "min_channels" else count == needed
    if key == "language":
        return lang(audio, value) if audio.get("language") else None
    attr = {"original": "is_original", "audio_codec": "codec", "atmos": "atmos"}[key]
    return audio[attr] == value if audio.get(attr) is not None else None


def language_code(value: Any) -> str:
    return _language_code(str(value or ""))


@lru_cache(maxsize=512)
def _language_code(value: str) -> str:
    head, dash, tail = value.lower().partition("-")
    return "" if head == "und" else quality.LANGS.get(head, head) + dash + tail


def lang(track: Row, token: str) -> bool:
    if token == "orig":
        return bool(track.get("is_original", track.get("is_original_lang")))
    code = language_code(track.get("language"))
    token = language_code(token)
    return token in ("all", "best") or (bool(code and token) and (code == token or code.startswith(token + "-")))


def score(ladder: Row, choice: Decision) -> None:
    total = floor = 0
    for rule in ladder["_rules"]:
        reject = rule.get("reject")
        outcomes = [_matches(rule, p, choice.service) for p in choice.parts]
        if reject:
            outcomes.extend(
                _matches(rule, {**p, "audio": a}, choice.service)
                for p in choice.parts
                for a in p.get("other_audio", [])
            )
        points = rule.get("points", 0)
        any_part = reject or points < 0
        matched = True in outcomes if any_part else all(outcomes)
        if not matched and None in outcomes and (any_part or False not in outcomes):
            choice.unknown.append(rule["name"])
            floor += min(points, 0)
            if reject:
                choice.reasons.append(f"Cannot verify {rule['name']}")
        elif matched:
            if reject:
                choice.reasons.append(f"Rejected by {rule['name']}")
            else:
                choice.contributions.append({k: rule[k] for k in ("id", "name", "field", "points")})
                total += points
    choice.score = None if choice.unknown else total
    minimum = ladder["profile"].get("min_score")
    if minimum is not None and total + floor < minimum:
        choice.reasons.append(f"Minimum score {minimum} not met")


def compact(track: Row) -> dict:
    item = {
        k: track[k]
        for k in (
            "height",
            "width",
            "codec",
            "range",
            "bitrate",
            "channels",
            "atmos",
            "language",
            "is_original",
            "is_original_lang",
            "descriptive",
            "hdr10_base",
            "hdr10plus",
            "forced",
            "sdh",
            "cc",
        )
        if k in track
    }
    if item.get("atmos") is not None:
        item["atmos"] = bool(item["atmos"])
    return item


def sample_parts(parts: Sequence[Row]) -> list[dict]:
    """Keep track evidence for re-scoring estimates without caching provider URLs or credentials."""

    variants: dict[str, str] = {}

    def evidence(kind: str, track: Row) -> dict:
        row = compact(track)
        if kind == "audio" and quality.is_commentary(track):
            row["commentary"] = True
        if (track.get("data") or {}).get("audio_variant"):
            # Selection groups alternate mixes by name. Preserve equality without saving provider text.
            group = variants.setdefault(str(track.get("name") or ""), str(len(variants)))
            row.update(name=group, data={"audio_variant": True})
        return row

    return [
        {
            **{
                key: [evidence(key, t) for t in part.get(key) or []]
                for key in ("video", "audio", "subtitles")
                if part.get(key) is not None
            },
            **(
                {"availability": {"access": "denied"}}
                if access_error(part.get("title") or part) or access_error(part)
                else {}
            ),
        }
        for part in parts
    ]


def estimate_audio_label(choice: Decision, parts: Sequence[Row]) -> str:
    """Read the mix from the chosen track without adding display fields to download identity."""
    if choice.reasons or not choice.parts:
        return ""
    audio = choice.parts[0]["audio"]
    # Equal choices keep listing order. Alternate mixes never compete for the primary slot.
    for track in parts[0].get("audio") or ():
        if not (track.get("data") or {}).get("audio_variant") and compact(track) == audio:
            return quality.listed_audio_label({**audio, "commentary": quality.is_commentary(track)})
    return quality.listed_audio_label(audio)


def tokens(raw: Any) -> list[str]:
    return [str(t) for t in (re.split(r"[,\s]+", raw) if isinstance(raw, str) else raw or ()) if t]


def _allowed(track: Row, codes: list[str]) -> bool:
    include = [t for t in codes if not t.startswith("-")]
    return (not include or any(lang(track, t) for t in include)) and not any(
        lang(track, t[1:]) for t in codes if t.startswith("-")
    )


def access_error(item: Row) -> str:
    access = item.get("availability") or {}
    if access.get("access") == "unknown":
        return "Needs confirmation: access unknown"
    if access.get("paid") and access.get("access") != "granted":
        return "Payment required"
    if access.get("access") == "denied":
        return "Access denied"
    return ""


def tier_of(ladder: Row, video: Row) -> int | None:
    for step in ladder["steps"]:
        rate = video.get("bitrate")
        if step.get("max_kbps") or step.get("min_kbps"):
            if not rate or rate < step.get("min_kbps", 0):
                continue
        if quality.fits(step, video):
            return int(step["tier"])
    return None


def _known_codec(track: Row) -> bool:
    return str(track.get("codec") or "").strip().lower() not in {"", "none", "unknown", "null"}


def _audio_choices(part: Row, req: Row, manual: bool) -> list[dict]:
    codes = tokens(req.get("a_lang") or req.get("lang"))
    choices = []

    def selector(track: Row) -> tuple:
        return tuple(track.get(k) for k in ("language", "codec", "channels", "atmos", "bitrate", "descriptive"))

    main_audio = [t for t in part.get("audio") or [] if not (t.get("data") or {}).get("audio_variant")]
    originals: dict[tuple, set] = {}
    for track in main_audio:
        originals.setdefault(selector(track), set()).add(track.get("is_original"))
    for track in main_audio:
        if len(originals[selector(track)]) > 1:
            continue
        if not _allowed(track, codes) or not language_code(track.get("language")) or not _known_codec(track):
            continue
        if bool(track.get("descriptive")) != bool(req.get("audio_description_only")):
            continue
        if manual:
            if upper := req.get("abitrate_range"):
                bounds = [int(s) for s in str(upper).split("-") if s.isdigit()]
                if len(bounds) != 2 or not track.get("bitrate") or not bounds[0] <= track["bitrate"] <= bounds[1]:
                    continue
            if req.get("no_audio") or req.get("no_atmos") and track.get("atmos"):
                continue
            if req.get("acodec") and track["codec"] not in tokens(req["acodec"]):
                continue
            if req.get("channels") and _channels(track) != _channels(req):
                continue
            if req.get("abitrate") and track.get("bitrate") != int(req["abitrate"]):
                continue
        choices.append(compact(track))
    return choices


def _subtitles(part: Row, policy: Row, req: Row, show: Row) -> list[dict] | None:
    selected = [
        compact(t)
        for t in part.get("subtitles") or []
        if language_code(t.get("language"))
        and not req.get("no_subs")
        and not req.get("forced_subs_only")
        and not t.get("forced")
        and _allowed(t, tokens(req.get("s_lang")))
        and not (req.get("sdh_mode") == "off" and (t.get("sdh") or t.get("cc")))
    ]
    required = tokens(req.get("require_subs")) + tokens(policy.get("require_subs"))
    accepted = tokens(show.get("subs_accept"))
    if accepted and not any(lang(t, code) for t in selected for code in accepted):
        return None
    if not all(any(lang(t, code) for t in selected) for code in required):
        return None
    if not req.get("no_subs") and (req.get("forced_subs_only") or req.get("forced_subs") or req.get("forced_s_lang")):
        codes = tokens(req.get("forced_s_lang") or req.get("s_lang"))
        forced = [
            compact(t)
            for t in part.get("subtitles") or []
            if t.get("forced") and language_code(t.get("language")) and _allowed(t, codes)
        ]
        if req.get("forced_subs_only") and not forced:
            return None
        if show.get("_manual_profile") and any(
            not any(lang(t, c) for t in forced) for c in codes if not c.startswith("-") and not every_subtitle(c)
        ):
            return None
        selected.extend(forced)
    return selected


def _bitrate_options(key: str, rates: list) -> dict:
    if not all(rates):
        return {}
    if min(rates) == max(rates):
        return {key: rates[0]}
    return {f"{key}_range": f"{min(rates)}-{max(rates)}"}


def _audio_options(parts: list[dict]) -> dict:
    chosen = [[p["audio"], *p.get("other_audio", [])] for p in parts]
    audio = chosen[0][0]
    opts = dict(
        a_lang=[a["language"] for a in chosen[0]],
        acodec=[audio["codec"]],
        exact_lang=True,
        **_bitrate_options("abitrate", [a.get("bitrate") for tracks in chosen for a in tracks]),
    )
    if re.fullmatch(r"\d+(?:\.\d+)?", str(audio.get("channels"))):
        opts["channels"] = float(audio["channels"])
    if audio.get("atmos") is False:
        opts["no_atmos"] = True
    return opts


def _listed_audio(part: Row) -> list[Audio]:
    """The part's audio in the downloader's order, each track with its place in the listing as its id.

    The languages asked for are left out: they order the languages, never the tracks within one.
    """
    tracks = Tracks()
    for i, row in enumerate(part.get("audio") or []):
        try:
            track = deserialize_audio({**row, "id": str(i)})
            track.data.update(row.get("data") or {})
        except (TypeError, ValueError):
            continue  # unreadable, so never kept: a profile that chose it is refused
        tracks.audio.append(track)
    tracks.sort_audio()
    return tracks.audio


def _kept_audio(listed: list[Audio], opts: Row, described: bool) -> list[Audio]:
    """The listed audio that the downloader keeps for these options."""
    tracks = Tracks()
    tracks.audio = list(listed)
    codecs = [enum_get(Audio.Codec, c) for c in opts["acodec"]]
    low, high = bitrate_range(opts.get("abitrate_range"), "--abitrate-range", "128-256") or (None, None)
    filter_audio(
        tracks,
        acodec=codecs,
        channels=opts.get("channels"),
        no_atmos=opts.get("no_atmos", False),
        abitrate=opts.get("abitrate"),
        abitrate_min=low,
        abitrate_max=high,
        audio_description=described,
        audio_description_only=described,
    )
    return select_best_audio(tracks.audio, opts["a_lang"], codecs, audio_description=described, exact_lang=True)


def _audio_check(parts: Sequence[Row], described: bool) -> Callable[[list[dict]], bool]:
    """A test of whether the download keeps exactly the audio chosen for every part."""
    listed = [_listed_audio(p) for p in parts]
    kept: dict[str, list[tuple[set, set]]] = {}

    def downloads(chosen: list[dict]) -> bool:
        opts = _audio_options(chosen)
        # Many choices share their filters. The order of the languages does not change what is kept.
        key = repr({**opts, "a_lang": sorted(opts["a_lang"])})
        if key not in kept:
            kept[key] = []
            for part, tracks in zip(parts, listed):
                rows = [
                    (t, tuple(compact(part["audio"][int(t.id)]).items())) for t in _kept_audio(tracks, opts, described)
                ]
                # An alternate mix is kept beside the main audio and replaces nothing.
                kept[key].append(
                    ({row for t, row in rows if not t.data.get("audio_variant")}, {row for _, row in rows})
                )
        approved = ({tuple(a.items()) for a in [p["audio"], *p.get("other_audio", [])]} for p in chosen)
        return all(main <= tracks <= every for (main, every), tracks in zip(kept[key], approved))

    return downloads


def _options(parts: list[dict]) -> dict:
    video = parts[0]["video"]
    opts: dict = dict(
        quality=[video["height"]],
        vcodec=[video["codec"]],
        range=[video["range"]],
        **_bitrate_options("vbitrate", [p["video"].get("bitrate") for p in parts]),
        **_audio_options(parts),
    )
    subtitles = parts[0]["subtitles"]
    if langs := list(dict.fromkeys(t["language"] for t in subtitles if not t.get("forced"))):
        opts["s_lang"] = langs
    if forced := list(dict.fromkeys(t["language"] for t in subtitles if t.get("forced"))):
        opts["forced_s_lang"] = forced
        opts["forced_subs" if langs else "forced_subs_only"] = True
    if not subtitles:
        opts["no_subs"] = True
    return opts


def _common_tracks(pools: list[list[dict]], keys: tuple[str, ...]) -> list[list[dict]]:
    groups: dict[tuple, list[list[dict]]] = {}
    for i, pool in enumerate(pools):
        for track in pool:
            key = tuple(track.get(k) for k in keys)
            groups.setdefault(key, [[] for _ in pools])[i].append(track)
    result = []
    for group in groups.values():
        if not all(group):
            continue
        rated = [[t for t in pool if t.get("bitrate")] for pool in group]
        if not all(rated):
            # A missing rate disables bitrate filtering for the entire job.
            result.append([max(pool, key=lambda t: t.get("bitrate") or 0) for pool in group])
            continue
        for cap in sorted({t["bitrate"] for pool in rated for t in pool}):
            selected = []
            for pool in rated:
                fits = [t for t in pool if t["bitrate"] <= cap]
                if not fits:
                    break
                selected.append(max(fits, key=lambda t: t.get("bitrate") or 0))
            else:
                result.append(selected)
    return result


_AUDIO_FIELDS = {"audio_codec", "atmos", "original", "min_channels", "channels", "language"}


def _points(rules: list[Row], part: Row, service: str) -> tuple[int, bool]:
    """Minimum guaranteed points and whether any rule is unknown, for one independent track."""
    total = 0
    unknown = False
    for rule in rules:
        match = _matches(rule, part, service)
        if match:
            total += rule["points"]
        elif match is None:
            unknown = True
            total += min(0, rule["points"])
    return total, unknown


def select(
    ladder: Row, service: str, parts: Sequence[Row], request: Row | None = None, show: Row | None = None
) -> Decision:
    """The profile's best choice, when the download keeps its audio, else its best choice that the download keeps."""
    choice = _choose(ladder, service, parts, request, show)
    if choice.reasons:
        return choice
    downloads = _audio_check(parts, bool((request or {}).get("audio_description_only")))
    if not downloads(choice.parts):
        choice = _choose(ladder, service, parts, request, show, downloads)
        if choice.reasons:
            return Decision(service, reasons=[AUDIO_REPLACED])
    choice.track_ids = _reviewed_ids(parts, choice.parts, request or {})
    return choice


def _reviewed_ids(parts: Sequence[Row], selected: list[dict], request: Row) -> dict[str, dict[str, list[str]]]:
    ids: dict[str, dict[str, list[str]]] = {}
    only = any(request.get(key) for key in ("audio_only", "video_only", "subs_only", "chapters_only"))
    for raw, chosen in zip(parts, selected):
        number = str((raw.get("title") or {}).get("part") or 0)
        if number in ids:
            return {}
        ids[number] = {}
        for kind, flag, picks in (
            ("video", "video_only", [chosen["video"]]),
            ("audio", "audio_only", [chosen["audio"], *chosen["other_audio"]]),
            ("subtitles", "subs_only", chosen["subtitles"]),
        ):
            remaining = [] if only and not request.get(flag) else list(picks)
            found = []
            candidates = (
                t for t in raw.get(kind) or [] if t.get("id") and not (t.get("data") or {}).get("audio_variant")
            )
            for track in sorted(candidates, key=reviewed_track_id):
                fields = compact(track)
                if fields in remaining:
                    found.append(reviewed_track_id(track))
                    remaining.remove(fields)
            if remaining:
                return {}
            ids[number][kind] = found
    return ids


def _choose(
    ladder: Row,
    service: str,
    parts: Sequence[Row],
    request: Row | None,
    show: Row | None,
    downloads: Callable[[list[dict]], bool] | None = None,
) -> Decision:
    req, source = request or {}, show or {}
    policy = ladder["profile"]
    restriction = source.get("_source_ladder") or {}
    if specific := restriction.get("profile"):
        policy = {
            **policy,
            "dv_fallback": policy.get("dv_fallback") or specific.get("dv_fallback"),
            **{k: tokens(policy.get(k)) + tokens(specific.get(k)) for k in ("require_audio", "require_subs")},
        }
    manual = bool(source.get("_manual_profile") or source.get("asked_video"))
    rejected = Decision(service)
    if not parts or len(parts) < int(source.get("parts") or 1) or req.get("remote"):
        return Decision(service, reasons=["Track information incomplete"])
    for part in parts:
        if error := access_error(part.get("title") or part) or access_error(part):
            return Decision(service, reasons=[error])
    if manual:
        if req.get("no_video"):
            return Decision(service, reasons=["Profile requires video"])
        parts = quality.filter_parts_for_request(parts, req)
    elif req.get("quality") or req.get("vcodec"):
        parts = quality.filter_parts_for_request(parts, {key: req.get(key) for key in ("quality", "vcodec")})
    subs = [_subtitles(p, policy, req, source) for p in parts]
    if None in subs:
        return Decision(service, reasons=["Required subtitles unavailable"])
    if len(parts) > 1:
        common = set.intersection(*[{(t["language"], bool(t.get("forced"))) for t in sub or []} for sub in subs])
        subs = [
            _subtitles(
                {"subtitles": [t for t in sub or [] if (t["language"], bool(t.get("forced"))) in common]},
                policy,
                req,
                source,
            )
            for sub in subs
        ]
        if None in subs:
            return Decision(service, reasons=["Required subtitles unavailable across parts"])
    required = tokens(req.get("require_audio")) + tokens(policy.get("require_audio"))
    accepted = tokens(source.get("audio_accept"))
    audio = _common_tracks([_audio_choices(p, req, manual) for p in parts], ("language", "codec", "channels", "atmos"))
    requested = [c for c in tokens(req.get("a_lang") or req.get("lang")) if not c.startswith("-")]
    select_all = bool({"all", "best"}.intersection(requested))
    available_languages = dict.fromkeys(group[0]["language"] for group in audio) if select_all else {}
    if select_all:
        required.extend(available_languages)
    elif manual or (len(requested) > 1 and not source.get("asked_audio")):
        required.extend(requested)

    def matches(track: Row, code: str) -> bool:
        if code in available_languages:
            return track["language"] == code
        return lang(track, code)

    def format_key(group: list[dict]) -> tuple:
        first = group[0]
        return first.get("codec"), first.get("channels"), first.get("atmos")

    def rates(group: list[dict]) -> list[int]:
        return [t.get("bitrate") or 0 for t in group]

    compatible: dict[tuple, list[list[dict]]] = {}
    for code in dict.fromkeys(required):
        for group in audio:
            if matches(group[0], code):
                compatible.setdefault((code, format_key(group)), []).append(group)

    def bundled(primary: list[dict], cap: int | None = None) -> list[list[dict]] | None:
        """The primary audio with the best partner per required language, none above the cap."""
        selected = [primary]
        for code in required:
            if any(matches(group[0], code) for group in selected):
                continue
            partners = compatible.get((code, format_key(primary)), [])
            if cap is None:
                partner = max(partners, key=lambda g: quality.audio_track_rank_key(g[0]), default=None)
            else:
                partner = max((g for g in partners if max(rates(g)) <= cap), key=rates, default=None)
            if partner is None:
                return None
            selected.append(partner)
        return selected

    def kept(bundle: list[list[dict]]) -> bool:
        return not downloads or downloads([dict(audio=first, other_audio=rest) for first, *rest in zip(*bundle)])

    bundles = []
    for primary in audio:
        if accepted and not any(lang(primary[0], code) for code in accepted):
            continue
        if required and not any(lang(primary[0], code) for code in required):
            continue
        selected = bundled(primary)
        if selected and not kept(selected):
            # Partners at lower bitrates narrow the range sent, down to the primary track's own bitrate.
            caps = sorted({max(*rates(primary), *rates(g)) for g in audio}, reverse=True)
            lower = (bundled(primary, cap) for cap in caps)
            selected = next((bundle for bundle in lower if bundle and kept(bundle)), None)
        if selected:
            bundles.append(selected)

    if not bundles:
        return Decision(service, reasons=["Required audio unavailable or unknown"])
    video = _common_tracks(
        [
            [compact(t) for t in p.get("video") or [] if t.get("height") and _known_codec(t) and t.get("range")]
            for p in parts
        ],
        ("height", "codec", "range"),
    )
    # Without cross-track conditions, rank combinations by adding independent scores.
    # Explain just the best bundle per video or the last rejection.
    rules = ladder["_rules"]
    independent = (
        len(parts) == 1
        and not specific
        and not any(r.get("reject") or r.get("height") or r.get("codec") for r in rules)
    )
    score_first = policy.get("order") == "score"
    minimum = policy.get("min_score")
    if independent:
        audio_rules = [r for r in rules if r["field"] in _AUDIO_FIELDS]
        video_rules = [r for r in rules if r["field"] not in _AUDIO_FIELDS]
        base = {
            "subtitles": subs[0],
            "unlisted_subtitles": parts[0].get("subtitles") is None and not req.get("no_subs"),
        }
        audio_scores = []
        for bundle in bundles:
            primary_track = bundle[0][0]
            points, unknown = _points(audio_rules, {"video": {}, "audio": primary_track}, service)
            tie = (-int(primary_track.get("bitrate") or 0), primary_track["language"], primary_track["codec"])
            audio_scores.append((bundle, points, unknown, tie))

    best: Decision | None = None
    best_key: tuple | None = None
    for videos in video:
        tiers = [tier_of(ladder, track) for track in videos]
        if None in tiers:
            continue
        if restriction and any(
            not any(
                quality.fits(step, v)
                and (not step.get("min_kbps") or (v.get("bitrate") or 0) >= step["min_kbps"])
                and (not step.get("max_kbps") or v.get("bitrate"))
                for step in restriction["steps"]
            )
            for v in videos
        ):
            rejected.reasons = ["Video outside the source's allowed formats"]
            continue
        if policy.get("dv_fallback") and any(
            v["range"] == "DV" and not (other.get("hdr10_base") or other.get("hdr10plus"))
            for v, part in zip(videos, parts)
            for other in part["video"]
            if all(v.get(k) == other.get(k) for k in ("codec", "height", "range", "bitrate"))
        ):
            rejected.reasons = ["Dolby Vision without verified HDR fallback"]
            continue
        tier = max(t for t in tiers if t)
        if best and not score_first and best.tier is not None and tier > best.tier:
            continue
        video_key = tuple(-i for i in quality.video_track_rank_key(videos[0]))
        if independent:
            points, unknown = _points(video_rules, {**base, "video": videos[0], "audio": {}}, service)
            candidate = None
            candidate_key = None
            for bundle, audio_points, audio_unknown, tie in audio_scores:
                total = points + audio_points
                if minimum is not None and total < minimum:
                    continue
                cost = (True, 0) if unknown or audio_unknown else (False, -total)
                pair_key = (cost, tie)
                if candidate_key is None or pair_key < candidate_key:
                    candidate_key, candidate = pair_key, bundle
            # Preserve the original last rejection if every bundle missed the minimum.
            contenders = [candidate if candidate is not None else bundles[-1]]
        else:
            contenders = bundles
        for audios, *extra in contenders:
            selection: list[dict] = [
                dict(video=v, audio=a, subtitles=s, other_audio=[group[i] for group in extra])
                for i, (v, a, s) in enumerate(zip(videos, audios, subs))
            ]
            for part, raw in zip(selection, parts):
                if raw.get("subtitles") is None and not req.get("no_subs"):
                    part["unlisted_subtitles"] = True
            decision = Decision(service, tier, parts=selection, score_first=score_first)
            if specific:
                constraint = Decision(service, parts=selection)
                score(restriction, constraint)
                if constraint.reasons:
                    rejected = constraint
                    continue
            score(ladder, decision)
            if decision.reasons:
                rejected = decision
                continue
            key = (
                *rank(vars(decision)),
                *video_key,
                -int(audios[0].get("bitrate") or 0),
                audios[0]["language"],
                audios[0]["codec"],
            )
            if best_key is None or key < best_key:
                best, best_key = decision, key
    if best:
        best.options = _options(best.parts)
        return best
    if not rejected.reasons:
        rejected.reasons.append("No verified video meets the allowed formats and bitrate limits")
    return rejected


def _number(value: Any, low: int = 0, high: int = 1_000_000) -> bool:
    return type(value) is int and low <= value <= high


def _tag(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z]{2,3}(?:-[A-Za-z0-9]{2,8})*", value))


def checked_rules(rows: Any) -> list[dict]:
    if not isinstance(rows, list) or len(rows) > 256:
        raise ValueError("Provide a list of up to 256 scoring rules")
    seen: set[str] = set()
    for rule in rows:
        if not isinstance(rule, dict) or set(rule) - {
            "id",
            "name",
            "field",
            "value",
            "points",
            "reject",
            "height",
            "codec",
        }:
            raise ValueError("Invalid scoring rule")
        key, name = rule.get("id"), rule.get("name")
        if not isinstance(key, str) or not re.fullmatch(r"[\w-]{1,64}", key) or key in seen:
            raise ValueError("Each scoring rule needs a unique ID")
        seen.add(key)
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 80:
            raise ValueError("Give every scoring rule a name")
        if type(rule.get("reject", False)) is not bool or (
            "points" in rule if rule.get("reject") else not _number(rule.get("points"), -1_000_000)
        ):
            raise ValueError(f"Choose points or rejection for {name}")
        if not _number(rule.get("height", 0), 0, 10000) or rule.get("codec", "") not in ("", *quality.CODECS):
            raise ValueError(f"Invalid resolution or codec for {name}")
        value = rule.get("value")
        match rule.get("field"):
            case "height" | "above_kbps" | "below_kbps":
                valid = _number(value, 1)
            case "channels" | "min_channels":
                valid = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= 32
            case "original" | "atmos":
                valid = type(value) is bool
            case "subtitles" | "language":
                valid = _tag(value)
            case "codec":
                valid = isinstance(value, str) and value in quality.CODECS
            case "range":
                valid = isinstance(value, str) and value in quality.RANGES and value != "HYBRID"
            case "service" | "audio_codec":
                valid = isinstance(value, str) and bool(re.fullmatch("[a-zA-Z0-9_-]{1,32}", value))
            case _:
                valid = False
        if not valid:
            raise ValueError(f"Invalid condition for {name}")
    return rows


def validate(ladder: dict, rules: list[dict]) -> None:
    policy = ladder["profile"]
    flags = {"upgrades", "audio_upgrades", "service_upgrades", "dv_fallback"}
    allowed = flags | {
        "rules",
        "order",
        "min_score",
        "target_score",
        "target_tier",
        "min_gain",
        "require_audio",
        "require_subs",
    }
    if not isinstance(policy, dict) or set(policy) - allowed or ladder.get("blind"):
        raise ValueError("A streaming profile needs a valid policy and listed tracks")
    if any(type(policy[k]) is not bool for k in flags & policy.keys()):
        raise ValueError("Profile switches must be true or false")
    if policy.get("order", "quality") not in ("quality", "score"):
        raise ValueError("Choose quality first or score first")
    refs = policy.get("rules")
    known = {r["id"] for r in rules}
    if (
        not isinstance(refs, list)
        or not all(isinstance(k, str) and k in known for k in refs)
        or len(set(refs)) != len(refs)
    ):
        raise ValueError("Choose existing scoring rules only once")
    for k in ("require_audio", "require_subs"):
        languages = policy.get(k, [])
        if not isinstance(languages, list) or not all(_tag(t) for t in languages):
            raise ValueError("Use language codes such as en or fr-CA")
    for k in ("min_score", "target_score", "min_gain"):
        if k in policy and not _number(policy[k], 0 if k == "min_gain" else -1_000_000):
            raise ValueError(f"Invalid {k.replace('_', ' ')}")
    last = 0
    for step in ladder["steps"]:
        tier = step.get("tier")
        if not _number(tier, max(1, last), last + 1):
            raise ValueError("Number tiers in order starting at 1")
        last = int(step["tier"])
        if step.get("range") == "HYBRID" or any(
            not _number(step.get(k, 0)) for k in ("min", "max", "min_kbps", "max_kbps")
        ):
            raise ValueError("Use a listed format and whole numbers for heights and bitrates")
        if step.get("max_kbps") and step["max_kbps"] < step.get("min_kbps", 0):
            raise ValueError("Minimum bitrate exceeds maximum bitrate")
    if "target_tier" in policy and not _number(policy["target_tier"], 1, last):
        raise ValueError("Choose a target tier included in the profile")


def disk(ladder: Row, file: Row, service: str = "") -> dict:
    info = file.get("mediaInfo") or {}
    service = file.get("sourceService") or info.get("sourceService") or service
    width, _, height = str(info.get("resolution") or "").partition("x")
    raw_dynamic = info.get("videoDynamicRangeType")
    if not raw_dynamic and "videoDynamicRange" in info and info.get("videoDynamicRange") is not None:
        raw_dynamic = info.get("videoDynamicRange")
    if raw_dynamic is None:
        dynamic = ""
    else:
        dynamic = str(raw_dynamic).strip().upper()
        if not dynamic:
            dynamic = "SDR"
    if "DV" in dynamic or "DOLBY VISION" in dynamic:
        dynamic = "DV"
    elif "HDR10+" in dynamic or "HDR10P" in dynamic:
        dynamic = "HDR10P"
    elif "HDR10" in dynamic or dynamic in ("HDR", "PQ"):
        dynamic = "HDR10"
    rate = str(info.get("videoBitrate") or 0)
    video = dict(
        width=int(width) if width.isdigit() else 0,
        height=int(height) if height.isdigit() else 0,
        codec=quality.norm_codec_name(info.get("videoCodec")),
        range=quality.norm_range_name(dynamic.replace("PLUS", "P")),
        bitrate=int(rate) // 1000 if rate.isdigit() else None,
    )
    streams = info.get("audioStreams")
    if not isinstance(streams, (list, tuple)) or not streams:
        streams = [{}]
    subs = info.get("subtitleStreams")
    subtitles = (
        [
            {**compact(t), "language": language_code(t.get("language"))}
            for t in subs
            if isinstance(t, Mapping) and not t.get("forced")
        ]
        if isinstance(subs, (tuple, list))
        else None
    )
    choices = []
    for stream in streams:
        stream = stream if isinstance(stream, Mapping) else {}
        codec = str(stream.get("codec") or info.get("audioCodec") or "").upper()
        audio = dict(
            codec={"EAC3": "EC3", "E-AC-3": "EC3", "DD+": "EC3"}.get(codec, codec) or None,
            channels=stream.get("channels") or info.get("audioChannels"),
            language=language_code(stream.get("language")),
            is_original=stream.get("isOriginal"),
            atmos=stream.get("atmos", info.get("audioAtmos")),
        )
        part = dict(video=video, audio=audio, subtitles=subtitles)
        item = Decision(service, tier_of(ladder, video), parts=[part])
        if not video["height"] or not video["codec"] or video["range"] not in quality.RANGES:
            item.unknown.append("Video format")
        if not audio["codec"]:
            item.unknown.append("Audio format")
        if ladder["profile"].get("require_audio") and not audio["language"]:
            item.unknown.append("Audio language")
        if ladder["profile"].get("require_subs") and subtitles is None:
            item.unknown.append("Subtitle languages")
        if not video["bitrate"] and any(s.get("min_kbps") or s.get("max_kbps") for s in ladder["steps"]):
            item.unknown.append("Video bitrate")
        score(ladder, item)
        choices.append(item)
    best = max(choices, key=lambda d: sum(c["points"] for c in d.contributions))
    if any(d.unknown for d in choices):
        best.score = None
        best.unknown = list(dict.fromkeys(k for d in choices for k in d.unknown))
    result = best.public()
    for kind, tracks in (("audio", [d.parts[0]["audio"] for d in choices]), ("subs", subtitles)):
        needed = ladder["profile"].get("require_" + kind) or []
        if tracks is not None and all(t.get("language") for t in tracks):
            missing = [code for code in needed if not any(lang(t, code) for t in tracks)]
            if missing:
                result["missing_" + kind] = missing
    return result


def compare(ladder: Row, current: Row, candidate: Row) -> dict:
    policy = ladder["profile"]
    before, after = current["score"], candidate["score"]
    result = dict(current=current, upgrade="", gain=None, reason="Insufficient evidence")
    if before is None or after is None or candidate.get("reasons") or not candidate.get("tier"):
        return result
    gain = after - before
    result["gain"] = gain
    previous = current.get("tier") or len(ladder["steps"]) + 1
    tier = candidate["tier"]
    target_tier, target_score = policy.get("target_tier"), policy.get("target_score")
    missing = current.get("missing_audio") or current.get("missing_subs")
    if not policy.get("upgrades"):
        result["reason"] = "Upgrades disabled"
    elif (
        not missing
        and (target_tier or target_score is not None)
        and (not target_tier or previous <= target_tier)
        and (target_score is None or before >= target_score)
    ):
        result["reason"] = "Target reached"
    elif gain < policy.get("min_gain", 0) or (not missing and gain <= 0 and tier >= previous):
        result["reason"] = "Insufficient gain"
    elif tier > previous and policy.get("order") != "score":
        result["reason"] = "Lower quality tier"
    else:
        prior = {c["id"]: c for c in current["contributions"]}
        new = {c["id"]: c for c in candidate["contributions"]}
        changed = [(new.get(k) or prior[k])["field"] for k in prior.keys() ^ new.keys()]
        category = "quality"
        if current.get("missing_audio"):
            changed.append("language")
        if tier == previous and changed and not current.get("missing_subs"):
            if all(k == "service" for k in changed):
                category = "service"
            elif all(
                k in ("channels", "min_channels", "audio_codec", "language", "original", "atmos") for k in changed
            ):
                category = "audio"
        if category != "quality" and not policy.get(f"{category}_upgrades"):
            result["reason"] = f"{category.title()} upgrades disabled"
        else:
            result.update(upgrade=category, reason=f"{category.title()} improvement")
    return result
