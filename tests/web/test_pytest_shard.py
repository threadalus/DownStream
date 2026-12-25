from __future__ import annotations

from types import SimpleNamespace

import pytest

from tools.ci import pytest_shard


def _fake_item(nodeid: str, scopes: tuple[str, ...] = ()) -> object:
    defs = {f"fix_{i}": [SimpleNamespace(scope=scope)] for i, scope in enumerate(scopes)}
    return SimpleNamespace(nodeid=nodeid, _fixtureinfo=SimpleNamespace(name2fixturedefs=defs))


@pytest.mark.parametrize(("spec", "expected"), [("1/1", (1, 1)), ("2/3", (2, 3)), (" 4/4 ", (4, 4))])
def test_parse_shard_spec_accepts_valid_specs(spec: str, expected: tuple[int, int]) -> None:
    assert pytest_shard.parse_shard_spec(spec) == expected


@pytest.mark.parametrize("bad", ["", "0/2", "3/2", "1/0", "a/b", "1/2/3", "-1/2"])
def test_parse_shard_spec_rejects_invalid_specs(bad: str) -> None:
    with pytest.raises(pytest.UsageError):
        pytest_shard.parse_shard_spec(bad)


def test_select_shard_indices_forms_a_complete_disjoint_partition() -> None:
    items = (
        [_fake_item(f"tests/web/test_web.py::test_{i}") for i in range(11)]
        + [_fake_item(f"tests/web/test_mod.py::test_m{i}", ("module",)) for i in range(4)]
        + [_fake_item(f"tests/web/test_cls.py::TestA::test_c{i}", ("class",)) for i in range(3)]
        + [_fake_item(f"tests/web/test_cls.py::TestB::test_c{i}", ("class",)) for i in range(2)]
    )

    shards = [pytest_shard.select_shard_indices(items, k, 3) for k in range(1, 4)]  # type: ignore[arg-type]

    # Exact disjoint union covering every collected item once.
    all_seen: list[int] = [idx for shard in shards for idx in shard]
    assert sorted(all_seen) == list(range(len(items)))
    assert len(all_seen) == len(set(all_seen))

    # Balanced counts across all 3 shards (20 items -> 7, 7, 6).
    assert sorted(len(s) for s in shards) == [6, 7, 7]

    # Module-scoped and class-scoped groups never split across shards.
    module_indices = set(range(11, 15))
    class_a_indices = set(range(15, 18))
    class_b_indices = set(range(18, 20))
    assert any(module_indices <= shard for shard in shards)
    assert any(class_a_indices <= shard for shard in shards)
    assert any(class_b_indices <= shard for shard in shards)

    # Single large function-scoped file IS split across multiple shards.
    web_shards = [shard & set(range(11)) for shard in shards]
    assert all(len(part) >= 2 for part in web_shards)


def test_select_shard_indices_is_deterministic_across_calls() -> None:
    items = [_fake_item(f"tests/t.py::test_{i}") for i in range(25)]
    first = [pytest_shard.select_shard_indices(items, k, 4) for k in range(1, 5)]  # type: ignore[arg-type]
    second = [pytest_shard.select_shard_indices(items, k, 4) for k in range(1, 5)]  # type: ignore[arg-type]
    assert first == second
