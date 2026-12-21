"""Multi-MUX batch_run of CheckResonatorQubitMapping (parallel_batch representatives)."""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import numpy as np
import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash_qubex.tasks._runtime.quel3_workarounds import Quel3PortRestoreError
from qdash_qubex.tasks.cw._mapping import batch as mapping_batch
from qdash_qubex.tasks.cw._mapping.batch import MUX_ERRORS_KEY, MUX_TARGETS_KEY
from qdash_qubex.tasks.cw.check_resonator_qubit_mapping import CheckResonatorQubitMapping

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from qdash_qubex.backend import QubexBackend

FREQUENCY_RANGE = (3.0, 5.75, 0.05)
STORED: dict[str, tuple[float, float, float | None]] = {
    "0": (10.10, 0.10, -20.0),
    "1": (10.20, 0.11, -19.0),
    "2": (10.30, 0.12, -18.0),
    "3": (10.40, 0.13, -17.0),
    "4": (11.10, 0.20, -20.0),
    "5": (11.20, 0.21, -19.0),
    "6": (11.30, 0.22, -18.0),
    "7": (11.40, 0.23, -17.0),
}
# The stored order is wrong for Q00/Q01 in MUX 0 and for Q06/Q07 in MUX 1.
TRUE_RESONATOR = {
    "Q00": 10.20,
    "Q01": 10.10,
    "Q02": 10.30,
    "Q03": 10.40,
    "Q04": 11.10,
    "Q05": 11.20,
    "Q06": 11.40,
    "Q07": 11.30,
}
F01 = {
    "Q00": 4.0,
    "Q01": 4.3,
    "Q02": 4.6,
    "Q03": 5.0,
    "Q04": 4.1,
    "Q05": 4.4,
    "Q06": 4.7,
    "Q07": 5.1,
}
EXPECTED = {
    "0": 10.20,
    "1": 10.10,
    "2": 10.30,
    "3": 10.40,
    "4": 11.10,
    "5": 11.20,
    "6": 11.40,
    "7": 11.30,
}


def _response(drive_label: str, drive_frequency: float, readout_frequency: float) -> float:
    if abs(TRUE_RESONATOR[drive_label] - readout_frequency) > 1e-6:
        return 0.0
    return 0.5 / (1.0 + ((drive_frequency - F01[drive_label]) / 0.05) ** 2)


@dataclass(frozen=True)
class Segment:
    values: np.ndarray
    configuration: tuple[str, int]


class FakeSystemManager:
    def __init__(self, exp: FakeQubexExperiment) -> None:
        self.exp = exp
        self.backend_kind = "quel1"
        self.segments: dict[str, int] = {}
        """Drive segment count per label; 2 by default."""

    def plan_frequency_sweep(
        self, label: str, frequencies: Any, subrange_width: float | None = None, **_: Any
    ) -> list[Segment]:
        values = np.asarray(frequencies, dtype=float).ravel()
        if label.startswith("R"):
            return [Segment(values, (label, 0))]
        chunks = np.array_split(values, self.segments.get(label, 2))
        return [Segment(chunk, (label, index)) for index, chunk in enumerate(chunks)]

    @contextmanager
    def modified_sweep_configuration(self, configuration: Any) -> Generator[None, None, None]:
        self.exp.configured.append(configuration)
        yield


class FakeMeasurement:
    def __init__(self, exp: FakeQubexExperiment) -> None:
        self.exp = exp

    def execute(self, *, schedule: Any, **kwargs: Any) -> Any:
        frequencies = dict(self.exp.current_frequencies)
        drives = {label: f for label, f in frequencies.items() if not label.startswith("R")}
        readouts = {label: f for label, f in frequencies.items() if label.startswith("R")}
        self.exp.executions.append(
            {"drives": drives, "readouts": sorted(readouts), "isolated": self.exp.isolated}
        )
        data = {}
        for resonator, readout_frequency in readouts.items():
            phase = sum(
                _response(label, drive_frequency, readout_frequency)
                for label, drive_frequency in drives.items()
            ) + self.exp.rng.normal(0.0, 0.02)
            data[resonator[1:]] = [SimpleNamespace(kerneled=np.exp(1j * phase))]
        return SimpleNamespace(data=data)


