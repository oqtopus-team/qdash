"""The runtime surface calibration steps and their execution helpers use.

Steps receive the run's ``CalibrationRuntime`` as ``session``, but depend only on
:class:`StepRuntime`, so neither the steps package nor the helpers it calls import
the runtime that runs them. ``CalibrationRuntime`` satisfies this protocol structurally.

It is part of the execution layer and imports nothing from the service, so the steps
(``qdash.workflow.service.steps``) and the barrier helpers both depend on it, never on the
runtime.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, Protocol

from qdash.workflow.execution.settings import WorkerSpec

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.workflow.execution.runner import BatchTaskRunResults, DistributedRun, TaskRunResult

WorkerSessionOpener = Callable[[WorkerSpec, list[str]], AbstractContextManager[Any]]
"""Opens, in a worker process, the runtime it borrows from its owner for ``qids``, and
releases it on exit. A submitted task carries it pickled by reference, so it is a
module-level function."""


class StepRuntime(Protocol):
    """What a step reads from and runs on the runtime of its Execution."""

    @property
    def username(self) -> str: ...

    @property
    def chip_id(self) -> str: ...

    @property
    def project_id(self) -> str: ...

    @property
    def backend_name(self) -> str: ...

    @property
    def task_parameters(self) -> dict[str, dict[str, Any]]: ...

    @property
    def mux_mapping(self) -> MuxMapping: ...

    def worker_spec(self) -> WorkerSpec: ...

    @property
    def worker_session_opener(self) -> WorkerSessionOpener: ...

    def execute_task(
        self,
        task_name: str,
        qid: str,
        upstream_id: str | None = None,
        *,
        parameters: Mapping[str, Any] | None = None,
        invocation: TaskInvocation | None = None,
    ) -> TaskRunResult: ...

    def execute_task_batch(
        self,
        task_name: str,
        qids: list[str],
        upstream_id: str | None = None,
        *,
        parameters: Mapping[str, Any] | None = None,
        invocation: TaskInvocation | None = None,
        mux_fanout: Mapping[str, Sequence[str]] | None = None,
    ) -> BatchTaskRunResults: ...

    def distributed_task_run(
        self, task_name: str, qid: str, invocation: TaskInvocation | None = None
    ) -> DistributedRun | None: ...

    def record_stage_result(self, stage_name: str, result: dict[str, Any]) -> None: ...
