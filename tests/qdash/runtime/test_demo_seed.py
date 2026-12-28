"""The made-up data of ``--demo-seeded``, on the in-memory MongoDB."""

from __future__ import annotations

import importlib.util
import math
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.services.chip.initializer import ChipInitializer
from qdash.common.config.metrics import load_metrics_config
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.plugin_sdk import ParameterModel
from qdash.plugin_sdk.units import parse_unit
from qdash.runtime.demo_seed import SEED_KEY, SEED_TAG, DemoChip, seed_demo_chip

if TYPE_CHECKING:
    from pathlib import Path

PROJECT, CHIP = "project-1", "demo-16q"
QUBIT_METRICS = {
    "qubit_frequency", "qubit_anharmonicity", "t1", "t2_star", "t2_echo",
    "average_readout_fidelity", "average_gate_fidelity", "x90_gate_fidelity",
}  # fmt: skip
COUPLING_METRICS = {"bell_state_fidelity", "zx90_gate_fidelity"}


@pytest.fixture
def chip(init_db: Any) -> DemoChip:
    ChipInitializer.create_chip("admin", CHIP, 16, PROJECT, "square-lattice-mux-16")
    couplings = CouplingDocument.find({"chip_id": CHIP}).run()
    qids = tuple(str(qid) for qid in range(16))
    return DemoChip(
        project_id=PROJECT,
        username="admin",
        chip_id=CHIP,
        backend="qubex_emulator",
        qids=qids,
        coupling_ids=tuple(coupling.qid for coupling in couplings),
        qubit_frequencies={qid: 7.0 + int(qid) / 100 for qid in qids},
    )


def _values() -> dict[tuple[str, str], Any]:
    documents = [*QubitDocument.find({}).run(), *CouplingDocument.find({}).run()]
    return {
        (doc.qid, name): entry["value"] for doc in documents for name, entry in doc.data.items()
    }


def _counts() -> tuple[int, int]:
    return (
        len(ExecutionHistoryDocument.find({}).run()),
        len(TaskResultHistoryDocument.find({}).run()),
    )


def test_every_target_gets_valid_metrics_in_the_units_of_the_metrics_page(chip: DemoChip) -> None:
    seed_demo_chip(chip)
    config = load_metrics_config()
    targets = [
        (QubitDocument.find({}).run(), QUBIT_METRICS, config.qubit_metrics),
        (CouplingDocument.find({}).run(), COUPLING_METRICS, config.coupling_metrics),
    ]
    assert [len(documents) for documents, _names, _shown in targets] == [16, 48]
    tasks = {task.task_id: task for task in TaskResultHistoryDocument.find({}).run()}
    for documents, names, shown in targets:
        for document in documents:
            assert names <= set(document.data)
            for name, entry in document.data.items():
                parameter = ParameterModel.model_validate(entry)
                assert math.isfinite(float(parameter.value or 0))
                source = tasks[parameter.task_id]
                assert (source.status, source.qid) == ("completed", document.qid)
                assert source.execution_id == parameter.execution_id
                if name in shown and shown[name].unit != "%":
                    assert parse_unit(parameter.unit) == parse_unit(shown[name].unit)
                if name.endswith("fidelity"):
                    assert 0.9 <= float(parameter.value or 0) < 1
                    assert parameter.unit == "a.u."


def test_the_coherence_times_are_physical(chip: DemoChip) -> None:
    seed_demo_chip(chip)
    for qubit in QubitDocument.find({}).run():
        t1, t2, t2_star = (qubit.data[name]["value"] for name in ("t1", "t2_echo", "t2_star"))
        assert 0 < t2 <= 2 * t1
        assert 0 < t2_star <= t2


def test_the_stored_frequency_is_that_of_the_simulated_qubit(chip: DemoChip) -> None:
    seed_demo_chip(chip)
    for qubit in QubitDocument.find({}).run():
        stored = qubit.data["qubit_frequency"]["value"]
        assert stored == pytest.approx(chip.qubit_frequencies[qubit.qid], abs=5e-5)


def test_the_history_holds_completed_and_failed_runs_in_the_past(chip: DemoChip) -> None:
    at = datetime(2026, 12, 28, 12, tzinfo=UTC)
    seed_demo_chip(chip, at=at)
    executions = {doc.execution_id: doc for doc in ExecutionHistoryDocument.find({}).run()}
    assert {doc.status for doc in executions.values()} == {"completed", "failed"}
    assert all(SEED_TAG in doc.tags for doc in executions.values())
    tasks = TaskResultHistoryDocument.find({}).run()
    assert {task.status for task in tasks} == {"completed", "failed", "skipped"}
    for task in tasks:
        execution = executions[task.execution_id]
        assert execution.start_at is not None
        assert execution.end_at is not None
        assert task.start_at is not None
        assert task.end_at is not None
        # mongomock returns naive UTC datetimes.
        limits = [execution.start_at, task.start_at, task.end_at, execution.end_at]
        assert limits == sorted(limits)
        assert execution.end_at.replace(tzinfo=UTC) < at
        assert task.message
        assert bool(task.output_parameters) == (task.status == "completed")


def test_a_second_seed_changes_nothing(chip: DemoChip) -> None:
    seed_demo_chip(chip)
    values, counts = _values(), _counts()
    revisions = [doc.data_revision for doc in QubitDocument.find({}).run()]
    assert "already has the demo data" in seed_demo_chip(chip)
    assert (_values(), _counts()) == (values, counts)
    assert [doc.data_revision for doc in QubitDocument.find({}).run()] == revisions