class FakeQubexExperiment:
    """An experiment with the low-level Qubex primitives the joint sweep needs."""

    def __init__(self, qubit_labels: Sequence[str] | None = None) -> None:
        self.qubit_labels = list(qubit_labels or TRUE_RESONATOR)
        self.rng = np.random.default_rng(3)
        self.calib_note = MagicMock()
        self.current_frequencies: dict[str, float] = {}
        self.executions: list[dict[str, Any]] = []
        self.configured: list[Any] = []
        self.pair_calls: list[tuple[str, float]] = []
        self.isolated: tuple[str, ...] = ()
        self.ctx = SimpleNamespace(
            system_manager=FakeSystemManager(self),
            measurement=FakeMeasurement(self),
            modified_frequencies=self._modified_frequencies,
            readout_duration=1024,
            readout_pre_margin=0,
            readout_post_margin=0,
        )

    def get_qubit_label(self, index: int) -> str:
        return f"Q{index:02d}"

    @contextmanager
    def _modified_frequencies(self, overrides: dict[str, float]) -> Generator[None, None, None]:
        self.current_frequencies = dict(overrides)
        try:
            yield
        finally:
            self.current_frequencies = {}

    def modified_frequencies(self, overrides: dict[str, float]) -> Any:
        return self._modified_frequencies(overrides)

    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        readout = round(kwargs["readout_frequency"], 6)
        self.pair_calls.append((target, readout))
        frequencies = np.asarray(kwargs["frequency_range"], dtype=float)
        phases = np.array([_response(target, f, readout) for f in frequencies])
        phases = phases + self.rng.normal(0.0, 0.02, frequencies.size)
        powers = np.asarray(kwargs["power_range"], dtype=float)
        return {
            "frequency_range": frequencies,
            "power_range": powers,
            "data": np.tile(phases, (powers.size, 1)),
        }


def _stored_entry(frequency: float, amplitude: float, power: float | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "readout_frequency": {"value": frequency, "unit": "GHz"},
        "resonator_frequency": {"value": frequency, "unit": "GHz"},
        "readout_amplitude": {"value": amplitude},
    }
    if power is not None:
        entry["optimal_power"] = {"value": power}
    return entry


def _make_task(
    monkeypatch: pytest.MonkeyPatch,
    exp: FakeQubexExperiment,
    *,
    multiplex: bool = True,
    stored: dict[str, tuple[float, float, float | None]] | None = None,
) -> tuple[CheckResonatorQubitMapping, QubexBackend]:
    entries = STORED if stored is None else stored
    task = CheckResonatorQubitMapping()
    task.run_parameters["frequency_range"].value = FREQUENCY_RANGE
    task.run_parameters["multiplex_readout"].value = multiplex
    backend = cast(
        "QubexBackend",
        SimpleNamespace(config={}, ensure_mux_mapping_compatible=MuxMapping.legacy),
    )
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(
        task,
        "_stored_calibration",
        lambda _backend, qid: _stored_entry(*entries[qid]) if qid in entries else {},
    )
    return task, backend


def _resolve_batch(
    task: CheckResonatorQubitMapping, backend: QubexBackend, qids: list[str]
) -> dict[str, dict[str, Any]]:
    """Resolve each qid as the executor does and return what it records per qid."""
    recorded: dict[str, dict[str, Any]] = {}
    for qid in qids:
        task.batch_strategy.prepare_inputs(backend, qid)
        task.resolve_run_parameters(backend, qid)
        recorded[qid] = {name: p.value for name, p in task.run_parameters.items()}
    return recorded


def _published(
    task: CheckResonatorQubitMapping, backend: QubexBackend, run_result: Any, qid: str
) -> float:
    result = task.postprocess(backend, "exec-1", run_result, qid)
    assert result.validation_error is None, result.validation_error
    value = result.output_parameters["resonator_frequency"].value
    assert value is not None
    return float(value)


def test_multi_mux_batch_sweeps_every_mux_in_one_execute_per_point(monkeypatch) -> None:
    exp = FakeQubexExperiment()
    task, backend = _make_task(monkeypatch, exp)
    _resolve_batch(task, backend, ["0", "4"])

    run_result = task.batch_strategy.run(backend, ["0", "4"])

    raw = run_result.raw_result
    assert raw[MUX_TARGETS_KEY] == {"0": "Q00", "1": "Q04"}
    assert exp.pair_calls == []
    # Slot by slot: each point drives slot s of both MUXes and reads both MUXes' bands.
    initial = [e["drives"].keys() for e in exp.executions if len(e["drives"]) == 2]
    slots = list(dict.fromkeys(tuple(sorted(drives)) for drives in initial))
    assert slots == [("Q00", "Q04"), ("Q01", "Q05"), ("Q02", "Q06"), ("Q03", "Q07")]
    assert all(
        e["readouts"] == ["RQ00", "RQ01", "RQ02", "RQ03", "RQ04", "RQ05", "RQ06", "RQ07"]
        for e in exp.executions
        if len(e["drives"]) == 2
    )
    points = int(np.arange(*FREQUENCY_RANGE).size)
    assert len(initial) == 4 * 2 * points  # slots x powers x points, shared by both MUXes
    for qid, frequency in EXPECTED.items():
        assert _published(task, backend, run_result, qid) == pytest.approx(frequency)


