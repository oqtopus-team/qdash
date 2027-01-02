"""Conformance tests of the calibration state store, run against MongoDB and in memory."""

from __future__ import annotations

import datetime as dt
import itertools
import math
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import pytest

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.hardware.qubit_history import QubitHistoryDocument
from qdash.plugin_sdk import ParameterModel
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    InMemoryCalibrationStateStore,
    MongoCalibrationStateStore,
    StoredParameter,
)
from qdash.repository.calibration_state._atomic import _MAX_ATTEMPTS
from qdash.repository.daily_history import create_qubit_history

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from qdash.repository.calibration_state._atomic import AtomicCalibrationStateStore

PROJECT = "proj-1"
QUBIT = CalibrationTarget(project_id=PROJECT, chip_id="chip-1", qid="0", target_type="qubit")
COUPLING = CalibrationTarget(
    project_id=PROJECT, chip_id="chip-1", qid="0-1", target_type="coupling"
)
WORKFLOW = CalibrationWriteOptions(username="alice", source="workflow")


@dataclass
class Harness:
    """A store and the storage-specific ways to seed it and to read its history."""

    store: AtomicCalibrationStateStore
    seed: Callable[[CalibrationTarget, dict[str, Any]], None]
    history: Callable[[CalibrationTarget], list[dict[str, Any]]]
    raw_set: Callable[[CalibrationTarget, str, Any], None]
    remove: Callable[[CalibrationTarget], None]
    history_editor: Callable[[CalibrationTarget], str]
    unsettled: Callable[[CalibrationTarget], dict[str, Any]]

    def data(self, target: CalibrationTarget) -> dict[str, Any] | None:
        return self.store.read_parameters(target)


def _mongo_harness() -> Harness:
    def seed(target: CalibrationTarget, data: dict[str, Any]) -> None:
        document = QubitDocument if target.target_type == "qubit" else CouplingDocument
        document(
            project_id=PROJECT,
            username="seed",
            chip_id=target.chip_id,
            qid=target.qid,
            status="active",
            data=data,
            system_info=SystemInfoModel(),
        ).insert()

    def history(target: CalibrationTarget) -> list[dict[str, Any]]:
        document = (
            QubitHistoryDocument if target.target_type == "qubit" else CouplingHistoryDocument
        )
        rows = document.get_collection().find({"chip_id": target.chip_id, "qid": target.qid})
        return [row["data"] for row in rows]

    def raw_set(target: CalibrationTarget, name: str, value: Any) -> None:
        """Another writer that bypasses the store and its revisions."""
        document = QubitDocument if target.target_type == "qubit" else CouplingDocument
        document.get_collection().update_one(
            {"project_id": PROJECT, "chip_id": target.chip_id, "qid": target.qid},
            {"$set": {f"data.{name}": value}},
        )

    def remove(target: CalibrationTarget) -> None:
        """Delete the target as deleting its chip does; its history is kept."""
        document = QubitDocument if target.target_type == "qubit" else CouplingDocument
        document.get_collection().delete_one(
            {"project_id": PROJECT, "chip_id": target.chip_id, "qid": target.qid}
        )

    def history_editor(target: CalibrationTarget) -> str:
        document = (
            QubitHistoryDocument if target.target_type == "qubit" else CouplingHistoryDocument
        )
        [row] = document.get_collection().find({"chip_id": target.chip_id, "qid": target.qid})
        return str(row["username"])

    def unsettled(target: CalibrationTarget) -> dict[str, Any]:
        document = QubitDocument if target.target_type == "qubit" else CouplingDocument
        row = document.get_collection().find_one(
            {"project_id": PROJECT, "chip_id": target.chip_id, "qid": target.qid}
        )
        assert row is not None
        return dict(row.get("data_unsettled") or {})

    return Harness(
        store=MongoCalibrationStateStore(),
        seed=seed,
        history=history,
        raw_set=raw_set,
        remove=remove,
        history_editor=history_editor,
        unsettled=unsettled,
    )


def _memory_harness() -> Harness:
    store = InMemoryCalibrationStateStore()

    def history(target: CalibrationTarget) -> list[dict[str, Any]]:
        return [
            entry.data
            for entry in store.history
            if (entry.chip_id, entry.qid, entry.target_type)
            == (target.chip_id, target.qid, target.target_type)
        ]

    def raw_set(target: CalibrationTarget, name: str, value: Any) -> None:
        found = store._locate(target, username=None)
        assert found is not None
        store._records[found].data[name] = value

    def history_editor(target: CalibrationTarget) -> str:
        [entry] = [entry for entry in store.history if entry.qid == target.qid]
        return entry.username

    def unsettled(target: CalibrationTarget) -> dict[str, Any]:
        record = store.record(target)
        assert record is not None
        return record.data_unsettled

    return Harness(
        store=store,
        seed=store.seed,
        history=history,
        raw_set=raw_set,
        remove=store.remove,
        history_editor=history_editor,
        unsettled=unsettled,
    )


@pytest.fixture(params=["mongo", "memory"])
def harness(request: pytest.FixtureRequest) -> Harness:
    if request.param == "mongo":
        request.getfixturevalue("init_db")
        return _mongo_harness()
    return _memory_harness()


def _fail_history_after(
    monkeypatch: pytest.MonkeyPatch,
    store: AtomicCalibrationStateStore,
    meanwhile: Callable[[], object] = lambda: None,
) -> None:
    """Make the next history snapshot run ``meanwhile`` and then fail."""

    def fail(*_args: Any, **_kwargs: Any) -> None:
        meanwhile()
        raise RuntimeError("history failed")

    monkeypatch.setattr(store, "_record_history", fail)


