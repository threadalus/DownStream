"""Say whether a live server was idle enough to measure. Judges the evidence it is given and contacts nothing itself."""

from __future__ import annotations

EVIDENCE = {
    "inbox_in_database": (bool, "the inbox has left its old file"),
    "no_sign_in_waiting": (bool, "no sign-in or cleanup is waiting"),
    "sources_answer": (bool, "every lookup behind the activity reply works"),
    "work_count": (int, "no work starts between two idle replies"),
}
# The benchmark collects none of it, because no release can show the last two. docs/web/benchmark.md says why.
RELEASED_BUILD: dict[str, bool | int] = {}
IDLE = {
    "running": 0,
    "queued": 0,
    "approvals": [],
    "authentication": [],
    "authentication_setups": [],
    "audio_questions": 0,
}


def refusal(evidence):
    """Why this evidence is too little to send even the first activity request, or None."""
    missing = [
        proof
        for name, (kind, proof) in EVIDENCE.items()
        if type(evidence.get(name)) is not kind or evidence[name] is False
    ]
    return "unavailable, because there was no read-only evidence that " + ", that ".join(missing) if missing else None
