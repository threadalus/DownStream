"""Deterministic pytest item sharding plugin for CI (`-p tools.ci.pytest_shard --ci-shard=K/N`).

Keeps tests that share a package-, module-, or class-scoped fixture together in the same shard so fixture setup is not
duplicated across runners, and balances the remaining tests evenly across all shards in deterministic collection order.
"""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest


def parse_shard_spec(spec: str) -> tuple[int, int]:
    """Parse a 1-indexed `K/N` shard specifier."""
    parts = spec.strip().split("/")
    if len(parts) != 2:
        raise pytest.UsageError(f"--ci-shard must be K/N (1-indexed), got {spec!r}")
    try:
        index, total = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise pytest.UsageError(f"--ci-shard must contain integers K/N, got {spec!r}") from exc
    if total < 1 or not (1 <= index <= total):
        raise pytest.UsageError(f"--ci-shard requires 1 <= K <= N and N >= 1, got {spec!r}")
    return index, total


def _group_key(item: pytest.Item) -> tuple[str, str]:
    """Group items sharing package-, module-, or class-scoped fixtures; split independent items individually."""
    fixtureinfo = getattr(item, "_fixtureinfo", None)
    name2defs = getattr(fixtureinfo, "name2fixturedefs", None) or {}
    scopes = {fdef.scope for defs in name2defs.values() for fdef in defs}
    file_part = item.nodeid.split("::", 1)[0]
    if "package" in scopes:
        return ("package", PurePosixPath(file_part).parent.as_posix())
    if "module" in scopes:
        return ("module", file_part)
    if "class" in scopes:
        parts = item.nodeid.split("::")
        if len(parts) >= 3:
            return ("class", "::".join(parts[:2]))
        return ("module", file_part)
    return ("item", item.nodeid)


def partition_groups(groups: list[list[int]], total: int) -> list[list[int]]:
    """Assign index groups to `total` shards via greedy largest-group-first bin packing.

    Deterministic for any input order; preserves original item indices inside each shard.
    """
    buckets: list[list[int]] = [[] for _ in range(total)]
    sizes = [0] * total
    ranked = sorted(enumerate(groups), key=lambda pair: (-len(pair[1]), pair[0]))
    for _, members in ranked:
        target = min(range(total), key=lambda shard_idx: (sizes[shard_idx], shard_idx))
        buckets[target].extend(members)
        sizes[target] += len(members)
    for bucket in buckets:
        bucket.sort()
    return buckets


def select_shard_indices(items: list[pytest.Item], shard_index: int, shard_total: int) -> set[int]:
    """Return the 0-based indices of `items` owned by 1-indexed `shard_index` of `shard_total`."""
    if shard_total == 1:
        return set(range(len(items)))
    by_key: dict[tuple[str, str], list[int]] = {}
    for pos, item in enumerate(items):
        by_key.setdefault(_group_key(item), []).append(pos)
    buckets = partition_groups(list(by_key.values()), shard_total)
    return set(buckets[shard_index - 1])


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--ci-shard",
        action="store",
        default="",
        help="Run only shard K/N (1-indexed) of collected tests, e.g. --ci-shard=1/3.",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    spec = config.getoption("--ci-shard")
    if not spec:
        return
    shard_index, shard_total = parse_shard_spec(spec)
    keep = select_shard_indices(items, shard_index, shard_total)
    selected: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for pos, item in enumerate(items):
        if pos in keep:
            selected.append(item)
        else:
            deselected.append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected
