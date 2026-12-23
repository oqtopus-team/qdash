"""Multi-MUX batch execution of the readout, classification and benchmarking tasks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import numpy as np
import plotly.graph_objects as go
import pytest
from qubex.experiment.models.result import Result

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import BaseTask, inputs
from qdash_qubex import params
from qdash_qubex.tasks._multiplexed.one_qubit import (
    LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
    OneQubitBatchRunner,
)
from qdash_qubex.tasks._runtime.quel3_workarounds import Quel3HardwareStateError
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.benchmark.randomized_benchmarking import RandomizedBenchmarking
from qdash_qubex.tasks.benchmark.x90_interleaved_randomized_benchmarking import (
    X90InterleavedRandomizedBenchmarking,
)
from qdash_qubex.tasks.measurement import readout_classification
from qdash_qubex.tasks.measurement.readout_classification import (
    ReadoutClassification,
    state_data,
)
from qdash_qubex.tasks.one_qubit_coarse.check_optimal_readout_amplitude import (
    CheckOptimalReadoutAmplitude,
)
from qdash_qubex.tasks.one_qubit_coarse.check_optimal_readout_frequency import (
    CheckOptimalReadoutFrequency,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.plugin_sdk import InputParameterSpec, PostProcessResult, RunResult

QIDS = [str(qid) for qid in range(12)]
GROUPS = [["0", "4", "8"], ["1", "5", "9"], ["2", "6", "10"], ["3", "7", "11"]]


def _runner(task: BaseTask) -> OneQubitBatchRunner:
    """``task``'s one-qubit batch runner, which every task under test here has."""
    runner = task.batch_runner
    assert isinstance(runner, OneQubitBatchRunner)
    return runner


def _postprocess(
    task: BaseTask, backend: Any, run_result: RunResult, qid: str
) -> PostProcessResult:
    """Postprocess batch qid ``qid`` as the executor does, through ``task``'s runner."""
    result = _runner(task).postprocess(backend, "exec", run_result, qid)
    assert result is not None
    return result


class Quel3ExecutionOutcomeUnknown(RuntimeError):
    """Stands in for Qubex's error when a QuEL-3 trigger may or may not have run."""


def _label(qid: str | int) -> str:
    return f"Q{int(qid):02d}"


class FakeClassifier:
    """A two-state classifier that splits the IQ plane at Re = 0.5."""

    centers: dict[int, complex] = {0: 0j, 1: 1 + 0j}  # noqa: RUF012  # read-only fixture

    def predict(self, points: Any) -> Any:
        return (np.real(points) > 0.5).astype(int)

    def save(self, path: Path) -> None:
        path.write_bytes(b"classifier")