def _intercept_first_history(
    monkeypatch: pytest.MonkeyPatch,
    store: AtomicCalibrationStateStore,
    instead: Callable[[Callable[[], None]], None],
) -> None:
    """Run ``instead(record)`` in place of the next history snapshot; later ones run as usual.

    ``record`` records the intercepted snapshot, so ``instead`` can delay it or fail it.
    """
    real = store._record_history
    calls = 0

    def record_history(*args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            instead(lambda: real(*args))
        else:
            real(*args)

    monkeypatch.setattr(store, "_record_history", record_history)


def test_apply_merges_touched_parameters_and_keeps_the_others(harness: Harness) -> None:
    harness.seed(
        QUBIT,
        {
            "qubit_frequency": {"value": 5.0, "unit": "GHz", "description": "kept"},
            "t1": {"value": 30.0, "unit": "us"},
        },
    )

    result = harness.store.apply_parameters(
        QUBIT, {"qubit_frequency": {"value": 5.1, "unit": "GHz"}}, WORKFLOW
    )

    assert result.applied is True
    assert result.created is False
    assert result.previous_values == {
        "qubit_frequency": {"value": 5.0, "unit": "GHz", "description": "kept"}
    }
    assert result.updated_values == {
        "qubit_frequency": {"value": 5.1, "unit": "GHz", "description": "kept"}
    }
    assert harness.data(QUBIT) == {
        "qubit_frequency": {"value": 5.1, "unit": "GHz", "description": "kept"},
        "t1": {"value": 30.0, "unit": "us"},
    }
    assert harness.history(QUBIT) == [harness.data(QUBIT)]


def test_a_model_parameter_replaces_the_stored_one_and_is_stored_as_a_mapping(
    harness: Harness,
) -> None:
    harness.seed(QUBIT, {"t1": {"value": 30.0, "unit": "us", "stale": True}})

    result = harness.store.apply_parameters(
        QUBIT, {"t1": ParameterModel(value=31.0, unit="us")}, WORKFLOW
    )

    stored = harness.data(QUBIT)
    assert stored is not None
    assert stored["t1"]["value"] == 31.0
    assert "stale" not in stored["t1"]
    assert result.updated_values["t1"] == stored["t1"]


def test_an_absent_parameter_is_omitted_from_previous_values(harness: Harness) -> None:
    harness.seed(COUPLING, {})

    result = harness.store.apply_parameters(
        COUPLING, {"zx90_gate_fidelity": {"value": 0.99}}, WORKFLOW
    )

    assert result.previous_values == {}
    assert harness.data(COUPLING) == {"zx90_gate_fidelity": {"value": 0.99}}


def test_a_missing_target_is_refused_unless_created(harness: Harness) -> None:
    with pytest.raises(ValueError, match="Qubit 0 not found in chip chip-1"):
        harness.store.apply_parameters(QUBIT, {"t1": {"value": 1.0}}, WORKFLOW)
    assert harness.data(QUBIT) is None

    result = harness.store.apply_parameters(
        QUBIT,
        {"t1": {"value": 1.0}},
        CalibrationWriteOptions(
            username="alice", source="seed_import", record_history=False, create_if_missing=True
        ),
    )

    assert (result.applied, result.created) == (True, True)
    assert harness.data(QUBIT) == {"t1": {"value": 1.0}}
    assert harness.history(QUBIT) == []

    again = harness.store.apply_parameters(
        QUBIT,
        {"t2": {"value": 2.0}},
        CalibrationWriteOptions(
            username="alice", source="seed_import", record_history=False, create_if_missing=True
        ),
    )
    assert again.created is False
    assert harness.data(QUBIT) == {"t1": {"value": 1.0}, "t2": {"value": 2.0}}


def test_concurrent_writes_to_different_parameters_keep_both(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"t1": {"value": 1.0}, "t2": {"value": 2.0}})
    store = harness.store
    find = store._find
    interleaved = False

    def find_then_write_another_parameter(*args: Any) -> Any:
        nonlocal interleaved
        found = find(*args)
        if not interleaved:
            interleaved = True
            store.apply_parameters(QUBIT, {"t2": {"value": 20.0}}, WORKFLOW)
        return found

    monkeypatch.setattr(store, "_find", find_then_write_another_parameter)
    store.apply_parameters(QUBIT, {"t1": {"value": 10.0}}, WORKFLOW)

    assert harness.data(QUBIT) == {"t1": {"value": 10.0}, "t2": {"value": 20.0}}


def test_a_concurrent_write_of_the_same_parameter_is_merged_and_reported(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"t1": {"value": 1.0, "unit": "us"}})
    store = harness.store
    find = store._find
    interleaved = False

    def find_then_write_the_same_parameter(*args: Any) -> Any:
        nonlocal interleaved
        found = find(*args)
        if not interleaved:
            interleaved = True
            store.apply_parameters(QUBIT, {"t1": {"value": 2.0, "error": 0.1}}, WORKFLOW)
        return found

    monkeypatch.setattr(store, "_find", find_then_write_the_same_parameter)
    result = store.apply_parameters(QUBIT, {"t1": {"value": 3.0}}, WORKFLOW)

    assert result.previous_values == {"t1": {"value": 2.0, "unit": "us", "error": 0.1}}
    assert harness.data(QUBIT) == {"t1": {"value": 3.0, "unit": "us", "error": 0.1}}


def test_a_multi_parameter_write_is_one_atomic_update(harness: Harness) -> None:
    harness.seed(QUBIT, {"a": {"value": 1.0}, "keep": {"value": 7}})

    result = harness.store.apply_parameters(
        QUBIT,
        {"a": {"value": 1.5}, "b": {"value": 2.5}},
        CalibrationWriteOptions(username="agent", source="agent_commit"),
    )

    assert result.previous_values == {"a": {"value": 1.0}}
    assert result.updated_values == {"a": {"value": 1.5}, "b": {"value": 2.5}}
    assert harness.data(QUBIT) == {
        "a": {"value": 1.5},
        "b": {"value": 2.5},
        "keep": {"value": 7},
    }
    assert harness.history(QUBIT) == [harness.data(QUBIT)]


def test_compare_and_set_writes_only_while_the_expected_values_hold(harness: Harness) -> None:
    harness.seed(QUBIT, {"a": {"value": 1.0}})
    expected = {"a": StoredParameter(True, {"value": 1.0}), "b": StoredParameter(False)}

    applied = harness.store.apply_parameters(
        QUBIT,
        {"a": {"value": 2.0}, "b": {"value": 3.0}},
        CalibrationWriteOptions(
            username="agent", source="agent_commit", expected_parameters=expected
        ),
    )
    assert applied.applied is True

    conflict = harness.store.apply_parameters(
        QUBIT,
        {"a": {"value": 9.0}},
        CalibrationWriteOptions(
            username="agent", source="agent_commit", expected_parameters=expected
        ),
    )

    assert conflict.applied is False
    assert conflict.updated_values == {}
    assert harness.data(QUBIT) == {"a": {"value": 2.0}, "b": {"value": 3.0}}
    assert len(harness.history(QUBIT)) == 1


def test_compare_and_set_refuses_a_value_written_after_the_read(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"a": {"value": 1.0}})
    store = harness.store
    find = store._find

    def find_then_write(*args: Any) -> Any:
        found = find(*args)
        monkeypatch.setattr(store, "_find", find)
        store.apply_parameters(QUBIT, {"a": {"value": 5.0}}, WORKFLOW)
        return found

    monkeypatch.setattr(store, "_find", find_then_write)
    result = store.apply_parameters(
        QUBIT,
        {"a": {"value": 2.0}},
        CalibrationWriteOptions(
            username="agent",
            source="agent_commit",
            expected_parameters={"a": StoredParameter(True, {"value": 1.0})},
        ),
    )

    assert result.applied is False
    assert harness.data(QUBIT) == {"a": {"value": 5.0}}


def test_a_failed_history_snapshot_reverts_only_this_writes_fields(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"a": {"value": 1.0}, "b": {"value": 2.0}, "c": {"value": 3.0}})
    store = harness.store

    def concurrent_writes() -> None:
        monkeypatch.undo()
        store.apply_parameters(QUBIT, {"b": {"value": 20.0}, "c": {"value": 30.0}}, WORKFLOW)

    _fail_history_after(monkeypatch, store, concurrent_writes)
    with pytest.raises(RuntimeError, match="history failed"):
        store.apply_parameters(
            QUBIT, {"a": {"value": 10.0}, "b": {"value": 11.0}, "new": {"value": 4}}, WORKFLOW
        )

    # ``a`` and ``new`` are restored; ``b`` keeps the concurrent writer's value, as does ``c``.
    assert harness.data(QUBIT) == {
        "a": {"value": 1.0},
        "b": {"value": 20.0},
        "c": {"value": 30.0},
    }


