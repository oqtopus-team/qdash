"""Raw data a plugin task returns reaches NetCDF files through the core TaskExecutor.

Raw data is saved before ``postprocess`` runs, so it survives a failed or rejected fit. The
frozen ``sdk_v1_0`` plugins, which return no raw data, must keep running unchanged.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    BatchRunner,
    OutputParameterSpec,
    PostProcessResult,
    PreFitRawData,
    RunResult,
    Unit,
)
from qdash.plugin_sdk.testing import isolated_task_registry
from qdash.repository import FilesystemCalibDataSaver
from qdash.workflow.engine.task.executor import TaskExecutor
from qdash.workflow.engine.task.state_manager.manager import TaskStateManager
from qdash.workflow.engine.task.types import PostprocessValidationError, TaskExecutionError
from tests.compatibility.conftest import HEALTHY, FrozenEnv
from tests.compatibility.test_plugin_compatibility import (
    STORED,
    connected_backend,
    frozen_task,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

pytest.importorskip("netCDF4")

QIDS = ["0", "1"]


class RawLabBackend(BaseBackend):
    name = "raw_lab"

    def __init__(self) -> None:
        self.instance: object | None = None

    @override
    def connect(self) -> None:
        self.instance = object()

    @override
    def get_instance(self) -> object:
        return self.instance


def sweep(qid: str) -> PreFitRawData:
    return PreFitRawData(
        target=f"Q{qid}",
        data=np.array([1.0 + 0.5j, 0.2 - 0.1j, 0.9 + 0.0j]),
        axes={"frequency_ghz": np.array([5.0, 5.1, 5.2])},
        source_type="raw_lab.sweep",
    )


class RawLabBatchRunner(BatchRunner):
    """Measures every qid in one sweep and extracts each qid's raw data from it."""

    def __init__(self, task: RawLabTask) -> None:
        self._task = task

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        return RunResult(raw_result={"qids": qids})

    @override
    def extract_raw_data(
        self, backend: Any, qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]] | None:
        return {qid: [sweep(qid)] if self._task.extracted else [] for qid in qids}


class RawLabTask(BaseTask):
    """Measures a sweep; subclasses choose whether it extracts raw data and how postprocess ends."""

    name = ""
    backend = "raw_lab"
    task_type = "qubit"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "qubit_frequency": OutputParameterSpec(unit=Unit.GHz),
    }
    outcome: ClassVar[str] = "ok"
    extracted: ClassVar[bool] = True

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        pass

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result={"qids": [qid]})

    @property
    @override
    def batch_runner(self) -> BatchRunner | None:
        return RawLabBatchRunner(self)

    @override
    def extract_raw_data(self, backend: BaseBackend, qid: str, run_result: RunResult) -> list[Any]:
        return [sweep(qid) for qid in run_result.raw_result["qids"]] if self.extracted else []

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if self.outcome == "raise":
            raise RuntimeError("fit diverged")
        self.output_parameters["qubit_frequency"].value = 5.1
        error = "fit rejected" if self.outcome == "reject" else None
        return PostProcessResult(output_parameters=self.output_parameters, validation_error=error)


@pytest.fixture
def tasks() -> Iterator[dict[str, type[RawLabTask]]]:
    with isolated_task_registry():

        class CheckSweep(RawLabTask):
            name = "CheckSweep"

        class CheckSweepRaises(RawLabTask):
            name = "CheckSweepRaises"
            outcome = "raise"

        class CheckSweepRejected(RawLabTask):
            name = "CheckSweepRejected"
            outcome = "reject"

        class CheckSweepWithoutRawData(RawLabTask):
            name = "CheckSweepWithoutRawData"
            extracted = False

        yield {
            task.name: task
            for task in (
                CheckSweep,
                CheckSweepRaises,
                CheckSweepRejected,
                CheckSweepWithoutRawData,
            )
        }


def make_executor(calib_dir: Path) -> TaskExecutor:
    return TaskExecutor(
        state_manager=TaskStateManager(qids=QIDS),
        calib_dir=str(calib_dir),
        execution_id="20261217-001",
        task_manager_id="tm-raw",
        data_saver=FilesystemCalibDataSaver(str(calib_dir)),
    )


def connected() -> RawLabBackend:
    backend = RawLabBackend()
    backend.connect()
    return backend


def saved_paths(run: TaskExecutor, task_name: str, qid: str) -> list[str]:
    return run.state_manager.get_task(task_name, "qubit", qid).raw_data_path


