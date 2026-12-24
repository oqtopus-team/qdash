"""ExecutionRecord: the persisted state of one Execution.

This module provides the ExecutionRecord class, which applies Execution state
transitions and persists them through the repository layer.

Every Execution a run owns starts and ends here, so this is where plugin hooks hear
about it: :meth:`ExecutionRecord.start` first asks the before-hooks with an
``execution.before_start`` event and then emits ``execution.started``, and the save that
moves the stored execution from open to terminal emits ``execution.completed``. That save is
atomic in the repository, so another handle to the same execution, or the finalizer closing
it from another process, never makes it emit twice.
"""

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

import bson
from bson.errors import BSONError

from qdash.common.plugins import (
    PluginInterceptionError,
    emit_event,
    require_allowed,
    thaw_override,
)
from qdash.datamodel.execution import (
    ExecutionModel,
    ExecutionStatusModel,
)
from qdash.datamodel.step_record import (
    NOTE_STEP_KEY,
    NOTE_STEP_KIND,
    NOTE_STEP_TYPE,
    NOTE_TRANSFORM_RESULT,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import CalibDataModel
from qdash.plugin_sdk import BeforeExecutionEvent, ExecutionCompletedEvent, ExecutionStartedEvent
from qdash.repository import MongoExecutionRepository
from qdash.repository.initialize import initialize_repository
from qdash.repository.protocols import ExecutionRepository
from qdash.repository.run_ledger import NOTE_RUN_KEY, NOTE_SESSION_KEY
from qdash.workflow.engine.execution.models import KNOWN_NOTE_FIELDS, ExecutionNote
from qdash.workflow.engine.execution.state_manager import (
    ExecutionStateManager,
)

initialize_repository()

logger = logging.getLogger(__name__)

EXECUTION_OVERRIDE_KEYS: Final = ("note", "tags")
"""The before-hook ``overrides`` keys :meth:`ExecutionRecord.start` applies."""

LIFECYCLE_NOTE_KEYS: Final = frozenset(
    {
        "flow_run_id",
        "hardware_reservation",
        NOTE_RUN_KEY,
        NOTE_SESSION_KEY,
        "pipeline",
        "pipeline_name",
        "step_name",
        "step_index",
        "step_id",
        NOTE_STEP_KEY,
        NOTE_STEP_KIND,
        NOTE_STEP_TYPE,
        NOTE_TRANSFORM_RESULT,
    }
)
"""Note keys the run lifecycle writes and API readers rely on to link executions to their
flow run, calibration session, reservation, and pipeline step. Before-hooks cannot replace
them."""

PROTECTED_NOTE_KEYS: Final = KNOWN_NOTE_FIELDS | LIFECYCLE_NOTE_KEYS


class ExecutionRecord:
    """Handle for one Execution record: its state transitions and persistence.

    This class combines:

    - Execution state transitions via ExecutionStateManager
    - Persistence via ExecutionRepository
    - Optimistic locking for concurrent updates

    Attributes
    ----------
    state_manager : ExecutionStateManager
        Manager for execution state (pure logic)
    repository : ExecutionRepository
        Repository for persistence operations

    Example
    -------
    ```python
    record = ExecutionRecord.create(
        username="alice",
        execution_id="20240101-001",
        calib_data_path="/app/calib_data/alice/20240101/001",
        chip_id="chip_1",
        name="My Calibration",
        tags=["daily"],
    )

    # Start execution
    record.start()

    # Merge calibration data
    record.merge_calib_data(calib_data)

    # Complete execution
    record.complete()
    ```
    """

    state_manager: ExecutionStateManager
    repository: ExecutionRepository

    def __init__(
        self,
        state_manager: ExecutionStateManager,
        repository: ExecutionRepository | None = None,
        *,
        backend: str = "",
        qids: Sequence[str] = (),
    ) -> None:
        self.state_manager = state_manager
        self.repository = repository or MongoExecutionRepository()
        # The backend is reported to plugin hooks and stored on the execution and its task
        # results; the qids are reported to plugin hooks only.
        self.backend = backend or state_manager.backend or ""
        if backend and state_manager.backend is None:
            state_manager.backend = backend
        self.qids = tuple(qids)

    @classmethod
    def create(
        cls,
        username: str,
        execution_id: str,
        calib_data_path: str,
        chip_id: str,
        name: str = "",
        tags: list[str] | None = None,
        note: dict[str, Any] | None = None,
        project_id: str | None = None,
        repository: ExecutionRepository | None = None,
        backend: str = "",
        qids: Sequence[str] = (),
    ) -> "ExecutionRecord":
        """Create a new ExecutionRecord with initial state.

        Parameters
        ----------
        username : str
            Username for the execution
        execution_id : str
            Unique execution identifier
        calib_data_path : str
            Path for calibration data storage
        chip_id : str
            Target chip ID
        name : str
            Human-readable execution name
        tags : list[str] | None
            Tags for categorization
        note : dict | None
            Additional notes
        project_id : str | None
            Project identifier
        repository : ExecutionRepository | None
            Custom repository (defaults to MongoDB)
        backend : str
            Backend the execution runs on, reported to plugin hooks and stored with the
            execution and its task results
        qids : Sequence[str]
            Qubits and couplings the execution calibrates, reported to plugin hooks

        Returns
        -------
        ExecutionRecord
            New record with initialized state
        """
        state_manager = ExecutionStateManager(
            username=username,
            execution_id=execution_id,
            calib_data_path=calib_data_path,
            chip_id=chip_id,
            name=name,
            tags=tags or [],
            note=ExecutionNote.from_dict(note),
            project_id=project_id,
            status=ExecutionStatusModel.SCHEDULED,
        )

        return cls(state_manager=state_manager, repository=repository, backend=backend, qids=qids)

    @classmethod
    def from_existing(
        cls,
        execution_id: str,
        repository: ExecutionRepository | None = None,
    ) -> "ExecutionRecord | None":
        """Load an existing execution from the repository.

        Parameters
        ----------
        execution_id : str
            Execution ID to load
        repository : ExecutionRepository | None
            Custom repository (defaults to MongoDB)

        Returns
        -------
        ExecutionRecord | None
            Record if found, None otherwise
        """
        repo = repository or MongoExecutionRepository()
        model = repo.find_by_id(execution_id)

        if model is None:
            return None

        state_manager = ExecutionStateManager.from_datamodel(model)
        return cls(state_manager=state_manager, repository=repo)

    def save(self) -> "ExecutionRecord":
        """Save current state to repository."""
        model = self.state_manager.to_datamodel()
        self.repository.save(model)
        return self

    def start(self) -> "ExecutionRecord":
        """Start the execution, persist, and emit ``execution.started``.

        The plugin before-hooks are asked first. When one stops the execution, it is
        persisted as failed with the hook's reason and never started. The ``overrides`` of
        the hooks that allowed it are applied before it starts: ``"note"`` (a mapping merged
        into the execution note) and ``"tags"`` (strings added to the execution tags). Any
        other key, or a value of the wrong type, is logged and ignored.

        Raises
        ------
        PluginInterceptionError
            A plugin before-hook stopped the execution.

        """
        try:
            decision = require_allowed(
                BeforeExecutionEvent(
                    project_id=self.project_id,
                    chip_id=self.chip_id,
                    execution_id=self.execution_id,
                    username=self.username,
                    backend=self.backend,
                    name=self.name,
                    qids=self.qids,
                )
            )
        except PluginInterceptionError as error:
            self.fail(str(error))
            raise
        self._apply_overrides(decision.overrides)
        self.state_manager.start()
        self.save()
        emit_event(
            ExecutionStartedEvent(
                project_id=self.project_id,
                chip_id=self.chip_id,
                execution_id=self.execution_id,
                username=self.username,
                backend=self.backend,
            )
        )
        return self

    def _apply_overrides(self, overrides: Mapping[str, object]) -> None:
        """Apply a before-hook decision's ``overrides``; log and skip what does not apply."""
        for key, value in overrides.items():
            if key == "note":
                self._merge_note_override(value)
            elif key == "tags":
                self._merge_tags_override(value)
            else:
                logger.warning(
                    "Ignoring unsupported plugin before-hook override %r for execution %s; "
                    "supported keys are %s",
                    key,
                    self.execution_id,
                    ", ".join(repr(k) for k in EXECUTION_OVERRIDE_KEYS),
                )

    def _merge_note_override(self, value: object) -> None:
        if not isinstance(value, Mapping) or not all(isinstance(k, str) for k in value):
            logger.warning(
                "Ignoring plugin before-hook override 'note' for execution %s: expected a "
                "mapping with str keys, got %s",
                self.execution_id,
                type(value).__name__,
            )
            return
        for key, frozen in value.items():
            # The decision holds read-only mappings and tuples; the note stores plain JSON.
            entry = thaw_override(frozen)
            if key in PROTECTED_NOTE_KEYS:
                logger.warning(
                    "Ignoring plugin before-hook note %r for execution %s: QDash owns it",
                    key,
                    self.execution_id,
                )
                continue
            if not _is_persistable(key, entry):
                logger.warning(
                    "Ignoring plugin before-hook note %r for execution %s: the entry cannot be "
                    "stored as JSON and BSON (%s)",
                    key,
                    self.execution_id,
                    type(entry).__name__,
                )
                continue
            self.state_manager.note.extra[key] = entry

    def _merge_tags_override(self, value: object) -> None:
        if not isinstance(value, (list, tuple)) or not all(isinstance(t, str) for t in value):
            logger.warning(
                "Ignoring plugin before-hook override 'tags' for execution %s: expected a list "
                "of strings, got %s",
                self.execution_id,
                type(value).__name__,
            )
            return
        tags = self.state_manager.tags
        for tag in value:
            if tag not in tags:
                tags.append(tag)

    def complete(self) -> "ExecutionRecord":
        """Complete the execution, persist, and emit ``execution.completed``."""
        return self._finish(self.state_manager.complete)

    def fail(self, error_message: str = "") -> "ExecutionRecord":
        """Fail the execution and persist, preserving an existing message if none is given.

        Emits ``execution.completed`` with status ``failed``.
        """
        if error_message:
            self.state_manager.message = error_message
        return self._finish(self.state_manager.fail)

    def cancel(self) -> "ExecutionRecord":
        """Cancel the execution, persist, and emit ``execution.completed``."""
        return self._finish(self.state_manager.cancel)

    def _finish(self, transition: Callable[[], object]) -> "ExecutionRecord":
        """Apply a terminal ``transition`` and persist it.

        Only the save that ends the stored execution emits ``execution.completed``, so an
        execution closed twice, by this record, another handle, or the finalizer, is reported
        once.
        """
        transition()
        if self.repository.save_finished(self.state_manager.to_datamodel()):
            emit_event(
                ExecutionCompletedEvent(
                    project_id=self.project_id,
                    chip_id=self.chip_id,
                    execution_id=self.execution_id,
                    username=self.username,
                    backend=self.backend,
                    status=self.status.value,
                )
            )
        return self

    def reload(self) -> "ExecutionRecord":
        """Reload state from repository, preserving in-memory calib_data."""
        # Preserve in-memory calib_data before reload
        current_calib_data = self.state_manager.calib_data

        model = self.repository.find_by_id(self.state_manager.execution_id)
        if model is None:
            raise ValueError(f"Execution {self.state_manager.execution_id} not found")
        self.state_manager = ExecutionStateManager.from_datamodel(model)

        # Restore in-memory calib_data (not persisted to DB)
        self.state_manager.calib_data = current_calib_data
        return self

    def merge_calib_data(self, calib_data: CalibDataModel) -> "ExecutionRecord":
        """Merge calibration data into in-memory state (not persisted to DB)."""
        # Only update in-memory state, not persisted to DB
        self.state_manager.merge_calib_data(calib_data)
        return self

    def update_note(self, key: str, value: Any) -> "ExecutionRecord":
        """Update a note entry and persist."""

        def update_func(model: ExecutionModel) -> None:
            model.note[key] = value

        self._update_with_lock(update_func)
        # Store in extra field for unknown keys
        self.state_manager.note.extra[key] = value
        return self

    def _update_with_lock(self, update_func: Callable[[ExecutionModel], None]) -> None:
        """Update with optimistic locking via repository."""
        initial_model = self.state_manager.to_datamodel()
        self.repository.update_with_optimistic_lock(
            execution_id=self.state_manager.execution_id,
            update_func=update_func,
            initial_model=initial_model,
        )

    # === Property accessors for compatibility ===

    @property
    def execution_id(self) -> str:
        """Get execution ID."""
        return str(self.state_manager.execution_id)

    @property
    def username(self) -> str:
        """Get username."""
        return str(self.state_manager.username)

    @property
    def chip_id(self) -> str:
        """Get chip ID."""
        return str(self.state_manager.chip_id)

    @property
    def calib_data_path(self) -> str:
        """Get calibration data path."""
        return str(self.state_manager.calib_data_path)

    @property
    def status(self) -> ExecutionStatusModel:
        """Get execution status."""
        return self.state_manager.status

    @property
    def calib_data(self) -> CalibDataModel:
        """Get calibration data."""
        return self.state_manager.calib_data

    @property
    def note(self) -> ExecutionNote:
        """Get note (returns ExecutionNote model)."""
        return self.state_manager.note

    @note.setter
    def note(self, value: ExecutionNote | dict[str, Any]) -> None:
        """Set note."""
        if isinstance(value, dict):
            self.state_manager.note = ExecutionNote.from_dict(value)
        else:
            self.state_manager.note = value

    def to_datamodel(self) -> ExecutionModel:
        """Convert to ExecutionModel."""
        return self.state_manager.to_datamodel()

    # === Additional properties for ExecutionManager compatibility ===

    @property
    def name(self) -> str:
        """Get execution name."""
        return str(self.state_manager.name)

    @property
    def project_id(self) -> str | None:
        """Get project ID."""
        return self.state_manager.project_id

    @property
    def tags(self) -> list[str]:
        """Get tags."""
        return list(self.state_manager.tags)

    @property
    def start_at(self) -> str:
        """Get start time."""
        return str(self.state_manager.start_at)

    @property
    def end_at(self) -> str:
        """Get end time."""
        return str(self.state_manager.end_at)

    @property
    def elapsed_time(self) -> str:
        """Get elapsed time."""
        return str(self.state_manager.elapsed_time)

    @property
    def system_info(self) -> SystemInfoModel:
        """Get system info."""
        return self.state_manager.system_info

    @property
    def message(self) -> str:
        """Get message."""
        return str(self.state_manager.message)


def _is_persistable(key: str, value: object) -> bool:
    """Whether note entry ``key: value`` is finite JSON that BSON can store, so saving cannot
    fail on it: BSON also rejects integers beyond 64 bits and keys holding a null byte."""
    try:
        json.dumps(value, allow_nan=False, default=_reject)
        bson.encode({key: value})
    except (BSONError, TypeError, ValueError, OverflowError, RecursionError):
        return False
    return True


def _reject(value: object) -> object:
    msg = f"{type(value).__name__} is not JSON-encodable"
    raise TypeError(msg)
