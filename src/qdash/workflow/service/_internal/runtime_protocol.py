"""The runtime surface calibration steps and their execution helpers use.

Steps receive the run's ``CalibrationRuntime`` as ``session``, but depend only on
:class:`StepRuntime`, so neither the steps package nor the helpers it calls import
the runtime that runs them. ``CalibrationRuntime`` satisfies this protocol structurally.

This module lives directly under ``_internal``, whose ``__init__`` imports nothing, so
importing it initializes no other package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.workflow.execution.runner import BatchTaskRunResults, DistributedRun, TaskRunResult
    from qdash.workflow.service._internal.settings import WorkerSpec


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
