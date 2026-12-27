"""Multi-MUX batch execution of the coarse and coherence one-qubit tasks."""

from __future__ import annotations

import asyncio
import concurrent.futures
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.plugin_sdk import BaseTask, InputParameterSpec, PostProcessResult, RunResult
from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry
from qdash.workflow.service._internal.execution.mux_calls import _run_cross_mux_qubit_batch_call
from qdash_qubex.tasks._multiplexed import one_qubit
from qdash_qubex.tasks._multiplexed.one_qubit import (
    LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
    OneQubitBatchRunner,
    QubitGroupResults,
    label_view,
    plan_mux_slot_groups,
    split_acquisitions,
)
from qdash_qubex.tasks._runtime.batch_errors import CalibrationNoteSaveError, in_measured_batch
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    Quel3HardwareStateError,
    Quel3PortRestoreError,
)
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.one_qubit_coarse import check_rabi
from qdash_qubex.tasks.one_qubit_coarse.check_coarse_readout_params import (
    CheckCoarseReadoutParams,
)
from qdash_qubex.tasks.one_qubit_coarse.check_hpi_pulse import CheckHPIPulse
from qdash_qubex.tasks.one_qubit_coarse.check_pi_pulse import CheckPIPulse
from qdash_qubex.tasks.one_qubit_coarse.check_rabi import CheckRabi
from qdash_qubex.tasks.one_qubit_coarse.check_ramsey import CheckRamsey
from qdash_qubex.tasks.one_qubit_coarse.check_t1 import CheckT1
from qdash_qubex.tasks.one_qubit_coarse.check_t2_echo import CheckT2Echo
from qdash_qubex.tasks.one_qubit_coarse.create_hpi_pulse import CreateHPIPulse
from qdash_qubex.tasks.one_qubit_coarse.create_pi_pulse import CreatePIPulse
from qdash_qubex.tasks.one_qubit_fine.check_drag_hpi_pulse import CheckDRAGHPIPulse
from qdash_qubex.tasks.one_qubit_fine.check_drag_pi_pulse import CheckDRAGPIPulse
from qdash_qubex.tasks.one_qubit_fine.create_drag_hpi_pulse import CreateDRAGHPIPulse
from qdash_qubex.tasks.one_qubit_fine.create_drag_pi_pulse import CreateDRAGPIPulse

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping

    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any

QIDS = [str(qid) for qid in range(12)]


def _runner(task: BaseTask) -> OneQubitBatchRunner:
    """``task``'s one-qubit batch runner, which every task under test here has."""
    runner = task.batch_runner
    assert isinstance(runner, OneQubitBatchRunner)
    return runner


def _postprocess(
    task: BaseTask, backend: Any, run_result: RunResult, qid: str
) -> PostProcessResult:
    """Postprocess batch qid ``qid`` as the task runner does, through ``task``'s runner."""
    result = _runner(task).postprocess(backend, qid, run_result)
    assert result is not None
    return result


class Quel3ExecutionOutcomeUnknown(RuntimeError):
    """Stands in for Qubex's error when a QuEL-3 trigger may or may not have run."""


def _label(qid: str | int) -> str:
    return f"Q{int(qid):02d}"


class FakeData:
    """One target's fitted data, as Qubex's experiment results hold it."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.r2 = 0.99
        self.t1 = 20_000.0
        self.t1_err = 100.0
        self.calib_value = 0.1

    def fit(self) -> dict[str, Any]:
        return {"fig": None}

    def plot(self, **_kwargs: Any) -> None:
        return None


class FakeResult:
    """A multi-target Qubex result: label-keyed ``data`` (and ``rabi_params``)."""

    def __init__(self, labels: Iterable[str]) -> None:
        self.data = {label: FakeData(label) for label in labels}
        self.rabi_params = {label: SimpleNamespace(r2=0.99) for label in self.data}


class FakeExperiment:
    """Records each Qubex call; a label in ``drop`` is left out of every result."""

    readout_duration = 1024.0

    def __init__(self, drop: Iterable[str] = ()) -> None:
        self.calls: list[tuple[str, list[str], dict[str, Any]]] = []
        self.readout_amplitudes_seen: list[dict[str, float]] = []
        self.drop = set(drop)
        self.saves = 0
        self.calib_note = SimpleNamespace(save=self._save)
        self.params = SimpleNamespace(readout_amplitude={}, control_amplitude={})
        self.hpi_pulse = _Pulses("hpi")
        self.pi_pulse = _Pulses("pi")
        self.drag_hpi_pulse = _Pulses("drag_hpi")
        self.drag_pi_pulse = _Pulses("drag_pi")
        self.frequency_calls: list[dict[str, float]] = []
        self.raise_on_call: BaseException | None = None
        self.experiment_system = SimpleNamespace(
            quantum_system=SimpleNamespace(get_qubit=lambda _label: SimpleNamespace(frequency=5.0))
        )

    def _save(self) -> None:
        self.saves += 1

    def get_qubit_label(self, qid: int) -> str:
        return _label(qid)

    @contextmanager
    def modified_frequencies(self, frequencies: Mapping[str, float]) -> Generator[None]:
        self.frequency_calls.append(dict(frequencies))
        yield

    def _measure(self, name: str, targets: Iterable[str], **kwargs: Any) -> FakeResult:
        labels = list(targets)
        self.calls.append((name, labels, kwargs))
        self.readout_amplitudes_seen.append(dict(self.params.readout_amplitude))
        if self.raise_on_call is not None:
            raise self.raise_on_call
        return FakeResult(label for label in labels if label not in self.drop)

    def t1_experiment(self, *, targets: list[str], **kwargs: Any) -> FakeResult:
        return self._measure("t1_experiment", targets, **kwargs)

    def t2_experiment(self, targets: list[str], **kwargs: Any) -> FakeResult:
        return self._measure("t2_experiment", targets, **kwargs)

    def ramsey_experiment(self, *, targets: list[str], **kwargs: Any) -> FakeResult:
        return self._measure("ramsey_experiment", targets, **kwargs)

    def obtain_rabi_params(self, *, targets: list[str], **kwargs: Any) -> FakeResult:
        return self._measure("obtain_rabi_params", targets, **kwargs)

    def repeat_sequence(self, *, sequence: Mapping[str, Any], **kwargs: Any) -> FakeResult:
        return self._measure("repeat_sequence", list(sequence), sequence=dict(sequence), **kwargs)

    def _calibrate(self, name: str, targets: list[str], **kwargs: Any) -> FakeResult:
        return self._measure(name, targets, **kwargs)

    def calibrate_hpi_pulse(self, *, targets: list[str], **kwargs: Any) -> FakeResult:
        return self._calibrate("calibrate_hpi_pulse", targets, **kwargs)

    def calibrate_pi_pulse(self, *, targets: list[str], **kwargs: Any) -> FakeResult:
        return self._calibrate("calibrate_pi_pulse", targets, **kwargs)

    def calibrate_drag_hpi_pulse(self, *, targets: list[str], **kwargs: Any) -> dict[str, Any]:
        return _drag_result(self._calibrate("calibrate_drag_hpi_pulse", targets, **kwargs))

    def calibrate_drag_pi_pulse(self, *, targets: list[str], **kwargs: Any) -> dict[str, Any]:
        return _drag_result(self._calibrate("calibrate_drag_pi_pulse", targets, **kwargs))


def _drag_result(result: FakeResult) -> dict[str, Any]:
    entries = {label: {"r2": 0.99, "amplitude": 0.1} for label in result.data}
    return {"amplitude": entries, "beta": entries}


class _Pulse(str):
    __slots__ = ()

    def shifted(self, _phase: float) -> _Pulse:
        return self


class _Pulses(dict[str, _Pulse]):
    """Every qubit's calibrated pulse, except those of the labels in ``absent``."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name
        self.absent: set[str] = set()

    def __missing__(self, label: str) -> _Pulse:
        if label in self.absent:
            raise KeyError(label)
        return _Pulse(f"{self.name}:{label}")