def assert_saved_sweep(paths: list[str], qid: str) -> None:
    [path] = paths
    assert Path(path).suffix == ".nc"
    restored = PreFitRawData.load_netcdf(path)
    assert restored.target == f"Q{qid}"
    assert restored.source_type == "raw_lab.sweep"
    np.testing.assert_array_equal(restored.data, sweep(qid).data)
    np.testing.assert_array_equal(restored.axes["frequency_ghz"], [5.0, 5.1, 5.2])


@pytest.mark.usefixtures("init_db")
def test_executor_saves_raw_data_as_netcdf_and_records_its_path(
    tasks: dict[str, type[RawLabTask]], tmp_path: Path
) -> None:
    run = make_executor(tmp_path)

    _, result = run.execute(tasks["CheckSweep"](), connected(), "0")

    assert result.success, result.message
    assert_saved_sweep(saved_paths(run, "CheckSweep", "0"), "0")


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize(
    ("task_name", "error"),
    [
        pytest.param("CheckSweepRaises", TaskExecutionError, id="postprocess-raises"),
        pytest.param("CheckSweepRejected", PostprocessValidationError, id="validation-error"),
    ],
)
def test_raw_data_survives_a_failed_postprocess(
    tasks: dict[str, type[RawLabTask]], tmp_path: Path, task_name: str, error: type[Exception]
) -> None:
    run = make_executor(tmp_path)

    with pytest.raises(error):
        run.execute(tasks[task_name](), connected(), "0")

    assert_saved_sweep(saved_paths(run, task_name, "0"), "0")


@pytest.mark.usefixtures("init_db")
def test_batch_raw_data_is_saved_per_qid(
    tasks: dict[str, type[RawLabTask]], tmp_path: Path
) -> None:
    run = make_executor(tmp_path)

    _, results = run.execute_batch(tasks["CheckSweep"](), connected(), QIDS)

    assert all(result.success for result in results.values())
    for qid in QIDS:
        assert_saved_sweep(saved_paths(run, "CheckSweep", qid), qid)


@pytest.mark.usefixtures("init_db")
def test_batch_raw_data_survives_a_postprocess_that_raises(
    tasks: dict[str, type[RawLabTask]], tmp_path: Path
) -> None:
    run = make_executor(tmp_path)

    # The batch already measured every qid, so a raising postprocess fails each qid
    # on its own instead of aborting the batch.
    _, results = run.execute_batch(tasks["CheckSweepRaises"](), connected(), QIDS)

    assert not any(result.success for result in results.values())
    for qid in QIDS:
        assert "fit diverged" in results[qid].message
        assert_saved_sweep(saved_paths(run, "CheckSweepRaises", qid), qid)


@pytest.mark.usefixtures("init_db")
def test_batch_raw_data_survives_a_rejected_postprocess(
    tasks: dict[str, type[RawLabTask]], tmp_path: Path
) -> None:
    run = make_executor(tmp_path)

    # A validation_error fails each qid on its own instead of aborting the batch.
    _, results = run.execute_batch(tasks["CheckSweepRejected"](), connected(), QIDS)

    assert not any(result.success for result in results.values())
    for qid in QIDS:
        assert_saved_sweep(saved_paths(run, "CheckSweepRejected", qid), qid)


@pytest.mark.usefixtures("init_db")
def test_a_task_without_raw_data_saves_nothing(
    tasks: dict[str, type[RawLabTask]], tmp_path: Path
) -> None:
    run = make_executor(tmp_path)

    _, result = run.execute(tasks["CheckSweepWithoutRawData"](), connected(), "0")
    _, batch = run.execute_batch(tasks["CheckSweepWithoutRawData"](), connected(), ["1"])

    assert result.success, result.message
    assert batch["1"].success, batch["1"].message
    assert saved_paths(run, "CheckSweepWithoutRawData", "0") == []
    assert saved_paths(run, "CheckSweepWithoutRawData", "1") == []


@pytest.mark.usefixtures("init_db")
def test_frozen_v1_0_tasks_run_unchanged_without_raw_data(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    run = make_executor(frozen_env.calib_dir)
    task = frozen_task("CheckFrozenT1")

    _, result = run.execute(task, connected_backend(STORED), "0")

    assert result.success, result.message
    assert saved_paths(run, "CheckFrozenT1", "0") == []