def test_each_representative_records_its_own_mux_candidates(monkeypatch) -> None:
    exp = FakeQubexExperiment()
    task, backend = _make_task(monkeypatch, exp)

    recorded = _resolve_batch(task, backend, ["0", "4"])

    first = json.loads(recorded["0"]["resonator_candidates"])
    second = json.loads(recorded["4"]["resonator_candidates"])
    assert [entry["qid"] for entry in first] == ["0", "1", "2", "3"]
    assert [entry["qid"] for entry in second] == ["4", "5", "6", "7"]


def test_explicit_candidates_are_never_replaced_by_another_mux(monkeypatch) -> None:
    exp = FakeQubexExperiment()
    task, backend = _make_task(monkeypatch, exp)
    explicit = json.dumps(
        [{"qid": q, "readout_frequency": STORED[q][0], "readout_amplitude": 0.1} for q in "0123"]
    )
    task.run_parameters["resonator_candidates"].value = explicit

    assert _resolve_batch(task, backend, ["0"])["0"]["resonator_candidates"] == explicit
    # An explicit list names one MUX's qubits, so another MUX refuses it instead of
    # measuring the wrong candidates; the batch then retries MUX by MUX.
    with pytest.raises(ValueError, match="outside MUX qubits"):
        _resolve_batch(task, backend, ["4"])


def test_quel3_ports_of_each_slot_are_isolated_during_the_joint_sweep(monkeypatch) -> None:
    exp = FakeQubexExperiment()
    task, backend = _make_task(monkeypatch, exp)
    isolated: list[tuple[str, ...]] = []

    @contextmanager
    def fake_workaround(_exp: Any, labels: Sequence[str]) -> Generator[None, None, None]:
        isolated.append(tuple(labels))
        exp.isolated = tuple(labels)
        try:
            yield
        finally:
            exp.isolated = ()

    monkeypatch.setattr(mapping_batch, "quel3_sweep_ports_workaround", fake_workaround)
    _resolve_batch(task, backend, ["0", "4"])

    task.batch_strategy.run(backend, ["0", "4"])

    assert isolated == [("Q00", "Q04"), ("Q01", "Q05"), ("Q02", "Q06"), ("Q03", "Q07")]
    joint = [e for e in exp.executions if len(e["drives"]) == 2]
    assert all(set(e["drives"]) == set(e["isolated"]) for e in joint)


def test_port_restore_error_aborts_the_batch(monkeypatch) -> None:
    exp = FakeQubexExperiment()
    task, backend = _make_task(monkeypatch, exp)

    @contextmanager
    def failing_restore(_exp: Any, labels: Sequence[str]) -> Generator[None, None, None]:
        yield
        raise Quel3PortRestoreError(f"could not restore {labels}")

    monkeypatch.setattr(mapping_batch, "quel3_sweep_ports_workaround", failing_restore)
    _resolve_batch(task, backend, ["0", "4"])

    with pytest.raises(Quel3PortRestoreError) as excinfo:
        task.batch_strategy.run(backend, ["0", "4"])
    assert excinfo.value.abort_batch_retry is True


def test_without_multiplexed_readout_each_mux_is_measured_pair_by_pair(monkeypatch) -> None:
    exp = FakeQubexExperiment()
    task, backend = _make_task(monkeypatch, exp, multiplex=False)
    _resolve_batch(task, backend, ["0", "4"])

    run_result = task.batch_strategy.run(backend, ["0", "4"])

    assert exp.executions == []
    assert {label for label, _ in exp.pair_calls} == set(TRUE_RESONATOR)
    for qid, frequency in EXPECTED.items():
        assert _published(task, backend, run_result, qid) == pytest.approx(frequency)


def test_misaligned_drive_plans_measure_each_mux_on_its_own(monkeypatch) -> None:
    exp = FakeQubexExperiment()
    exp.ctx.system_manager.segments["Q05"] = 3
    task, backend = _make_task(monkeypatch, exp)
    _resolve_batch(task, backend, ["0", "4"])

    run_result = task.batch_strategy.run(backend, ["0", "4"])

    assert exp.executions
    assert all(len(e["drives"]) == 1 for e in exp.executions)
    for qid, frequency in EXPECTED.items():
        assert _published(task, backend, run_result, qid) == pytest.approx(frequency)


