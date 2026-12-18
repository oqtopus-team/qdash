"""Qubex tasks keep their measurement when analysis, fitting, or plotting fails afterwards.

Each test runs the task through the real ``TaskExecutor`` with an execution record, a
filesystem data saver, and an in-memory task result history, injects a failure after
the measurement, and checks that the raw data files are on disk and readable, that the
history references them, and that the task is recorded as failed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import numpy as np
import pytest
from test_check_resonator_qubit_mapping import FakeExperiment as MappingExperiment
from test_check_resonator_qubit_mapping import _make_task as make_mapping_task
from test_correct_capture_delay import _backend as capture_backend
from test_correct_capture_delay import _FakeQuel1
from test_cr_zx90_controls import (
    LABEL,
    PRIOR_ENTRY,
    FakeZX90Qubex,
    _backend,
    _cr_exp,
    _cr_task,
    _note,
    _note_time,
    _zx90_exp,
)
from test_cr_zx90_controls import _zx90_task as zx90_task
from typing_extensions import override

import qdash_qubex.tasks.one_qubit_coarse.check_rabi as check_rabi_module
from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import InputParameterModel, PreFitRawData
from qdash.repository import filesystem
from qdash.repository.inmemory import (
    InMemoryExecutionRepository,
    InMemoryTaskResultHistoryRepository,
)
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.task.executor import TaskExecutor
from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.state_manager import TaskStateManager
from qdash_qubex.tasks._runtime.raw_data import CRTomographyRawData
from qdash_qubex.tasks.box_setup import correct_capture_delay
from qdash_qubex.tasks.box_setup.correct_capture_delay import CorrectCaptureDelay
from qdash_qubex.tasks.cw import check_resonator_qubit_mapping
from qdash_qubex.tasks.two_qubit import check_cross_resonance

if TYPE_CHECKING:
    from qdash.datamodel.task import BaseTaskResultModel
    from qdash_qubex.backend import QubexBackend


def _analysis_error(*_args: Any, **_kwargs: Any) -> Any:
    msg = "analysis exploded"
    raise RuntimeError(msg)


class _Execution:
    """One task execution through the real ``TaskExecutor`` with recorded history."""

    def __init__(self, tmp_path: Path, mux_mapping: MuxMapping | None = None) -> None:
        self.calib_dir = tmp_path / "calib"
        self.state = TaskStateManager()
        self.history = InMemoryTaskResultHistoryRepository()
        self.executor = TaskExecutor(
            state_manager=self.state,
            calib_dir=str(self.calib_dir),
            execution_id="exec-1",
            task_manager_id="tm-1",
            history_recorder=TaskHistoryRecorder(
                task_result_history_repo=cast("Any", self.history),
                chip_history_repo=cast("Any", MagicMock()),
            ),
            mux_mapping=mux_mapping,
        )
        # The calibration database is outside this test; only its calls are recorded.
        self.executor._backend_saver = cast("Any", MagicMock())
        self.executor._mux_distributor._backend_saver = cast("Any", MagicMock())
        self.record = ExecutionRecord.create(
            username="alice",
            execution_id="exec-1",
            calib_data_path=str(self.calib_dir),
            chip_id="chip-1",
            project_id="project-1",
            repository=InMemoryExecutionRepository(),
        ).save()
        self.task_model: BaseTaskResultModel | None = None
        self.error: Exception | None = None

    def execute(
        self, task: Any, backend: Any, qid: str, monkeypatch: pytest.MonkeyPatch
    ) -> _Execution:
        # Calibration inputs come from the test, not from a stored calibration; an input
        # the test leaves unset that validation requires gets its default or a placeholder.
        monkeypatch.setattr(task, "preprocess", lambda _backend, _qid: None)
        # Figures are saved as Plotly JSON only; PNG rendering needs a browser.
        monkeypatch.setattr(filesystem, "_write_plotly_png", lambda _fig, _path: (None, "off"))
        monkeypatch.setattr(task, "prepare_run", lambda _backend, _qid: None)
        for name, declaration in type(task).input_spec.items():
            parameter = task.input_parameters.get(name)
            if declaration.resolution != "database_optional" and (
                parameter is None or parameter.value is None
            ):
                value = declaration.default if declaration.default is not None else 0.1
                task.input_parameters[name] = InputParameterModel(
                    value=value, unit=declaration.unit
                )
        # readout_duration is the Qubex session's; take it from the fake session.
        experiment = task.get_experiment(backend)
        if not hasattr(experiment, "readout_duration"):
            experiment.readout_duration = 512.0
        if "readout_duration" in task.run_parameters:
            task.run_parameters["readout_duration"].value = None
        try:
            self.executor.execute(task, backend, qid, self.record)
        except Exception as error:  # the executor raises the task's failure
            self.error = error
        self.task_model = self.state.get_task(task.name, task.task_type, qid)
        return self

    @property
    def raw_paths(self) -> list[Path]:
        assert self.task_model is not None
        return [Path(path) for path in self.task_model.raw_data_path]

    def assert_failed_with_raw_data_recorded(self, match: str) -> None:
        assert self.task_model is not None
        assert self.error is not None
        assert match in str(self.error)
        assert self.task_model.status == TaskStatusModel.FAILED
        assert self.raw_paths
        assert all(path.is_file() for path in self.raw_paths)
        entry = [e for e in self.history._history if e.task_id == self.task_model.task_id][-1]
        assert entry.status == TaskStatusModel.FAILED
        assert entry.raw_data_path == self.task_model.raw_data_path


@dataclass
class _RabiData:
    """A Qubex Rabi dataset whose fit fails or reports ``fit_result``."""

    target: str
    data: np.ndarray
    time_range: np.ndarray = field(default_factory=lambda: np.arange(0, 400, 8.0))
    fit_result: dict[str, Any] | None = None

    def fit(self) -> dict[str, Any]:
        if self.fit_result is None:
            msg = "fit diverged"
            raise RuntimeError(msg)
        return self.fit_result


def _rabi_params(r2: Any = 0.95) -> SimpleNamespace:
    return SimpleNamespace(
        amplitude=0.4,
        frequency=0.02,
        phase=0.1,
        offset=0.2,
        angle=math.pi,
        noise=0.01,
        distance=0.9,
        r2=r2,
        reference_phase=0.3,
    )


class _BrokenFitData:
    """Rabi data whose ``fit`` accessor itself raises."""

    target = "Q01"
    data = np.zeros(3)
    r2 = None

    @property
    def fit(self) -> Any:
        msg = "fit accessor exploded"
        raise RuntimeError(msg)


def _rabi(
    data: Any, rabi_params: SimpleNamespace
) -> tuple[check_rabi_module.CheckRabi, QubexBackend, SimpleNamespace]:
    task = check_rabi_module.CheckRabi()
    values = {
        "control_frequency": 5.0,
        "control_amplitude": 0.01,
        "readout_frequency": 10.0,
        "readout_amplitude": 0.2,
    }
    for name, value in values.items():
        task.input_parameters[name] = InputParameterModel(
            value=value, unit=task.input_spec[name].unit
        )
    result = SimpleNamespace(data={"Q01": data}, rabi_params={"Q01": rabi_params})
    exp = SimpleNamespace(
        params=SimpleNamespace(readout_amplitude={}),
        ctx=SimpleNamespace(store_rabi_params=MagicMock()),
        calib_note=MagicMock(),
        state_centers={},
        get_qubit_label=lambda _qid: "Q01",
        obtain_rabi_params=lambda **_kwargs: result,
    )
    return task, cast("QubexBackend", SimpleNamespace(get_instance=lambda: exp)), exp


def test_check_rabi_keeps_raw_data_when_the_fit_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    iq = np.exp(1j * np.linspace(0.0, 2.0, 50))
    task, backend, _exp = _rabi(_RabiData(target="Q01", data=iq), _rabi_params())

    execution = _Execution(tmp_path).execute(task, backend, "1", monkeypatch)

    execution.assert_failed_with_raw_data_recorded("fit diverged")
    [path] = execution.raw_paths
    np.testing.assert_allclose(PreFitRawData.load_netcdf(path).data, iq)


@pytest.mark.parametrize(
    ("fit_result", "params_r2", "expected"),
    [
        ({"r2": "unavailable"}, 0.95, 0.95),
        ({"r2": math.nan}, "n/a", None),
        ({"r2": True}, None, None),
        ({"r2": np.bool_(True)}, np.bool_(True), None),
    ],
)
def test_check_rabi_run_ignores_unusable_r2_values(
    fit_result: dict[str, Any], params_r2: Any, expected: float | None
) -> None:
    data = _RabiData(target="Q01", data=np.zeros(3), fit_result=fit_result)
    task, backend, exp = _rabi(data, _rabi_params(params_r2))

    run_result = task.run(backend, "1")

    assert run_result.r2 == {"1": expected}
    exp.ctx.store_rabi_params.assert_not_called()


def test_check_rabi_run_survives_a_raising_fit_accessor() -> None:
    task, backend, _exp = _rabi(_BrokenFitData(), _rabi_params(0.9))

    run_result = task.run(backend, "1")

    assert run_result.r2 == {"1": 0.9}


def test_check_rabi_stores_accepted_params_in_postprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    task, backend, exp = _rabi(_RabiData(target="Q01", data=np.zeros(3)), _rabi_params())
    save_calibration = MagicMock()
    monkeypatch.setattr(task, "save_calibration", save_calibration)
    run_result = task.run(backend, "1")
    save_calibration.assert_not_called()

    with pytest.raises(RuntimeError, match="fit diverged"):
        task.postprocess(backend, "exec-1", run_result, "1")

    # Stored once the result is validated, before the analysis that failed.
    exp.ctx.store_rabi_params.assert_called_once_with(run_result.raw_result.rabi_params)
    save_calibration.assert_called_once_with(backend)


def test_resonator_qubit_mapping_keeps_raw_data_when_analysis_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    task, backend = make_mapping_task(monkeypatch, MappingExperiment())
    monkeypatch.setattr(check_resonator_qubit_mapping, "estimate_mapped_windows", _analysis_error)
    monkeypatch.setattr(check_resonator_qubit_mapping, "mapping_figure", _analysis_error)
    monkeypatch.setattr(check_resonator_qubit_mapping, "fill_outputs", _analysis_error)

    execution = _Execution(tmp_path, MuxMapping.legacy()).execute(task, backend, "0", monkeypatch)

    execution.assert_failed_with_raw_data_recorded("analysis exploded")
    assert len(execution.raw_paths) == 16
    stored = PreFitRawData.load_netcdf(execution.raw_paths[0])
    assert stored.source_type == "qubex.qubit_spectroscopy"
    assert set(stored.axes) == {"power_range", "frequency_range"}
    assert stored.data.shape == (
        stored.axes["power_range"].size,
        stored.axes["frequency_range"].size,
    )


def test_cross_resonance_keeps_tomography_history_when_the_fit_check_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A future-dated note entry makes Qubex drop this run's update, which postprocess
    # detects after the tomography history was saved.
    incumbent = {**PRIOR_ENTRY, "timestamp": _note_time(timedelta(hours=1))}
    note = _note(tmp_path, incumbent)
    task = _cr_task()
    monkeypatch.setattr(task, "save_calibration", MagicMock())

    execution = _Execution(tmp_path).execute(task, _backend(_cr_exp(note)), "0-1", monkeypatch)

    execution.assert_failed_with_raw_data_recorded("did not store fresh CR parameters")
    assert note.get_cr_param(LABEL) == incumbent
    stored = CRTomographyRawData.load_netcdf(execution.raw_paths[0])
    assert stored.target == LABEL
    assert stored.terms == ["IX", "IY", "ZX", "ZY"]
    np.testing.assert_allclose(stored.data[stored.terms.index("ZX")], [0.001, 0.001])
    np.testing.assert_array_equal(stored.axes["iteration"], [1, 2])
    assert [p["cancel_amplitude"] for p in stored.params_history] == [0.0, 0.03]


def test_cross_resonance_puts_the_entry_back_when_postprocess_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    note = _note(tmp_path)
    task = _cr_task()
    monkeypatch.setattr(task, "save_calibration", MagicMock())
    monkeypatch.setattr(check_cross_resonance, "first_validation_error", _analysis_error)

    execution = _Execution(tmp_path).execute(task, _backend(_cr_exp(note)), "0-1", monkeypatch)

    execution.assert_failed_with_raw_data_recorded("analysis exploded")
    assert note.get_cr_param(LABEL) == PRIOR_ENTRY


class _ZX90WithSignals(FakeZX90Qubex):
    """``calibrate_zx90`` that also returns the measured n=1 and n=3 signals."""

    @staticmethod
    def signal(amplitudes: np.ndarray, repetitions: int) -> np.ndarray:
        return np.sin(repetitions * amplitudes)

    @override
    def __call__(self, control: str, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().__call__(control, target, **kwargs)
        amplitudes = np.asarray(result["amplitude_range"])
        result["n1"]["signal"] = self.signal(amplitudes, 1)
        result["n3"]["signal"] = self.signal(amplitudes, 3)
        return result


def _zx90_scans(paths: list[Path]) -> dict[str, PreFitRawData]:
    stored = [PreFitRawData.load_netcdf(path) for path in paths]
    return {scan.source_type.removeprefix("qubex.calibrate_zx90."): scan for scan in stored}


def test_zx90_keeps_the_scans_when_the_final_fit_has_no_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    note = _note(tmp_path)
    task = zx90_task(run={"adiabatic_safe_factor": 1.0, "amplitude_range": [0.8, 1.0, 10]})
    monkeypatch.setattr(task, "save_calibration", MagicMock())
    calibrate = _ZX90WithSignals(note, [{"root": 1.0, "no_root_key": True}])

    execution = _Execution(tmp_path).execute(
        task, _backend(_zx90_exp(note, calibrate)), "0-1", monkeypatch
    )

    execution.assert_failed_with_raw_data_recorded("has no final root")
    assert note.get_cr_param(LABEL) == PRIOR_ENTRY
    scans = _zx90_scans(execution.raw_paths)
    assert set(scans) == {"final_n1", "final_n3"}
    amplitudes = np.linspace(0.8, 1.0, 10)
    for name, repetitions in (("final_n1", 1), ("final_n3", 3)):
        assert scans[name].target == LABEL
        np.testing.assert_allclose(scans[name].axes["amplitude_range"], amplitudes)
        np.testing.assert_allclose(
            scans[name].data, _ZX90WithSignals.signal(amplitudes, repetitions)
        )


def test_zx90_keeps_the_rough_scan_when_it_finds_no_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    note = _note(tmp_path)
    task = zx90_task(run={"duration": 208.0})
    monkeypatch.setattr(task, "save_calibration", MagicMock())
    calibrate = _ZX90WithSignals(note, [{"n1_root": math.nan}])

    execution = _Execution(tmp_path).execute(
        task, _backend(_zx90_exp(note, calibrate)), "0-1", monkeypatch
    )

    execution.assert_failed_with_raw_data_recorded("fixed duration 208.0 ns")
    assert len(calibrate.calls) == 1
    assert note.get_cr_param(LABEL) == PRIOR_ENTRY
    assert set(_zx90_scans(execution.raw_paths)) == {"rough_n1", "rough_n3"}


def test_zx90_keeps_the_rough_scan_when_its_root_is_not_a_number(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    note = _note(tmp_path)
    task = zx90_task(run={"duration": 208.0})
    monkeypatch.setattr(task, "save_calibration", MagicMock())
    calibrate = _ZX90WithSignals(note, [{"n1_root": "unavailable"}])

    execution = _Execution(tmp_path).execute(
        task, _backend(_zx90_exp(note, calibrate)), "0-1", monkeypatch
    )

    execution.assert_failed_with_raw_data_recorded("could not convert string to float")
    # The conversion error is raised unchanged from postprocess.
    assert isinstance(execution.error, ValueError)
    assert len(calibrate.calls) == 1
    assert note.get_cr_param(LABEL) == PRIOR_ENTRY
    assert set(_zx90_scans(execution.raw_paths)) == {"rough_n1", "rough_n3"}


def _capture_stages(paths: list[Path]) -> dict[str, PreFitRawData]:
    stored = [PreFitRawData.load_netcdf(path) for path in paths]
    return {artifact.source_type.rsplit(".", 1)[-1]: artifact for artifact in stored}


def test_correct_capture_delay_keeps_every_capture_when_plotting_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(correct_capture_delay, "_figures", _analysis_error)
    task = CorrectCaptureDelay()

    execution = _Execution(tmp_path, MuxMapping.legacy()).execute(
        task, capture_backend(_FakeQuel1(1400.0)), "0", monkeypatch
    )

    execution.assert_failed_with_raw_data_recorded("analysis exploded")
    stages = _capture_stages(execution.raw_paths)
    assert set(stages) == {"coarse", "fine", "verification", "final_check"}
    coarse = stages["coarse"]
    assert coarse.target == "Q00"
    assert coarse.data.ndim == 2
    assert coarse.axes["total_delay_ns"].size == coarse.data.shape[0]


def test_correct_capture_delay_keeps_measured_captures_when_selection_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(correct_capture_delay, "select_delay", _analysis_error)
    experiment = _FakeQuel1(1400.0)
    task = CorrectCaptureDelay()

    execution = _Execution(tmp_path, MuxMapping.legacy()).execute(
        task, capture_backend(experiment), "0", monkeypatch
    )

    execution.assert_failed_with_raw_data_recorded("analysis failed")
    # The sweep stops at the failed selection; the coarse captures are kept.
    stages = _capture_stages(execution.raw_paths)
    assert set(stages) == {"coarse"}
    assert stages["coarse"].data.shape[0] == len(experiment.captured)


def test_correct_capture_delay_still_raises_a_measurement_error() -> None:
    experiment = _FakeQuel1(1400.0, restore=False)
    task = CorrectCaptureDelay()
    backend = capture_backend(experiment)
    task.resolve_run_parameters(backend, "0")

    with pytest.raises(RuntimeError, match="not restored"):
        task.run(backend, "0")