class FakeExperiment:
    """Records each Qubex call; a label in ``drop`` is left out of every result."""

    readout_duration = 1024.0
    chip_id = "stub"
    classifier_dir = "/classifiers"

    def __init__(self, drop: Iterable[str] = (), *, simultaneous_shape: bool = True) -> None:
        self.calls: list[tuple[str, list[str], dict[str, Any]]] = []
        self.drop = set(drop)
        self.simultaneous_shape = simultaneous_shape
        self.saves = 0
        self.calib_note = SimpleNamespace(save=self._save)
        self.params = SimpleNamespace(readout_amplitude={}, control_amplitude={})
        self.readout_amplitudes_seen: list[dict[str, float]] = []
        self.drag_hpi_pulse: dict[str, str] = {
            _label(qid): f"x90:{_label(qid)}" for qid in range(64)
        }
        self.raise_on_call: BaseException | None = None
        self.fail_target: str | None = None
        self.experiment_system = SimpleNamespace(
            quantum_system=SimpleNamespace(get_qubit=lambda _label: SimpleNamespace(frequency=5.0))
        )

    def _save(self) -> None:
        self.saves += 1

    def get_qubit_label(self, qid: int) -> str:
        return _label(qid)

    def _record(self, name: str, targets: Iterable[str], **kwargs: Any) -> list[str]:
        labels = list(targets)
        self.calls.append((name, labels, kwargs))
        self.readout_amplitudes_seen.append(dict(self.params.readout_amplitude))
        if self.raise_on_call is not None:
            raise self.raise_on_call
        if self.fail_target in labels:
            raise ValueError(f"fit failed for {self.fail_target}")
        return [label for label in labels if label not in self.drop]

    def find_optimal_readout_amplitude(self, *, target: str, **kwargs: Any) -> Result:
        self._record("find_optimal_readout_amplitude", [target], **kwargs)
        figures = {
            "readout_fidelity": go.Figure(),
            f"{target}_prepared_0": go.Figure(),
            f"{target}_prepared_1": go.Figure(),
        }
        return Result(data={"optimal_amplitude": 0.1 + int(target[1:]) / 100}, figures=figures)

    def find_optimal_readout_frequency(self, *, target: str, **kwargs: Any) -> Any:
        self._record("find_optimal_readout_frequency", [target], **kwargs)
        # A plain payload: the task reads the figure from ``data["fig"]``.
        data = {"optimal_frequency": 6.0 + int(target[1:]) / 100, "fig": go.Figure()}
        return SimpleNamespace(data=data)

    def build_classifier(self, *, targets: Any, **kwargs: Any) -> Result:
        labels = self._record(
            "build_classifier", [targets] if isinstance(targets, str) else targets, **kwargs
        )
        states = {label: {0: np.array([0.1, 0.2]), 1: np.array([0.8, 0.9])} for label in labels}
        data = (
            states
            if self.simultaneous_shape
            else {label: {label: entry} for label, entry in states.items()}
        )
        figures = {}
        for label in labels:
            figures[f"{label}_prepared_0"] = go.Figure()
            figures[f"{label}_prepared_1"] = go.Figure()
        return Result(
            data={
                "readout_fidelities": {label: [0.98, 0.96] for label in labels},
                "average_readout_fidelity": dict.fromkeys(labels, 0.97),
                "data": data,
                "classifiers": {label: FakeClassifier() for label in labels},
            },
            figures=figures,
        )

    def randomized_benchmarking(self, *, targets: Any, **kwargs: Any) -> Result:
        labels = self._record(
            "randomized_benchmarking", [targets] if isinstance(targets, str) else targets, **kwargs
        )
        return Result(
            data={
                label: {
                    "avg_gate_fidelity": 0.999,
                    "avg_gate_fidelity_err": 0.0001,
                    "depolarizing_rate": 0.002,
                    "r2": 0.98,
                    "fig": go.Figure(),
                }
                for label in labels
            }
        )

    def interleaved_randomized_benchmarking(self, *, targets: Any, **kwargs: Any) -> Result:
        labels = self._record(
            "interleaved_randomized_benchmarking",
            [targets] if isinstance(targets, str) else targets,
            **kwargs,
        )
        return Result(
            data={
                label: {
                    "gate_fidelity": 0.9995,
                    "gate_fidelity_err": 0.0001,
                    "rb_fit_result": {"depolarizing_rate": 0.001, "r2": 0.97},
                    "fig": go.Figure(),
                }
                for label in labels
            }
        )


class FakeBackend:
    def __init__(self, exp: FakeExperiment, stored: dict[str, dict[str, Any]]) -> None:
        self.exp = exp
        self.stored = stored
        self.config = {"project_id": "project", "chip_id": "chip"}

    def get_instance(self) -> FakeExperiment:
        return self.exp

    def ensure_mux_mapping_compatible(self) -> MuxMapping:
        return MuxMapping.legacy()

    def get_qubit_calibration_data(self, qid: str) -> dict[str, Any]:
        return dict(self.stored.get(qid, {}))


def _value(name: str, spec: InputParameterSpec, qid: str) -> float:
    if name == "readout_amplitude":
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


def _backend(
    task_class: type[QubexTask],
    qids: Iterable[str] = QIDS,
    **experiment: Any,
) -> Any:
    """A backend whose store holds every input ``task_class`` declares, and a readout amplitude."""
    stored: dict[str, dict[str, Any]] = {}
    for qid in qids:
        data = {"readout_amplitude": {"value": 0.01 * (1 + int(qid)), "unit": "a.u."}}
        for name, spec in task_class.input_spec.items():
            data[spec.parameter_name or name] = {
                "value": _value(name, spec, qid),
                "unit": spec.unit,
            }
        stored[qid] = data
    return FakeBackend(FakeExperiment(**experiment), stored)


