"""Tests for TaskExecutor."""

import asyncio
import concurrent.futures
from collections.abc import Iterator, Mapping
from typing import Any, ClassVar, cast
from unittest.mock import ANY, MagicMock

import plotly.graph_objects as go
import pytest
from typing_extensions import override

from qdash.common.plugins import clear_event_bus, get_event_bus
from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
from qdash.plugin_sdk import (
    BatchRunner,
    InputParameterModel,
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    ParameterModel,
    PluginEvent,
    PostProcessResult,
    PreProcessResult,
    RunParameterModel,
    RunResult,
    TaskCompletedEvent,
    TaskFailedEvent,
)
from qdash.workflow.engine.task.executor import TaskExecutor
from qdash.workflow.engine.task.parameter_resolver import TaskParameterResolver
from qdash.workflow.engine.task.result_processor import (
    FidelityValidationError,
    OutputValueValidationError,
    R2ValidationError,
)
from qdash.workflow.engine.task.types import TaskExecutionError, TaskProtocol


class CancelledRun(Exception):
    """Named like ``prefect.exceptions.CancelledRun``, which is matched by name."""


class ExternalSignal(BaseException):
    """Named like ``prefect.exceptions.ExternalSignal``, which is matched by name."""


class TerminationSignal(ExternalSignal):
    """Named like Prefect's ``TerminationSignal``, raised in a flow on SIGTERM."""


class _HardwareStateError(RuntimeError):
    """A plugin error that left the hardware state unknown."""

    abort_batch_retry = True


