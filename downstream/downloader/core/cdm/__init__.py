"""
CDM helpers and implementations.

Keep this module import-light: downstream code frequently imports helpers from
`downstream.downloader.core.cdm.detect`, which requires importing this package first.
Some CDM implementations pull in optional/heavy dependencies, so we lazily
import them through `__getattr__` (PEP 562).
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "load_cdm",
]


def __getattr__(name: str) -> Any:
    if name == "load_cdm":
        from .loader import load_cdm

        return load_cdm

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
