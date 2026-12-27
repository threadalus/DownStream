"""Shared sign-in error matching for the scheduler and adapter tests."""

from __future__ import annotations

import re

# The service turned Downloader away: cookies or credentials out of date, most of the time.
LOGIN = re.compile(
    r"\b40[13]\b|unauthori[sz]ed|forbidden|not logged|\blog ?in(?![a-z])|\bsign ?in(?![a-z])|cookie|expired|session|"
    r"invalid token|access token|credential|authenticat",
    re.IGNORECASE,
)
