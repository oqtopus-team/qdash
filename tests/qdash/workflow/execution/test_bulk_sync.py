"""The V2 driver reads many targets' parameters together instead of one target at a time."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

from typing_extensions import override

from qdash.repository.calibration_state import (
    BulkRevisionReader,
    CalibrationTarget,
    CalibrationWriteOptions,
    InMemoryCalibrationStateStore,
)
from qdash.workflow.core import BatchPolicy, Device, HardwareProfile, TaskCall

from ..core.fakes import FREQ
from .test_session import CHIP, PROJECT, disjoint_device, execution, plan_of, session

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from qdash.repository.calibration_state import (
        CalibrationTargetType,
        CalibrationWriteResult,
    )

QUBITS = [str(qid) for qid in range(64)]
COUPLINGS = ["0-1", "2-3"]
EDITOR = CalibrationWriteOptions(username="bob", source="workflow")
StoreT = TypeVar("StoreT", bound=InMemoryCalibrationStateStore)


class CountingStore(InMemoryCalibrationStateStore):
    """Records every bulk read, and every single-target read made outside one."""

    def __init__(self) -> None:
        super().__init__()
        self.bulk: list[tuple[str, int]] = []
        self.single = 0
        self._in_bulk = False

    @override
    def read_many_parameters_with_revisions(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: CalibrationTargetType,
        qids: Sequence[str],
        names: Sequence[str] | None = None,
    ) -> dict[str, tuple[dict[str, Any], dict[str, int]]]:
        self.bulk.append((target_type, len(qids)))
        self._in_bulk = True
        try:
            return super().read_many_parameters_with_revisions(
                project_id=project_id,
                chip_id=chip_id,
                target_type=target_type,
                qids=qids,
                names=names,
            )
        finally:
            self._in_bulk = False

    @override
    def read_parameters_with_revisions(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> tuple[dict[str, Any], dict[str, int]] | None:
        if not self._in_bulk:
            self.single += 1
        return super().read_parameters_with_revisions(target, names)


class PerTargetStore:
    """A store that reads one target at a time only, over another store."""

    def __init__(self, inner: InMemoryCalibrationStateStore) -> None:
        self.inner = inner
        self.reads = 0

    def read_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        return self.inner.read_parameters(target, names)

    def read_parameters_with_revisions(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> tuple[dict[str, Any], dict[str, int]] | None:
        self.reads += 1
        return self.inner.read_parameters_with_revisions(target, names)

    def apply_parameters(
        self,
        target: CalibrationTarget,
        parameters: Mapping[str, Any],
        options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult:
        return self.inner.apply_parameters(target, parameters, options)

    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        return self.inner.delete_parameter(target, name, options)


def qubit(qid: str) -> CalibrationTarget:
    return CalibrationTarget(PROJECT, CHIP, qid, "qubit")


def seeded(store: StoreT) -> StoreT:
    for qid in QUBITS:
        store.seed(qubit(qid), {FREQ: {"value": 5.0 + int(qid) / 100, "unit": ""}})
    for pair in COUPLINGS:
        store.seed(CalibrationTarget(PROJECT, CHIP, pair, "coupling"), {})
    return store


def state(running: Any) -> dict[Any, Any]:
    """What a session believes: each key's database state and its stored value."""
    return {
        key: (revision, (record := running.store.current(key)) and record.value)
        for key, revision in running.last_revisions.items()
    }


def test_a_sync_of_many_targets_is_one_read_per_target_type(tmp_path: Path) -> None:
    store = seeded(CountingStore())
    running, _ = session(store, tmp_path)

    running.sync(PROJECT, [*QUBITS, *COUPLINGS, "missing"])

    assert store.bulk == [("qubit", 65), ("coupling", 2)] and store.single == 0
    assert isinstance(store, BulkRevisionReader)
    assert not isinstance(PerTargetStore(store), BulkRevisionReader)


def test_bulk_and_per_target_reads_see_the_same_database(tmp_path: Path) -> None:
    store = seeded(InMemoryCalibrationStateStore())
    per_target = PerTargetStore(store)
    bulk, _ = session(store, tmp_path)
    single, _ = session(per_target, tmp_path)
    targets = [*QUBITS, *COUPLINGS, "99"]

    for running in (bulk, single):
        running.sync(PROJECT, targets)
    store.apply_parameters(qubit("5"), {FREQ: {"value": 6.0, "unit": ""}}, EDITOR)
    store.delete_parameter(qubit("7"), FREQ, EDITOR)
    store.remove(qubit("9"))
    for running in (bulk, single):
        running.sync(PROJECT, targets)
        running.sync(PROJECT, ["5", "7"], [FREQ])

    # Two full syncs and one of two targets, each read target by target.
    assert per_target.reads == 2 * len(targets) + 2
    assert state(bulk) == state(single)
    assert bulk.last_revisions[("5", FREQ)] == (True, 1)
    assert bulk.last_revisions[("7", FREQ)] == bulk.last_revisions[("9", FREQ)] == (False, 0)
    gone = bulk.store.current(("9", FREQ))
    assert gone is not None and gone.value is None


