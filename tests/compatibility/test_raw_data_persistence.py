"""Raw data a plugin task returns reaches NetCDF files through the core TaskExecutor.

The tasks here use contract 1.1.0 additions (``raw_data_policy``); the frozen ``sdk_v1_0``
plugins, which predate the policy, must keep running unchanged with no raw data saved and no
warning.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    OutputParameterSpec,
    PostProcessResult,
    PreFitRawData,
    PreProcessResult,
    RawDataPolicy,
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

ARTIFACTS_LOGGER = "qdash.workflow.engine.task.artifacts"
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


class RawLabTask(BaseTask):
    """Measures a sweep; subclasses choose the policy and how postprocess ends."""

    name = ""
    backend = "raw_lab"
    task_type = "qubit"
    raw_data_policy: ClassVar[RawDataPolicy] = "required"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "qubit_frequency": OutputParameterSpec(unit=Unit.GHz),
    }
    outcome: ClassVar[str] = "ok"
    extracted: ClassVar[bool] = True

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        return PreProcessResult()

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result={"qids": [qid]})

    @override
    def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        return RunResult(raw_result={"qids": qids})

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        return [sweep(qid) for qid in run_result.raw_result["qids"]] if self.extracted else []

    @override
    def extract_batch_raw_data(
        self, backend: BaseBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        return {qid: [sweep(qid)] if self.extracted else [] for qid in qids}

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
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

        class CheckSweepDropsData(RawLabTask):
            name = "CheckSweepDropsData"
            extracted = False

        class CheckSweepOptional(RawLabTask):
            name = "CheckSweepOptional"
            raw_data_policy = "optional"
            extracted = False

        class ConfigureLab(RawLabTask):
            name = "ConfigureLab"
            raw_data_policy = "none"
            extracted = False

        yield {
            task.name: task
            for task in (
                CheckSweep,
                CheckSweepRaises,
                CheckSweepRejected,
                CheckSweepDropsData,
                CheckSweepOptional,
                ConfigureLab,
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

    with pytest.raises(TaskExecutionError, match="fit diverged"):
        run.execute_batch(tasks["CheckSweepRaises"](), connected(), QIDS)

    for qid in QIDS:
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
def test_missing_required_raw_data_logs_a_structured_warning(
    tasks: dict[str, type[RawLabTask]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    run = make_executor(tmp_path)

    with caplog.at_level(logging.WARNING, logger=ARTIFACTS_LOGGER):
        _, result = run.execute(tasks["CheckSweepDropsData"](), connected(), "0")
        run.execute_batch(tasks["CheckSweepDropsData"](), connected(), ["1"])

    assert result.success, result.message
    assert saved_paths(run, "CheckSweepDropsData", "0") == []
    warnings = [record for record in caplog.records if record.name == ARTIFACTS_LOGGER]
    assert [(vars(r)["event"], vars(r)["task_name"], vars(r)["qid"]) for r in warnings] == [
        ("raw_data_missing", "CheckSweepDropsData", "0"),
        ("raw_data_missing", "CheckSweepDropsData", "1"),
    ]
    assert all(vars(record)["raw_data_policy"] == "required" for record in warnings)


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("task_name", ["CheckSweepOptional", "ConfigureLab"])
def test_optional_or_no_raw_data_may_be_missing_without_a_warning(
    tasks: dict[str, type[RawLabTask]],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    task_name: str,
) -> None:
    run = make_executor(tmp_path)

    with caplog.at_level(logging.WARNING, logger=ARTIFACTS_LOGGER):
        _, result = run.execute(tasks[task_name](), connected(), "0")
        run.execute_batch(tasks[task_name](), connected(), ["1"])

    assert result.success, result.message
    assert saved_paths(run, task_name, "0") == []
    assert saved_paths(run, task_name, "1") == []
    assert not [record for record in caplog.records if record.name == ARTIFACTS_LOGGER]


@pytest.mark.usefixtures("init_db")
def test_frozen_v1_0_tasks_run_unchanged_without_raw_data_or_warnings(
    frozen_env: FrozenEnv, caplog: pytest.LogCaptureFixture
) -> None:
    frozen_env.install(HEALTHY)
    run = make_executor(frozen_env.calib_dir)
    task = frozen_task("CheckFrozenT1")

    with caplog.at_level(logging.WARNING, logger=ARTIFACTS_LOGGER):
        _, result = run.execute(task, connected_backend(STORED), "0")

    assert result.success, result.message
    assert type(task).raw_data_policy == "optional"
    assert saved_paths(run, "CheckFrozenT1", "0") == []
    assert not [record for record in caplog.records if record.name == ARTIFACTS_LOGGER]