def test_mock_experiment_measures_each_mux_on_its_own() -> None:
    plan = SimpleNamespace(readout_groups=[[]], settings=SimpleNamespace(powers=np.array([0.0])))
    plans = cast("Any", [plan, plan])

    assert mapping_batch.joint_initial_measurements(MagicMock(), plans) is None
    assert "primitives" in str(mapping_batch.joint_sweep_blocker(MagicMock(), plans))


def test_single_mux_batch_runs_as_a_single_run(monkeypatch) -> None:
    exp = FakeQubexExperiment(qubit_labels=["Q00", "Q01", "Q02", "Q03"])
    task, backend = _make_task(monkeypatch, exp)
    _resolve_batch(task, backend, ["0"])

    run_result = task.batch_strategy.run(backend, ["0"])

    assert MUX_TARGETS_KEY not in run_result.raw_result
    assert run_result.raw_result["mapping"].mapped_qids == ("0", "1", "2", "3")
    assert _published(task, backend, run_result, "1") == pytest.approx(10.10)


def test_mux_without_enough_candidates_fails_only_its_own_qubits(monkeypatch) -> None:
    exp = FakeQubexExperiment()
    stored = {qid: entry for qid, entry in STORED.items() if qid not in {"5", "6", "7"}}
    task, backend = _make_task(monkeypatch, exp, stored=stored)
    _resolve_batch(task, backend, ["0", "4"])

    run_result = task.batch_strategy.run(backend, ["0", "4"])

    assert "1" in run_result.raw_result[MUX_ERRORS_KEY]
    assert _published(task, backend, run_result, "0") == pytest.approx(10.20)
    with pytest.raises(ValueError, match="at least 2 resonator candidates"):
        task.postprocess(backend, "exec-1", run_result, "5")
    artifacts = task.batch_strategy.extract_raw_data(backend, run_result, ["0", "4"])
    assert artifacts is not None
    assert artifacts["0"]
    assert artifacts["4"] == []


def test_raw_data_is_saved_under_each_mux_representative(monkeypatch) -> None:
    exp = FakeQubexExperiment()
    task, backend = _make_task(monkeypatch, exp)
    _resolve_batch(task, backend, ["0", "4"])
    run_result = task.batch_strategy.run(backend, ["0", "4"])

    artifacts = task.batch_strategy.extract_raw_data(backend, run_result, ["0", "4"])
    assert artifacts is not None

    assert len(artifacts["0"]) == 16
    assert len(artifacts["4"]) == 16
    assert len(task.extract_raw_data(run_result)) == 32


def test_task_is_batch_capable_and_runs_in_bringupv3_batch_step() -> None:
    from qdash.workflow.service._internal.mux_execution import batch_capable_tasks

    assert batch_capable_tasks("qubex")["CheckResonatorQubitMapping"] is True


def test_a_stopped_mux_member_is_not_driven_and_keeps_its_resonator(monkeypatch) -> None:
    """Partial swap: Q01 stopped after CheckResonatorSpectroscopy failed for it.

    Q00 truly reads 10.20 GHz, which stopped Q01 still stores. Q01 must not be
    driven, and as an unmeasured holder of 10.20 GHz it keeps Q00 from publishing
    that resonator, so no two qubits end up reading the same one.
    """
    from test_check_resonator_qubit_mapping import FakeExperiment as SingleMuxExperiment
    from test_check_resonator_qubit_mapping import _make_task as make_single_mux_task

    exp = SingleMuxExperiment()
    task, backend = make_single_mux_task(monkeypatch, exp)
    task.batch_strategy.prepare_mux_participants({"0": ["0", "2", "3"]})

    run_result = task.batch_strategy.run(backend, ["0"])

    assert {target for target, _kwargs in exp.calls} == {"Q00", "Q02", "Q03"}
    raw = run_result.raw_result
    assert raw["mapping"].outcomes["0"].status == "mapped"
    assert "1" not in raw["mapping"].outcomes
    assert raw["retained_frequencies"]["1"] == pytest.approx(10.20)
    assert "0" in raw["withheld"]
    assert "qid=1" in raw["withheld"]["0"]
    withheld = task.postprocess(backend, "exec-1", run_result, "0")
    assert withheld.output_parameters == {}
    assert withheld.validation_error is not None
    # The participants applied to that batch only.
    assert task._batch_mux_participants == {}


def test_without_participants_every_loaded_member_is_driven(monkeypatch) -> None:
    from test_check_resonator_qubit_mapping import FakeExperiment as SingleMuxExperiment
    from test_check_resonator_qubit_mapping import _make_task as make_single_mux_task

    exp = SingleMuxExperiment()
    task, backend = make_single_mux_task(monkeypatch, exp)

    task.batch_strategy.run(backend, ["0"])

    assert {target for target, _kwargs in exp.calls} == {"Q00", "Q01", "Q02", "Q03"}