def test_a_run_over_many_qubits_reads_them_in_bulk(tmp_path: Path) -> None:
    store = seeded(CountingStore())
    running, _ = session(
        store, tmp_path, device=Device("unmapped", {}, {}, {}), session_reuse="safe"
    )
    plan = plan_of(("f", QUBITS, [TaskCall("CheckFreq", update_params=False)]))

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 64} and summary.sessions_recreated == 0
    assert store.single == 0
    # The run reads every target once; after that each batch reads only its own targets
    # (inputs and hardware settings, then the final checks), never the whole chip again.
    assert store.bulk[0] == ("qubit", 64)
    assert summary.batches_executed == 64
    assert store.bulk[1:] == [("qubit", 1)] * 3 * 64


def test_a_store_without_bulk_reads_runs_target_by_target(tmp_path: Path) -> None:
    per_target = PerTargetStore(seeded(InMemoryCalibrationStateStore()))
    running, _ = session(per_target, tmp_path, device=Device("unmapped", {}, {}, {}))
    plan = plan_of(("f", ["0", "1"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 2}
    assert per_target.reads > 0
    stored = per_target.read_parameters(qubit("1"), [FREQ])
    assert stored is not None and stored[FREQ]["value"] == 6.01


def test_a_fused_publishing_batch_takes_its_revisions_from_its_writes(tmp_path: Path) -> None:
    store = seeded(CountingStore())
    running, _ = session(
        store, tmp_path, device=disjoint_device(), policy=BatchPolicy(),
        profile=HardwareProfile("fake", max_batch_size=8),
    )  # fmt: skip
    plan = plan_of(("amp", QUBITS[:4], [TaskCall("CheckAmplitude")]))

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 4} and summary.batches_executed == 1
    assert store.single == 0
    # Run sync, input sync, and the two final checks: what the batch published comes from
    # its writes, so nothing is read back after it.
    assert store.bulk == [("qubit", 4)] * 4
    for qid in QUBITS[:4]:
        key = (qid, "amplitude")
        record = running.store.current(key)
        assert record is not None and record.calibrated_at is not None
        assert running.last_revisions[key] == (True, record.revision)
        read = store.read_parameters_with_revisions(qubit(qid))
        assert read is not None and record.revision == read[1]["amplitude"]
    assert [running.store.value((qid, "amplitude")) for qid in QUBITS[:4]] == [
        0.5,
        0.501,
        0.502,
        0.503,
    ]


def test_a_recalibration_to_the_same_value_is_a_new_revision_not_a_change(tmp_path: Path):
    store = seeded(InMemoryCalibrationStateStore())
    running, _ = session(store, tmp_path)
    key, fit = ("5", FREQ), ("5", "rabi")
    running.sync(PROJECT, ["5"])
    first = running.store.current(key)
    assert first is not None
    running.store.commit(fit, 0.3, at=0.0, source_op_id="rabi", dependency_versions={key: 1})

    store.apply_parameters(qubit("5"), {FREQ: {"value": first.value, "unit": ""}}, EDITOR)
    running.sync(PROJECT, ["5"])
    again = running.store.current(key)
    revision = store.read_parameters_with_revisions(qubit("5"), [FREQ])
    assert again is not None and revision is not None
    # The new revision is held, with the same value: what was computed from it stays valid.
    assert again.value == first.value and again.version == first.version + 1
    assert again.revision == revision[1][FREQ] != first.revision
    assert running.last_revisions[key] == (True, again.revision)
    record = running.store.current(fit)
    assert record is not None and record.invalidated_by is None
    # Reading the database never tells when a value was calibrated.
    assert first.calibrated_at is None and again.calibrated_at is None
    assert again.valid_from >= first.valid_from

    running.sync(PROJECT, ["5"])
    assert running.store.version(key) == again.version
    store.apply_parameters(qubit("5"), {FREQ: {"value": 6.5, "unit": ""}}, EDITOR)
    running.sync(PROJECT, ["5"])
    record = running.store.current(fit)
    assert record is not None and record.invalidated_by == "database"


def test_a_unit_change_is_a_change_even_with_the_same_number(tmp_path: Path):
    store = seeded(InMemoryCalibrationStateStore())
    running, _ = session(store, tmp_path)
    key, fit = ("5", FREQ), ("5", "rabi")

    def write(unit: str) -> None:
        store.apply_parameters(qubit("5"), {FREQ: {"value": 5.0, "unit": unit}}, EDITOR)
        running.sync(PROJECT, ["5"])

    write("GHz")
    running.store.commit(
        fit, 0.3, at=0.0, source_op_id="rabi", dependency_versions={key: running.store.version(key)}
    )
    write("GHz")
    record = running.store.current(fit)
    assert record is not None and record.invalidated_by is None
    assert running.last_units[key] == "GHz"
    write("MHz")
    record = running.store.current(fit)
    assert record is not None and record.invalidated_by == "database"
    assert running.store.value(key) == 5.0 and running.last_units[key] == "MHz"
