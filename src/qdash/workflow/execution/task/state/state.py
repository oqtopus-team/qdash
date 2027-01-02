"""TaskState: the in-memory results of an Execution's tasks and their lifecycle."""

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, PrivateAttr

from qdash.common.mux_mapping import canonical_qid
from qdash.common.utils.datetime import now
from qdash.datamodel.task import (
    BaseTaskResultModel,
    CalibDataModel,
    TaskResultModel,
    TaskStatusModel,
)
from qdash.plugin_sdk import ParameterModel, TaskTypes
from qdash.workflow.execution.task.state import data as data_ops
from qdash.workflow.execution.task.state import lookup

_FINISHED_STATUSES = frozenset({TaskStatusModel.COMPLETED, TaskStatusModel.FAILED})


class TaskState(BaseModel):
    """The task results and calibration data of one Execution, and their transitions.

    This class handles:
    - Task creation and lookup
    - Task status transitions (start, end, complete, fail, skip)
    - Input/output parameter management
    - Calibration data management

    Attributes
    ----------
    task_result : TaskResultModel
        Container for all task results
    calib_data : CalibDataModel
        Container for calibration data
    _upstream_task_id : str
        Upstream task ID for dependency tracking. Global and system tasks always
        use it; qubit and coupling tasks use it unless per-qid IDs are set.
    _upstream_task_ids_by_qid : dict[str, str] | None
        Per-qid upstream task IDs for qubit and coupling tasks. When set, a qid
        without an entry has no upstream instead of borrowing another qid's.

    """

    task_result: TaskResultModel = TaskResultModel()
    calib_data: CalibDataModel = CalibDataModel(qubit={}, coupling={})
    _upstream_task_id: str = ""
    _upstream_task_ids_by_qid: dict[str, str] | None = PrivateAttr(default=None)
    # Published calib_data keys per (task_name, task_type, qid), so a rollback
    # removes publish targets as well as the raw output names.
    _published_parameter_names: dict[tuple[str, str, str], list[str]] = PrivateAttr(
        default_factory=dict
    )
    # calib_data values each attempt's published outputs replaced, so a rollback
    # restores a previously valid value instead of deleting it.
    _calib_data_snapshots: dict[tuple[str, str, str], data_ops.CalibDataSnapshot] = PrivateAttr(
        default_factory=dict
    )

    def __init__(self, qids: list[str] | None = None, **data: Any) -> None:
        super().__init__(**data)
        if qids is not None:
            for qid in qids:
                self.task_result.qubit_tasks[qid] = []
                self.task_result.coupling_tasks[qid] = []
                self.calib_data.qubit[qid] = {}

    # Upstream task ID

    def set_upstream_task_id(self, task_id: str) -> None:
        """Set one upstream task ID for every task, clearing any per-qid IDs."""
        self._upstream_task_id = task_id
        self._upstream_task_ids_by_qid = None

    def set_upstream_task_ids_by_qid(
        self, upstream_ids: Mapping[str, str], fallback_task_id: str = ""
    ) -> None:
        """Set per-qid upstream task IDs for qubit and coupling tasks.

        Each qubit or coupling task links to the entry for its own qid, so a
        MUX-distributed or batched qid chains to its own previous run. Global
        and system tasks have no per-qid identity and use ``fallback_task_id``.
        Qubit aliases such as ``"Q01"`` and ``"1"`` share one entry; coupling
        IDs such as ``"0-1"`` are not qubit IDs and keep their own form.
        """
        self._upstream_task_id = fallback_task_id
        self._upstream_task_ids_by_qid = {
            canonical_qid(qid): task_id for qid, task_id in upstream_ids.items()
        }

    def _get_upstream_task_id(self, task_type: str = TaskTypes.GLOBAL, qid: str = "") -> str:
        """Get the upstream task ID for a task, or an empty string if it has none."""
        if self._upstream_task_ids_by_qid is None:
            return self._upstream_task_id
        if task_type == TaskTypes.QUBIT:
            return self._upstream_task_ids_by_qid.get(canonical_qid(qid), "")
        if task_type == TaskTypes.COUPLING:
            return self._upstream_task_ids_by_qid.get(qid, "")
        return self._upstream_task_id

    # Lookup delegation

    def _ensure_task_exists(self, task_name: str, task_type: str, qid: str) -> BaseTaskResultModel:
        """Ensure a task exists in the appropriate container."""
        return lookup.ensure_task_exists(
            self.task_result,
            task_name,
            task_type,
            qid,
            self._get_upstream_task_id(task_type, qid),
        )

    def get_task(self, task_name: str, task_type: str, qid: str) -> BaseTaskResultModel:
        """Get an existing task, raising ValueError if not found."""
        return lookup.get_task(self.task_result, task_name, task_type, qid)

    def ensure_task_exists(self, task_name: str, task_type: str, qid: str) -> BaseTaskResultModel:
        """Ensure a task exists, creating it if needed."""
        return self._ensure_task_exists(task_name, task_type, qid)

    # Status transitions

    def start_task(self, task_name: str, task_type: str, qid: str) -> None:
        """Start a task (set status to RUNNING and record start time)."""
        task = self._ensure_task_exists(task_name, task_type, qid)
        if task.end_at is not None or task.status in _FINISHED_STATUSES:
            # A retry is a new result: its own task ID keeps the earlier attempt's
            # history row, and the outputs that row published, from being overwritten.
            task.task_id = str(uuid4())
            task.end_at = None
            task.elapsed_time = None
            task.message = ""
            task.stack_trace = ""
            # Artifacts belong to the attempt that saved them; the earlier attempt's
            # history row keeps its own paths.
            task.raw_data_path = []
            task.figure_path = []
            task.json_figure_path = []
            # A run restarted under the same task ID keeps the record of what the
            # interrupted one published, so its revisions go on from there.
            task.native_export = None
        task.status = TaskStatusModel.RUNNING
        task.start_at = now()
        # Warnings and quality metrics describe one attempt's result; a new attempt
        # starts without them, so a retry that reports no R² keeps no stale one.
        task.warnings = []
        task.quality_metrics = {}
        # Outputs also belong to one attempt: a failed retry must not report or save
        # the previous attempt's values. calib_data keeps them, since they were valid.
        key = (task_name, task_type, qid)
        task.output_parameters = {}
        task.output_parameter_names = []
        self._published_parameter_names.pop(key, None)
        # A rollback restores the values this attempt replaced, not an older attempt's.
        self._calib_data_snapshots.pop(key, None)

    def end_task(self, task_name: str, task_type: str, qid: str) -> None:
        """End a task (record end time and calculate elapsed time)."""
        task = self.get_task(task_name, task_type, qid)
        end_time = now()
        task.end_at = end_time
        if task.start_at is not None:
            task.elapsed_time = task.calculate_elapsed_time(task.start_at, end_time)

    def update_task_status_to_completed(
        self, task_name: str, message: str, task_type: str, qid: str
    ) -> None:
        """Update task status to COMPLETED."""
        task = self._ensure_task_exists(task_name, task_type, qid)
        task.status = TaskStatusModel.COMPLETED
        task.message = message

    def update_task_status_to_failed(
        self, task_name: str, message: str, task_type: str, qid: str, stack_trace: str = ""
    ) -> None:
        """Update task status to FAILED."""
        task = self._ensure_task_exists(task_name, task_type, qid)
        task.status = TaskStatusModel.FAILED
        task.message = message
        task.stack_trace = stack_trace

    # Parameter management

    def put_input_parameters(
        self, task_name: str, input_parameters: dict[str, Any], task_type: str, qid: str
    ) -> None:
        """Store input parameters for a task."""
        task = self._ensure_task_exists(task_name, task_type, qid)
        task.put_input_parameter(input_parameters)

    def put_run_parameters(
        self, task_name: str, run_parameters: dict[str, Any], task_type: str, qid: str
    ) -> None:
        """Store run parameters for a task."""
        task = self._ensure_task_exists(task_name, task_type, qid)
        task.put_run_parameter(run_parameters)

    def put_output_parameters(
        self,
        task_name: str,
        output_parameters: Mapping[str, ParameterModel],
        task_type: str,
        qid: str,
        publish_targets: Mapping[str, Sequence[str]] | None = None,
        *,
        publish: bool = True,
    ) -> None:
        """Store output parameters for a task and update calibration data.

        The task result keeps the raw output names. ``calib_data`` is keyed by
        the published calibration parameter names from ``publish_targets`` so
        it mirrors the calibration database; an output without targets
        publishes under its own name. The values they replace are kept until
        the next attempt starts so :meth:`clear_output_parameters` can restore
        them.

        With ``publish=False`` the outputs are staged: the task result keeps
        them, but ``calib_data``, which downstream tasks and backend sync read,
        is left untouched.
        """
        key = (task_name, task_type, qid)
        task = self._ensure_task_exists(task_name, task_type, qid)
        published = (
            data_ops.expand_published_parameters(output_parameters, publish_targets)
            if publish
            else {}
        )
        # Undo an earlier publish of this attempt so its names cannot linger.
        self._restore_calib_data(key)
        task.output_parameter_names = []
        task.put_output_parameter(dict(output_parameters))

        if not published:
            self._published_parameter_names.pop(key, None)
            return
        target = self._calib_data_target(task_type)
        if target is None:
            self._published_parameter_names[key] = list(published)
            return
        self._published_parameter_names[key] = list(published)
        self._calib_data_snapshots[key] = data_ops.publish_calib_data(target, qid, published)

    def get_published_parameter_names(self, task_name: str, task_type: str, qid: str) -> set[str]:
        """Return calibration parameter names published by this task run."""
        return set(self._published_parameter_names.get((task_name, task_type, qid), ()))

    def clear_output_parameters(self, task_name: str, task_type: str, qid: str) -> None:
        """Discard a task's outputs and restore the calib_data values they replaced.

        A parameter that held a value before the outputs were published gets
        that value back; one that did not is removed. Calibration data the
        outputs never touched, or that another task has overwritten since, is
        left alone.
        """
        key = (task_name, task_type, qid)
        task = self._ensure_task_exists(task_name, task_type, qid)
        task.output_parameters = {}
        task.output_parameter_names = []
        self._published_parameter_names.pop(key, None)
        self._restore_calib_data(key)

    def get_output_parameter_by_task_name(
        self, task_name: str, task_type: str, qid: str
    ) -> dict[Any, Any]:
        """Get output parameters for a specific task."""
        task = self.get_task(task_name, task_type, qid)
        return dict(task.output_parameters)

    # Calibration data delegation

    def _calib_data_target(self, task_type: str) -> data_ops.CalibDataSection | None:
        """Return the calib_data section a task type publishes to, if any."""
        if task_type == TaskTypes.QUBIT:
            return self.calib_data.qubit
        if task_type == TaskTypes.COUPLING:
            return self.calib_data.coupling
        return None

    def _restore_calib_data(self, key: tuple[str, str, str]) -> None:
        """Put back the calib_data values an attempt's publish replaced."""
        snapshot = self._calib_data_snapshots.pop(key, None)
        target = self._calib_data_target(key[1])
        if snapshot is None or target is None:
            return
        data_ops.restore_calib_data(target, key[2], snapshot)

    def _clear_qubit_calib_data(self, qid: str, parameter_names: list[str]) -> None:
        """Clear specific parameters from qubit calibration data."""
        data_ops.clear_qubit_calib_data(self.calib_data, qid, parameter_names)

    def get_qubit_calib_data(self, qid: str) -> dict[Any, Any]:
        """Get calibration data for a qubit."""
        return data_ops.get_qubit_calib_data(self.calib_data, qid)

    # Artifacts

    def set_figure_paths(
        self,
        task_name: str,
        task_type: str,
        qid: str,
        png_paths: list[str],
        json_paths: list[str],
    ) -> None:
        """Set figure paths for a task."""
        task = self.get_task(task_name, task_type, qid)
        task.figure_path = png_paths
        task.json_figure_path = json_paths

    def set_raw_data_paths(
        self, task_name: str, task_type: str, qid: str, paths: list[str]
    ) -> None:
        """Set raw data paths for a task."""
        task = self.get_task(task_name, task_type, qid)
        task.raw_data_path = paths