def test_a_failed_history_snapshot_keeps_the_write_when_rollback_is_off(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"a": {"value": 1.0}})
    _fail_history_after(monkeypatch, harness.store)

    with pytest.raises(RuntimeError, match="history failed"):
        harness.store.apply_parameters(
            QUBIT,
            {"a": {"value": 2.0}},
            CalibrationWriteOptions(
                username="alice", source="workflow", rollback_on_history_failure=False
            ),
        )

    assert harness.data(QUBIT) == {"a": {"value": 2.0}}


def test_delete_removes_one_parameter_and_records_history(harness: Harness) -> None:
    harness.seed(COUPLING, {"a": {"value": 1.0}, "b": {"value": 2.0}})

    result = harness.store.delete_parameter(
        COUPLING, "a", CalibrationWriteOptions(username="bob", source="manual")
    )

    assert result.applied is True
    assert result.previous_values == {"a": {"value": 1.0}}
    assert harness.data(COUPLING) == {"b": {"value": 2.0}}
    assert harness.history(COUPLING) == [{"b": {"value": 2.0}}]

    with pytest.raises(ValueError, match="Parameter a not found for coupling 0-1"):
        harness.store.delete_parameter(
            COUPLING, "a", CalibrationWriteOptions(username="bob", source="manual")
        )
    with pytest.raises(ValueError, match="Coupling 9-8 not found"):
        harness.store.delete_parameter(
            CalibrationTarget(PROJECT, "chip-1", "9-8", "coupling"),
            "a",
            CalibrationWriteOptions(username="bob", source="manual"),
        )


def test_a_guarded_delete_removes_only_exactly_what_was_written(harness: Harness) -> None:
    written_at = dt.datetime(2026, 11, 24, 1, 2, 3, 456789, tzinfo=dt.UTC)
    value = {"value": 1.0, "task_id": "t1", "calibrated_at": written_at}
    harness.seed(QUBIT, {"b": {"value": 2.0}})
    written = harness.store.apply_parameters(QUBIT, {"a": value}, WORKFLOW).updated_values
    mine = replace(WORKFLOW, expected_parameters={"a": StoredParameter(True, written["a"])})

    # The same number from another task is another write.
    harness.store.apply_parameters(QUBIT, {"a": {"value": 1.0, "task_id": "t2"}}, WORKFLOW)
    assert harness.store.delete_parameter(QUBIT, "a", mine).applied is False
    kept = harness.data(QUBIT)
    assert kept is not None and kept["a"]["task_id"] == "t2"

    harness.store.apply_parameters(QUBIT, {"a": value}, WORKFLOW)
    assert harness.store.delete_parameter(QUBIT, "a", mine).applied is True
    assert harness.data(QUBIT) == {"b": {"value": 2.0}}


@pytest.mark.parametrize("between", [[], [{"value": 9.0}]], ids=["rewritten", "round-trip"])
def test_a_revision_guard_tells_a_later_write_of_the_same_value_apart(
    harness: Harness, between: list[dict[str, Any]]
) -> None:
    value = {"value": 1.0, "task_id": "t1"}
    harness.seed(QUBIT, {})
    first = harness.store.apply_parameters(QUBIT, {"a": value}, WORKFLOW)
    for other in (*between, value):
        last = harness.store.apply_parameters(QUBIT, {"a": other}, WORKFLOW)
    assert last.updated_values == first.updated_values and last.revisions != first.revisions

    def guarded(revisions: Mapping[str, int]) -> CalibrationWriteOptions:
        stored = {"a": StoredParameter(True, first.updated_values["a"])}
        return replace(WORKFLOW, expected_parameters=stored, expected_revisions=revisions)

    stale, current = guarded(first.revisions), guarded(last.revisions)
    assert harness.store.delete_parameter(QUBIT, "a", stale).applied is False
    assert harness.store.apply_parameters(QUBIT, {"a": 2.0}, stale).applied is False
    # The guard may name a parameter the write does not touch.
    assert harness.store.apply_parameters(QUBIT, {"b": 2.0}, stale).applied is False
    assert harness.data(QUBIT) == {"a": value}
    assert harness.store.apply_parameters(QUBIT, {"b": 2.0}, current).applied is True
    assert harness.store.delete_parameter(QUBIT, "a", current).applied is True
    assert harness.data(QUBIT) == {"b": 2.0}


def test_a_replacing_write_keeps_nothing_of_what_it_replaces(harness: Harness) -> None:
    before = {"value": 0.4, "unit": "a.u."}
    harness.seed(QUBIT, {"a": before})
    written = harness.store.apply_parameters(
        QUBIT, {"a": {"value": 0.5, "task_id": "revoked"}}, WORKFLOW
    )
    assert written.updated_values == {"a": {**before, "value": 0.5, "task_id": "revoked"}}
    undo = replace(
        WORKFLOW,
        replace_existing=True,
        expected_parameters={"a": StoredParameter(True, written.updated_values["a"])},
        expected_revisions=written.revisions,
    )

    undone = harness.store.apply_parameters(QUBIT, written.previous_values, undo)

    assert undone.applied and undone.updated_values == {"a": before}
    assert harness.data(QUBIT) == {"a": before}
    assert undone.revisions["a"] == written.revisions["a"] + 1
    # The guards hold all the same: a second undo finds another revision.
    assert not harness.store.apply_parameters(QUBIT, written.previous_values, undo).applied


def test_a_revision_guard_holds_against_a_write_during_the_delete(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    value = {"value": 1.0}
    harness.seed(QUBIT, {})
    written = harness.store.apply_parameters(QUBIT, {"a": value}, WORKFLOW)
    update, raced = harness.store._update, []

    def race(*args: Any, **kwargs: Any) -> Any:
        """Writes the same value again between the delete's read and its update."""
        if not raced:
            raced.append(True)
            harness.store.apply_parameters(QUBIT, {"a": value}, WORKFLOW)
        return update(*args, **kwargs)

    monkeypatch.setattr(harness.store, "_update", race)
    options = replace(WORKFLOW, expected_revisions=written.revisions)
    assert harness.store.delete_parameter(QUBIT, "a", options).applied is False
    assert raced and harness.data(QUBIT) == {"a": value}


@pytest.mark.parametrize(
    "guard",
    [{"expected_parameters": {"a": StoredParameter(True, 1.0)}}, {"expected_revisions": {"a": 1}}],
)
def test_a_guarded_delete_of_what_is_absent_applies_nothing(
    harness: Harness, guard: dict[str, Any]
) -> None:
    options = replace(WORKFLOW, **guard)
    assert harness.store.delete_parameter(QUBIT, "a", options).applied is False
    harness.seed(QUBIT, {"b": 2.0})
    assert harness.store.delete_parameter(QUBIT, "a", options).applied is False
    assert harness.data(QUBIT) == {"b": 2.0} and harness.history(QUBIT) == []


def test_a_failed_history_snapshot_restores_a_deleted_parameter(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"a": {"value": 1.0}, "b": {"value": 2.0}})
    store = harness.store

    def concurrent_write() -> None:
        monkeypatch.undo()
        store.apply_parameters(QUBIT, {"b": {"value": 20.0}}, WORKFLOW)

    _fail_history_after(monkeypatch, store, concurrent_write)
    with pytest.raises(RuntimeError, match="history failed"):
        store.delete_parameter(QUBIT, "a", CalibrationWriteOptions(username="bob", source="manual"))

    assert harness.data(QUBIT) == {"a": {"value": 1.0}, "b": {"value": 20.0}}


