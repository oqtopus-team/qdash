"""TaskRunContext: the task state of a set of targets and the task runner that runs on it."""

import json
import logging
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qdash.datamodel.task import CalibDataModel, TaskResultModel
from qdash.plugin_sdk import TaskTypes
from qdash.repository import FilesystemCalibDataSaver
from qdash.workflow.calibtasks.raw_data import to_raw_data_artifacts
from qdash.workflow.execution.task.inputs.snapshot_loader import SnapshotParameterLoader
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.result_processor import TaskResultProcessor
from qdash.workflow.execution.task.runner import TaskRunner
from qdash.workflow.execution.task.state import TaskState

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.common.mux_mapping import MuxMapping
    from qdash.repository.calibration_state import CalibrationStateStore
    from qdash.workflow.execution.task.runner import BeforeRunStage

logger = logging.getLogger(__name__)


class TaskRunContext:
    """The task state and task runner for runs on ``qids`` within one Execution.

    ExecutionRunner keeps one for the whole Execution and builds a fresh one for each
    task call (see :class:`~qdash.workflow.execution.runner.ExecutionRunner`).

    Attributes
    ----------
    id : str
        Unique session identifier
    username : str
        Username for this session
    execution_id : str
        Execution identifier
    calib_dir : str
        Calibration data directory
    state : TaskState
        Direct access to task state (no sync needed)
    runner : TaskRunner
        Runs calibration tasks on ``state``

    Example
    -------
    Production usage::

        session = TaskRunContext(
            username="alice",
            execution_id="20240101-001",
            qids=["0", "1"],
            calib_dir="/app/calib_data/alice/20240101/001",
        )

        # Direct access to state - preferred pattern
        session.state.start_task("CheckFreq", TaskTypes.QUBIT, "0")

    Testing with dependency injection::

        mock_state = MagicMock(spec=TaskState)
        mock_runner = MagicMock(spec=TaskRunner)
        session = TaskRunContext(
            username="test",
            execution_id="test-001",
            qids=["0"],
            calib_dir="/tmp/test",
            state=mock_state,
            runner=mock_runner,
        )
    """

    def __init__(
        self,
        username: str,
        execution_id: str,
        qids: list[str],
        calib_dir: str,
        *,
        state: TaskState | None = None,
        data_saver: FilesystemCalibDataSaver | None = None,
        runner: TaskRunner | None = None,
        result_processor: TaskResultProcessor | None = None,
        history_recorder: TaskHistoryRecorder | None = None,
        context_id: str | None = None,
        snapshot_loader: SnapshotParameterLoader | None = None,
        source_task_id: str | None = None,
        update_calibration_parameters: bool = True,
        mux_mapping: "MuxMapping | None" = None,
        calibration_state: "CalibrationStateStore | None" = None,
        before_run: "Callable[[BeforeRunStage], None] | None" = None,
        on_note: "Callable[[str, Mapping[str, Any]], None] | None" = None,
    ) -> None:
        self.id = context_id or str(uuid.uuid4())
        self.username = username
        self.execution_id = execution_id
        self.calib_dir = calib_dir
        # Initialize task state (the source of truth)
        # Use injected or create default
        self.state: TaskState = state or TaskState(qids=qids)

        # Initialize data saver
        self.data_saver = data_saver or FilesystemCalibDataSaver(calib_dir)

        # Initialize task runner with task state
        # Use injected or create default
        self.runner = runner or TaskRunner(
            state=self.state,
            calib_dir=calib_dir,
            execution_id=execution_id,
            task_manager_id=self.id,
            username=username,
            result_processor=result_processor or TaskResultProcessor(),
            history_recorder=history_recorder or TaskHistoryRecorder(),
            data_saver=self.data_saver,
            snapshot_loader=snapshot_loader,
            source_task_id=source_task_id,
            update_calibration_parameters=update_calibration_parameters,
            mux_mapping=mux_mapping,
            calibration_state=calibration_state,
            before_run=before_run,
            on_note=on_note,
        )

        # Initialize containers for coupling qids (only if state was not injected)
        if state is None:
            for qid in qids:
                if self._is_coupling_format(qid):
                    self.state.calib_data.coupling[qid] = {}

    # === Direct Properties (no sync needed) ===

    @property
    def task_result(self) -> TaskResultModel:
        """Get task result directly from task state."""
        return self.state.task_result

    @property
    def calib_data(self) -> CalibDataModel:
        """Get calibration data directly from task state."""
        return self.state.calib_data

    # === Format Checking ===

    def _is_coupling_format(self, qid: str) -> bool:
        """Check if qid is in coupling format (has hyphen)."""
        return "-" in qid

    # === Upstream Task ID ===

    def set_upstream_task_id(self, task_id: str) -> None:
        """Set upstream task ID for dependency tracking."""
        self.state.set_upstream_task_id(task_id)

    def set_upstream_task_ids_by_qid(
        self, upstream_ids: Mapping[str, str], fallback_task_id: str = ""
    ) -> None:
        """Set per-qid upstream task IDs; see TaskState for the rules."""
        self.state.set_upstream_task_ids_by_qid(upstream_ids, fallback_task_id)

    # === Figure/Data Saving ===

    def save_figures(
        self,
        figures: list[Any],
        task_name: str,
        task_type: str = TaskTypes.GLOBAL,
        savedir: str = "",
        qid: str = "",
    ) -> None:
        """Save figures for a task."""
        # Absolute, so the recorded paths never read as relative to the calibration data root.
        override_dir = str(Path(savedir).absolute()) if savedir else None
        png_paths, json_paths = self.data_saver.save_figures(
            figures,
            task_name,
            task_type,
            qid,
            output_dir=override_dir,
        )
        self.state.set_figure_paths(task_name, task_type, qid, png_paths, json_paths)

    def save_figure(
        self,
        figure: Any,
        task_name: str,
        task_type: str = TaskTypes.GLOBAL,
        savedir: str = "",
        qid: str = "",
    ) -> None:
        """Save a single figure."""
        self.save_figures([figure], task_name, task_type, savedir, qid)

    def save_raw_data(
        self,
        raw_data: list[Any],
        task_name: str,
        task_type: str = TaskTypes.GLOBAL,
        qid: str = "",
    ) -> None:
        """Save raw data for a task."""
        paths = self.data_saver.save_raw_data(
            to_raw_data_artifacts(raw_data),
            task_name,
            task_type,
            qid,
            output_dir=None,
        )
        self.state.set_raw_data_paths(task_name, task_type, qid, paths)

    # === Persistence ===

    def save(self, calib_dir: str = "") -> None:
        """Save task session state to JSON file."""
        if calib_dir == "":
            calib_dir = f"{self.calib_dir}/task"

        Path(calib_dir).mkdir(parents=True, exist_ok=True)

        data = {
            "id": self.id,
            "username": self.username,
            "execution_id": self.execution_id,
            "calib_dir": self.calib_dir,
            "task_result": self.task_result.model_dump(mode="json"),
            "calib_data": self.calib_data.model_dump(mode="json"),
        }

        with Path(f"{calib_dir}/{self.id}.json").open("w") as f:
            json.dump(data, f, indent=2)

    # =========================================================================
    # Core Task Operations
    # =========================================================================
    # These methods are frequently used and provide convenient shortcuts.

    def get_task(self, task_name: str, task_type: str = TaskTypes.GLOBAL, qid: str = "") -> Any:
        """Get a task by name.

        This is a core operation used frequently in calibration flows.
        """
        return self.state.get_task(task_name, task_type, qid)

    def start_task(self, task_name: str, task_type: str = TaskTypes.GLOBAL, qid: str = "") -> None:
        """Start a task (set status to RUNNING and record start time).

        This is a core operation used frequently in calibration flows.
        """
        self.state.start_task(task_name, task_type, qid)

    def end_task(self, task_name: str, task_type: str = TaskTypes.GLOBAL, qid: str = "") -> None:
        """End a task (record end time and calculate elapsed time).

        This is a core operation used frequently in calibration flows.
        """
        self.state.end_task(task_name, task_type, qid)