class FakeBackend:
    def __init__(
        self,
        exp: FakeExperiment,
        mapping: MuxMapping | None = None,
        stored: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.exp = exp
        self.mapping = mapping or MuxMapping.legacy()
        self.config = {"project_id": "project", "chip_id": "chip"}
        self.stored = stored

    def get_instance(self) -> FakeExperiment:
        return self.exp

    def ensure_mux_mapping_compatible(self) -> MuxMapping:
        return self.mapping

    def get_qubit_calibration_data(self, qid: str) -> dict[str, Any]:
        return {} if self.stored is None else dict(self.stored.get(qid, {}))


def _any(value: object) -> Any:
    """A fake passed where Qubex code expects the real backend."""
    return value


def _value(name: str, spec: InputParameterSpec, qid: str) -> float:
    """A value inside ``spec``'s bounds that differs by qubit for amplitudes."""
    if name in ("readout_amplitude", "control_amplitude"):
        return 0.01 * (1 + int(qid))
    if "frequency" in name:
        return 5.0
    low = spec.greater_than if spec.greater_than is not None else spec.greater_than_or_equal
    high = spec.less_than if spec.less_than is not None else spec.less_than_or_equal
    if low is not None and high is not None:
        return (low + high) / 2
    if low is not None:
        return low + 1
    if high is not None:
        return high - 0.5
    return 0.9


def _stored(task_class: type[QubexTask], qids: Iterable[str]) -> dict[str, Any]:
    """Each qid's stored calibration, holding every input ``task_class`` declares."""
    stored: dict[str, Any] = {}
    for qid in qids:
        data: dict[str, Any] = {}
        for name, spec in task_class.input_spec.items():
            data[spec.parameter_name or name] = {
                "value": _value(name, spec, qid),
                "unit": spec.unit,
            }
        stored[qid] = data
    return stored


@pytest.fixture(autouse=True)
def restored_contexts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Record each restored context instead of writing the fake Qubex session."""
    restored: list[tuple[str, Any]] = []

    def prepare_run(self: QubexTask, _backend: Any, qid: str) -> None:
        restored.append((qid, self.input_parameters["readout_amplitude"].value))

    monkeypatch.setattr(QubexTask, "prepare_run", prepare_run)
    monkeypatch.setattr(QubexTask, "_restore_rabi_context", lambda *_args: None)
    return restored


def _backend(
    task_class: type[QubexTask],
    qids: Iterable[str] = QIDS,
    *,
    drop: Iterable[str] = (),
    mapping: MuxMapping | None = None,
) -> Any:
    return FakeBackend(FakeExperiment(drop), mapping, _stored(task_class, qids))


class TestPlanMuxSlotGroups:
    def test_each_group_holds_one_local_slot_of_every_mux(self) -> None:
        groups = plan_mux_slot_groups(_any(FakeBackend(FakeExperiment())), QIDS)

        assert groups == [["0", "4", "8"], ["1", "5", "9"], ["2", "6", "10"], ["3", "7", "11"]]

    def test_a_partial_mux_joins_only_the_groups_of_its_qubits(self) -> None:
        groups = plan_mux_slot_groups(_any(FakeBackend(FakeExperiment())), ["5", "0", "9", "3"])

        assert groups == [["0"], ["5", "9"], ["3"]]

    def test_a_qubit_outside_every_mux_runs_alone_after_the_muxes(self) -> None:
        mapping = MuxMapping.from_groups({0: ["0", "1", "2", "3"], 1: ["4", "5", "6", "7"]})

        groups = plan_mux_slot_groups(
            _any(FakeBackend(FakeExperiment(), mapping)), ["0", "99", "4", "5", "98"]
        )

        assert groups == [["0", "4"], ["5"], ["99"], ["98"]]

    def test_a_backend_without_a_mapping_check_uses_the_qubex_layout(self) -> None:
        backend = _any(SimpleNamespace())

        assert plan_mux_slot_groups(backend, ["0", "4", "1"]) == [["0", "4"], ["1"]]


class TestSplitAcquisitions:
    def test_a_group_over_the_cap_splits_into_even_ordered_parts(self) -> None:
        group = [str(qid) for qid in range(10)]

        assert split_acquisitions([group, ["x"]], 4) == [
            ["0", "1", "2", "3"],
            ["4", "5", "6"],
            ["7", "8", "9"],
            ["x"],
        ]

    def test_a_group_within_the_cap_stays_whole(self) -> None:
        assert split_acquisitions([["0", "4"], []], 16) == [["0", "4"]]

    @pytest.mark.parametrize("cap", [0, -1, True, 1.5])
    def test_a_cap_that_is_not_a_positive_integer_is_rejected(self, cap: Any) -> None:
        with pytest.raises(ValueError, match="max_targets"):
            split_acquisitions([["0"]], cap)


GROUP_TASKS: list[tuple[type[QubexTask], str]] = [
    (CheckT1, "t1_experiment"),
    (CheckRabi, "obtain_rabi_params"),
    (CheckHPIPulse, "repeat_sequence"),
    (CheckPIPulse, "repeat_sequence"),
    (CheckDRAGHPIPulse, "repeat_sequence"),
    (CheckDRAGPIPulse, "repeat_sequence"),
]
# Every task whose group measurement applies the qubits' readout amplitudes.
AMPLITUDE_TASKS: list[tuple[type[QubexTask], str]] = [
    *GROUP_TASKS,
    (CheckRamsey, "ramsey_experiment"),
]
# Amplitudes the session held before the batch: one batch qubit and one other label.
SESSION_READOUT_AMPLITUDES: dict[str, float] = {"Q00": 0.5, "Q99": 0.7}


def _stored_readout_amplitudes(labels: Iterable[str]) -> dict[str, Any]:
    return {label: pytest.approx(0.01 * (1 + int(label[1:]))) for label in labels}


EACH_QUBIT_TASKS: list[tuple[type[QubexTask], str]] = [
    (CreateHPIPulse, "calibrate_hpi_pulse"),
    (CreatePIPulse, "calibrate_pi_pulse"),
    (CreateDRAGHPIPulse, "calibrate_drag_hpi_pulse"),
    (CreateDRAGPIPulse, "calibrate_drag_pi_pulse"),
    (CheckT2Echo, "t2_experiment"),
]


def _ids(cases: list[tuple[type[QubexTask], str]]) -> list[str]:
    return [task_class.name for task_class, _ in cases]


class TestGroupMeasurement:
    @pytest.mark.parametrize(("task_class", "call"), GROUP_TASKS, ids=_ids(GROUP_TASKS))
    def test_each_group_is_one_qubex_call_over_its_muxes(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        groups = [["0", "4", "8"], ["1", "5", "9"], ["2", "6", "10"], ["3", "7", "11"]]
        backend = _backend(task_class)

        run_result = _runner(task_class()).run(backend, QIDS)

        assert [(name, labels) for name, labels, _ in backend.exp.calls] == [
            (call, [_label(qid) for qid in group]) for group in groups
        ]
        batch = run_result.raw_result
        assert isinstance(batch, QubitGroupResults)
        assert sorted(batch.results, key=int) == QIDS
        assert batch.errors == {}

    @pytest.mark.parametrize(("task_class", "call"), AMPLITUDE_TASKS, ids=_ids(AMPLITUDE_TASKS))
    def test_each_qubit_measures_with_its_own_stored_amplitude(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class)
        backend.exp.params.readout_amplitude.update(SESSION_READOUT_AMPLITUDES)

        _runner(task_class()).run(backend, QIDS)

        assert backend.exp.readout_amplitudes_seen == [
            {**SESSION_READOUT_AMPLITUDES, **_stored_readout_amplitudes(labels)}
            for _, labels, _ in backend.exp.calls
        ]
        assert backend.exp.params.readout_amplitude == SESSION_READOUT_AMPLITUDES

    @pytest.mark.parametrize(("task_class", "call"), AMPLITUDE_TASKS, ids=_ids(AMPLITUDE_TASKS))
    def test_a_failed_group_measurement_restores_the_session_amplitudes(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class)
        backend.exp.params.readout_amplitude.update(SESSION_READOUT_AMPLITUDES)
        backend.exp.raise_on_call = Quel3ExecutionOutcomeUnknown("trigger state unknown")

        with pytest.raises(Quel3HardwareStateError):
            _runner(task_class()).run(backend, QIDS)

        assert backend.exp.readout_amplitudes_seen[0] == {
            **SESSION_READOUT_AMPLITUDES,
            **_stored_readout_amplitudes(backend.exp.calls[0][1]),
        }
        assert backend.exp.params.readout_amplitude == SESSION_READOUT_AMPLITUDES

    def test_rabi_measures_every_group_target_simultaneously(self) -> None:
        backend = _backend(CheckRabi)

        CheckRabi().batch_runner.run(backend, ["0", "4", "8"])

        ((_, labels, kwargs),) = backend.exp.calls
        assert kwargs["simultaneous"] is True
        assert kwargs["store_params"] is False
        assert kwargs["amplitudes"] == {
            label: pytest.approx(0.01 * (1 + int(label[1:]))) for label in labels
        }
        assert set(kwargs["frequencies"]) == set(labels)

    def test_pulse_checks_repeat_each_qubits_own_pulse(self) -> None:
        backend = _backend(CheckDRAGPIPulse)

        CheckDRAGPIPulse().batch_runner.run(backend, ["0", "4"])

        ((_, _, kwargs),) = backend.exp.calls
        assert kwargs["sequence"] == {"Q00": "drag_pi:Q00", "Q04": "drag_pi:Q04"}

    def test_ramsey_measures_both_fringes_of_a_group_in_two_calls(self) -> None:
        backend = _backend(CheckRamsey)

        CheckRamsey().batch_runner.run(backend, ["0", "1", "4"])

        assert [
            (name, labels, kwargs["second_rotation_axis"])
            for name, labels, kwargs in (backend.exp.calls)
        ] == [
            ("ramsey_experiment", ["Q00", "Q04"], "Y"),
            ("ramsey_experiment", ["Q00", "Q04"], "X"),
            ("ramsey_experiment", ["Q01"], "Y"),
            ("ramsey_experiment", ["Q01"], "X"),
        ]

    def test_ramsey_applies_group_frequency_overrides_in_one_managed_change(self) -> None:
        backend = _backend(CheckRamsey)
        backend.exp.experiment_system = SimpleNamespace(
            quantum_system=SimpleNamespace(get_qubit=lambda _label: SimpleNamespace(frequency=4.0))
        )

        CheckRamsey().batch_runner.run(backend, ["0", "4"])

        assert backend.exp.frequency_calls == [{"Q00": 5.0, "Q04": 5.0}]

    @pytest.mark.parametrize("task_class", [CheckT1, CheckRamsey])
    def test_long_sweeps_cap_the_targets_of_one_call(self, task_class: type[QubexTask]) -> None:
        qids = [str(4 * mux) for mux in range(24)]
        backend = _backend(task_class, qids)

        _runner(task_class()).run(backend, qids)

        sizes = [len(labels) for _, labels, _ in backend.exp.calls]
        assert set(sizes) == {LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION}
        assert sum(sizes) == len(qids) * (2 if task_class is CheckRamsey else 1)

    def test_the_default_cap_splits_a_large_group(self) -> None:
        qids = [str(4 * mux) for mux in range(40)]
        backend = _backend(CheckHPIPulse, qids)

        CheckHPIPulse().batch_runner.run(backend, qids)

        assert [len(labels) for _, labels, _ in backend.exp.calls] == [14, 13, 13]

    def test_the_calibration_note_is_saved_once_per_batch(self) -> None:
        backend = _backend(CheckT1)

        CheckT1().batch_runner.run(backend, QIDS)

        assert backend.exp.saves == 1

    def test_a_batch_reports_each_qubits_r2(self) -> None:
        task, backend = CheckT1(), _backend(CheckT1)
        run_result = task.batch_runner.run(backend, ["0", "4"])

        for qid in ("0", "4"):
            assert _postprocess(task, backend, run_result, qid).quality_metrics == {"r2": 0.99}

    def test_a_pulse_check_reports_no_r2_as_its_run_does(self) -> None:
        task, backend = CheckHPIPulse(), _backend(CheckHPIPulse)
        run_result = task.batch_runner.run(backend, ["0", "4"])

        for qid in ("0", "4"):
            assert _postprocess(task, backend, run_result, qid).quality_metrics == {}

    @pytest.mark.parametrize("flag", [True, False, np.True_, np.False_], ids=repr)
    def test_a_ramsey_batch_never_reports_a_boolean_r2_as_a_perfect_fit(
        self, monkeypatch: pytest.MonkeyPatch, flag: Any
    ) -> None:
        # Q00's X fringe reports a bool and its Y fringe a low R²; Q04's X fringe a bool
        # and its Y fringe nothing. float(True) would have passed both as 1.0.
        task, backend = CheckRamsey(), _backend(CheckRamsey)
        original = backend.exp.ramsey_experiment

        def ramsey_experiment(**kwargs: Any) -> Any:
            result = original(**kwargs)
            for label, data in result.data.items():
                data.t2, data.ramsey_freq, data.data = 20_000.0, 0.0015, [0.0, 1.0]
                data.fit = Mock(side_effect=RuntimeError("no refit"))
                if kwargs["second_rotation_axis"] == "X":
                    data.r2, data.bare_freq = flag, 4.9985
                else:
                    data.r2, data.bare_freq = (0.1 if label == "Q00" else None), 4.9975
            return result

        backend.exp.ramsey_experiment = ramsey_experiment
        monkeypatch.setattr(CheckRamsey, "make_figure", lambda *_args: None)
        run_result = task.batch_runner.run(backend, ["0", "4"])

        selected_y = _postprocess(task, backend, run_result, "0")
        refused = _postprocess(task, backend, run_result, "4")

        assert selected_y.quality_metrics == {"r2": 0.1}
        assert selected_y.output_parameters["qubit_frequency"].value == pytest.approx(4.9975)
        assert refused.quality_metrics == {}
        assert refused.validation_error == "CheckRamsey R² value is not finite: nan"


class TestEachQubitMeasurement:
    @pytest.mark.parametrize(("task_class", "call"), EACH_QUBIT_TASKS, ids=_ids(EACH_QUBIT_TASKS))
    def test_each_qubit_runs_on_its_own_in_group_order(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class)
        task = task_class()

        run_result = _runner(task).run(backend, QIDS)

        order = ["0", "4", "8", "1", "5", "9", "2", "6", "10", "3", "7", "11"]
        assert [(name, labels) for name, labels, _ in backend.exp.calls] == [
            (call, [_label(qid)]) for qid in order
        ]
        results = run_result.raw_result.results
        assert {qid: task.fit_r2(backend, qid, results[qid]) for qid in order} == dict.fromkeys(
            order, 0.99
        )
        assert backend.exp.readout_amplitudes_seen == [
            {_label(qid): pytest.approx(0.01 * (1 + int(qid)))} for qid in order
        ]
        # Each run's session override is undone once its measurement ends.
        assert backend.exp.params.readout_amplitude == {}

    def test_a_qubit_whose_run_finds_no_fit_fails_alone(self) -> None:
        backend = _backend(CreateHPIPulse, drop={"Q04"})

        run_result = CreateHPIPulse().batch_runner.run(backend, ["0", "4", "8"])

        batch = run_result.raw_result
        assert sorted(batch.results) == ["0", "8"]
        assert "Q04" in batch.errors["4"]
        assert len(backend.exp.calls) == 3

    def test_a_qubit_whose_run_fails_its_checks_fails_alone(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def prepare_run(_self: QubexTask, _backend: Any, qid: str) -> None:
            if qid == "4":
                raise ValueError("no Rabi source task")

        monkeypatch.setattr(QubexTask, "prepare_run", prepare_run)
        backend = _backend(CreatePIPulse)

        batch = CreatePIPulse().batch_runner.run(backend, ["0", "4", "8"]).raw_result

        assert sorted(batch.results) == ["0", "8"]
        assert "no Rabi source task" in batch.errors["4"]
        assert [labels for _, labels, _ in backend.exp.calls] == [["Q00"], ["Q08"]]


class TestFailureIsolation:
    def test_a_qubit_qubex_left_out_fails_alone_without_raising(self) -> None:
        backend = _backend(CheckT1, drop={"Q04"})
        task = CheckT1()

        run_result = task.batch_runner.run(backend, QIDS)

        batch = run_result.raw_result
        assert "4" not in batch.results
        assert "no result for Q04" in batch.errors["4"]
        assert len(batch.results) == 11
        failed = _postprocess(task, backend, run_result, "4")
        assert failed.validation_error == batch.errors["4"]

    def test_rabi_without_a_qubits_rabi_params_fails_that_qubit(self) -> None:
        backend = _backend(CheckRabi)
        original = backend.exp.obtain_rabi_params

        def without_q04(**kwargs: Any) -> Any:
            result = original(**kwargs)
            result.rabi_params.pop("Q04", None)
            return result

        backend.exp.obtain_rabi_params = without_q04

        batch = CheckRabi().batch_runner.run(backend, ["0", "4"]).raw_result

        assert list(batch.results) == ["0"]
        assert "Q04" in batch.errors["4"]

    def test_ramsey_keeps_a_qubit_one_fringe_still_holds(self) -> None:
        backend = _backend(CheckRamsey)
        calls = 0
        original = backend.exp.ramsey_experiment

        def x_drops_q04(**kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            result = original(**kwargs)
            if calls == 2:
                result.data.pop("Q04")
            return result

        backend.exp.ramsey_experiment = x_drops_q04

        batch = CheckRamsey().batch_runner.run(backend, ["0", "4"]).raw_result

        assert sorted(batch.results) == ["0", "4"]

    def test_a_qubit_missing_a_stored_input_fails_alone(self) -> None:
        backend = _backend(CheckT1)
        assert backend.stored is not None
        del backend.stored["4"]

        run_result = CheckT1().batch_runner.run(backend, ["0", "4", "8"])

        batch = run_result.raw_result
        assert "inputs for Q04" in batch.errors["4"]
        assert [labels for _, labels, _ in backend.exp.calls] == [["Q00", "Q08"]]

    def test_a_qubit_whose_context_cannot_be_restored_fails_alone(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def prepare_run(_self: QubexTask, _backend: Any, qid: str) -> None:
            if qid == "4":
                raise ValueError("no hpi pulse")

        monkeypatch.setattr(QubexTask, "prepare_run", prepare_run)
        backend = _backend(CheckHPIPulse)

        batch = CheckHPIPulse().batch_runner.run(backend, ["0", "4", "8"]).raw_result

        assert "no hpi pulse" in batch.errors["4"]
        assert [labels for _, labels, _ in backend.exp.calls] == [["Q00", "Q08"]]

    def test_each_qubit_is_restored_with_its_own_inputs(
        self, restored_contexts: list[tuple[str, Any]]
    ) -> None:
        CheckT1().batch_runner.run(_backend(CheckT1), ["0", "4"])

        assert restored_contexts == [("0", pytest.approx(0.01)), ("4", pytest.approx(0.05))]

    def test_snapshot_inputs_the_task_runner_did_not_apply_per_qubit_are_refused(self) -> None:
        task = CheckT1()
        task.input_parameters_from_snapshot = True

        batch = task.batch_runner.run(_backend(CheckT1), ["0"]).raw_result

        assert "snapshot inputs were not applied" in batch.errors["0"]

    def test_an_unknown_hardware_outcome_ends_the_batch(self) -> None:
        backend = _backend(CheckT1)
        backend.exp.raise_on_call = Quel3ExecutionOutcomeUnknown("trigger state unknown")

        with pytest.raises(Quel3HardwareStateError) as raised:
            CheckT1().batch_runner.run(backend, QIDS)

        assert raised.value.abort_batch_retry is True
        assert len(backend.exp.calls) == 1

    def test_an_unknown_outcome_in_a_per_qubit_run_ends_the_batch(self) -> None:
        backend = _backend(CreateHPIPulse)
        backend.exp.raise_on_call = Quel3ExecutionOutcomeUnknown("trigger state unknown")

        with pytest.raises(Quel3HardwareStateError):
            CreateHPIPulse().batch_runner.run(backend, QIDS)

        assert len(backend.exp.calls) == 1


class TestCheckT1SharedMeasurement:
    """``CheckT1.run`` and its batch group measure through one ``_measure_t1``."""

    def test_single_and_batch_runs_share_one_measurement(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        measured: list[dict[str, float]] = []
        original = CheckT1._measure_t1

        def recording(task: CheckT1, backend: Any, amplitudes: dict[str, float]) -> Any:
            measured.append(dict(amplitudes))
            return original(task, backend, amplitudes)

        monkeypatch.setattr(CheckT1, "_measure_t1", recording)
        backend = _backend(CheckT1, ["0", "4"])
        single_task = CheckT1()
        single_task.resolve_inputs(backend, "4")

        single = single_task.run(backend, "4")
        batch_task = CheckT1()
        batched = batch_task.batch_runner.run(backend, ["0", "4"])

        assert measured == [
            {"Q04": pytest.approx(0.05)},
            {"Q00": pytest.approx(0.01), "Q04": pytest.approx(0.05)},
        ]
        assert [(name, labels) for name, labels, _ in backend.exp.calls] == [
            ("t1_experiment", ["Q04"]),
            ("t1_experiment", ["Q00", "Q04"]),
        ]
        single_kwargs, batch_kwargs = (kwargs for _, _, kwargs in backend.exp.calls)
        assert repr(single_kwargs) == repr(batch_kwargs)
        assert backend.exp.params.readout_amplitude == {}
        single_post = single_task.postprocess(backend, "4", single)
        batch_post = _postprocess(batch_task, backend, batched, "4")
        assert batch_post.validation_error is single_post.validation_error is None
        assert batch_post.quality_metrics == single_post.quality_metrics == {"r2": 0.99}
        assert {name: (p.value, p.error) for name, p in batch_post.output_parameters.items()} == {
            name: (p.value, p.error) for name, p in single_post.output_parameters.items()
        }


class TestPostprocessParity:
    @pytest.mark.parametrize("task_class", [CheckT1, CheckHPIPulse, CreateHPIPulse])
    def test_a_batch_qubit_postprocesses_as_its_single_run(
        self, task_class: type[QubexTask]
    ) -> None:
        backend = _backend(task_class, ["0", "4"])
        single_task = task_class()
        single_task.resolve_inputs(backend, "4")
        single = single_task.postprocess(backend, "4", single_task.run(backend, "4"))
        batch_task = task_class()

        batched = _postprocess(
            batch_task, backend, _runner(batch_task).run(backend, ["0", "4"]), "4"
        )

        assert batched.validation_error == single.validation_error
        assert {name: param.value for name, param in batched.output_parameters.items()} == {
            name: param.value for name, param in single.output_parameters.items()
        }

    def test_a_missing_key_in_postprocess_fails_only_that_qubit(self) -> None:
        backend = _backend(CheckT1)
        task = CheckT1()
        run_result = task.batch_runner.run(backend, ["0", "4"])
        del run_result.raw_result.results["4"].data["Q04"]

        failed = _postprocess(task, backend, run_result, "4")

        assert failed.validation_error is not None
        assert "Q04" in failed.validation_error

    def test_a_single_run_passes_through_the_postprocess(self) -> None:
        backend = _backend(CheckT1, ["0"])
        task = CheckT1()
        task.resolve_inputs(backend, "0")

        run_result = RunResult(raw_result=FakeResult(["Q00"]))

        result = task.postprocess(backend, "0", run_result)

        assert task.batch_runner.postprocess(backend, "0", run_result) is None
        assert result.output_parameters["t1"].value == pytest.approx(20.0)


class TestBatchRawData:
    def test_each_qubit_keeps_only_its_own_part_of_a_group_result(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(one_qubit, "extract_qubex_raw_data", lambda value: [value])
        backend = _backend(CheckT1)
        task = CheckT1()
        run_result = task.batch_runner.run(backend, ["0", "4"])

        raw = task.batch_runner.extract_raw_data(backend, ["0", "4", "8"], run_result)
        assert raw is not None

        assert [data.label for (data,) in (raw["0"], raw["4"])] == ["Q00", "Q04"]
        assert raw["8"] == []

    def test_a_label_view_drops_other_targets_entries(self) -> None:
        labels = frozenset({"Q00", "Q04"})
        value = {"amplitude": {"Q00": 1, "Q04": 2}, "other": {"Q04": 3}, "meta": [1]}

        assert label_view(value, "Q00", labels) == {
            "amplitude": 1,
            "other": None,
            "meta": [1],
        }


def test_no_task_declares_a_simultaneous_count_run_parameter() -> None:
    for task_class, _ in [*GROUP_TASKS, *EACH_QUBIT_TASKS]:
        assert not any("simultaneous" in name for name in task_class.run_spec)


class CoarseReadoutExperiment(FakeExperiment):
    """Adds the Qubex context the readout grid sweep reads and writes."""

    def __init__(self, drop: Iterable[str] = ()) -> None:
        super().__init__(drop)
        self.rabi_calls: list[dict[str, Any]] = []
        labels = [_label(qid) for qid in range(12)]
        self.params.readout_amplitude = dict.fromkeys(labels, 0.5)
        self.params.control_amplitude = dict.fromkeys(labels, 0.5)
        self.ctx = SimpleNamespace(
            params=self.params,
            resonators={
                label: SimpleNamespace(label=f"R{label[1:]}", frequency=6.0) for label in labels
            },
            resolve_qubit_label=lambda label: label,
        )
        self.experiment_system = SimpleNamespace(
            control_params=SimpleNamespace(
                get_readout_amplitude=lambda _label: 0.5,
                get_control_amplitude=lambda _label: 0.5,
            ),
            quantum_system=SimpleNamespace(get_qubit=lambda _label: SimpleNamespace(frequency=5.0)),
        )

    def rabi_experiment(self, **kwargs: Any) -> SimpleNamespace:
        self.rabi_calls.append(
            {**kwargs, "readout_amplitude": dict(self.ctx.params.readout_amplitude)}
        )
        # The response grows with readout amplitude and frequency, so the grid's
        # highest point is each qubit's optimum.
        data = {
            label: SimpleNamespace(
                data=[
                    0,
                    1j
                    * self.ctx.params.readout_amplitude[label]
                    * kwargs["frequencies"][self.ctx.resonators[label].label],
                ]
            )
            for label in kwargs["amplitudes"]
            if label not in self.drop
        }
        rabi_params = {label: SimpleNamespace(r2=0.99) for label in data}
        return SimpleNamespace(data=data, rabi_params=rabi_params)


class TestCoarseReadoutBatch:
    def _run(self, drop: Iterable[str] = ()) -> tuple[Any, Any, RunResult]:
        task = CheckCoarseReadoutParams(
            {
                "run": {
                    "readout_duration": 1024.0,
                    "detuning_range": {"value": [-0.01, 0.01, 2], "value_type": "np.linspace"},
                    "readout_amplitude_ratio_range": {
                        "value": [0.5, 1.0, 2],
                        "value_type": "np.linspace",
                    },
                }
            }
        )
        stored = _stored(CheckCoarseReadoutParams, ["0", "4"])
        stored["4"]["readout_frequency"]["value"] = 7.0
        backend: Any = FakeBackend(CoarseReadoutExperiment(drop), stored=stored)
        return task, backend, task.batch_runner.run(backend, ["0", "4"])

    def test_each_grid_point_is_one_rabi_run_of_every_group_qubit(self) -> None:
        _, backend, _ = self._run()
        exp = backend.exp
        assert isinstance(exp, CoarseReadoutExperiment)

        assert len(exp.rabi_calls) == 4
        assert [sorted(call["amplitudes"]) for call in exp.rabi_calls] == [["Q00", "Q04"]] * 4
        assert exp.rabi_calls[0]["frequencies"] == {
            "R00": pytest.approx(4.99),
            "R04": pytest.approx(6.99),
        }
        assert exp.rabi_calls[0]["readout_amplitude"]["Q04"] == pytest.approx(0.025)
        assert exp.rabi_calls[-1]["readout_amplitude"]["Q04"] == pytest.approx(0.05)
        assert exp.params.readout_amplitude["Q04"] == 0.5

    def test_each_qubit_selects_its_own_readout_point(self) -> None:
        task, backend, run_result = self._run()

        for qid, frequency in (("0", 5.01), ("4", 7.01)):
            result = _postprocess(task, backend, run_result, qid)
            assert result.validation_error is None
            assert result.quality_metrics == {"r2": 0.99}
            outputs = result.output_parameters
            assert outputs["readout_frequency"].value == pytest.approx(frequency)
            assert outputs["readout_amplitude"].value == pytest.approx(0.01 * (1 + int(qid)))

    def test_a_qubit_left_out_of_every_rabi_run_fails_alone(self) -> None:
        task, backend, run_result = self._run(drop={"Q04"})

        assert _postprocess(task, backend, run_result, "0").validation_error is None
        assert _postprocess(task, backend, run_result, "4").validation_error is not None


class CancelledRun(Exception):
    """Named like ``prefect.exceptions.CancelledRun``, which is matched by name."""


class ExternalSignal(BaseException):
    """Named like ``prefect.exceptions.ExternalSignal``, which is matched by name."""


class TerminationSignal(ExternalSignal):
    """Named like Prefect's ``TerminationSignal``, raised in a flow on SIGTERM."""


def _raised_while(error: BaseException, during: BaseException) -> BaseException:
    error.__context__ = during
    return error


def _raised_from(error: BaseException, cause: BaseException) -> BaseException:
    error.__cause__ = cause
    return error


# Ordinary error types a batch would turn into one qubit's failure, wrapping an
# error that must end the batch instead.
WRAPPED_ENDING_ERRORS = [
    pytest.param(
        lambda: _raised_while(ValueError("cleanup"), asyncio.CancelledError()),
        id="value-error-during-asyncio-cancel",
    ),
    pytest.param(
        lambda: _raised_from(KeyError("Q00"), concurrent.futures.CancelledError()),
        id="key-error-from-futures-cancel",
    ),
    pytest.param(
        lambda: _raised_from(IndexError("cleanup"), CancelledRun("cancelled")),
        id="index-error-from-prefect-cancel",
    ),
    pytest.param(
        lambda: _raised_while(ValueError("cleanup"), Quel3PortRestoreError("port unknown")),
        id="value-error-during-port-restore-failure",
    ),
    pytest.param(
        lambda: _raised_from(ValueError("cleanup"), Quel3ExecutionOutcomeUnknown("lost")),
        id="value-error-from-unknown-outcome",
    ),
    pytest.param(
        lambda: _raised_while(ValueError("cleanup"), TerminationSignal(15)),
        id="value-error-during-termination-signal",
    ),
    pytest.param(
        lambda: _raised_while(
            ValueError("cleanup"), BaseExceptionGroup("stop", [TerminationSignal(15)])
        ),
        id="value-error-during-grouped-termination-signal",
    ),
]


class TestErrorsThatEndTheBatch:
    @pytest.mark.parametrize("make_error", WRAPPED_ENDING_ERRORS)
    @pytest.mark.parametrize("task_class", [CheckT1, CreateHPIPulse], ids=["group", "each"])
    def test_a_wrapped_cancellation_or_hardware_error_is_never_a_qubit_failure(
        self, task_class: type[QubexTask], make_error: Any
    ) -> None:
        backend = _backend(task_class)
        error = make_error()
        backend.exp.raise_on_call = error

        # The guard turns an unknown outcome into a hardware state error; every
        # other wrapped error propagates as raised.
        with pytest.raises((type(error), Quel3HardwareStateError)) as raised:
            _runner(task_class()).run(backend, QIDS)

        assert raised.value is error or raised.value.__cause__ is error
        assert len(backend.exp.calls) == 1

    @pytest.mark.parametrize("make_error", WRAPPED_ENDING_ERRORS)
    def test_a_wrapped_ending_error_while_restoring_a_context_ends_the_batch(
        self, monkeypatch: pytest.MonkeyPatch, make_error: Any
    ) -> None:
        error = make_error()

        def prepare_run(_self: QubexTask, _backend: Any, qid: str) -> None:
            if qid == "4":
                raise error

        monkeypatch.setattr(QubexTask, "prepare_run", prepare_run)
        backend = _backend(CheckT1)

        with pytest.raises(type(error)):
            CheckT1().batch_runner.run(backend, QIDS)

        assert backend.exp.calls == []

    @pytest.mark.parametrize("make_error", WRAPPED_ENDING_ERRORS)
    def test_a_wrapped_ending_error_in_postprocess_propagates(
        self, make_error: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = _backend(CheckT1, ["0"])
        task = CheckT1()
        run_result = task.batch_runner.run(backend, ["0"])
        error = make_error()

        def failing(*_args: Any) -> Any:
            raise error

        monkeypatch.setattr(task, "postprocess", failing)
        with pytest.raises(type(error)):
            task.batch_runner.postprocess(backend, "0", run_result)


class AliasController:
    """A QuEL-3 controller cache of instrument specs."""

    def __init__(self, *aliases: str) -> None:
        self.instruments = tuple(SimpleNamespace(alias=alias) for alias in aliases)

    def get_instrument_configuration(self) -> SimpleNamespace:
        return SimpleNamespace(instruments=self.instruments)


class TestNativeRestoreFailures:
    @pytest.mark.parametrize("task_class", [CheckT1, CreateHPIPulse], ids=["group", "each"])
    def test_a_failure_that_lost_deployed_instruments_ends_the_batch(
        self, task_class: type[QubexTask]
    ) -> None:
        # A Qubex routine changed frequencies itself; redeploying the originals on
        # exit failed with an unprefixed controller error and emptied the cache.
        backend = _backend(task_class)
        controller = AliasController("RQ00", "RQ04")
        backend.exp.system_manager = SimpleNamespace(
            backend_kind="quel3", backend_controller=controller
        )
        measure = backend.exp._measure

        def losing_instruments(name: str, targets: Iterable[str], **kwargs: Any) -> FakeResult:
            measure(name, targets, **kwargs)
            controller.instruments = ()
            raise RuntimeError("QuEL-3 quelware append request failed without retry")

        backend.exp._measure = losing_instruments

        with pytest.raises(Quel3PortRestoreError) as raised:
            _runner(task_class()).run(backend, QIDS)

        assert raised.value.abort_batch_retry is True
        assert len(backend.exp.calls) == 1


class TestPrerequisitesBeforeAcquisition:
    def test_a_later_groups_missing_pulse_fails_before_any_measurement(self) -> None:
        backend = _backend(CheckHPIPulse, ["0", "1", "4", "5"])
        backend.exp.hpi_pulse.absent.add("Q05")

        batch = CheckHPIPulse().batch_runner.run(backend, ["0", "1", "4", "5"]).raw_result

        assert [labels for _, labels, _ in backend.exp.calls] == [["Q00", "Q04"], ["Q01"]]
        assert "no calibrated hpi_pulse for Q05" in batch.errors["5"]
        assert sorted(batch.results) == ["0", "1", "4"]

    def test_every_qubit_is_checked_before_the_first_group_is_measured(
        self, restored_contexts: list[tuple[str, Any]]
    ) -> None:
        backend = _backend(CheckT1, ["0", "1", "4", "5"])
        measured_after: list[int] = []
        measure = backend.exp._measure

        def recording(name: str, targets: Iterable[str], **kwargs: Any) -> Any:
            measured_after.append(len(restored_contexts))
            return measure(name, targets, **kwargs)

        backend.exp._measure = recording

        CheckT1().batch_runner.run(backend, ["0", "1", "4", "5"])

        assert measured_after == [4, 4]


class TestGroupDataFailures:
    def _failing_on(
        self, backend: Any, error: Exception, when: Callable[[list[str]], bool]
    ) -> None:
        measure = backend.exp._measure

        def failing(name: str, targets: Iterable[str], **kwargs: Any) -> Any:
            labels = list(targets)
            result = measure(name, labels, **kwargs)
            if when(labels):
                raise error
            return result

        backend.exp._measure = failing

    def test_a_qubit_qubex_got_no_data_for_fails_and_its_group_is_measured_without_it(
        self,
    ) -> None:
        backend = _backend(CheckT1, ["0", "1", "4", "5", "8"])
        self._failing_on(backend, KeyError("Q05"), lambda labels: "Q05" in labels)

        run_result = CheckT1().batch_runner.run(backend, ["0", "1", "4", "5", "8"])

        assert [labels for _, labels, _ in backend.exp.calls] == [
            ["Q00", "Q04", "Q08"],
            ["Q01", "Q05"],
            ["Q01"],
        ]
        batch = run_result.raw_result
        assert sorted(batch.results) == ["0", "1", "4", "8"]
        assert "KeyError('Q05')" in batch.errors["5"]

    @pytest.mark.parametrize(
        "error", [ValueError("bad fit input"), KeyError("R01"), IndexError("shots")]
    )
    def test_a_group_whose_call_failed_on_its_data_fails_without_replaying_others(
        self, error: Exception
    ) -> None:
        backend = _backend(CheckT1, ["0", "1", "4", "5"])
        self._failing_on(backend, error, lambda labels: "Q01" in labels)

        batch = CheckT1().batch_runner.run(backend, ["0", "1", "4", "5"]).raw_result

        assert [labels for _, labels, _ in backend.exp.calls] == [["Q00", "Q04"], ["Q01", "Q05"]]
        assert sorted(batch.results) == ["0", "4"]
        assert set(batch.errors) == {"1", "5"}


class TestBatchInputs:
    def test_each_qubits_resolved_inputs_are_offered_for_its_record(self) -> None:
        backend = _backend(CheckT1, ["0", "4"])
        task = CheckT1()

        for qid in ["0", "4"]:
            task.batch_runner.resolve_inputs(backend, qid)

        recorded = {qid: task.batch_runner.input_parameters(qid) for qid in ["0", "4"]}
        for qid, inputs in recorded.items():
            assert inputs is not None
            assert set(inputs) == set(CheckT1.input_spec)
            assert inputs["readout_amplitude"].value == pytest.approx(0.01 * (1 + int(qid)))

    def test_a_qubit_whose_inputs_cannot_be_resolved_has_none_to_record_and_fails(
        self,
    ) -> None:
        backend = _backend(CheckT1, ["0", "4"])
        assert backend.stored is not None
        del backend.stored["4"]
        task = CheckT1()

        for qid in ["0", "4"]:
            task.batch_runner.resolve_inputs(backend, qid)
        batch = task.batch_runner.run(backend, ["0", "4"]).raw_result

        assert task.batch_runner.input_parameters("4") is None
        assert "inputs for Q04" in batch.errors["4"]
        assert sorted(batch.results) == ["0"]

    def test_a_re_execution_replays_each_qubits_snapshot_inputs(
        self, restored_contexts: list[tuple[str, Any]]
    ) -> None:
        # The task runner applies each qid's snapshot, then prepares that qid.
        backend = FakeBackend(FakeExperiment(), stored=None)
        snapshots = {
            qid: {name: spec.create_model() for name, spec in CheckT1.input_spec.items()}
            for qid in ["0", "4"]
        }
        for qid, inputs in snapshots.items():
            for name, spec in CheckT1.input_spec.items():
                inputs[name].value = _value(name, spec, qid) + (
                    0.5 if name == "readout_amplitude" else 0.0
                )
        task = CheckT1()
        task.input_parameters_from_snapshot = True

        for qid in ["0", "4"]:
            task.input_parameters = snapshots[qid]
            task.batch_runner.resolve_inputs(_any(backend), qid)
        batch = task.batch_runner.run(_any(backend), ["0", "4"]).raw_result

        assert sorted(batch.results) == ["0", "4"]
        assert restored_contexts == [("0", pytest.approx(0.51)), ("4", pytest.approx(0.55))]


def test_a_group_is_retried_at_most_once_without_the_qubits_qubex_lacked() -> None:
    backend = _backend(CheckT1, ["0", "4", "8"])
    measure = backend.exp._measure

    def lacking_the_last(name: str, targets: Iterable[str], **kwargs: Any) -> Any:
        labels = list(targets)
        measure(name, labels, **kwargs)
        raise KeyError(labels[-1])

    backend.exp._measure = lacking_the_last

    batch = CheckT1().batch_runner.run(backend, ["0", "4", "8"]).raw_result

    assert [labels for _, labels, _ in backend.exp.calls] == [
        ["Q00", "Q04", "Q08"],
        ["Q00", "Q04"],
    ]
    assert batch.results == {}
    assert "KeyError('Q08')" in batch.errors["8"]
    assert "KeyError('Q04')" in batch.errors["0"]
    assert "KeyError('Q04')" in batch.errors["4"]


def _replay_with_shots(task: QubexTask, backend: Any, shots: dict[str, int]) -> None:
    """Prepare each qid as the task runner does after applying its own snapshot."""
    shared = task.run_parameters
    for qid, count in shots.items():
        task.run_parameters = {name: model.model_copy(deep=True) for name, model in shared.items()}
        task.run_parameters["shots"].value = count
        _runner(task).resolve_inputs(backend, qid)
        task.resolve_run_parameters(backend, qid)
        _runner(task).record_run_parameters(qid)


class TestPerQubitRunParameters:
    def test_a_group_is_measured_in_parts_that_share_their_recorded_run_parameters(
        self,
    ) -> None:
        backend = _backend(CheckT1, ["0", "4", "8"])
        task = CheckT1()
        _replay_with_shots(task, backend, {"0": 64, "4": 2048, "8": 64})

        batch = task.batch_runner.run(backend, ["0", "4", "8"]).raw_result

        assert [(labels, kwargs["n_shots"]) for _, labels, kwargs in backend.exp.calls] == [
            (["Q00", "Q08"], 64),
            (["Q04"], 2048),
        ]
        assert sorted(batch.results) == ["0", "4", "8"]

    def test_a_qubit_measured_on_its_own_uses_its_own_run_parameters(self) -> None:
        backend = _backend(CreateHPIPulse, ["0", "4"])
        task = CreateHPIPulse()
        _replay_with_shots(task, backend, {"0": 64, "4": 2048})

        task.batch_runner.run(backend, ["0", "4"])

        assert [kwargs["n_shots"] for _, _, kwargs in backend.exp.calls] == [64, 2048]

    def test_identical_run_parameters_keep_one_call_per_group(self) -> None:
        backend = _backend(CheckT1, ["0", "4"])
        task = CheckT1()
        _replay_with_shots(task, backend, {"0": 512, "4": 512})

        task.batch_runner.run(backend, ["0", "4"])

        assert [(labels, kwargs["n_shots"]) for _, labels, kwargs in backend.exp.calls] == [
            (["Q00", "Q04"], 512)
        ]


class TestCalibrationNoteSaveFailures:
    def _failing_note(self, backend: Any) -> None:
        def disk_full() -> None:
            raise OSError(28, "No space left on device")

        backend.exp.calib_note.save = disk_full

    @pytest.mark.parametrize("task_class", [CheckT1, CreateHPIPulse], ids=["group", "each"])
    def test_a_note_that_cannot_be_written_after_measuring_is_never_retried(
        self, task_class: type[QubexTask]
    ) -> None:
        backend = _backend(task_class, ["0", "4"])
        self._failing_note(backend)

        with pytest.raises(CalibrationNoteSaveError) as raised:
            _runner(task_class()).run(backend, ["0", "4"])

        assert aborts_batch_retry(raised.value)
        assert isinstance(raised.value.__cause__, OSError)
        # The group call, or the first qubit's own run, measured exactly once.
        assert len(backend.exp.calls) == 1

    @pytest.mark.parametrize("task_class", [CheckT1, CreateHPIPulse], ids=["group", "each"])
    def test_the_cross_mux_runner_does_not_measure_again(self, task_class: type[QubexTask]) -> None:
        backend = _backend(task_class, ["0", "4"])
        self._failing_note(backend)
        plan = StepCalls(step_id="qa", calls=normalize_calls([TaskCall(name=task_class.name)]))
        attempts: list[list[str]] = []

        def execute_task_batch(_name: str, qids: list[str], **_kwargs: Any) -> Any:
            attempts.append(list(qids))
            _runner(task_class()).run(backend, qids)
            return {qid: {"status": "success"} for qid in qids}

        with pytest.raises(CalibrationNoteSaveError):
            _run_cross_mux_qubit_batch_call(
                _any(SimpleNamespace(execute_task_batch=execute_task_batch)),
                plan.calls[0],
                [["0"], ["4"]],
                plan,
                MagicMock(),
            )

        assert attempts == [["0", "4"]]
        assert len(backend.exp.calls) == 1

    def _rabi_saving_in_postprocess(self, monkeypatch: pytest.MonkeyPatch, qids: list[str]) -> Any:
        """A ``CheckRabi`` backend whose fits pass, so postprocess reaches its note save."""
        monkeypatch.setattr(
            check_rabi, "_rabi_validation_error", lambda _task, _result, _label: None
        )
        backend = _backend(CheckRabi, qids)
        backend.exp.ctx = SimpleNamespace(store_rabi_params=lambda _params: None)
        self._failing_note(backend)
        return backend

    def test_rabi_postprocess_of_a_batch_never_retries_a_failed_write(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = self._rabi_saving_in_postprocess(monkeypatch, ["0", "4"])
        plan = StepCalls(step_id="qa", calls=normalize_calls([TaskCall(name=CheckRabi.name)]))
        attempts: list[list[str]] = []
        raised: list[BaseException] = []

        def execute_task_batch(_name: str, qids: list[str], **_kwargs: Any) -> Any:
            attempts.append(list(qids))
            task = CheckRabi()
            run_result = task.batch_runner.run(backend, qids)
            try:
                for qid in qids:
                    _postprocess(task, backend, run_result, qid)
            except BaseException as error:
                raised.append(error)
                raise
            return {qid: {"status": "success"} for qid in qids}

        with pytest.raises(CalibrationNoteSaveError):
            _run_cross_mux_qubit_batch_call(
                _any(SimpleNamespace(execute_task_batch=execute_task_batch)),
                plan.calls[0],
                [["0"], ["4"]],
                plan,
                MagicMock(),
            )

        assert attempts == [["0", "4"]]
        assert len(backend.exp.calls) == 1
        assert len(raised) == 1
        assert aborts_batch_retry(raised[0])
        assert isinstance(raised[0].__cause__, OSError)

    def test_rabi_postprocess_of_a_single_run_keeps_the_write_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = self._rabi_saving_in_postprocess(monkeypatch, ["0"])
        task = CheckRabi()
        run_result = RunResult(raw_result=FakeResult(["Q00"]))

        with pytest.raises(OSError, match="No space left") as raised:
            task.postprocess(backend, "0", run_result)

        assert not isinstance(raised.value, CalibrationNoteSaveError)
        assert not in_measured_batch(task)

    def test_a_single_run_keeps_the_write_error(self) -> None:
        backend = _backend(CreateHPIPulse, ["0"])
        self._failing_note(backend)
        task = CreateHPIPulse()
        task.resolve_inputs(backend, "0")

        with pytest.raises(OSError, match="No space left"):
            task.run(backend, "0")