@pytest.mark.parametrize("name", ["", "a.b", "$set", "nul\x00l"])
def test_unsafe_parameter_names_are_refused(harness: Harness, name: str) -> None:
    harness.seed(QUBIT, {})

    with pytest.raises(ValueError, match="cannot be written as one field"):
        harness.store.apply_parameters(QUBIT, {name: {"value": 1.0}}, WORKFLOW)
    assert harness.data(QUBIT) == {}


@pytest.mark.parametrize(
    "parameter",
    [
        {"value": True},
        {"value": math.nan},
        {"value": math.inf},
        {"value": -math.inf},
        {"value": "NaN"},
        {"value": "-Infinity"},
        {"value": "1e9999"},
        {"value": 1.0, "error": math.nan},
        {"value": 1.0, "error": False},
        math.inf,
    ],
    ids=repr,
)
def test_non_finite_and_bool_values_are_refused(harness: Harness, parameter: object) -> None:
    harness.seed(QUBIT, {"t1": {"value": 1.0}})

    with pytest.raises(ValueError, match="Parameter 't1'"):
        harness.store.apply_parameters(QUBIT, {"t1": parameter}, WORKFLOW)
    assert harness.data(QUBIT) == {"t1": {"value": 1.0}}


def test_a_measured_zero_and_a_missing_none_are_stored(harness: Harness) -> None:
    harness.seed(QUBIT, {})

    harness.store.apply_parameters(
        QUBIT,
        {
            "zero": {"value": 0, "error": 0.0},
            "missing": {"value": None, "error": None},
            "label": {"value": "manual"},
        },
        WORKFLOW,
    )

    assert harness.data(QUBIT) == {
        "zero": {"value": 0, "error": 0.0},
        "missing": {"value": None, "error": None},
        "label": {"value": "manual"},
    }


def test_read_parameters_selects_names(harness: Harness) -> None:
    harness.seed(QUBIT, {"a": {"value": 1}, "b": {"value": 2}})

    assert harness.store.read_parameters(QUBIT, ["a", "z"]) == {"a": {"value": 1}}
    assert harness.store.read_parameters(COUPLING) is None


def _stored_qubit() -> QubitDocument:
    stored = QubitDocument.find_one({"project_id": PROJECT, "chip_id": "chip-1", "qid": "0"}).run()
    assert stored is not None
    return stored


def test_a_mongo_write_sets_only_its_fields_and_the_editor(init_db: Any) -> None:
    harness = _mongo_harness()
    harness.seed(QUBIT, {"a": {"value": 1.0}})
    before = _stored_qubit()

    harness.store.apply_parameters(
        QUBIT, {"a": {"value": 2.0}}, CalibrationWriteOptions(username="bob", source="manual")
    )

    after = _stored_qubit()
    assert after.username == "bob"
    assert after.status == "active"
    assert after.system_info.created_at == before.system_info.created_at
    assert after.system_info.updated_at >= before.system_info.updated_at


def test_a_legacy_target_without_a_project_is_written_by_its_writer(init_db: Any) -> None:
    harness = _mongo_harness()
    harness.seed(QUBIT, {"a": {"value": 1.0}})
    legacy = CalibrationTarget(project_id=None, chip_id="chip-1", qid="0", target_type="qubit")

    with pytest.raises(ValueError, match="not found"):
        harness.store.apply_parameters(legacy, {"a": {"value": 2.0}}, WORKFLOW)
    result = harness.store.apply_parameters(
        legacy, {"a": {"value": 2.0}}, CalibrationWriteOptions(username="seed", source="workflow")
    )

    assert result.previous_values == {"a": {"value": 1.0}}
    assert harness.data(QUBIT) == {"a": {"value": 2.0}}
    assert harness.history(QUBIT)[0] == {"a": {"value": 2.0}}


def test_a_status_write_of_a_stale_document_keep_newer_data(init_db: Any) -> None:
    from qdash.repository._calib_target import save_status

    harness = _mongo_harness()
    harness.seed(QUBIT, {"a": {"value": 1.0}})
    stale = _stored_qubit()

    harness.store.apply_parameters(QUBIT, {"a": {"value": 2.0}, "b": {"value": 3.0}}, WORKFLOW)
    save_status(stale, "calibrated")

    stored = _stored_qubit()
    assert stored.data == {"a": {"value": 2.0}, "b": {"value": 3.0}}
    assert stored.status == "calibrated"
    assert stored.username == "alice"


