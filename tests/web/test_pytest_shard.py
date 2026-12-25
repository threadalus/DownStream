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


def test_package_scoped_fixtures_stay_in_same_shard_across_files() -> None:
    items = [
        _fake_item("tests/pkg_a/test_one.py::test_1", ("package",)),
        _fake_item("tests/pkg_a/test_two.py::test_2", ("package",)),
        _fake_item("tests/pkg_a/test_three.py::test_3", ("package",)),
        _fake_item("tests/pkg_b/test_one.py::test_4", ("package",)),
        _fake_item("tests/pkg_b/test_two.py::test_5", ("package",)),
    ] + [_fake_item(f"tests/other/test_x.py::test_{i}") for i in range(6)]

    shards = [pytest_shard.select_shard_indices(items, k, 3) for k in range(1, 4)]  # type: ignore[arg-type]
    assert any({0, 1, 2} <= shard for shard in shards)
    assert any({3, 4} <= shard for shard in shards)


def test_pytest_addoption_registers_ci_shard_flag() -> None:
    recorded: list[tuple[tuple[object, ...], dict[str, object]]] = []

    class FakeParser:
        def addoption(self, *args: object, **kwargs: object) -> None:
            recorded.append((args, kwargs))

    pytest_shard.pytest_addoption(FakeParser())  # type: ignore[arg-type]
    assert len(recorded) == 1
    args, kwargs = recorded[0]
    assert args == ("--ci-shard",)
    assert kwargs["action"] == "store"
    assert kwargs["default"] == ""


def test_pytest_collection_modifyitems_noop_when_spec_empty() -> None:
    deselected_calls: list[list[object]] = []
    config = SimpleNamespace(
        getoption=lambda name: "" if name == "--ci-shard" else None,
        hook=SimpleNamespace(pytest_deselected=lambda *, items: deselected_calls.append(list(items))),
    )
    original = [_fake_item(f"tests/t.py::test_{i}") for i in range(4)]
    items = list(original)

    pytest_shard.pytest_collection_modifyitems(config, items)  # type: ignore[arg-type]

    assert items == original
    assert deselected_calls == []


def test_pytest_collection_modifyitems_mutates_items_and_reports_deselected() -> None:
    original = [_fake_item(f"tests/t.py::test_{i}") for i in range(6)]
    selected_by_shard: list[list[object]] = []

    for spec in ("1/2", "2/2"):
        deselected_calls: list[list[object]] = []
        config = SimpleNamespace(
            getoption=lambda name, current=spec: current if name == "--ci-shard" else None,
            hook=SimpleNamespace(pytest_deselected=lambda *, items, sink=deselected_calls: sink.append(list(items))),
        )
        items = list(original)

        pytest_shard.pytest_collection_modifyitems(config, items)  # type: ignore[arg-type]

        assert len(deselected_calls) == 1
        assert len(items) == 3
        assert len(deselected_calls[0]) == 3
        assert {item.nodeid for item in items}.isdisjoint({item.nodeid for item in deselected_calls[0]})  # type: ignore[attr-defined]
        assert {item.nodeid for item in items} | {item.nodeid for item in deselected_calls[0]} == {  # type: ignore[attr-defined]
            item.nodeid
            for item in original  # type: ignore[attr-defined]
        }
        selected_by_shard.append(items)

    assert {item.nodeid for item in selected_by_shard[0]}.isdisjoint(  # type: ignore[attr-defined]
        {item.nodeid for item in selected_by_shard[1]}  # type: ignore[attr-defined]
    )