@pytest.fixture(autouse=True)
def _no_context_restore(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the fake Qubex session out of the calibration context restore."""
    monkeypatch.setattr(QubexTask, "prepare_run", lambda *_args: None)
    monkeypatch.setattr(FakeExperiment, "classifier_dir", str(tmp_path))


def _unexpected_read(qid: str) -> dict[str, Any]:
    raise AssertionError(f"a re-execution read the current calibration of {qid}")


def _calls(backend: Any) -> list[tuple[str, list[str]]]:
    return [(name, labels) for name, labels, _ in backend.exp.calls]


def _outputs(result: Any) -> dict[str, Any]:
    return {name: param.value for name, param in result.output_parameters.items()}


Cases = list[tuple[type[QubexTask], str]]

READOUT_TASKS: Cases = [
    (CheckOptimalReadoutAmplitude, "find_optimal_readout_amplitude"),
    (CheckOptimalReadoutFrequency, "find_optimal_readout_frequency"),
]
GROUP_TASKS: Cases = [
    (ReadoutClassification, "build_classifier"),
    (RandomizedBenchmarking, "randomized_benchmarking"),
    (X90InterleavedRandomizedBenchmarking, "interleaved_randomized_benchmarking"),
]
RB_TASKS: Cases = GROUP_TASKS[1:]
ALL_TASKS: Cases = [*READOUT_TASKS, *GROUP_TASKS]


def _ids(cases: Cases) -> list[str]:
    return [task_class.name for task_class, _ in cases]


class TestReadoutOptimization:
    @pytest.mark.parametrize(("task_class", "call"), READOUT_TASKS, ids=_ids(READOUT_TASKS))
    def test_each_qubit_runs_alone_in_mux_slot_order(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class)

        run_result = _runner(task_class()).run(backend, QIDS)

        order = [qid for group in GROUPS for qid in group]
        assert _calls(backend) == [(call, [_label(qid)]) for qid in order]
        assert sorted(run_result.raw_result.results, key=int) == QIDS
        assert run_result.r2 is None

    def test_the_frequency_search_reads_each_qubits_stored_readout_amplitude(self) -> None:
        backend = _backend(CheckOptimalReadoutFrequency, ["0", "4"])
        backend.stored["4"]["readout_amplitude"]["value"] = 0.123

        CheckOptimalReadoutFrequency().batch_runner.run(backend, ["0", "4"])

        amplitudes = [kwargs["readout_amplitude"] for _, _, kwargs in backend.exp.calls]
        assert amplitudes == [pytest.approx(0.01), pytest.approx(0.123)]

    def test_the_resolved_amplitude_is_recorded_with_each_qubits_inputs(self) -> None:
        backend = _backend(CheckOptimalReadoutFrequency, ["0", "4"])
        task = CheckOptimalReadoutFrequency()

        for qid in ["0", "4"]:
            task.batch_runner.prepare_inputs(backend, qid)

        recorded = [task.batch_runner.input_parameters(qid) for qid in ["0", "4"]]
        assert [inputs and inputs["readout_amplitude"].value for inputs in recorded] == [
            pytest.approx(0.01),
            pytest.approx(0.05),
        ]

    def test_a_single_run_records_the_amplitude_it_searches_with(self) -> None:
        backend = _backend(CheckOptimalReadoutFrequency, ["4"])
        task = CheckOptimalReadoutFrequency()

        preprocessed = task.preprocess(backend, "4")
        task.run(backend, "4")

        assert preprocessed.input_parameters["readout_amplitude"].value == pytest.approx(0.05)
        ((_, _, kwargs),) = backend.exp.calls
        assert kwargs["readout_amplitude"] == pytest.approx(0.05)

    @pytest.mark.parametrize("snapshot_amplitude", [0.42, None])
    def test_a_re_execution_replays_the_snapshot_amplitude_never_the_current_one(
        self, snapshot_amplitude: float | None
    ) -> None:
        backend = _backend(CheckOptimalReadoutFrequency, ["4"])
        backend.stored["4"]["readout_amplitude"]["value"] = 0.77
        task = CheckOptimalReadoutFrequency()
        task.input_parameters_from_snapshot = True
        if snapshot_amplitude is not None:
            amplitude = inputs(params.readout_amplitude)["readout_amplitude"].create_model()
            amplitude.value = snapshot_amplitude
            task.input_parameters = {"readout_amplitude": amplitude}
        backend.get_qubit_calibration_data = _unexpected_read

        task.batch_runner.prepare_inputs(backend, "4")
        batch = task.batch_runner.run(backend, ["4"]).raw_result

        assert list(batch.results) == ["4"]
        ((_, _, kwargs),) = backend.exp.calls
        assert kwargs["readout_amplitude"] == snapshot_amplitude

    def test_without_a_stored_amplitude_the_session_value_is_used(self) -> None:
        backend = _backend(CheckOptimalReadoutFrequency, ["0"])
        backend.stored["0"] = {}

        CheckOptimalReadoutFrequency().batch_runner.run(backend, ["0"])

        ((_, _, kwargs),) = backend.exp.calls
        assert kwargs["readout_amplitude"] is None

    @pytest.mark.parametrize(("task_class", "call"), READOUT_TASKS, ids=_ids(READOUT_TASKS))
    def test_a_qubit_whose_search_fails_fails_alone(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class)
        backend.exp.fail_target = "Q04"

        batch = _runner(task_class()).run(backend, ["0", "4", "8"]).raw_result

        assert sorted(batch.results) == ["0", "8"]
        assert "fit failed for Q04" in batch.errors["4"]
        assert backend.exp.saves == 2

    @pytest.mark.parametrize(("task_class", "call"), READOUT_TASKS, ids=_ids(READOUT_TASKS))
    def test_a_batch_qubit_postprocesses_as_its_single_run(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class, ["0", "4"])
        single_task = task_class()
        single = single_task.postprocess(backend, "exec", single_task.run(backend, "4"), "4")
        batch_task = task_class()

        batched = _postprocess(
            batch_task, backend, _runner(batch_task).run(backend, ["0", "4"]), "4"
        )

        assert batched.validation_error is None
        assert single.validation_error is None
        assert _outputs(batched) == _outputs(single)


class TestReadoutClassification:
    def test_each_group_trains_its_classifiers_in_one_simultaneous_call(self) -> None:
        backend = _backend(ReadoutClassification)

        ReadoutClassification().batch_runner.run(backend, QIDS)

        assert _calls(backend) == [
            ("build_classifier", [_label(qid) for qid in group]) for group in GROUPS
        ]
        for _, _, kwargs in backend.exp.calls:
            assert kwargs["simultaneous"] is True
            assert kwargs["save_classifier"] is False
        saved = Path(backend.exp.classifier_dir) / "stub"
        assert sorted(path.name for path in saved.iterdir()) == [
            f"{_label(qid)}.pkl" for qid in QIDS
        ]
        assert backend.exp.readout_amplitudes_seen == [
            {_label(qid): pytest.approx(0.01 * (1 + int(qid))) for qid in group} for group in GROUPS
        ]
        assert backend.exp.params.readout_amplitude == {}

    @pytest.mark.parametrize("simultaneous_shape", [True, False])
    def test_state_data_reads_both_qubex_shapes(self, simultaneous_shape: bool) -> None:
        exp = FakeExperiment(simultaneous_shape=simultaneous_shape)

        result = exp.build_classifier(targets=["Q00", "Q04"])

        assert list(state_data(result, "Q04")) == [0, 1]
        assert state_data(result, "Q04")[1][0] == pytest.approx(0.8)

    def test_a_batch_qubit_postprocesses_as_its_single_run(self) -> None:
        single_backend = _backend(ReadoutClassification, ["0", "4"], simultaneous_shape=False)
        single_task = ReadoutClassification()
        single_task.preprocess(single_backend, "4")
        single = single_task.postprocess(
            single_backend, "exec", single_task.run(single_backend, "4"), "4"
        )
        backend = _backend(ReadoutClassification, ["0", "4"])
        task = ReadoutClassification()

        batched = _postprocess(task, backend, _runner(task).run(backend, ["0", "4"]), "4")

        assert batched.validation_error is None
        assert single.validation_error is None
        assert _outputs(batched) == _outputs(single)
        assert len(batched.figures) == len(single.figures) == 3
        assert batched.warnings == single.warnings == []

    def test_a_qubit_qubex_left_out_fails_alone(self) -> None:
        backend = _backend(ReadoutClassification, drop={"Q04"})

        batch = ReadoutClassification().batch_runner.run(backend, ["0", "4", "8"]).raw_result

        assert sorted(batch.results) == ["0", "8"]
        assert "no classifiers for Q04" in batch.errors["4"]

    def test_a_classifier_that_cannot_be_saved_fails_only_its_qubit(self) -> None:
        backend = _backend(ReadoutClassification, ["0", "4"])
        saved = Path(backend.exp.classifier_dir) / "stub"
        (saved / "Q04.pkl").mkdir(parents=True)

        batch = ReadoutClassification().batch_runner.run(backend, ["0", "4"]).raw_result

        assert _calls(backend) == [("build_classifier", ["Q00", "Q04"])]
        assert list(batch.results) == ["0"]
        assert "could not be saved" in batch.errors["4"]
        assert (saved / "Q00.pkl").read_bytes() == b"classifier"

    def test_a_failed_write_keeps_the_previous_classifier_intact(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = _backend(ReadoutClassification, ["0", "4"])
        saved = Path(backend.exp.classifier_dir) / "stub"
        saved.mkdir(parents=True)
        (saved / "Q04.pkl").write_bytes(b"previous classifier")

        def disk_full(self: FakeClassifier, path: Path) -> None:
            path.write_bytes(b"trunc")
            if path.name.endswith("Q04.pkl"):
                raise OSError(28, "No space left on device")

        monkeypatch.setattr(FakeClassifier, "save", disk_full)

        batch = ReadoutClassification().batch_runner.run(backend, ["0", "4"]).raw_result

        assert list(batch.results) == ["0"]
        assert "No space left" in batch.errors["4"]
        assert (saved / "Q04.pkl").read_bytes() == b"previous classifier"
        assert (saved / "Q00.pkl").read_bytes() == b"trunc"
        assert sorted(path.name for path in saved.iterdir()) == ["Q00.pkl", "Q04.pkl"]

    def test_a_qubit_qubex_got_no_state_data_for_is_left_out_of_a_new_group_call(
        self,
    ) -> None:
        backend = _backend(ReadoutClassification, ["0", "4", "8"])
        original = backend.exp.build_classifier

        def lacking_q04(**kwargs: Any) -> Any:
            result = original(**kwargs)
            if "Q04" in kwargs["targets"]:
                raise KeyError("Q04")
            return result

        backend.exp.build_classifier = lacking_q04

        batch = ReadoutClassification().batch_runner.run(backend, ["0", "4", "8"]).raw_result

        assert _calls(backend) == [
            ("build_classifier", ["Q00", "Q04", "Q08"]),
            ("build_classifier", ["Q00", "Q08"]),
        ]
        assert sorted(batch.results) == ["0", "8"]
        assert "KeyError('Q04')" in batch.errors["4"]

    def test_each_qubit_keeps_only_its_own_classifier_snapshot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(readout_classification, "extract_qubex_raw_data", lambda _value: [])
        monkeypatch.setattr(
            readout_classification,
            "extract_state_classifier_raw_data",
            lambda value: sorted(value["classifiers"]),
        )
        backend = _backend(ReadoutClassification, ["0", "4"])
        task = ReadoutClassification()
        run_result = task.batch_runner.run(backend, ["0", "4"])

        raw = task.batch_runner.extract_raw_data(backend, run_result, ["0", "4", "8"])

        assert raw == {"0": ["Q00"], "4": ["Q04"], "8": []}


class TestRandomizedBenchmarking:
    @pytest.mark.parametrize(("task_class", "call"), RB_TASKS, ids=_ids(RB_TASKS))
    def test_each_group_benchmarks_in_parallel_with_each_qubits_x90(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class)

        run_result = _runner(task_class()).run(backend, QIDS)

        assert _calls(backend) == [(call, [_label(qid) for qid in group]) for group in GROUPS]
        for _, labels, kwargs in backend.exp.calls:
            assert kwargs["in_parallel"] is True
            assert kwargs["x90"] == {label: f"x90:{label}" for label in labels}
        assert run_result.r2 == dict.fromkeys(
            QIDS, 0.98 if task_class is RandomizedBenchmarking else 0.97
        )

    def test_interleaved_rb_pairs_each_qubits_reference_and_interleaved_gate(self) -> None:
        backend = _backend(X90InterleavedRandomizedBenchmarking, ["0", "4"])

        X90InterleavedRandomizedBenchmarking().batch_runner.run(backend, ["0", "4"])

        ((_, _, kwargs),) = backend.exp.calls
        assert kwargs["interleaved_clifford"] == "X90"
        assert (
            kwargs["interleaved_waveform"]
            == kwargs["x90"]
            == {
                "Q00": "x90:Q00",
                "Q04": "x90:Q04",
            }
        )

    @pytest.mark.parametrize(("task_class", "call"), RB_TASKS, ids=_ids(RB_TASKS))
    def test_a_qubit_without_an_x90_waveform_is_left_out_of_its_group(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class)
        del backend.exp.drag_hpi_pulse["Q04"]

        batch = _runner(task_class()).run(backend, ["0", "4", "8"]).raw_result

        assert _calls(backend) == [(call, ["Q00", "Q08"])]
        assert "no DRAG HPI pulse for Q04" in batch.errors["4"]
        assert sorted(batch.results) == ["0", "8"]

    @pytest.mark.parametrize(("task_class", "call"), RB_TASKS, ids=_ids(RB_TASKS))
    def test_a_qubit_qubex_left_out_fails_alone(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class, drop={"Q04"})
        task = task_class()

        run_result = _runner(task).run(backend, ["0", "4", "8"])

        assert sorted(run_result.raw_result.results) == ["0", "8"]
        assert run_result.r2 is not None
        assert "4" not in run_result.r2
        failed = _postprocess(task, backend, run_result, "4")
        assert failed.validation_error == run_result.raw_result.errors["4"]

    def test_a_qubit_without_a_fit_r2_fails_alone(self) -> None:
        backend = _backend(RandomizedBenchmarking, ["0", "4"])
        original = backend.exp.randomized_benchmarking

        def without_r2(**kwargs: Any) -> Any:
            result = original(**kwargs)
            del result.data["Q04"]["r2"]
            return result

        backend.exp.randomized_benchmarking = without_r2

        batch = RandomizedBenchmarking().batch_runner.run(backend, ["0", "4"]).raw_result

        assert list(batch.results) == ["0"]
        assert "'r2'" in batch.errors["4"]

    def test_long_benchmarks_cap_the_targets_of_one_call(self) -> None:
        qids = [str(4 * mux) for mux in range(16)]
        backend = _backend(RandomizedBenchmarking, qids)

        RandomizedBenchmarking().batch_runner.run(backend, qids)

        sizes = [len(labels) for _, labels, _ in backend.exp.calls]
        assert sizes == [LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION] * 2

    @pytest.mark.parametrize(("task_class", "call"), RB_TASKS, ids=_ids(RB_TASKS))
    def test_a_batch_qubit_postprocesses_as_its_single_run(
        self, task_class: type[QubexTask], call: str
    ) -> None:
        backend = _backend(task_class, ["0", "4"])
        single_task = task_class()
        single_task.preprocess(backend, "4")
        single = single_task.postprocess(backend, "exec", single_task.run(backend, "4"), "4")
        task = task_class()

        batched = _postprocess(task, backend, _runner(task).run(backend, ["0", "4"]), "4")

        assert batched.validation_error is None
        assert single.validation_error is None
        assert _outputs(batched) == _outputs(single)


@pytest.mark.parametrize(("task_class", "call"), ALL_TASKS, ids=_ids(ALL_TASKS))
def test_an_unknown_hardware_outcome_ends_the_batch(task_class: type[QubexTask], call: str) -> None:
    backend = _backend(task_class)
    backend.exp.raise_on_call = Quel3ExecutionOutcomeUnknown("trigger state unknown")

    with pytest.raises(Quel3HardwareStateError) as raised:
        _runner(task_class()).run(backend, QIDS)

    assert raised.value.abort_batch_retry is True
    assert len(backend.exp.calls) == 1


@pytest.mark.parametrize(("task_class", "call"), GROUP_TASKS, ids=_ids(GROUP_TASKS))
@pytest.mark.parametrize("fails", [False, True], ids=["success", "failure"])
def test_a_group_measurement_restores_the_session_readout_amplitudes(
    task_class: type[QubexTask], call: str, fails: bool
) -> None:
    session = {"Q00": 0.5, "Q99": 0.7}
    backend = _backend(task_class)
    backend.exp.params.readout_amplitude.update(session)
    if fails:
        backend.exp.raise_on_call = Quel3ExecutionOutcomeUnknown("trigger state unknown")

    if fails:
        with pytest.raises(Quel3HardwareStateError):
            _runner(task_class()).run(backend, QIDS)
    else:
        _runner(task_class()).run(backend, QIDS)

    assert backend.exp.readout_amplitudes_seen == [
        {**session, **{label: pytest.approx(0.01 * (1 + int(label[1:]))) for label in labels}}
        for _, labels, _ in backend.exp.calls
    ]
    assert backend.exp.params.readout_amplitude == session


@pytest.mark.parametrize(("task_class", "call"), ALL_TASKS, ids=_ids(ALL_TASKS))
def test_every_task_supports_batch_execution(task_class: type[QubexTask], call: str) -> None:
    assert task_class.supports_batch_run()