class MockTask:
    """Mock task for testing."""

    persist_calibration_note = True
    is_mux_level = False
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}
    batch_runner: BatchRunner | None = None

    def __init__(
        self,
        name: str = "CheckRabi",
        task_type: str = "qubit",
        r2_threshold: float = 0.7,
        backend: str = "qubex_emulator",
    ) -> None:
        self.name = name
        self._task_type = task_type
        self.r2_threshold = r2_threshold
        self.backend = backend
        self.input_parameters: dict[str, Any] = {}
        self.input_parameters_from_snapshot = False
        self.input_overrides: dict[str, Any] = {}
        self.run_overrides: dict[str, Any] = {}
        self.run_parameters: dict[str, Any] = {}
        self.resolve_run_parameters_callback: Any = None

    def get_name(self) -> str:
        return self.name

    def get_task_type(self) -> str:
        return self._task_type

    def is_qubit_task(self) -> bool:
        return self._task_type == "qubit"

    def is_coupling_task(self) -> bool:
        return self._task_type == "coupling"

    def preprocess(self, backend: Any, qid: str) -> PreProcessResult:
        return PreProcessResult(input_parameters={"param1": InputParameterModel(value=1.0)})

    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        pass

    def prepare_run(self, backend: Any, qid: str) -> None:
        pass

    def resolve_run_parameters(self, backend: Any, qid: str) -> None:
        if self.resolve_run_parameters_callback is not None:
            self.resolve_run_parameters_callback(backend, qid)

    def run(self, backend: Any, qid: str) -> RunResult:
        return RunResult(raw_result={"data": [1, 2, 3]}, r2={"0": 0.95})

    def batch_run(self, backend: Any, qids: list[str]) -> RunResult:
        return RunResult(raw_result={qid: {"data": [1, 2, 3]} for qid in qids})

    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        return []

    def extract_batch_raw_data(
        self, backend: Any, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        return {qid: [] for qid in qids}

    def postprocess(
        self, backend: Any, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        return PostProcessResult(
            output_parameters={"qubit_frequency": OutputParameterModel(value=5.0)},
            figures=[],
            raw_data=[],
        )

    def attach_task_id(self, task_id: str) -> dict[str, OutputParameterModel]:
        return {}


class MockSession:
    """Mock session for testing."""

    name = "test-session"

    def update_note(self, key: str, value: Any) -> None:
        pass


class TestTaskExecutorInit:
    """Test TaskExecutor initialization."""

    def test_init_with_all_dependencies(self) -> None:
        """Test initialization with all dependencies provided."""
        state_manager = MagicMock()
        result_processor = MagicMock()
        data_saver = MagicMock()

        executor = TaskExecutor(
            state_manager=state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            result_processor=result_processor,
            data_saver=data_saver,
        )

        assert executor.state_manager == state_manager
        assert executor.result_processor == result_processor
        assert executor.data_saver == data_saver
        assert executor.execution_id == "exec-001"
        assert executor.task_manager_id == "tm-001"

    def test_effective_input_validation_fails_without_mutating_value(self) -> None:
        class DeclaredTask(MockTask):
            input_spec: ClassVar = {
                "amplitude": InputParameterSpec(
                    resolution="database_or_default",
                    user_override="allowed",
                    default=0.1,
                    greater_than=0.0,
                    less_than=1.0,
                )
            }

        task = DeclaredTask()
        task.input_parameters["amplitude"] = ParameterModel(value=2.0)

        with pytest.raises(ValueError, match="must be less than"):
            TaskParameterResolver.validate_effective_inputs(task)

        assert task.input_parameters["amplitude"].value == 2.0

    def test_init_creates_default_dependencies(self) -> None:
        """Test initialization creates default dependencies if not provided."""
        state_manager = MagicMock()

        executor = TaskExecutor(
            state_manager=state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
        )

        assert executor.result_processor is not None
        assert executor.data_saver is not None


class TestTaskExecutorExecuteTask:
    """Test TaskExecutor.execute_task method."""

    @pytest.fixture
    def event_hook(self) -> Iterator[list[PluginEvent]]:
        """Record the task events the executor emits through the process-wide bus."""
        received: list[PluginEvent] = []
        clear_event_bus()
        get_event_bus().register_hook(
            "record", received.append, events=("task.completed", "task.failed")
        )
        yield received
        clear_event_bus()

    @pytest.fixture
    def mock_state_manager(self) -> MagicMock:
        """Create a mock state manager."""
        state_manager = MagicMock()
        state_manager.get_task.return_value = QubitTaskModel(
            name="CheckRabi",
            qid="0",
            task_id="task-001",
            status=TaskStatusModel.RUNNING,
        )
        return state_manager

    @pytest.fixture
    def mock_result_processor(self) -> MagicMock:
        """Create a mock result processor."""
        processor = MagicMock()
        processor.validate_r2.return_value = True
        processor.attach_metadata.return_value = {
            "qubit_frequency": ParameterModel(
                value=5.0, execution_id="exec-001", task_id="task-001"
            )
        }
        return processor

    @pytest.fixture
    def mock_data_saver(self) -> MagicMock:
        """Create a mock data saver."""
        saver = MagicMock()
        saver.save_figures.return_value = ([], [])
        saver.save_raw_data.return_value = []
        return saver

    @pytest.fixture
    def executor(
        self,
        mock_state_manager: MagicMock,
        mock_result_processor: MagicMock,
        mock_data_saver: MagicMock,
    ) -> TaskExecutor:
        """Create an executor with mocked dependencies."""
        return TaskExecutor(
            state_manager=mock_state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            result_processor=mock_result_processor,
            data_saver=mock_data_saver,
        )

    def test_execute_task_success(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Test successful task execution."""
        task = MockTask()
        session: Any = MockSession()

        result = executor.execute_task(task, session, "0")

        assert result["success"] is True
        assert result["task_name"] == "CheckRabi"
        assert result["qid"] == "0"
        mock_state_manager.start_task.assert_called_once_with("CheckRabi", "qubit", "0")
        mock_state_manager.end_task.assert_called_once_with("CheckRabi", "qubit", "0")

    def test_execute_task_calls_preprocess(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Test execute_task calls preprocess and stores input parameters."""
        task = MockTask()
        session: Any = MockSession()

        executor.execute_task(task, session, "0")

        mock_state_manager.put_input_parameters.assert_called_once()
        call_args = mock_state_manager.put_input_parameters.call_args
        assert call_args[0][0] == "CheckRabi"
        assert "param1" in call_args[0][1]
        assert call_args[0][1]["param1"].value == 1.0

    def test_task_input_override_replaces_preprocess_value_without_snapshot_loader(
        self, executor: TaskExecutor
    ) -> None:
        """A workflow input override wins over the database value loaded in preprocess."""

        class DeclaredTask(MockTask):
            input_spec: ClassVar = {
                "coarse_control_amplitude": InputParameterSpec.required_database(
                    greater_than=0.0,
                )
            }

            @override
            def preprocess(self, backend: Any, qid: str) -> PreProcessResult:
                self.input_parameters["coarse_control_amplitude"] = InputParameterModel(value=0.2)
                return PreProcessResult(input_parameters=self.input_parameters)

            @override
            def run(self, backend: Any, qid: str) -> RunResult:
                backend.used_value = self.input_parameters["coarse_control_amplitude"].value
                return super().run(backend, qid)

        task = DeclaredTask()
        task.input_overrides = {"coarse_control_amplitude": 0.05}
        session: Any = MockSession()

        result = executor.execute_task(task, session, "0")

        assert result["success"] is True
        assert session.used_value == 0.05

    def test_execute_batch_rejects_task_input_overrides(self, executor: TaskExecutor) -> None:
        """Batch execution has no preprocess step, so an input override cannot apply."""
        task: Any = MockTask()
        task.input_overrides = {"control_amplitude": 0.05}
        task.batch_run = MagicMock()
        session: Any = MockSession()

        with pytest.raises(ValueError, match="does not support calibration input overrides"):
            executor.execute_batch(task, session, ["0", "4"])

        task.batch_run.assert_not_called()

    def test_execute_task_handles_no_run_result(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Test execute_task handles task with no run result."""
        task: Any = MockTask()
        task.run = MagicMock(return_value=None)
        session: Any = MockSession()

        result = executor.execute_task(task, session, "0")

        assert result["success"] is True
        assert result["message"] == "Completed without run result"
        mock_state_manager.update_task_status_to_completed.assert_called_once()

    def test_execute_does_not_snapshot_chip_history_per_task(self, executor: TaskExecutor) -> None:
        """Chip history is left to the execution's finish, not rewritten by each task."""
        task: Any = MockTask()
        task.run = MagicMock(return_value=None)
        session: Any = MockSession()
        execution_record = MagicMock(project_id="proj-1", chip_id="chip-1")
        execution_record.merge_calib_data.return_value = execution_record
        history_recorder = MagicMock()
        executor.history_recorder = history_recorder

        executor.execute(task, session, "0", execution_record)

        history_recorder.create_chip_history_snapshot.assert_not_called()
        execution_record.merge_calib_data.assert_called()

    @pytest.mark.parametrize("update_calibration_parameters", [False, True])
    def test_execute_keeps_history_and_artifacts_when_updates_are_disabled(
        self,
        mock_state_manager: MagicMock,
        mock_result_processor: MagicMock,
        mock_data_saver: MagicMock,
        update_calibration_parameters: bool,
    ) -> None:
        """Disabling updates suppresses write-back only; the run is still recorded."""
        from unittest.mock import patch

        import plotly.graph_objects as go

        model = mock_state_manager.get_task.return_value
        # The executor replaces each model with its serialized dict on save.
        output_parameters: dict[str, Any] = {"qubit_frequency": ParameterModel(value=5.0)}
        model.output_parameters = output_parameters
        executor = TaskExecutor(
            state_manager=mock_state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            result_processor=mock_result_processor,
            data_saver=mock_data_saver,
            update_calibration_parameters=update_calibration_parameters,
        )
        history_recorder = MagicMock()
        executor.history_recorder = history_recorder
        execution_record = MagicMock(project_id="proj-1", chip_id="chip-1")
        execution_record.merge_calib_data.return_value = execution_record
        backend: Any = MagicMock()
        backend.name = "qubex_emulator"

        with (
            patch("qdash.repository.MongoQubitCalibrationRepository") as qubit_repo,
            patch("qdash.repository.MongoCouplingCalibrationRepository"),
            patch.object(backend, "create_params_updater"),
        ):
            task: Any = MockTask()
            task.postprocess = MagicMock(
                return_value=PostProcessResult(
                    output_parameters={"qubit_frequency": OutputParameterModel(value=5.0)},
                    figures=[go.Figure()],
                    raw_data=[],
                )
            )
            executor.execute(task, backend, "0", execution_record)

        # The start record, its refresh after run-parameter resolution, the end
        # record and the artifacts are saved either way.
        assert history_recorder.record_task_result.call_count == 3
        mock_data_saver.save_figures.assert_called_once()
        assert qubit_repo.return_value.update_calib_data.called is update_calibration_parameters
        if not update_calibration_parameters:
            assert model.output_parameters["qubit_frequency"]["database_updated"] is False

    def test_execute_batch_calls_batch_run_once(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Test batch execution calls batch_run once for all qids."""
        task: Any = MockTask()
        task.run = MagicMock(return_value=RunResult(raw_result={}))
        task.batch_run = MagicMock(return_value=RunResult(raw_result={"0": {}, "4": {}}))
        task.postprocess = MagicMock(
            return_value=PostProcessResult(
                output_parameters={"qubit_frequency": OutputParameterModel(value=5.0)},
                figures=[],
                raw_data=[],
            )
        )
        session: Any = MockSession()

        _, results = executor.execute_batch(task, session, ["0", "4"])

        assert set(results) == {"0", "4"}
        assert all(result.success for result in results.values())
        task.batch_run.assert_called_once_with(session, ["0", "4"])
        task.run.assert_not_called()
        assert mock_state_manager.start_task.call_count == 2
        assert mock_state_manager.end_task.call_count == 2

    @pytest.mark.parametrize(
        "cause",
        [
            pytest.param(asyncio.CancelledError, id="asyncio-cancelled"),
            pytest.param(concurrent.futures.CancelledError, id="futures-cancelled"),
            pytest.param(lambda: CancelledRun("cancelled"), id="prefect-cancelled-run"),
            pytest.param(lambda: _HardwareStateError("port unknown"), id="abort-batch-retry"),
            pytest.param(
                lambda: ExceptionGroup("stop", [concurrent.futures.CancelledError()]),
                id="grouped-cancellation",
            ),
            pytest.param(lambda: TerminationSignal(15), id="termination-signal"),
            pytest.param(lambda: ExternalSignal("stop"), id="external-signal"),
            pytest.param(
                lambda: BaseExceptionGroup("stop", [TerminationSignal(15)]),
                id="grouped-termination-signal",
            ),
        ],
    )
    def test_a_postprocess_error_linked_to_a_batch_ending_error_propagates(
        self, executor: TaskExecutor, mock_state_manager: MagicMock, cause: Any
    ) -> None:
        """A ValueError raised while handling a cancellation or hardware error is not a qid failure."""
        task: Any = MockTask()
        task.batch_run = MagicMock(return_value=RunResult(raw_result={"0": {}, "4": {}}))
        linked = cause()

        def postprocess(_backend: Any, _execution_id: str, _run: Any, qid: str) -> Any:
            if qid == "0":
                raise ValueError("interrupted during fit") from linked
            return PostProcessResult(output_parameters={})

        task.postprocess = postprocess
        session: Any = MockSession()

        with pytest.raises(ValueError, match="interrupted during fit") as raised:
            executor.execute_batch(task, session, ["0", "4"])

        assert raised.value.__cause__ is linked

    def test_a_plain_postprocess_value_error_fails_only_its_qid(
        self, executor: TaskExecutor
    ) -> None:
        task: Any = MockTask()
        task.batch_run = MagicMock(return_value=RunResult(raw_result={"0": {}, "4": {}}))

        def postprocess(_backend: Any, _execution_id: str, _run: Any, qid: str) -> Any:
            if qid == "0":
                raise ValueError("fit failed")
            return PostProcessResult(output_parameters={})

        task.postprocess = postprocess
        session: Any = MockSession()

        _, results = executor.execute_batch(task, session, ["0", "4"])

        assert results["0"].success is False
        assert results["4"].success is True

    def test_execute_batch_re_records_run_parameters_a_batch_run_changed(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Only the qid whose sweep batch_run widened is recorded again, after the run."""
        narrow = RunParameterModel(value=(4.0, 4.4, 0.005), value_type="tuple")
        widened = RunParameterModel(value=(3.0, 5.75, 0.005), value_type="tuple")
        events: list[str] = []

        class WideningTask(MockTask):
            @override
            def batch_run(self, backend: Any, qids: list[str]) -> RunResult:
                events.append("batch_run")
                return RunResult(raw_result={qid: {} for qid in qids})

            def post_batch_run_parameters(self, qid: str) -> dict[str, RunParameterModel] | None:
                return {"frequency_range": widened} if qid == "4" else None

        task = WideningTask()
        task.run_parameters = {"frequency_range": narrow}
        mock_state_manager.put_run_parameters.side_effect = lambda _name, params, _type, qid: (
            events.append(f"put:{qid}:{params['frequency_range']['value']}")
        )

        executor.execute_batch(task, MockSession(), ["0", "4"])  # ty: ignore[invalid-argument-type]

        assert events == [
            "put:0:(4.0, 4.4, 0.005)",
            "put:4:(4.0, 4.4, 0.005)",
            "batch_run",
            "put:4:(3.0, 5.75, 0.005)",
        ]

    def test_execute_batch_records_a_widened_sweep_when_batch_run_fails_later(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """A qid widened before batch_run failed still records the sweep it measured."""
        narrow = RunParameterModel(value=(4.0, 4.4, 0.005), value_type="tuple")
        widened = RunParameterModel(value=(3.0, 5.75, 0.005), value_type="tuple")
        widened_qids: set[str] = set()
        events: list[str] = []

        class FailingAfterWideningTask(MockTask):
            @override
            def batch_run(self, backend: Any, qids: list[str]) -> RunResult:
                widened_qids.add("0")
                raise RuntimeError("instrument timeout on qid 4")

            def post_batch_run_parameters(self, qid: str) -> dict[str, RunParameterModel] | None:
                return {"frequency_range": widened} if qid in widened_qids else None

        task = FailingAfterWideningTask()
        task.run_parameters = {"frequency_range": narrow}
        mock_state_manager.put_run_parameters.side_effect = lambda _name, params, _type, qid: (
            events.append(f"put:{qid}:{params['frequency_range']['value']}")
        )

        with pytest.raises(TaskExecutionError) as raised:
            executor.execute_batch(task, MockSession(), ["0", "4"])  # ty: ignore[invalid-argument-type]

        assert isinstance(raised.value.__cause__, RuntimeError)
        assert str(raised.value.__cause__) == "instrument timeout on qid 4"
        assert events[-1] == "put:0:(3.0, 5.75, 0.005)"
        assert "put:4:(3.0, 5.75, 0.005)" not in events

    def test_execute_batch_keeps_the_batch_run_error_when_recording_also_fails(
        self,
        executor: TaskExecutor,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A recording failure after a failed batch_run is logged, not raised over it."""
        task: Any = MockTask()
        task.batch_run = MagicMock(side_effect=RuntimeError("instrument timeout"))
        record = MagicMock(side_effect=OSError("database unavailable"))
        executor._parameter_resolver.record_post_batch_run_parameters = record

        with caplog.at_level("ERROR"), pytest.raises(TaskExecutionError) as raised:
            executor.execute_batch(task, MockSession(), ["0", "4"])  # ty: ignore[invalid-argument-type]

        record.assert_called_once_with(task, ANY, ["0", "4"])
        assert isinstance(raised.value.__cause__, RuntimeError)
        assert str(raised.value.__cause__) == "instrument timeout"
        assert "Failed to record post-batch run parameters" in caplog.text
        assert "database unavailable" in caplog.text

    def test_execute_batch_does_not_snapshot_chip_history(self, executor: TaskExecutor) -> None:
        """A batch records each qid's result but leaves chip history to the execution."""
        task: Any = MockTask()
        task.batch_run = MagicMock(return_value=None)
        session: Any = MockSession()
        execution_record = MagicMock(project_id="proj-1", chip_id="chip-1")
        execution_record.merge_calib_data.return_value = execution_record
        history_recorder = MagicMock()
        executor.history_recorder = history_recorder

        executor.execute_batch(task, session, ["0", "4"], execution_record)

        history_recorder.create_chip_history_snapshot.assert_not_called()
        # One start record and one final record per qid.
        assert history_recorder.record_task_result.call_count == 4

    def test_execute_batch_continues_after_qid_validation_error(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Test batch execution records per-qid validation failures without aborting."""
        task: Any = MockTask()
        task.batch_run = MagicMock(return_value=RunResult(raw_result={"0": {}, "4": {}}))

        def postprocess(
            _session: Any, _execution_id: str, _run_result: RunResult, qid: str
        ) -> PostProcessResult:
            if qid == "0":
                return PostProcessResult(
                    output_parameters={"qubit_frequency": OutputParameterModel(value=0.0)},
                    figures=[],
                    raw_data=[],
                    validation_error="Qubit frequency too low for qid=0",
                )
            return PostProcessResult(
                output_parameters={"qubit_frequency": OutputParameterModel(value=5.0)},
                figures=[],
                raw_data=[],
            )

        task.postprocess = MagicMock(side_effect=postprocess)
        session: Any = MockSession()

        _, results = executor.execute_batch(task, session, ["0", "4"])

        assert results["0"].success is False
        assert results["0"].message == "Qubit frequency too low for qid=0"
        assert results["4"].success is True
        assert results["4"].message == "Completed"
        assert task.postprocess.call_count == 2
        mock_state_manager.update_task_status_to_failed.assert_called()
        mock_state_manager.update_task_status_to_completed.assert_called()

    def test_execute_batch_records_one_outcome_per_qid_when_a_later_qid_raises(
        self,
        executor: TaskExecutor,
        mock_state_manager: MagicMock,
        event_hook: list[PluginEvent],
    ) -> None:
        task: Any = MockTask()
        task.batch_run = MagicMock(return_value=RunResult(raw_result={"0": {}, "4": {}}))

        def postprocess(
            _session: Any, _execution_id: str, _run_result: RunResult, qid: str
        ) -> PostProcessResult:
            if qid == "0":
                return PostProcessResult(
                    output_parameters={"qubit_frequency": OutputParameterModel(value=0.0)},
                    validation_error="Qubit frequency too low for qid=0",
                )
            raise RuntimeError("qid 4 crashed")

        task.postprocess = MagicMock(side_effect=postprocess)

        _, results = executor.execute_batch(task, MockSession(), ["0", "4"])  # ty: ignore[invalid-argument-type]

        assert not results["0"].success
        assert not results["4"].success

        failures = [event for event in event_hook if isinstance(event, TaskFailedEvent)]
        assert len(failures) == len(event_hook)
        assert [(event.qid, event.error) for event in failures] == [
            ("0", "Qubit frequency too low for qid=0"),
            ("4", "qid 4 crashed"),
        ]
        failed = mock_state_manager.update_task_status_to_failed.call_args_list
        assert [(call.args[3], call.args[1]) for call in failed] == [
            ("0", "Qubit frequency too low for qid=0"),
            ("4", "qid 4 crashed"),
        ]

    def test_execute_batch_saves_qid_raw_data_before_postprocess(
        self, executor: TaskExecutor, mock_data_saver: MagicMock
    ) -> None:
        """Test batch artifacts are distributed and saved before postprocessing."""
        mock_task = MockTask()
        original_postprocess = mock_task.postprocess
        task: Any = mock_task
        events: list[str] = []
        task.extract_batch_raw_data = MagicMock(
            return_value={"0": [{"raw": [1]}], "4": [{"raw": [2]}]}
        )

        def record_postprocess(*args: Any) -> PostProcessResult:
            events.append(f"postprocess:{args[-1]}")
            return original_postprocess(*args)

        def record_save(
            raw_data: list[Any], _name: str, _type: str, qid: str, **_kwargs: Any
        ) -> list[str]:
            events.append(f"save:{qid}")
            return [f"/{qid}.nc"]

        task.postprocess = MagicMock(side_effect=record_postprocess)
        mock_data_saver.save_raw_data.side_effect = record_save
        session: Any = MockSession()

        executor.execute_batch(task, session, ["0", "4"])

        task.extract_batch_raw_data.assert_called_once()
        assert events == ["save:0", "save:4", "postprocess:0", "postprocess:4"]

    def test_execute_task_validates_r2(
        self, executor: TaskExecutor, mock_result_processor: MagicMock
    ) -> None:
        """Test execute_task validates R² values."""
        task = MockTask()
        session: Any = MockSession()

        executor.execute_task(task, session, "0")

        mock_result_processor.validate_r2.assert_called_once()
        call_args = mock_result_processor.validate_r2.call_args
        assert call_args[0][0] == {"0": 0.95}  # r2 dict
        assert call_args[0][1] == "0"  # qid
        assert call_args[0][2] == 0.7  # threshold from task

    def test_execute_task_raises_on_r2_validation_failure(
        self,
        executor: TaskExecutor,
        mock_result_processor: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        """Test execute_task raises on R² validation failure."""
        mock_result_processor.validate_r2.side_effect = R2ValidationError("R² value too low")
        task = MockTask()
        session: Any = MockSession()

        with pytest.raises(ValueError, match="R² value too low"):
            executor.execute_task(task, session, "0")

        mock_state_manager.update_task_status_to_failed.assert_called_once()

    @pytest.mark.parametrize(
        "error",
        [
            FidelityValidationError("Fidelity exceeds 100%"),
            OutputValueValidationError("Output value is not a finite number"),
        ],
        ids=["fidelity", "output-value"],
    )
    def test_execute_task_raises_value_error_when_outputs_are_rejected(
        self,
        executor: TaskExecutor,
        mock_result_processor: MagicMock,
        mock_state_manager: MagicMock,
        error: Exception,
    ) -> None:
        """A rejected output fails the task as a ValueError and attaches no metadata."""
        mock_result_processor.validate_outputs.side_effect = error
        task = MockTask()
        session: Any = MockSession()

        with pytest.raises(ValueError, match=str(error)):
            executor.execute_task(task, session, "0")

        mock_result_processor.attach_metadata.assert_not_called()
        mock_state_manager.put_output_parameters.assert_not_called()
        mock_state_manager.update_task_status_to_failed.assert_called_once()

    def test_execute_task_raises_task_execution_error_on_exception(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Test execute_task raises TaskExecutionError on unexpected exception."""
        task: Any = MockTask()
        task.run = MagicMock(side_effect=RuntimeError("Unexpected error"))
        session: Any = MockSession()

        with pytest.raises(TaskExecutionError, match="Task CheckRabi failed"):
            executor.execute_task(task, session, "0")

        mock_state_manager.update_task_status_to_failed.assert_called_once()

    def test_execute_task_emits_task_completed_to_plugin_hooks(
        self, executor: TaskExecutor, event_hook: list[PluginEvent]
    ) -> None:
        executor.execute_task(MockTask(), MockSession(), "0")  # ty: ignore[invalid-argument-type]

        assert event_hook == [
            TaskCompletedEvent(
                execution_id="exec-001",
                task_name="CheckRabi",
                qid="0",
                backend="test-session",
                status="completed",
            )
        ]

    def test_execute_task_emits_task_failed_and_survives_a_raising_hook(
        self, executor: TaskExecutor, event_hook: list[PluginEvent]
    ) -> None:
        def explode(event: PluginEvent) -> None:
            raise RuntimeError("hook broke")

        get_event_bus().register_hook("explode", explode)
        task: Any = MockTask()
        task.run = MagicMock(side_effect=RuntimeError("Unexpected error"))

        with pytest.raises(TaskExecutionError, match="Unexpected error"):
            executor.execute_task(task, MockSession(), "0")  # ty: ignore[invalid-argument-type]

        assert event_hook == [
            TaskFailedEvent(
                execution_id="exec-001",
                task_name="CheckRabi",
                qid="0",
                backend="test-session",
                error="Unexpected error",
            )
        ]

    def test_execute_task_always_calls_end_task(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Test execute_task always calls end_task even on failure."""
        task: Any = MockTask()
        task.run = MagicMock(side_effect=RuntimeError("Error"))
        session: Any = MockSession()

        with pytest.raises(TaskExecutionError):
            executor.execute_task(task, session, "0")

        # end_task should always be called (in finally block)
        mock_state_manager.end_task.assert_called_once()

    def test_execute_task_saves_figures(
        self, executor: TaskExecutor, mock_data_saver: MagicMock
    ) -> None:
        """Test execute_task saves figures from postprocess result."""
        import plotly.graph_objects as go

        task: Any = MockTask()
        fig = go.Figure()
        task.postprocess = MagicMock(
            return_value=PostProcessResult(
                output_parameters={},
                figures=[fig],
                raw_data=[],
            )
        )
        session: Any = MockSession()

        executor.execute_task(task, session, "0")

        mock_data_saver.save_figures.assert_called_once()

    def test_execute_task_saves_extracted_raw_data_before_postprocess(
        self, executor: TaskExecutor, mock_data_saver: MagicMock
    ) -> None:
        """Test run-result artifacts are persisted before postprocessing."""
        mock_task = MockTask()
        original_postprocess = mock_task.postprocess
        task: Any = mock_task
        events: list[str] = []
        task.extract_raw_data = MagicMock(return_value=[{"raw": [1, 2]}])

        def record_postprocess(*args: Any) -> PostProcessResult:
            events.append("postprocess")
            return original_postprocess(*args)

        def record_save(*args: Any, **_kwargs: Any) -> list[str]:
            events.append("save")
            return []

        task.postprocess = MagicMock(side_effect=record_postprocess)
        mock_data_saver.save_raw_data.side_effect = record_save
        session: Any = MockSession()

        executor.execute_task(task, session, "0")

        assert events == ["save", "postprocess"]

    def test_execute_task_saves_raw_data(
        self, executor: TaskExecutor, mock_data_saver: MagicMock
    ) -> None:
        """Test execute_task saves raw data from postprocess result."""
        task: Any = MockTask()
        task.postprocess = MagicMock(
            return_value=PostProcessResult(
                output_parameters={},
                figures=[],
                raw_data=[{"x": [1, 2], "y": [3, 4]}],
            )
        )
        session: Any = MockSession()

        executor.execute_task(task, session, "0")

        mock_data_saver.save_raw_data.assert_called_once()

    def test_execute_task_processes_output_parameters(
        self,
        executor: TaskExecutor,
        mock_result_processor: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        """Test execute_task processes and stores output parameters."""
        task = MockTask()
        session: Any = MockSession()

        result = executor.execute_task(task, session, "0")

        mock_result_processor.validate_outputs.assert_called_once()
        mock_result_processor.attach_metadata.assert_called_once()
        mock_state_manager.put_output_parameters.assert_called_once()
        # calib_data is keyed by publish targets; an undeclared output publishes as itself.
        put_kwargs = mock_state_manager.put_output_parameters.call_args.kwargs
        assert put_kwargs["publish_targets"] == {"qubit_frequency": ("qubit_frequency",)}
        assert "output_parameters" in result

    def test_execute_task_returns_r2_in_result(
        self,
        executor: TaskExecutor,
        mock_state_manager: MagicMock,
    ) -> None:
        """Test execute_task returns and persists R² as a quality metric."""
        task = MockTask()
        session: Any = MockSession()

        result = executor.execute_task(task, session, "0")

        assert result["r2"] == {"0": 0.95}
        assert mock_state_manager.get_task.return_value.quality_metrics == {"r2": 0.95}

    def test_execute_task_records_run_parameters(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Test execute_task records run_parameters when present."""
        task = MockTask()
        task.run_parameters = {
            "shots": RunParameterModel(value=1024, value_type="int", description="Number of shots"),
            "interval": RunParameterModel(value=150, value_type="int", unit="us"),
        }
        session: Any = MockSession()

        executor.execute_task(task, session, "0")

        mock_state_manager.put_run_parameters.assert_called_once()
        call_args = mock_state_manager.put_run_parameters.call_args[0]
        assert call_args[0] == "CheckRabi"  # task_name
        assert "shots" in call_args[1]  # run_params dict
        assert "interval" in call_args[1]
        assert call_args[1]["shots"]["value"] == 1024
        assert call_args[2] == "qubit"  # task_type
        assert call_args[3] == "0"  # qid

    def test_execute_task_resolves_run_parameters_before_recording(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        task = MockTask()
        task.run_parameters = {
            "frequency_range": RunParameterModel(value=None, value_type="np.arange")
        }

        def resolve_run_parameters(_backend: Any, _qid: str) -> None:
            task.run_parameters["frequency_range"].value = (5.75, 6.75, 0.002)

        task.resolve_run_parameters_callback = resolve_run_parameters
        session: Any = MockSession()

        executor.execute_task(task, session, "0")

        recorded = mock_state_manager.put_run_parameters.call_args.args[1]
        assert recorded["frequency_range"]["value"] == (5.75, 6.75, 0.002)

    def test_execute_task_records_effective_run_parameters(
        self, executor: TaskExecutor, mock_state_manager: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        task = MockTask()
        task.run_parameters = {"center_frequency": RunParameterModel(unit="GHz")}
        original_run = task.run

        def run(backend: Any, qid: str) -> RunResult:
            task.run_parameters["center_frequency"].value = 4.7
            return original_run(backend, qid)

        monkeypatch.setattr(task, "run", run)
        session: Any = MockSession()
        executor.execute_task(task, session, "0")

        records = mock_state_manager.put_run_parameters.call_args_list
        assert [record.args[1]["center_frequency"]["value"] for record in records] == [None, 4.7]

    def test_execute_task_skips_empty_run_parameters(
        self, executor: TaskExecutor, mock_state_manager: MagicMock
    ) -> None:
        """Test execute_task does not call put_run_parameters when empty."""
        task = MockTask()
        task.run_parameters = {}
        session: Any = MockSession()

        executor.execute_task(task, session, "0")

        mock_state_manager.put_run_parameters.assert_not_called()


class _WindowedTask(MockTask):
    """Task whose run parameter derives from a database-resolved input."""

    input_spec: ClassVar = {
        "window": InputParameterSpec(
            resolution="database_or_default",
            user_override="allowed",
            default=0.0,
            greater_than=0.0,
        ),
        "width": InputParameterSpec(
            resolution="database_or_default",
            user_override="allowed",
            default=0.0,
        ),
    }

    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events
        self.input_parameters = {
            "window": InputParameterModel(value=None),
            "width": InputParameterModel(value=None),
        }
        self.run_parameters = {
            "frequency_range": RunParameterModel(value=None, value_type="np.arange")
        }
        self.resolved_inputs: dict[str, Any] = {}

    @override
    def preprocess(self, backend: Any, qid: str) -> PreProcessResult:
        self.events.append("preprocess")
        self.input_parameters["window"].value = 4.0
        self.input_parameters["width"].value = 0.2
        return PreProcessResult(input_parameters=self.input_parameters)

    @override
    def resolve_run_parameters(self, backend: Any, qid: str) -> None:
        self.events.append("resolve_run_parameters")
        self.resolved_inputs = {k: v.value for k, v in self.input_parameters.items()}
        window = self.input_parameters["window"].value
        width = self.input_parameters["width"].value
        self.run_parameters["frequency_range"].value = (window, window + width, 0.005)

    @override
    def prepare_run(self, backend: Any, qid: str) -> None:
        self.events.append("prepare_run")

    @override
    def run(self, backend: Any, qid: str) -> RunResult:
        self.events.append("run")
        return RunResult(raw_result={})


def _session() -> Any:
    return MockSession()


class TestExecuteLifecycleOrder:
    """Run parameters resolve from final effective inputs, before hardware work."""

    @pytest.fixture
    def events(self) -> list[str]:
        return []

    @pytest.fixture
    def state_manager(self, events: list[str]) -> MagicMock:
        state_manager = MagicMock()
        state_manager.get_task.return_value = QubitTaskModel(
            name="CheckRabi", qid="0", task_id="task-001", status=TaskStatusModel.RUNNING
        )
        state_manager.put_input_parameters.side_effect = lambda *_a: events.append(
            "put_input_parameters"
        )
        state_manager.put_run_parameters.side_effect = lambda *_a: events.append(
            "put_run_parameters"
        )
        return state_manager

    @pytest.fixture
    def history_recorder(self, events: list[str]) -> MagicMock:
        recorder = MagicMock()
        recorder.record_task_result.side_effect = lambda *_a: events.append("record_history")
        recorder.set_source_task_id.side_effect = lambda **_k: events.append("set_source_task_id")
        return recorder

    @pytest.fixture
    def executor(self, state_manager: MagicMock, history_recorder: MagicMock) -> TaskExecutor:
        result_processor = MagicMock()
        result_processor.attach_metadata.return_value = {}
        executor = TaskExecutor(
            state_manager=state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            result_processor=result_processor,
            data_saver=MagicMock(),
        )
        executor.history_recorder = history_recorder
        executor._result_saver = MagicMock()
        return executor

    @staticmethod
    def _execution_record() -> MagicMock:
        service = MagicMock(project_id="proj-1", chip_id="chip-1")
        service.merge_calib_data.return_value = service
        return service

    def test_resolves_run_parameters_from_loaded_and_overridden_inputs(
        self, executor: TaskExecutor, state_manager: MagicMock, events: list[str]
    ) -> None:
        task = _WindowedTask(events)
        task.input_overrides = {"width": 0.3}

        executor.execute(task, _session(), "0")

        assert events == [
            "preprocess",
            "put_input_parameters",
            "put_input_parameters",
            "resolve_run_parameters",
            "put_run_parameters",
            "prepare_run",
            "run",
        ]
        assert task.resolved_inputs == {"window": 4.0, "width": 0.3}
        recorded = state_manager.put_run_parameters.call_args.args[1]
        assert recorded["frequency_range"]["value"] == (4.0, 4.3, 0.005)

    def test_invalid_effective_input_fails_before_run_parameters_resolve(
        self, executor: TaskExecutor, events: list[str]
    ) -> None:
        task = _WindowedTask(events)
        task.input_overrides = {"window": -1.0}

        with pytest.raises(ValueError, match="window"):
            executor.execute(task, _session(), "0")

        assert "resolve_run_parameters" not in events
        assert "run" not in events

    def test_start_is_recorded_before_preprocess_and_refreshed_before_run(
        self, executor: TaskExecutor, history_recorder: MagicMock, events: list[str]
    ) -> None:
        executor._outcomes.source_task_id = "parent-task"
        task = _WindowedTask(events)

        executor.execute(
            task,
            _session(),
            "0",
            self._execution_record(),
        )

        assert events[: events.index("run")] == [
            "record_history",
            "set_source_task_id",
            "preprocess",
            "put_input_parameters",
            "resolve_run_parameters",
            "put_run_parameters",
            "record_history",
            "prepare_run",
        ]
        history_recorder.set_source_task_id.assert_called_once_with(
            project_id="proj-1", task_id="task-001", source_task_id="parent-task"
        )

    def test_snapshot_is_applied_before_preprocess_and_resolution(
        self, state_manager: MagicMock, history_recorder: MagicMock, events: list[str]
    ) -> None:
        snapshot_loader = MagicMock()
        snapshot_loader.requires_snapshot.return_value = True
        snapshot_loader.get_snapshot.side_effect = lambda *_a: (
            events.append("get_snapshot")
            or ({"window": {"value": 6.0}, "width": {"value": 0.1}}, {})
        )
        executor = TaskExecutor(
            state_manager=state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            result_processor=MagicMock(),
            data_saver=MagicMock(),
            snapshot_loader=snapshot_loader,
        )
        executor.history_recorder = history_recorder

        class SnapshotTask(_WindowedTask):
            @override
            def preprocess(self, backend: Any, qid: str) -> PreProcessResult:
                # Mirrors QubexTask: a complete snapshot suppresses the DB reload.
                self.events.append("preprocess")
                assert self.input_parameters_from_snapshot is True
                return PreProcessResult(input_parameters=self.input_parameters)

        task = SnapshotTask(events)

        executor.execute(task, _session(), "0")

        assert events.index("get_snapshot") < events.index("preprocess")
        assert task.resolved_inputs == {"window": 6.0, "width": 0.1}
        recorded = state_manager.put_run_parameters.call_args.args[1]
        assert recorded["frequency_range"]["value"] == (6.0, 6.1, 0.005)


class TestTaskExecutorHelperMethods:
    """Test TaskExecutor helper methods."""

    @pytest.fixture
    def executor(self) -> TaskExecutor:
        """Create an executor with mocked dependencies."""
        state_manager = MagicMock()
        state_manager.get_task.return_value = QubitTaskModel(
            name="CheckRabi",
            qid="0",
            task_id="task-001",
            status=TaskStatusModel.RUNNING,
        )
        return TaskExecutor(
            state_manager=state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
        )

    def test_run_preprocess_returns_result(self, executor: TaskExecutor) -> None:
        """Test run_preprocess returns preprocess result."""
        task = MockTask()
        session: Any = MockSession()

        result = executor._parameter_resolver.run_preprocess(task, session, "0")

        assert result is not None
        assert "param1" in result.input_parameters
        param1 = result.input_parameters["param1"]
        assert param1 is not None
        assert param1.value == 1.0

    def test_run_preprocess_tolerates_unresolved_inputs(self, executor: TaskExecutor) -> None:
        """A missing-input ValueError leaves the inputs to overrides and validation."""

        class RequiredInputTask(MockTask):
            input_spec: ClassVar = {"qubit_frequency": InputParameterSpec.required_database()}

        task: Any = RequiredInputTask()
        task.preprocess = MagicMock(side_effect=ValueError("Required input parameter missing"))
        session: Any = MockSession()

        assert executor._parameter_resolver.run_preprocess(task, session, "0") is None

    def test_run_preprocess_raises_a_value_error_without_unresolved_inputs(
        self, executor: TaskExecutor
    ) -> None:
        task: Any = MockTask()
        task.preprocess = MagicMock(side_effect=ValueError("invalid device configuration"))
        session: Any = MockSession()

        with pytest.raises(ValueError, match="invalid device configuration"):
            executor._parameter_resolver.run_preprocess(task, session, "0")

    @pytest.mark.parametrize(
        "error",
        [RuntimeError("DB unavailable"), OSError("disk gone"), TypeError("plugin bug")],
        ids=["runtime", "os", "type"],
    )
    def test_run_preprocess_propagates_operational_errors(
        self, executor: TaskExecutor, error: Exception
    ) -> None:
        task: Any = MockTask()
        task.preprocess = MagicMock(side_effect=error)
        session: Any = MockSession()

        with pytest.raises(type(error), match=str(error)):
            executor._parameter_resolver.run_preprocess(task, session, "0")

    def test_operational_preprocess_error_fails_the_task_before_it_runs(
        self, executor: TaskExecutor
    ) -> None:
        task: Any = MockTask()
        task.preprocess = MagicMock(side_effect=RuntimeError("DB unavailable"))
        task.run = MagicMock()
        session: Any = MockSession()

        with pytest.raises(TaskExecutionError, match="DB unavailable"):
            executor.execute_task(task, session, "0")

        task.run.assert_not_called()
        cast("MagicMock", executor.state_manager).update_task_status_to_failed.assert_called_once()

    def test_run_task_returns_result(self, executor: TaskExecutor) -> None:
        """Test _run_task returns run result."""
        task = MockTask()
        session: Any = MockSession()

        result = executor._run_task(task, session, "0")

        assert result is not None
        assert result.raw_result == {"data": [1, 2, 3]}
        assert result.r2 == {"0": 0.95}

    def test_run_postprocess_returns_result(self, executor: TaskExecutor) -> None:
        """Test run_postprocess returns postprocess result."""
        task = MockTask()
        session: Any = MockSession()
        run_result = RunResult(raw_result={}, r2={})

        result = executor._completer.run_postprocess(task, session, run_result, "0")

        assert result is not None
        assert "qubit_frequency" in result.output_parameters


class TestTaskProtocol:
    """Test TaskProtocol compliance."""

    def test_protocol_requires_name_attribute(self) -> None:
        """Test TaskProtocol requires name attribute."""

        class IncompleteTask:
            def get_name(self) -> str:
                return "test"

        task = IncompleteTask()
        assert not isinstance(task, TaskProtocol)


class TestCouplingTask:
    """Test TaskExecutor with coupling tasks."""

    @pytest.fixture
    def executor(self) -> TaskExecutor:
        """Create an executor for coupling task tests."""
        state_manager = MagicMock()
        state_manager.get_task.return_value = MagicMock(task_id="task-001")
        result_processor = MagicMock()
        result_processor.validate_r2.return_value = True
        result_processor.attach_metadata.return_value = {}
        data_saver = MagicMock()
        data_saver.save_figures.return_value = ([], [])
        data_saver.save_raw_data.return_value = []

        return TaskExecutor(
            state_manager=state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            result_processor=result_processor,
            data_saver=data_saver,
        )

    def test_execute_coupling_task(self, executor: TaskExecutor) -> None:
        """Test executing a coupling task."""
        task = MockTask(name="CheckCoupling", task_type="coupling")
        session: Any = MockSession()

        result = executor.execute_task(task, session, "0-1")

        assert result["task_type"] == "coupling"
        assert result["qid"] == "0-1"
        assert result["success"] is True


class TestSnapshotOverrides:
    """Test TaskExecutor snapshot override integration."""

    @pytest.fixture
    def mock_state_manager(self) -> MagicMock:
        state_manager = MagicMock()
        state_manager.get_task.return_value = MagicMock(task_id="task-001")
        return state_manager

    @pytest.fixture
    def mock_snapshot_loader(self) -> MagicMock:
        loader = MagicMock()
        loader.has_snapshot_source = False
        loader.requires_snapshot.side_effect = lambda task_name: loader.has_snapshot_source
        return loader

    @pytest.fixture
    def executor_with_snapshot(
        self, mock_state_manager: MagicMock, mock_snapshot_loader: MagicMock
    ) -> TaskExecutor:
        return TaskExecutor(
            state_manager=mock_state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            snapshot_loader=mock_snapshot_loader,
        )

    def test_apply_snapshot_overrides_with_data(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        """Test apply_snapshot_overrides applies input and run parameters."""
        snap_input = {"freq": {"value": 5.0, "unit": "GHz"}}
        snap_run = {"shots": {"value": 1024, "value_type": "int"}}
        mock_snapshot_loader.get_snapshot.return_value = (snap_input, snap_run)

        task = MockTask()
        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "CheckRabi", "qubit", "0"
        )

        # Verify input_parameters were set on the task
        assert "freq" in task.input_parameters
        assert task.input_parameters["freq"].value == 5.0

        # Verify run_parameters were set on the task
        assert "shots" in task.run_parameters
        assert task.run_parameters["shots"].value == 1024

        # Verify state_manager was updated
        mock_state_manager.put_input_parameters.assert_called_once()
        mock_state_manager.put_run_parameters.assert_called_once()

    def test_apply_snapshot_overrides_normalizes_legacy_parameter_alias(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        class AliasedTask(MockTask):
            input_spec: ClassVar = {
                "control_drag_pi_duration": InputParameterSpec.required_database(
                    parameter_name="drag_pi_duration",
                    parameter_aliases=("drag_pi_length",),
                    qid_role="control",
                )
            }

        mock_snapshot_loader.has_snapshot_source = True
        mock_snapshot_loader.get_snapshot.return_value = (
            {"control_drag_pi_length": {"value": 32, "unit": "ns"}},
            {},
        )

        task = AliasedTask()
        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "Task", "coupling", "0-1"
        )

        assert set(task.input_parameters) == {"control_drag_pi_duration"}
        assert task.input_parameters["control_drag_pi_duration"].value == 32

        mock_snapshot_loader.get_snapshot.return_value = (
            {
                "control_drag_pi_duration": {"value": 48, "unit": "ns"},
                "control_drag_pi_length": {"value": 32, "unit": "ns"},
            },
            {},
        )
        canonical_task = AliasedTask()
        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            canonical_task, "Task", "coupling", "0-1"
        )

        assert set(canonical_task.input_parameters) == {"control_drag_pi_duration"}
        assert canonical_task.input_parameters["control_drag_pi_duration"].value == 48

    def test_apply_snapshot_overrides_normalizes_frequency_fallback_name(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        class FrequencyTask(MockTask):
            input_spec: ClassVar = {
                "control_frequency": InputParameterSpec.required_database(
                    fallback_parameter_names=("qubit_frequency",),
                )
            }

        mock_snapshot_loader.has_snapshot_source = True
        mock_snapshot_loader.get_snapshot.return_value = (
            {"qubit_frequency": {"value": 5.2, "unit": "GHz"}},
            {},
        )

        task = FrequencyTask()
        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "Task", "qubit", "0"
        )

        assert set(task.input_parameters) == {"control_frequency"}
        assert task.input_parameters["control_frequency"].value == 5.2
        assert task.input_parameters["control_frequency"].parameter_name == "qubit_frequency"

    def test_apply_snapshot_overrides_preserves_declared_fallback_input(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        class FrequencyTask(MockTask):
            input_spec: ClassVar = {
                "control_frequency": InputParameterSpec.required_database(
                    fallback_parameter_names=("qubit_frequency",),
                ),
                "qubit_frequency": InputParameterSpec.required_database(),
            }

        mock_snapshot_loader.has_snapshot_source = True
        mock_snapshot_loader.get_snapshot.return_value = (
            {
                "control_frequency": {"value": 5.1, "unit": "GHz"},
                "qubit_frequency": {"value": 5.2, "unit": "GHz"},
            },
            {},
        )

        task = FrequencyTask()
        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "Task", "qubit", "0"
        )

        assert set(task.input_parameters) == {"control_frequency", "qubit_frequency"}
        assert task.input_parameters["control_frequency"].value == 5.1
        assert task.input_parameters["qubit_frequency"].value == 5.2

    def test_incompatible_snapshot_prompts_fresh_calibration(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        class ExpandedTask(MockTask):
            input_spec: ClassVar = {
                "existing": InputParameterSpec.required_database(),
                "new_dependency": InputParameterSpec.required_database(),
            }

        mock_snapshot_loader.has_snapshot_source = True
        mock_snapshot_loader.get_snapshot.return_value = (
            {"existing": {"value": 1.0}},
            {},
        )

        with pytest.raises(ValueError, match="run a fresh calibration instead"):
            executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
                ExpandedTask(), "ExpandedTask", "qubit", "0"
            )

    def test_apply_snapshot_overrides_missing_snapshot(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        """Test apply_snapshot_overrides gracefully handles missing snapshot."""
        mock_snapshot_loader.get_snapshot.return_value = None

        task = MockTask()
        original_run_params = task.run_parameters

        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "CheckRabi", "qubit", "0"
        )

        # Task parameters should be unchanged
        assert task.run_parameters == original_run_params
        mock_state_manager.put_input_parameters.assert_not_called()
        mock_state_manager.put_run_parameters.assert_not_called()

    def test_reexecution_fails_when_snapshot_is_missing(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        mock_snapshot_loader.has_snapshot_source = True
        mock_snapshot_loader.get_snapshot.return_value = None

        with pytest.raises(ValueError, match=r"Snapshot inputs.*were not found"):
            executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
                MockTask(), "CheckRabi", "qubit", "0"
            )

    def test_snapshot_exempt_task_allows_fresh_resolution(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        mock_snapshot_loader.has_snapshot_source = True
        mock_snapshot_loader.requires_snapshot.side_effect = lambda task_name: (
            task_name != "Configure"
        )
        mock_snapshot_loader.get_snapshot.return_value = None

        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            MockTask(), "Configure", "qubit", "0"
        )

        mock_state_manager.put_input_parameters.assert_not_called()
        mock_state_manager.put_run_parameters.assert_not_called()

    def test_user_input_override_is_coerced_to_declared_float(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        class DeclaredTask(MockTask):
            input_spec: ClassVar = {
                "control_amplitude": InputParameterSpec.required_database(
                    greater_than=0.0,
                )
            }

            @override
            def prepare_run(self, backend: Any, qid: str) -> None:
                backend.applied_value = self.input_parameters["control_amplitude"].value

        task = DeclaredTask()
        task.input_parameters["control_amplitude"] = ParameterModel(value=0.1)
        task.input_overrides = {"control_amplitude": "0.002479649788714785"}

        executor_with_snapshot._parameter_resolver.apply_input_overrides(
            task, "CheckControlAmplitude", "qubit", "0"
        )
        TaskParameterResolver.validate_effective_inputs(task)
        session = MagicMock()
        task.prepare_run(session, "0")

        value = task.input_parameters["control_amplitude"].value
        assert value == pytest.approx(0.002479649788714785)
        assert isinstance(value, float)
        assert session.applied_value == pytest.approx(value)

    def test_explicit_overrides_replace_snapshot_values(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        """Re-execution applies the request's overrides on top of the recorded values."""
        mock_snapshot_loader.get_snapshot.return_value = (
            {"control_amplitude": {"value": 0.1, "unit": "a.u."}},
            {"resonator_assignment_order": {"value": [3, 0, 2, 1], "value_type": "list"}},
        )
        task = MockTask()
        task.input_overrides = {"control_amplitude": 0.05}
        task.run_overrides = {"resonator_assignment_order": [0, 3, 1, 2]}

        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "Task", "qubit", "0"
        )

        assert task.input_parameters["control_amplitude"].value == 0.05
        assert task.input_parameters["control_amplitude"].unit == "a.u."
        assert task.run_parameters["resonator_assignment_order"].value == [0, 3, 1, 2]
        recorded_run = mock_state_manager.put_run_parameters.call_args[0][1]
        assert recorded_run["resonator_assignment_order"]["value"] == [0, 3, 1, 2]

    def test_run_override_keeps_declared_type_and_parameters_missing_from_snapshot(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        """A partial legacy snapshot must not erase current run declarations."""
        mock_snapshot_loader.get_snapshot.return_value = (
            {},
            {"shots": {"value": 512, "value_type": "int"}},
        )
        task = MockTask()
        task.run_parameters = {
            "shots": RunParameterModel(value=1024, value_type="int"),
            "time_range": RunParameterModel(value=(0, 101, 4), value_type="range"),
            "interval": RunParameterModel(value=8, value_type="int"),
        }
        task.run_overrides = {"time_range": (0, 201, 8)}

        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "Task", "qubit", "0"
        )

        assert task.run_parameters["shots"].value == 512
        assert task.run_parameters["time_range"].value_type == "range"
        assert task.run_parameters["time_range"].value == (0, 201, 8)
        assert task.run_parameters["interval"].value == 8

    def test_apply_snapshot_overrides_empty_params(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        """Test apply_snapshot_overrides handles empty snapshot parameters."""
        mock_snapshot_loader.get_snapshot.return_value = ({}, {})

        task = MockTask()
        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "CheckRabi", "qubit", "0"
        )

        # With empty dicts, no state updates should occur
        mock_state_manager.put_input_parameters.assert_not_called()
        mock_state_manager.put_run_parameters.assert_not_called()

    def test_snapshot_run_parameters_are_not_seeded_without_run_overrides(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        """Declared run defaults are seeded only when explicit run overrides exist."""
        mock_snapshot_loader.get_snapshot.return_value = (
            {},
            {"shots": {"value": 512, "value_type": "int"}},
        )
        task = MockTask()
        task.run_parameters = {
            "shots": RunParameterModel(value=1024, value_type="int"),
            "interval": RunParameterModel(value=8, value_type="int"),
        }

        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "Task", "qubit", "0"
        )

        assert set(task.run_parameters) == {"shots"}
        assert task.run_parameters["shots"].value == 512
        recorded_run = mock_state_manager.put_run_parameters.call_args[0][1]
        assert set(recorded_run) == {"shots"}
        mock_state_manager.put_input_parameters.assert_not_called()

    def test_explicit_input_override_takes_precedence_over_alias_value(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        """An override on the declared name wins and the legacy alias is dropped."""

        class AliasedTask(MockTask):
            input_spec: ClassVar = {
                "control_drag_pi_duration": InputParameterSpec.required_database(
                    parameter_name="drag_pi_duration",
                    parameter_aliases=("drag_pi_length",),
                    qid_role="control",
                )
            }

        mock_snapshot_loader.has_snapshot_source = True
        mock_snapshot_loader.get_snapshot.return_value = (
            {"control_drag_pi_length": {"value": 32, "unit": "ns"}},
            {},
        )
        task = AliasedTask()
        task.input_overrides = {"control_drag_pi_duration": 40}

        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "Task", "coupling", "0-1"
        )

        assert set(task.input_parameters) == {"control_drag_pi_duration"}
        assert task.input_parameters["control_drag_pi_duration"].value == 40
        assert task.input_parameters_from_snapshot is True

    def test_optional_snapshot_with_missing_inputs_is_applied_without_snapshot_flag(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        """Only a required snapshot is checked against the declared inputs."""

        class ExpandedTask(MockTask):
            input_spec: ClassVar = {
                "existing": InputParameterSpec.required_database(),
                "new_dependency": InputParameterSpec.required_database(),
            }

        mock_snapshot_loader.get_snapshot.return_value = ({"existing": {"value": 1.0}}, {})
        task = ExpandedTask()

        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "ExpandedTask", "qubit", "0"
        )

        assert set(task.input_parameters) == {"existing"}
        assert task.input_parameters_from_snapshot is False

    def test_run_only_optional_snapshot_keeps_fresh_input_declarations(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        class TaskWithOptionalInput(MockTask):
            input_spec: ClassVar = {
                "required": InputParameterSpec.required_database(),
                "optional": InputParameterSpec.database_optional(),
            }

        task = TaskWithOptionalInput()
        initial_inputs = {
            name: declaration.create_model() for name, declaration in task.input_spec.items()
        }
        task.input_parameters = initial_inputs
        mock_snapshot_loader.get_snapshot.return_value = ({}, {"shots": {"value": 512}})

        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, task.name, "qubit", "0"
        )

        assert task.input_parameters is initial_inputs
        assert task.run_parameters["shots"].value == 512
        mock_state_manager.put_input_parameters.assert_not_called()

    def test_incompatible_snapshot_lists_missing_inputs_before_state_changes(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        class ExpandedTask(MockTask):
            input_spec: ClassVar = {
                "existing": InputParameterSpec.required_database(),
                "z_dependency": InputParameterSpec.required_database(),
                "a_dependency": InputParameterSpec.required_database(),
            }

        mock_snapshot_loader.has_snapshot_source = True
        mock_snapshot_loader.get_snapshot.return_value = (
            {"existing": {"value": 1.0}},
            {"shots": {"value": 512}},
        )
        task = ExpandedTask()

        with pytest.raises(
            ValueError, match="incompatible with the current task definition"
        ) as exc_info:
            executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
                task, "ExpandedTask", "qubit", "0"
            )

        assert str(exc_info.value) == (
            "Snapshot inputs for task 'ExpandedTask' and qid '0' are incompatible "
            "with the current task definition; run a fresh calibration instead. "
            "Missing inputs: a_dependency, z_dependency"
        )
        assert task.input_parameters == {}
        assert task.input_parameters_from_snapshot is False
        mock_state_manager.put_input_parameters.assert_not_called()
        mock_state_manager.put_run_parameters.assert_not_called()

    def test_apply_snapshot_overrides_filters_invalid_params(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
        mock_state_manager: MagicMock,
    ) -> None:
        """Test that invalid parameters are filtered out during reconstruction."""
        snap_input = {
            "good_param": {"value": 5.0},
            "bad_param": [1, 2, 3],  # Not a valid ParameterModel input
        }
        mock_snapshot_loader.get_snapshot.return_value = (snap_input, {})

        task = MockTask()
        executor_with_snapshot._parameter_resolver.apply_snapshot_overrides(
            task, "CheckRabi", "qubit", "0"
        )

        # Only good_param should survive
        assert "good_param" in task.input_parameters
        assert "bad_param" not in task.input_parameters

    def test_execute_with_snapshot_loader_applies_overrides(
        self, mock_state_manager: MagicMock
    ) -> None:
        """Test that execute() applies snapshot overrides when loader is present."""
        mock_snapshot_loader = MagicMock()
        mock_snapshot_loader.get_snapshot.return_value = (
            {"freq": {"value": 5.0}},
            {},
        )

        result_processor = MagicMock()
        result_processor.validate_r2.return_value = True
        result_processor.attach_metadata.return_value = {}

        data_saver = MagicMock()
        data_saver.save_figures.return_value = ([], [])

        executor = TaskExecutor(
            state_manager=mock_state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            result_processor=result_processor,
            data_saver=data_saver,
            snapshot_loader=mock_snapshot_loader,
        )

        task = MockTask()
        session: Any = MockSession()

        result = executor.execute_task(task, session, "0")

        assert result["success"] is True
        # Snapshot should have been queried once (before preprocess in step 1.5)
        assert mock_snapshot_loader.get_snapshot.call_count == 1

    def test_execute_without_snapshot_loader_skips_overrides(
        self, mock_state_manager: MagicMock
    ) -> None:
        """Test that execute() works normally without a snapshot loader."""
        result_processor = MagicMock()
        result_processor.validate_r2.return_value = True
        result_processor.attach_metadata.return_value = {}

        data_saver = MagicMock()
        data_saver.save_figures.return_value = ([], [])

        executor = TaskExecutor(
            state_manager=mock_state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            result_processor=result_processor,
            data_saver=data_saver,
            snapshot_loader=None,
        )

        task = MockTask()
        session: Any = MockSession()

        result = executor.execute_task(task, session, "0")

        assert result["success"] is True

    def test_execute_batch_assigns_r2_per_qid(
        self,
        executor_with_snapshot: TaskExecutor,
        mock_snapshot_loader: MagicMock,
    ) -> None:
        task: Any = MockTask()
        task.batch_run = MagicMock(
            return_value=RunResult(
                raw_result={"0": {}, "4": {}},
                r2={"0": 0.91, "4": 0.87},
            )
        )
        mock_snapshot_loader.get_snapshot.return_value = ({}, {})
        session: Any = MockSession()

        _, results = executor_with_snapshot.execute_batch(task, session, ["0", "4"])

        assert results["0"].r2 == {"0": 0.91}
        assert results["4"].r2 == {"4": 0.87}


class TestPostprocessResultParity:
    """Single-qid and batch execution apply one postprocess result policy."""

    @pytest.fixture
    def state_manager(self) -> MagicMock:
        state_manager = MagicMock()
        state_manager.get_task.return_value = QubitTaskModel(
            name="CheckRabi", qid="0", task_id="task-001", status=TaskStatusModel.RUNNING
        )
        return state_manager

    @pytest.fixture
    def result_processor(self) -> MagicMock:
        processor = MagicMock()
        processor.attach_metadata.return_value = {"qubit_frequency": ParameterModel(value=5.0)}
        return processor

    @pytest.fixture
    def saver(self) -> MagicMock:
        saver = MagicMock()
        saver.save_figures.return_value = ([], [])
        saver.save_raw_data.return_value = []
        return saver

    @pytest.fixture
    def history_recorder(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def result_saver(self) -> MagicMock:
        return MagicMock()

    @pytest.fixture
    def executor(
        self,
        state_manager: MagicMock,
        result_processor: MagicMock,
        saver: MagicMock,
        history_recorder: MagicMock,
        result_saver: MagicMock,
    ) -> TaskExecutor:
        executor = TaskExecutor(
            state_manager=state_manager,
            calib_dir="/tmp/calib",
            execution_id="exec-001",
            task_manager_id="tm-001",
            result_processor=result_processor,
            data_saver=saver,
        )
        executor.history_recorder = history_recorder
        executor._result_saver = result_saver
        return executor

    @staticmethod
    def _execution_record() -> MagicMock:
        service = MagicMock(project_id="proj-1", chip_id="chip-1")
        service.merge_calib_data.return_value = service
        return service

    @staticmethod
    def _run(
        executor: TaskExecutor, task: MockTask, mode: str, service: MagicMock
    ) -> tuple[bool, str]:
        session: Any = MockSession()
        if mode == "single":
            try:
                _, result = executor.execute(task, session, "0", service)
            except ValueError as e:
                return False, str(e)
            return result.success, result.message
        _, results = executor.execute_batch(task, session, ["0"], service)
        return results["0"].success, results["0"].message

    @staticmethod
    def _task(run_result: RunResult, postprocess_result: PostProcessResult) -> Any:
        task: Any = MockTask()
        task.run = MagicMock(return_value=run_result)
        task.batch_run = MagicMock(return_value=run_result)
        task.postprocess = MagicMock(return_value=postprocess_result)
        return task

    @pytest.mark.parametrize("mode", ["single", "batch"])
    def test_r2_failure_commits_no_outputs_and_records_only_the_note(
        self,
        executor: TaskExecutor,
        state_manager: MagicMock,
        result_processor: MagicMock,
        result_saver: MagicMock,
        mode: str,
    ) -> None:
        result_processor.validate_r2.side_effect = R2ValidationError("low")
        task = self._task(
            RunResult(raw_result={}, r2={"0": 0.2}),
            PostProcessResult(
                output_parameters={"qubit_frequency": OutputParameterModel(value=5.0)}
            ),
        )
        service = self._execution_record()

        success, message = self._run(executor, task, mode, service)

        assert success is False
        assert message == "CheckRabi R² value too low: 0.2000 (threshold = 0.7)"
        # R² is judged before anything is committed, so the outputs never reach calib_data.
        state_manager.put_output_parameters.assert_not_called()
        result_saver.save.assert_not_called()
        result_saver.record_rejected_note.assert_called_once_with(task, service, "0", ANY)

    @pytest.mark.parametrize("mode", ["single", "batch"])
    def test_validation_error_saves_artifacts_then_fails(
        self,
        executor: TaskExecutor,
        state_manager: MagicMock,
        saver: MagicMock,
        result_saver: MagicMock,
        mode: str,
    ) -> None:
        task = self._task(
            RunResult(raw_result={}),
            PostProcessResult(
                output_parameters={"qubit_frequency": OutputParameterModel(value=5.0)},
                figures=[go.Figure()],
                validation_error="out of range",
            ),
        )
        service = self._execution_record()

        success, message = self._run(executor, task, mode, service)

        assert (success, message) == (False, "out of range")
        saver.save_figures.assert_called_once()
        state_manager.put_output_parameters.assert_not_called()
        result_saver.save.assert_not_called()
        result_saver.record_rejected_note.assert_called_once()

    @pytest.mark.parametrize("mode", ["single", "batch"])
    @pytest.mark.parametrize("validation_error", [None, "out of range"])
    def test_quality_warnings_are_stored_on_the_task_result(
        self,
        executor: TaskExecutor,
        state_manager: MagicMock,
        mode: str,
        validation_error: str | None,
    ) -> None:
        from qdash.plugin_sdk import TaskWarning

        warning = TaskWarning(code="low_quality_level", message="f01_quality_level=1 (<= 2)")
        task = self._task(
            RunResult(raw_result={}),
            PostProcessResult(
                output_parameters={"qubit_frequency": OutputParameterModel(value=5.0)},
                validation_error=validation_error,
                warnings=[warning],
            ),
        )

        success, _ = self._run(executor, task, mode, self._execution_record())

        assert success is (validation_error is None)
        # Kept on a rejected result too, so its review sees why it looked borderline.
        assert state_manager.get_task.return_value.warnings == [warning]

    @pytest.mark.parametrize("mode", ["single", "batch"])
    def test_missing_r2_records_only_the_note_without_raising(
        self,
        executor: TaskExecutor,
        state_manager: MagicMock,
        result_saver: MagicMock,
        mode: str,
    ) -> None:
        task = self._task(
            RunResult(raw_result={}, r2={"4": 0.99}),
            PostProcessResult(
                output_parameters={"qubit_frequency": OutputParameterModel(value=5.0)}
            ),
        )
        service = self._execution_record()

        success, _ = self._run(executor, task, mode, service)

        assert success is True
        state_manager.put_output_parameters.assert_not_called()
        result_saver.save.assert_not_called()
        result_saver.record_rejected_note.assert_called_once_with(task, service, "0", ANY)

    @pytest.mark.parametrize("mode", ["single", "batch"])
    def test_start_is_recorded_with_source_task_id(
        self,
        executor: TaskExecutor,
        state_manager: MagicMock,
        history_recorder: MagicMock,
        mode: str,
    ) -> None:
        executor._outcomes.source_task_id = "parent-task"
        task = self._task(
            RunResult(raw_result={}),
            PostProcessResult(output_parameters={}),
        )
        task.run_parameters = {"shots": RunParameterModel(value=1024)}

        success, _ = self._run(executor, task, mode, self._execution_record())

        assert success is True
        state_manager.put_run_parameters.assert_called_once()
        history_recorder.set_source_task_id.assert_called_once_with(
            project_id="proj-1", task_id="task-001", source_task_id="parent-task"
        )
