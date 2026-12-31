"""Fakes of the V2 service tests that Dask worker processes import by reference.

A worker process that builds a :class:`LabWorkerFactory`'s resources first registers
:class:`LabBackend` under :data:`LAB_BACKEND`, then builds its backend through the backend
registry, as production does. The factory keeps the production backend path and replaces
only the database: the calibration store is a file every process shares, and the task
history appends each saved task result to a file the test reads back.
"""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.workflow.backends.registry import register_backend
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.service._internal.execution.worker_factory import RuntimeWorkerFactory

from ..core.fakes import CheckFreq
from ..execution._dask_fakes import (
    REGISTRY,
    LoggingBackend,
    SharedCalibrationStateStore,
    WorkerHistory,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.datamodel.execution import ExecutionModel
    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.plugin_sdk import (
        BaseBackend,
        BaseTask,
        PostProcessResult,
        RunResult,
        TaskResultProvider,
    )
    from qdash.repository.calibration_state import RevisionedCalibrationStateStore
    from qdash.workflow.service._internal.settings import WorkerSpec

LAB_BACKEND = "speclab"
LOG_ENV = "QDASH_TEST_SPEC_LAB_LOG"
"""Where a :class:`LabBackend` logs, read in the process that builds it."""
FAIL_DISCONNECT_ENV = "QDASH_TEST_SPEC_LAB_FAIL_DISCONNECT"
"""Set when a :class:`LabBackend` built now fails to close its sessions."""


def configuration_mode(config: Mapping[str, Any] | None) -> str:
    """The configuration mode a backend's session ``config`` sets it up in."""
    options = dict(config or {}).get("backend_options") or {}
    return str(options.get("configuration_mode", "unset"))


class LabBackend(LoggingBackend):
    """The logging fake backend, built by the registry from a session config; it logs its
    sessions with the configuration mode it was built for."""

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        super().__init__(
            os.environ.get(LOG_ENV, os.devnull),
            fail_disconnect=os.environ.get(FAIL_DISCONNECT_ENV) == "1",
        )
        self.mode = configuration_mode(config)

    @override
    def connect(self) -> None:
        self.events.append(("connect", id(self), self.mode))

    @override
    def disconnect(self) -> None:
        self.events.append(("disconnect", id(self), self.mode))
        if self.fail_disconnect:
            raise OSError("the box did not answer the close")


class RejectsThree(CheckFreq):
    """A frequency check whose fit fails on qubit 3."""

    name = "RejectsThree"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if qid == "3":
            return self.reject("fit failed on 3")
        return super().postprocess(backend, qid, run_result)


LAB_TASKS: dict[str, type[BaseTask]] = {**REGISTRY, RejectsThree.name: RejectsThree}


class FileHistory(WorkerHistory):
    """A worker's task history that also appends each saved result to ``path``."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path

    @override
    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        super().save(task, execution_model)
        invocation = task.invocation.model_dump() if task.invocation is not None else None
        line = json.dumps(
            {
                "pid": os.getpid(),
                "task_id": task.task_id,
                "name": task.name,
                "qid": getattr(task, "qid", ""),
                "status": task.status.value,
                "upstream_id": task.upstream_id,
                "invocation": invocation,
                "execution_id": execution_model.execution_id,
            }
        )
        with Path(self.path).open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.write(line + "\n")


def read_history(path: str) -> list[dict[str, Any]]:
    """Every task result a worker saved, in the order saved."""
    if not Path(path).exists():
        return []
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line]


@dataclass(frozen=True)
class LabWorkerFactory(RuntimeWorkerFactory):
    """The production worker factory on the lab's shared files instead of MongoDB."""

    store_path: str = ""
    history_path: str = ""
    log_path: str = ""
    fail_disconnect: bool = False

    @override
    def connect_repositories(self) -> None:
        # Only in the worker process: the test process's registry stays as it was.
        os.environ[LOG_ENV] = self.log_path
        os.environ[FAIL_DISCONNECT_ENV] = "1" if self.fail_disconnect else ""
        register_backend(LAB_BACKEND, LabBackend, overwrite=True)

    @override
    def state_store(self) -> RevisionedCalibrationStateStore:
        return SharedCalibrationStateStore(self.store_path)

    @override
    def history(self) -> TaskHistoryRecorder:
        return TaskHistoryRecorder(
            FileHistory(self.history_path), InMemoryChipHistoryRepository(), None
        )

    @override
    def task_registry(self, spec: WorkerSpec) -> Mapping[str, type[BaseTask]]:
        return LAB_TASKS

    @override
    def task_result_provider(self, spec: WorkerSpec) -> TaskResultProvider | None:
        return None