def _user_execution(execution_id: str) -> None:
    ExecutionHistoryDocument(
        project_id=PROJECT, username="admin", name="mine", execution_id=execution_id,
        calib_data_path="", note={}, status="completed", tags=[], chip_id=CHIP, message="",
        system_info=SystemInfoModel(),
    ).insert()  # fmt: skip


def _interrupt(chip: DemoChip, monkeypatch: pytest.MonkeyPatch, stored: int) -> None:
    """Seed ``chip``, but fail once ``stored`` executions are in the database."""

    def interrupted(documents: list[ExecutionHistoryDocument]) -> None:
        for document in documents[:stored]:
            document.insert()
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(ExecutionHistoryDocument, "insert_many", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            seed_demo_chip(chip)


def test_a_chip_with_its_own_executions_is_left_as_it_is(chip: DemoChip) -> None:
    _user_execution("20261201-000")
    assert "no demo data added" in seed_demo_chip(chip)
    assert _counts() == (1, 0)
    assert _values() == {}


def test_a_partial_seed_is_completed_without_touching_user_data(
    chip: DemoChip, monkeypatch: pytest.MonkeyPatch
) -> None:
    _interrupt(chip, monkeypatch, 2)
    _user_execution("20261201-000")
    mine = {"value": 1.5, "unit": "μs", "task_id": "measured"}
    QubitDocument.find_one({"qid": "3"}).update({"$set": {"data.t1": mine}}).run()
    # Interrupted a second time, before the third run completes it.
    _interrupt(chip, monkeypatch, 4)

    assert "added made-up data" in seed_demo_chip(chip)

    executions = ExecutionHistoryDocument.find({}).run()
    seeded = [doc for doc in executions if SEED_TAG in doc.tags]
    assert sorted(doc.note[SEED_KEY] for doc in seeded) == list(range(6))
    assert [doc.execution_id for doc in executions if doc not in seeded] == ["20261201-000"]
    tasks = TaskResultHistoryDocument.find({}).run()
    assert {task.execution_id for task in tasks} == {doc.execution_id for doc in seeded}
    assert len({(t.execution_id, t.name, t.qid) for t in tasks}) == len(tasks)
    ids = {task.task_id for task in tasks}
    for qubit in QubitDocument.find({}).run():
        kept = {"t1"} if qubit.qid == "3" else set()
        assert {e["task_id"] for name, e in qubit.data.items() if name not in kept} <= ids
    assert _values()["3", "t1"] == 1.5

    counts = _counts()
    assert "already has the demo data" in seed_demo_chip(chip)
    assert _counts() == counts


def test_an_interrupted_seed_is_completed_with_the_same_values(
    chip: DemoChip, monkeypatch: pytest.MonkeyPatch
) -> None:
    _interrupt(chip, monkeypatch, 0)
    frequencies = {key: value for key, value in _values().items() if key[1] == "qubit_frequency"}

    seed_demo_chip(chip)

    executions = {doc.execution_id for doc in ExecutionHistoryDocument.find({}).run()}
    assert {doc.execution_id for doc in TaskResultHistoryDocument.find({}).run()} == executions
    for qubit in QubitDocument.find({}).run():
        assert {entry["execution_id"] for entry in qubit.data.values()} <= executions
        found = qubit.data["qubit_frequency"]["value"]
        assert found == pytest.approx(frequencies[qubit.qid, "qubit_frequency"], abs=2e-5)


def test_measured_parameters_are_kept(chip: DemoChip) -> None:
    measured = {"t1": {"value": 0, "unit": "μs", "task_id": "measured"}}
    QubitDocument.find_one({"qid": "3"}).update({"$set": {"data": measured}}).run()
    seed_demo_chip(chip)
    found = {doc.qid: doc.data for doc in QubitDocument.find({}).run()}
    assert found["3"] == measured
    assert set(found["4"]) >= QUBIT_METRICS


def test_execution_ids_never_repeat_those_of_another_chip(chip: DemoChip) -> None:
    from qdash.repository.execution_counter import MongoExecutionCounterRepository

    at = datetime(2026, 12, 28, 12, tzinfo=UTC)
    index = MongoExecutionCounterRepository().get_next_index("20261227", "admin", "other", PROJECT)
    seed_demo_chip(chip, at=at)
    ids = [doc.execution_id for doc in ExecutionHistoryDocument.find({}).run()]
    assert len(set(ids)) == len(ids)
    assert f"20261227-{index:03d}" not in ids


@pytest.mark.skipif(
    importlib.util.find_spec("qdash_qubex_emulator") is None,
    reason="needs the qdash-qubex-emulator plugin (qdash-app[emulator])",
)
def test_the_first_run_setup_seeds_only_on_request(
    init_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.runtime.bootstrap import run_bootstrap

    tree = tmp_path / "tree"
    tree.mkdir()
    monkeypatch.setenv("CONFIG_PATH", str(tree))
    credentials = tmp_path / "config" / "admin-credentials.json"
    run_bootstrap(credentials, demo=True, environ={})
    assert _counts() == (0, 0)

    report = run_bootstrap(credentials, demo=True, demo_seeded=True, environ={})
    assert any("made-up data" in line for line in report.lines())
    counts = _counts()
    assert counts[0] > 0
    [first] = QubitDocument.find({"qid": "0"}).run()
    assert first.data["qubit_frequency"]["value"] == pytest.approx(7.157231, abs=5e-5)

    run_bootstrap(credentials, demo=True, demo_seeded=True, environ={})
    assert _counts() == counts
