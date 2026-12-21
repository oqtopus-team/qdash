"""ExecutionStateManager for pure state management without DB dependencies.

This module provides the ExecutionStateManager class that handles execution state
transitions without any database or I/O operations.
"""

from datetime import datetime, timedelta
from typing import Any, cast

from pydantic import BaseModel, Field, field_validator

from qdash.common.utils.datetime import calculate_elapsed_time, now
from qdash.datamodel.execution import (
    ExecutionModel,
    ExecutionStatusModel,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import CalibDataModel
from qdash.workflow.engine.execution.models import ExecutionNote


class ExecutionStateManager(BaseModel):
    """Manager for execution state transitions (pure logic, no DB dependencies).

    This class handles:
    - Execution lifecycle (start, complete, fail)
    - Calibration data merging
    - Controller info updates

    Attributes
    ----------
    execution : ExecutionModel
        The execution model being managed

    """

    username: str = "admin"
    name: str = ""
    execution_id: str = ""
    calib_data_path: str = ""
    note: ExecutionNote = Field(default_factory=ExecutionNote)
    status: ExecutionStatusModel = ExecutionStatusModel.SCHEDULED
    tags: list[str] = Field(default_factory=list)
    chip_id: str = ""
    project_id: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    elapsed_time: timedelta | None = None
    calib_data: CalibDataModel = Field(
        default_factory=lambda: CalibDataModel(qubit={}, coupling={})
    )
    message: str = ""
    system_info: SystemInfoModel = Field(default_factory=SystemInfoModel)
    # The backend the execution runs on; None when unknown (executions stored before it was).
    backend: str | None = None

    @field_validator("note", mode="before")
    @classmethod
    def _convert_note(cls, v: Any) -> ExecutionNote:
        """Convert dict to ExecutionNote for backward compatibility."""
        if isinstance(v, dict):
            return ExecutionNote.from_dict(v)
        return cast("ExecutionNote", v)

    def start(self) -> "ExecutionStateManager":
        """Set execution to started state.

        Returns
        -------
        ExecutionStateManager
            Self for method chaining

        """
        self.start_at = now()
        self.status = ExecutionStatusModel.RUNNING
        self.system_info.update_time()
        return self

    def _finish(self, status: ExecutionStatusModel) -> "ExecutionStateManager":
        """Record the end time and elapsed time, and set a terminal status."""
        end_at = now()
        self.end_at = end_at
        if self.start_at is not None:
            self.elapsed_time = calculate_elapsed_time(self.start_at, end_at)
        self.status = status
        self.system_info.update_time()
        return self

    def complete(self) -> "ExecutionStateManager":
        """Set execution to completed state.

        Returns
        -------
        ExecutionStateManager
            Self for method chaining

        """
        return self._finish(ExecutionStatusModel.COMPLETED)

    def fail(self) -> "ExecutionStateManager":
        """Set execution to failed state.

        Returns
        -------
        ExecutionStateManager
            Self for method chaining

        """
        return self._finish(ExecutionStatusModel.FAILED)

    def cancel(self) -> "ExecutionStateManager":
        """Set execution to cancelled state.

        Returns
        -------
        ExecutionStateManager
            Self for method chaining

        """
        return self._finish(ExecutionStatusModel.CANCELLED)

    def update_status(self, new_status: ExecutionStatusModel) -> "ExecutionStateManager":
        """Update execution status.

        Parameters
        ----------
        new_status : ExecutionStatusModel
            The new status to set

        Returns
        -------
        ExecutionStateManager
            Self for method chaining

        """
        self.status = new_status
        self.system_info.update_time()
        return self

    def merge_calib_data(self, calib_data: CalibDataModel) -> None:
        """Merge calibration data into execution.

        Parameters
        ----------
        calib_data : CalibDataModel
            The calibration data to merge

        """
        # Merge qubit calibration data
        for qid, data in calib_data.qubit.items():
            if qid not in self.calib_data.qubit:
                self.calib_data.qubit[qid] = {}
            self.calib_data.qubit[qid].update(data)

        # Merge coupling calibration data
        for qid, data in calib_data.coupling.items():
            if qid not in self.calib_data.coupling:
                self.calib_data.coupling[qid] = {}
            self.calib_data.coupling[qid].update(data)

        self.system_info.update_time()

    def get_qubit_parameter(self, qid: str, param_name: str) -> Any:
        """Get a qubit parameter from calibration data.

        Parameters
        ----------
        qid : str
            The qubit ID
        param_name : str
            The parameter name

        Returns
        -------
        any
            The parameter value, or None if not found

        """
        qubit_data = self.calib_data.qubit.get(qid, {})
        param = qubit_data.get(param_name)
        if param is None:
            return None
        # Handle ParameterModel
        return param.value if hasattr(param, "value") else param

    def get_coupling_parameter(self, qid_pair: str, param_name: str) -> Any:
        """Get a coupling parameter from calibration data.

        Parameters
        ----------
        qid_pair : str
            The coupling pair ID (e.g., "0-1")
        param_name : str
            The parameter name

        Returns
        -------
        any
            The parameter value, or None if not found

        """
        coupling_data = self.calib_data.coupling.get(qid_pair, {})
        param = coupling_data.get(param_name)
        if param is None:
            return None
        # Handle ParameterModel
        return param.value if hasattr(param, "value") else param

    def to_datamodel(self) -> ExecutionModel:
        """Convert to ExecutionModel for persistence.

        Returns
        -------
        ExecutionModel
            The execution model representation

        """
        return ExecutionModel(
            username=self.username,
            name=self.name,
            execution_id=self.execution_id,
            calib_data_path=self.calib_data_path,
            note=self.note.to_dict(),
            status=self.status,
            tags=self.tags,
            chip_id=self.chip_id,
            project_id=self.project_id,
            start_at=self.start_at,
            end_at=self.end_at,
            elapsed_time=self.elapsed_time,
            message=self.message,
            system_info=self.system_info,
            backend=self.backend,
        )

    @classmethod
    def from_datamodel(cls, model: ExecutionModel) -> "ExecutionStateManager":
        """Create from ExecutionModel.

        Parameters
        ----------
        model : ExecutionModel
            The execution model to convert from

        Returns
        -------
        ExecutionStateManager
            New instance from the model

        """
        return cls(
            username=model.username,
            name=model.name,
            execution_id=model.execution_id,
            calib_data_path=model.calib_data_path,
            note=ExecutionNote.from_dict(model.note),
            status=ExecutionStatusModel(model.status),
            tags=model.tags,
            chip_id=model.chip_id,
            project_id=model.project_id,
            start_at=model.start_at,
            end_at=model.end_at,
            elapsed_time=model.elapsed_time,
            message=model.message,
            system_info=SystemInfoModel(**model.system_info)
            if isinstance(model.system_info, dict)
            else model.system_info,
            backend=model.backend,
        )