def test_a_seed_import_race_on_a_missing_target_merges_into_the_winner(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MongoCalibrationStateStore()
    find = store._find
    seed = _mongo_harness().seed
    raced = False

    def find_missing_then_lose_the_insert(*args: Any) -> Any:
        nonlocal raced
        found = find(*args)
        if not raced:
            raced = True
            seed(QUBIT, {"t1": {"value": 1.0}})
        return found

    monkeypatch.setattr(store, "_find", find_missing_then_lose_the_insert)
    result = store.apply_parameters(
        QUBIT,
        {"t2": {"value": 2.0}},
        CalibrationWriteOptions(
            username="alice", source="seed_import", record_history=False, create_if_missing=True
        ),
    )

    assert (result.applied, result.created) == (True, False)
    assert store.read_parameters(QUBIT) == {"t1": {"value": 1.0}, "t2": {"value": 2.0}}


def test_a_rollback_never_undoes_an_identical_later_write(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store

    def identical_write_then_fail(_record: Callable[[], None]) -> None:
        store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)
        raise RuntimeError("history failed")

    _intercept_first_history(monkeypatch, store, identical_write_then_fail)
    with pytest.raises(RuntimeError, match="history failed"):
        store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    assert harness.data(QUBIT) == {"x": {"value": 1}}
    assert harness.history(QUBIT) == [{"x": {"value": 1}}]


def test_a_late_history_snapshot_never_replaces_a_newer_one(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store

    def newer_write_then_record(record: Callable[[], None]) -> None:
        store.apply_parameters(QUBIT, {"y": {"value": 2}}, WORKFLOW)
        record()

    _intercept_first_history(monkeypatch, store, newer_write_then_record)
    store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    assert harness.data(QUBIT) == {"x": {"value": 1}, "y": {"value": 2}}
    assert harness.history(QUBIT) == [{"x": {"value": 1}, "y": {"value": 2}}]


def test_a_rollback_snapshots_the_rolled_back_state(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store

    def newer_write_then_fail(_record: Callable[[], None]) -> None:
        store.apply_parameters(QUBIT, {"y": {"value": 2}}, WORKFLOW)
        raise RuntimeError("history failed")

    _intercept_first_history(monkeypatch, store, newer_write_then_fail)
    with pytest.raises(RuntimeError, match="history failed"):
        store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    assert harness.data(QUBIT) == {"x": {"value": 0}, "y": {"value": 2}}
    assert harness.history(QUBIT) == [{"x": {"value": 0}, "y": {"value": 2}}]


def test_a_failed_rollback_snapshot_keeps_the_original_error(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    attempts = 0

    def always_fail(*_args: Any) -> None:
        nonlocal attempts
        attempts += 1
        raise RuntimeError(f"history failed {attempts}")

    monkeypatch.setattr(harness.store, "_record_history", always_fail)
    with pytest.raises(RuntimeError, match="history failed 1"):
        harness.store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    assert attempts == 2
    assert harness.data(QUBIT) == {"x": {"value": 0}}
    assert "rolled-back state could not be recorded" in caplog.text


@pytest.mark.parametrize(
    "parameter",
    [
        {"value": [True, "NaN"]},
        {"value": [1.0, 2.0]},
        {"value": {"nested": True}},
        {"value": {"nested": 1.0}},
        {"value": 1.0, "error": [0.1]},
        {"value": object()},
        [1.0],
    ],
    ids=[
        "list-with-bool-and-nan",
        "list-of-numbers",
        "mapping-with-bool",
        "mapping-of-numbers",
        "list-error",
        "object",
        "bare-list",
    ],
)
def test_container_and_object_values_are_refused(harness: Harness, parameter: object) -> None:
    harness.seed(QUBIT, {"t1": {"value": 1.0}})

    with pytest.raises(ValueError, match=r"Parameter 't1'.*not a number or a string"):
        harness.store.apply_parameters(QUBIT, {"t1": parameter}, WORKFLOW)
    assert harness.data(QUBIT) == {"t1": {"value": 1.0}}


def test_an_empty_write_is_refused(harness: Harness) -> None:
    harness.seed(QUBIT, {})

    with pytest.raises(ValueError, match="at least one parameter"):
        harness.store.apply_parameters(QUBIT, {}, WORKFLOW)


def test_reading_no_names_returns_nothing_for_an_existing_target(harness: Harness) -> None:
    harness.seed(QUBIT, {"a": {"value": 1}})

    assert harness.store.read_parameters(QUBIT, []) == {}
    assert harness.store.read_parameters(COUPLING, []) is None


def test_compare_and_set_never_equates_a_bool_with_a_number(harness: Harness) -> None:
    harness.seed(QUBIT, {"a": {"value": 1}})

    result = harness.store.apply_parameters(
        QUBIT,
        {"a": {"value": 2}},
        CalibrationWriteOptions(
            username="agent",
            source="agent_commit",
            expected_parameters={"a": StoredParameter(True, {"value": True})},
        ),
    )

    assert result.applied is False
    assert harness.data(QUBIT) == {"a": {"value": 1}}


def test_compare_and_set_never_matches_an_array_holding_the_expected_value(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"a": 1})
    store = harness.store
    find = store._find

    def find_then_store_an_array(*args: Any) -> Any:
        found = find(*args)
        monkeypatch.setattr(store, "_find", find)
        harness.raw_set(QUBIT, "a", [1, 2])
        return found

    monkeypatch.setattr(store, "_find", find_then_store_an_array)
    result = store.apply_parameters(
        QUBIT,
        {"a": 3},
        CalibrationWriteOptions(
            username="agent",
            source="agent_commit",
            expected_parameters={"a": StoredParameter(True, 1)},
        ),
    )

    assert result.applied is False
    assert harness.data(QUBIT) == {"a": [1, 2]}


@pytest.mark.parametrize(
    ("stored", "expected", "matches"),
    [
        ({"value": 1}, {"value": 1.0}, True),
        ({"value": 1}, {"value": True}, False),
        ({"value": False}, {"value": 0}, False),
        ([1, {"a": True}], [1, {"a": 1}], False),
        ([1, 2], 1, False),
        ({"value": None}, {"value": None}, True),
    ],
)
def test_parameter_matches_compares_as_mongodb_does(
    stored: Any, expected: Any, matches: bool
) -> None:
    from qdash.repository.calibration_state import parameter_matches

    assert (
        parameter_matches(StoredParameter(True, stored), StoredParameter(True, expected)) is matches
    )


def test_mongo_writes_count_document_and_parameter_revisions(init_db: Any) -> None:
    harness = _mongo_harness()
    harness.seed(QUBIT, {"a": {"value": 1}})

    harness.store.apply_parameters(QUBIT, {"a": {"value": 2}, "b": {"value": 3}}, WORKFLOW)
    harness.store.apply_parameters(QUBIT, {"a": {"value": 4}}, WORKFLOW)
    harness.store.delete_parameter(QUBIT, "b", WORKFLOW)

    stored = _stored_qubit()
    assert stored.data_revision == 3
    assert stored.data_revisions == {"a": 2, "b": 2}
    [snapshot] = QubitHistoryDocument.find({"qid": "0"}).run()
    assert snapshot.source_revision == 3
    assert snapshot.data == {"a": {"value": 4}}


def test_a_legacy_snapshot_without_a_revision_is_replaced(init_db: Any) -> None:
    from qdash.datamodel.qubit import QubitModel

    harness = _mongo_harness()
    harness.seed(QUBIT, {"a": {"value": 1}})
    create_qubit_history(
        QubitModel(project_id=PROJECT, qid="0", chip_id="chip-1", data={}, username="seed")
    )

    harness.store.apply_parameters(QUBIT, {"a": {"value": 2}}, WORKFLOW)

    [snapshot] = QubitHistoryDocument.find({"qid": "0"}).run()
    assert snapshot.source_revision == 1
    assert snapshot.data == {"a": {"value": 2}}


def test_overlapping_failed_writes_both_roll_back(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store
    real = store._record_history
    calls = 0

    def record_history(*args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            # A's snapshot: B writes over A's value, B's own snapshot fails and B rolls
            # back, and then A's snapshot fails too.
            with pytest.raises(RuntimeError, match="history of B failed"):
                store.apply_parameters(QUBIT, {"x": {"value": 2}}, WORKFLOW)
            raise RuntimeError("history of A failed")
        if calls == 2:
            raise RuntimeError("history of B failed")
        real(*args)

    monkeypatch.setattr(store, "_record_history", record_history)
    with pytest.raises(RuntimeError, match="history of A failed"):
        store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    assert harness.data(QUBIT) == {"x": {"value": 0}}
    assert harness.history(QUBIT) == [{"x": {"value": 0}}]


def test_a_target_recreated_the_same_day_records_its_own_history(harness: Harness) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    for value in (1, 2, 3):
        harness.store.apply_parameters(QUBIT, {"x": {"value": value}}, WORKFLOW)
    harness.remove(QUBIT)
    harness.seed(QUBIT, {"x": {"value": 0}})

    harness.store.apply_parameters(QUBIT, {"x": {"value": 10}}, WORKFLOW)
    assert harness.history(QUBIT) == [{"x": {"value": 10}}]
    harness.store.apply_parameters(QUBIT, {"x": {"value": 11}}, WORKFLOW)
    assert harness.history(QUBIT) == [{"x": {"value": 11}}]


def test_a_late_snapshot_of_a_deleted_target_never_replaces_its_successors(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store
    # The deleted document's late snapshot is at a higher revision than its successor's.
    for value in (1, 2):
        store.apply_parameters(QUBIT, {"x": {"value": value}}, WORKFLOW)

    def recreate_and_write_then_record(record: Callable[[], None]) -> None:
        harness.remove(QUBIT)
        harness.seed(QUBIT, {"x": {"value": 5}})
        store.apply_parameters(QUBIT, {"x": {"value": 6}}, WORKFLOW)
        record()

    _intercept_first_history(monkeypatch, store, recreate_and_write_then_record)
    store.apply_parameters(QUBIT, {"x": {"value": 3}}, WORKFLOW)

    assert harness.data(QUBIT) == {"x": {"value": 6}}
    assert harness.history(QUBIT) == [{"x": {"value": 6}}]


def test_a_rollback_snapshot_keeps_the_targets_recorded_editor(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store

    def bob_writes_then_fail(_record: Callable[[], None]) -> None:
        store.apply_parameters(
            QUBIT, {"y": {"value": 2}}, CalibrationWriteOptions(username="bob", source="manual")
        )
        raise RuntimeError("history failed")

    _intercept_first_history(monkeypatch, store, bob_writes_then_fail)
    with pytest.raises(RuntimeError, match="history failed"):
        store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    assert harness.history(QUBIT) == [{"x": {"value": 0}, "y": {"value": 2}}]
    assert harness.history_editor(QUBIT) == "bob"


def test_a_rollback_restores_the_parameter_revision(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _mongo_harness()
    harness.seed(QUBIT, {"x": {"value": 0}})
    harness.store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)
    _fail_history_after(monkeypatch, harness.store)

    with pytest.raises(RuntimeError, match="history failed"):
        harness.store.apply_parameters(QUBIT, {"x": {"value": 2}, "y": {"value": 3}}, WORKFLOW)

    stored = _stored_qubit()
    assert stored.data == {"x": {"value": 1}}
    assert stored.data_revisions == {"x": 1}
    # The document revision only grows: the write, then one rollback per field.
    assert stored.data_revision == 4


@pytest.mark.parametrize(
    ("stored", "supersedes"),
    [
        (None, True),
        (("b", 1, 2), True),
        (("b", 1, 3), False),
        (("b", 1, 4), False),
        (("a", 0, 9), True),
        (("a", 1, 9), True),
        (("c", 1, 1), False),
        (("c", 0, 1), True),
        (("a", 2, 1), False),
    ],
)
def test_snapshot_ordering_matches_in_python_and_mongodb(
    init_db: Any, stored: tuple[str, int, int] | None, supersedes: bool
) -> None:
    from datetime import UTC, datetime, timedelta

    from qdash.repository.daily_history import SnapshotSource

    base = datetime(2026, 1, 1, tzinfo=UTC)
    new = SnapshotSource(document_id="b", created_at=base + timedelta(seconds=1), revision=3)
    collection = init_db["snapshot_probe"]
    if stored is None:
        row: dict[str, Any] = {"_id": 1}
        old = None
    else:
        document_id, seconds, revision = stored
        old = SnapshotSource(
            document_id=document_id, created_at=base + timedelta(seconds=seconds), revision=revision
        )
        row = {
            "_id": 1,
            "source_document_id": document_id,
            "source_created_at": old.created_at,
            "source_revision": revision,
        }
    collection.insert_one(row)

    assert new.supersedes(old) is supersedes
    assert (collection.find_one(new.superseded_query()) is not None) is supersedes


_TIMEOUT = 10.0
_VALUES = {"A": 1, "B": 2, "C": 3}


def _run_overlapping_writers(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    writes: Sequence[tuple[str, int]],
    order: Sequence[str],
    settles: Mapping[str, bool],
) -> None:
    """Run ``writes`` on their own threads; their snapshots then succeed or fail in ``order``.

    Each writer stores its value after the one before it, every value is stored before any
    snapshot is attempted, and each writer's write (with any rollback) finishes before the
    next writer in ``order`` attempts its snapshot. The parameter must end at the latest
    settled value, or at 0 when every write failed, with no rollback bookkeeping left.
    """
    store = harness.store
    real = store._record_history
    written = {name: threading.Event() for name, _ in writes}
    finished = {name: threading.Event() for name, _ in writes}
    last = writes[-1][0]
    intercepted: set[str] = set()
    timeouts: list[str] = []
    failures: dict[str, BaseException] = {}

    def wait(event: threading.Event, what: str) -> None:
        if not event.wait(_TIMEOUT):
            timeouts.append(what)

    def record_history(*args: Any) -> None:
        name = threading.current_thread().name
        if name not in settles or name in intercepted:
            real(*args)
            return
        intercepted.add(name)
        written[name].set()
        wait(written[last], f"{name} waiting for {last}'s write")
        position = order.index(name)
        if position:
            previous = order[position - 1]
            wait(finished[previous], f"{name} waiting for {previous}")
        if not settles[name]:
            raise RuntimeError(f"history of {name} failed")
        real(*args)

    def write(index: int, name: str, value: int) -> None:
        try:
            if index:
                earlier = writes[index - 1][0]
                wait(written[earlier], f"{name} waiting for {earlier}'s write")
            store.apply_parameters(QUBIT, {"x": {"value": value}}, WORKFLOW)
        except BaseException as exc:
            failures[name] = exc
        finally:
            finished[name].set()

    monkeypatch.setattr(store, "_record_history", record_history)
    threads = [
        threading.Thread(target=write, args=(index, name, value), name=name)
        for index, (name, value) in enumerate(writes)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(_TIMEOUT)

    settled = [value for name, value in writes if settles[name]]
    final = settled[-1] if settled else 0
    assert timeouts == []
    assert sorted(failures) == sorted(name for name, ok in settles.items() if not ok)
    for name, exc in failures.items():
        assert str(exc) == f"history of {name} failed"
    assert harness.data(QUBIT) == {"x": {"value": final}}
    assert harness.history(QUBIT) == [{"x": {"value": final}}]
    assert harness.unsettled(QUBIT) == {}


@pytest.mark.parametrize(
    ("a_settles", "b_settles", "first", "b_value"),
    [
        (False, False, "A", 2),
        (False, False, "B", 2),
        (True, False, "A", 2),
        (True, False, "B", 2),
        (False, True, "A", 2),
        (False, True, "B", 2),
        (False, True, "A", 1),
        (True, True, "A", 2),
        (True, True, "B", 2),
    ],
    ids=[
        "A-fails-then-B-fails",
        "B-fails-then-A-fails",
        "A-succeeds-then-B-fails",
        "B-fails-then-A-succeeds",
        "A-fails-then-B-succeeds",
        "B-succeeds-then-A-fails",
        "A-fails-then-B-succeeds-identically",
        "A-succeeds-then-B-succeeds",
        "B-succeeds-then-A-succeeds",
    ],
)
def test_two_overlapping_writers_end_at_the_last_settled_value(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    a_settles: bool,
    b_settles: bool,
    first: str,
    b_value: int,
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})

    _run_overlapping_writers(
        harness,
        monkeypatch,
        [("A", 1), ("B", b_value)],
        [first, "B" if first == "A" else "A"],
        {"A": a_settles, "B": b_settles},
    )


@pytest.mark.parametrize(
    "outcomes",
    list(itertools.product([True, False], repeat=3)),
    ids=lambda o: "".join("s" if ok else "f" for ok in o),
)
@pytest.mark.parametrize("order", list(itertools.permutations("ABC")), ids="".join)
def test_three_overlapping_writers_end_at_the_last_settled_value(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    order: tuple[str, ...],
    outcomes: tuple[bool, ...],
) -> None:
    """A writes 1, B writes 2, C writes 3; each snapshot settles (s) or fails (f) in order."""
    harness.seed(QUBIT, {"x": {"value": 0}})

    _run_overlapping_writers(
        harness,
        monkeypatch,
        [(name, _VALUES[name]) for name in "ABC"],
        order,
        dict(zip("ABC", outcomes, strict=True)),
    )


def test_overlapping_deletes_and_writes_end_at_the_last_settled_state(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store
    real = store._record_history
    calls = 0

    def record_history(*args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            # A deleted x; B writes it again, B's snapshot fails, then A's fails.
            with pytest.raises(RuntimeError, match="history of B failed"):
                store.apply_parameters(QUBIT, {"x": {"value": 2}}, WORKFLOW)
            raise RuntimeError("history of A failed")
        if calls == 2:
            raise RuntimeError("history of B failed")
        real(*args)

    monkeypatch.setattr(store, "_record_history", record_history)
    with pytest.raises(RuntimeError, match="history of A failed"):
        store.delete_parameter(QUBIT, "x", WORKFLOW)

    assert harness.data(QUBIT) == {"x": {"value": 0}}
    assert harness.history(QUBIT) == [{"x": {"value": 0}}]
    assert harness.unsettled(QUBIT) == {}


def test_a_write_without_rollback_supersedes_pending_writes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store
    seed_import = CalibrationWriteOptions(
        username="seed", source="seed_import", record_history=False
    )
    bookkeeping: list[dict[str, Any]] = []

    def import_then_failed_write_then_fail(_record: Callable[[], None]) -> None:
        store.apply_parameters(QUBIT, {"x": {"value": 5}}, seed_import)
        bookkeeping.append(harness.unsettled(QUBIT))
        _fail_next_history(monkeypatch, store)
        with pytest.raises(RuntimeError, match="history failed"):
            store.apply_parameters(QUBIT, {"x": {"value": 2}}, WORKFLOW)
        raise RuntimeError("history of A failed")

    _intercept_first_history(monkeypatch, store, import_then_failed_write_then_fail)
    with pytest.raises(RuntimeError, match="history of A failed"):
        store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    # The seed import dropped A's bookkeeping in its own write, so A's rollback left it.
    assert bookkeeping == [{}]
    assert harness.data(QUBIT) == {"x": {"value": 5}}
    assert harness.unsettled(QUBIT) == {}


def _fail_next_history(monkeypatch: pytest.MonkeyPatch, store: AtomicCalibrationStateStore) -> None:
    """Make the next history snapshot fail; the one after it runs as it did before."""
    current = store._record_history
    failed = False

    def record_history(*args: Any) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("history failed")
        current(*args)

    monkeypatch.setattr(store, "_record_history", record_history)


def _lose_every_resolution_race(
    monkeypatch: pytest.MonkeyPatch, store: AtomicCalibrationStateStore, name: str
) -> list[str]:
    """Miss each compare-and-set that settles or rolls back ``name``; returns the misses."""
    update = store._update
    misses: list[str] = []

    def update_or_miss(key: Any, **kwargs: Any) -> Any:
        if name in (kwargs.get("restored_revisions") or {}):
            misses.append(name)
            return None
        return update(key, **kwargs)

    monkeypatch.setattr(store, "_update", update_or_miss)
    return misses


def test_an_exhausted_rollback_is_reported_as_unfinished(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}, "y": {"value": 0}})
    misses = _lose_every_resolution_race(monkeypatch, harness.store, "x")
    _fail_next_history(monkeypatch, harness.store)

    with pytest.raises(RuntimeError, match="history failed"):
        harness.store.apply_parameters(QUBIT, {"x": {"value": 1}, "y": {"value": 1}}, WORKFLOW)

    assert len(misses) == _MAX_ATTEMPTS
    assert harness.data(QUBIT) == {"x": {"value": 1}, "y": {"value": 0}}
    assert set(harness.unsettled(QUBIT)) == {"x"}
    assert harness.history(QUBIT) == [harness.data(QUBIT)]
    assert "rollback of ['x'] after a failed history snapshot is unfinished" in caplog.text
    assert "another writer changed them since" not in caplog.text


def test_a_superseded_rollback_is_not_reported_as_unfinished(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store

    def later_write_then_fail(_record: Callable[[], None]) -> None:
        store.apply_parameters(QUBIT, {"x": {"value": 2}}, WORKFLOW)
        raise RuntimeError("history failed")

    _intercept_first_history(monkeypatch, store, later_write_then_fail)
    with pytest.raises(RuntimeError, match="history failed"):
        store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    assert harness.data(QUBIT) == {"x": {"value": 2}}
    assert "kept ['x'] after a failed history snapshot" in caplog.text
    assert "unfinished" not in caplog.text


def test_an_exhausted_settle_is_reported_and_keeps_the_write(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    harness.seed(QUBIT, {"x": {"value": 0}})
    misses = _lose_every_resolution_race(monkeypatch, harness.store, "x")

    result = harness.store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    assert result.applied is True
    assert len(misses) == _MAX_ATTEMPTS
    assert harness.data(QUBIT) == {"x": {"value": 1}}
    assert set(harness.unsettled(QUBIT)) == {"x"}
    assert "could not settle x after its history snapshot" in caplog.text


def test_a_project_import_is_never_reverted_by_pending_writes(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.repository.project_import import MongoProjectImportRepository

    harness = _mongo_harness()
    harness.seed(QUBIT, {"x": {"value": 0}})
    store = harness.store
    imports = MongoProjectImportRepository()
    real = store._record_history
    calls = 0
    bookkeeping: list[dict[str, Any]] = []

    def import_value() -> None:
        written = imports.write_parameters(
            project_id=PROJECT,
            chip_id="chip-1",
            target_type="qubit",
            qid="0",
            username="importer",
            user_id=None,
            parameters={"x": {"value": 5}},
            expected={"x": {"value": 2}},
            on_written=lambda _name: None,
        )
        assert written == {"x"}
        imports.record_history(
            project_id=PROJECT,
            chip_id="chip-1",
            target_type="qubit",
            qid="0",
            username="importer",
            user_id=None,
        )
        bookkeeping.append(harness.unsettled(QUBIT))

    def record_history(*args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            # A wrote 1 and B writes 2; the import lands while both are pending, then B's
            # snapshot fails and A's fails.
            with pytest.raises(RuntimeError, match="history of B failed"):
                store.apply_parameters(QUBIT, {"x": {"value": 2}}, WORKFLOW)
            raise RuntimeError("history of A failed")
        if calls == 2:
            import_value()
            raise RuntimeError("history of B failed")
        real(*args)

    monkeypatch.setattr(store, "_record_history", record_history)
    with pytest.raises(RuntimeError, match="history of A failed"):
        store.apply_parameters(QUBIT, {"x": {"value": 1}}, WORKFLOW)

    # The import dropped both pending writes in its own update, so neither rollback touched it.
    assert bookkeeping == [{}]
    assert harness.data(QUBIT) == {"x": {"value": 5}}
    assert harness.history(QUBIT) == [{"x": {"value": 5}}]
    assert harness.unsettled(QUBIT) == {}


def test_an_interrupted_history_snapshot_reverts_the_write(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.seed(QUBIT, {"a": {"value": 1.0}})

    def interrupt(*_args: Any, **_kwargs: Any) -> None:
        monkeypatch.undo()
        raise KeyboardInterrupt

    monkeypatch.setattr(harness.store, "_record_history", interrupt)
    with pytest.raises(KeyboardInterrupt):
        harness.store.apply_parameters(QUBIT, {"a": {"value": 2.0}}, WORKFLOW)

    assert harness.data(QUBIT) == {"a": {"value": 1.0}}
    assert harness.unsettled(QUBIT) == {}


def test_writes_report_revisions_a_reader_can_compare(harness: Harness) -> None:
    harness.seed(QUBIT, {"a": {"value": 1.0}, "b": {"value": 2.0}})
    first = harness.store.apply_parameters(QUBIT, {"a": {"value": 10.0}}, WORKFLOW)
    second = harness.store.apply_parameters(QUBIT, {"a": {"value": 11.0}}, WORKFLOW)
    assert first.revisions == {"a": 1} and second.revisions == {"a": 2}

    read = harness.store.read_parameters_with_revisions(QUBIT)
    assert read == ({"a": {"value": 11.0}, "b": {"value": 2.0}}, {"a": 2, "b": 0})
    named = harness.store.read_parameters_with_revisions(QUBIT, names=["a"])
    assert named == ({"a": {"value": 11.0}}, {"a": 2})
    harness.store.delete_parameter(QUBIT, "a", WORKFLOW)
    assert harness.store.read_parameters_with_revisions(QUBIT, names=["a"]) == ({}, {})
    assert harness.store.read_parameters_with_revisions(COUPLING) is None


def test_a_created_target_reports_first_revisions(harness: Harness) -> None:
    created = harness.store.apply_parameters(
        QUBIT,
        {"a": {"value": 1.0}},
        CalibrationWriteOptions(username="alice", source="workflow", create_if_missing=True),
    )
    assert created.created and created.revisions == {"a": 1}


def _bulk_and_single(
    store: AtomicCalibrationStateStore, qids: Sequence[str], names: Sequence[str] | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    bulk = store.read_many_parameters_with_revisions(
        project_id=PROJECT, chip_id="chip-1", target_type="qubit", qids=qids, names=names
    )
    single = {
        qid: found
        for qid in qids
        if (
            found := store.read_parameters_with_revisions(
                CalibrationTarget(PROJECT, "chip-1", qid, "qubit"), names
            )
        )
        is not None
    }
    return bulk, single


@pytest.mark.parametrize("names", [None, ["a"], ["a", "missing"], []])
def test_a_bulk_read_matches_reading_each_target(harness: Harness, names: list[str] | None) -> None:
    for qid in ("0", "1", "2"):
        harness.seed(CalibrationTarget(PROJECT, "chip-1", qid, "qubit"), {})
    first = CalibrationTarget(PROJECT, "chip-1", "0", "qubit")
    harness.store.apply_parameters(first, {"a": {"value": 1.0}, "b": {"value": 2.0}}, WORKFLOW)
    harness.store.apply_parameters(first, {"a": {"value": 3.0}}, WORKFLOW)
    harness.store.apply_parameters(
        CalibrationTarget(PROJECT, "chip-1", "1", "qubit"), {"a": {"value": 0.0}}, WORKFLOW
    )
    # A value written outside the store has no revision.
    harness.raw_set(CalibrationTarget(PROJECT, "chip-1", "2", "qubit"), "a", {"value": 5.0})

    bulk, single = _bulk_and_single(harness.store, ["0", "1", "2", "absent", "0"], names)

    assert bulk == single
    assert "absent" not in bulk
    if names is None:
        assert bulk["0"][1] == {"a": 2, "b": 1} and bulk["2"][1] == {"a": 0}


class _RecordingCollection:
    """A collection that records every ``find`` it is asked for."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.finds: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def find(self, query: dict[str, Any], projection: dict[str, Any]) -> Any:
        self.finds.append((query, projection))
        return self.inner.find(query, projection)


@pytest.fixture
def recorded_qubits(init_db: Any, monkeypatch: pytest.MonkeyPatch) -> _RecordingCollection:
    recording = _RecordingCollection(QubitDocument.get_collection())
    monkeypatch.setattr(QubitDocument, "get_collection", classmethod(lambda _cls: recording))
    return recording


def test_a_mongo_bulk_read_is_one_query_of_only_the_named_fields(
    recorded_qubits: _RecordingCollection,
) -> None:
    store = MongoCalibrationStateStore()
    read = store.read_many_parameters_with_revisions

    assert read(project_id=PROJECT, chip_id="chip-1", target_type="qubit", qids=[]) == {}
    assert recorded_qubits.finds == []
    read(
        project_id=PROJECT, chip_id="chip-1", target_type="qubit", qids=["0", "1", "0"], names=["a"]
    )
    read(project_id=PROJECT, chip_id="chip-1", target_type="qubit", qids=["0"], names=[])
    read(project_id=PROJECT, chip_id="chip-1", target_type="qubit", qids=["0"])

    query = {"project_id": PROJECT, "chip_id": "chip-1", "qid": {"$in": ["0", "1"]}}
    assert recorded_qubits.finds == [
        (query, {"qid": 1, "data.a": 1, "data_revisions.a": 1}),
        ({**query, "qid": {"$in": ["0"]}}, {"qid": 1}),
        ({**query, "qid": {"$in": ["0"]}}, {"qid": 1, "data": 1, "data_revisions": 1}),
    ]


@pytest.mark.parametrize(
    ("scope", "message"),
    [
        ({"project_id": ""}, "in a project"),
        ({"chip_id": ""}, "chip ID"),
        ({"target_type": "mux"}, "Unknown calibration target type"),
        ({"qids": [""]}, "chip ID and a qid"),
        ({"names": ["a.b"]}, "cannot be written as one field"),
    ],
)
def test_a_mongo_bulk_read_checks_its_scope_before_querying(
    recorded_qubits: _RecordingCollection, scope: dict[str, Any], message: str
) -> None:
    arguments: dict[str, Any] = {
        "project_id": PROJECT,
        "chip_id": "chip-1",
        "target_type": "qubit",
        "qids": ["0"],
        **scope,
    }

    with pytest.raises(ValueError, match=message):
        MongoCalibrationStateStore().read_many_parameters_with_revisions(**arguments)
    assert recorded_qubits.finds == []


@pytest.mark.parametrize(
    ("scope", "message"),
    [
        ({"project_id": ""}, "in a project"),
        ({"chip_id": ""}, "chip ID"),
        ({"target_type": "mux"}, "Unknown calibration target type"),
        ({"names": ["a.b"]}, "cannot be written as one field"),
    ],
)
def test_a_bulk_read_of_no_target_still_checks_its_scope(
    harness: Harness, scope: dict[str, Any], message: str
) -> None:
    arguments: dict[str, Any] = {
        "project_id": PROJECT,
        "chip_id": "chip-1",
        "target_type": "qubit",
        "qids": [],
        **scope,
    }

    with pytest.raises(ValueError, match=message):
        harness.store.read_many_parameters_with_revisions(**arguments)
    assert (
        harness.store.read_many_parameters_with_revisions(
            project_id=PROJECT, chip_id="chip-1", target_type="qubit", qids=[]
        )
        == {}
    )
