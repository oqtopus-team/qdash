"""The production worker factory of scheduled runs, which builds a Dask worker process's resources.

The execution layer defines what a worker needs (``WorkerResources``); this service module
supplies it from the owner's ``CalibrationRuntime``, whose reservation and topology decide
what a worker may run, so the dependency points from the service to the execution layer.

A run sends each batch to a worker process (see :mod:`qdash.workflow.execution.dask_executor`);
the process builds its backend, calibration state store, task history and tasks once, from
the request's picklable ``worker_factory``. :class:`RuntimeWorkerFactory` builds them from
its owner's :class:`~qdash.workflow.execution.settings.WorkerSpec`, as a step-runtime
worker borrows its owner's Execution: the backend through the backend registry, for the run's
qubits (which the owner's reservation must cover), prepared for the owner's Execution and
left unconnected (the worker sets its session up for each batch); the shared calibration
database; the task history with provenance; and the backend's tasks.

Nothing here names a backend: the backend, its tasks and its MUX handling come from the
settings' ``backend_name`` and the registry, so every plugin runs the same way. Nor does
it need a Prefect run context: a Dask worker process has none.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

from qdash.repository.calibration_state import MongoCalibrationStateStore
from qdash.repository.initialize import initialize_repository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository
from qdash.workflow.backends.factory import create_backend_for_execution
from qdash.workflow.backends.registry import backend_class
from qdash.workflow.calibtasks import backend_tasks
from qdash.workflow.execution.config import build_execution_config
from qdash.workflow.execution.dask_executor import WorkerResources
from qdash.workflow.execution.session import HistoryTaskResultProvider
from qdash.workflow.execution.settings import WorkerSpec
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.provenance_recorder import ProvenanceRecorder
from qdash.workflow.service.runtime import CalibrationRuntime, disable_interactive_plotly

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from qdash.plugin_sdk import BaseBackend, BaseTask, TaskResultProvider
    from qdash.repository.calibration_state import RevisionedCalibrationStateStore

__all__ = ["RuntimeWorkerFactory"]


@dataclass(frozen=True)
class RuntimeWorkerFactory:
    """Builds a worker process's
    :class:`~qdash.workflow.execution.dask_executor.WorkerResources` for one owner's run.

    It holds only plain data, the owner's worker spec as JSON and the run's ``qids``, so it
    pickles to the worker and equal factories hash alike: a process builds its resources
    once per run. Build one with :meth:`of`.
    """

    spec_json: str
    qids: tuple[str, ...]

    @classmethod
    def of(cls, spec: WorkerSpec, qids: Iterable[str]) -> Self:
        """The factory of the workers of ``spec``'s owner, measuring ``qids``.

        Raises:
            ValueError: ``qids`` is empty: a worker must know the targets it may run.
        """
        targets = tuple(dict.fromkeys(qids))
        if not targets:
            raise ValueError("a worker factory needs the qubits of its run")
        return cls(spec.model_dump_json(), targets)

    @property
    def spec(self) -> WorkerSpec:
        """The owner's worker spec."""
        return WorkerSpec.model_validate_json(self.spec_json)

    def __call__(self) -> WorkerResources:
        """Build this process's resources (see the module docstring).

        Raises:
            RuntimeError: The owner's reservation does not cover the run's qubits.
        """
        self.connect_repositories()
        spec = self.spec
        return WorkerResources(
            backend=self.backend(spec),
            state_store=self.state_store(),
            history=self.history(),
            task_registry=self.task_registry(spec),
            task_result_provider=self.task_result_provider(spec),
        )

    def connect_repositories(self) -> None:
        """Connect this process's repositories: it shares no connection with its owner."""
        initialize_repository()

    def backend(self, spec: WorkerSpec) -> BaseBackend:
        """The backend of ``spec``'s settings, from the registry, prepared for the owner's
        Execution and the run's qubits as a borrowing step-runtime worker's is, and unconnected."""
        disable_interactive_plotly()
        settings, qids = spec.settings, list(self.qids)
        borrowed = CalibrationRuntime(
            settings, lease=spec.lease, mux_mapping=spec.mux_mapping.to_mapping()
        )
        # As a step-runtime worker does: only qubits the owner's reservation covers.
        borrowed.validate_resource_scope({"qids": qids})
        config = build_execution_config(
            settings,
            qids=qids,
            execution_id=spec.lease.execution_id,
            note={},
            worker=True,
            connect_backend=False,
            mux_mapping=borrowed.backend_mux_mapping(backend_class(settings.backend_name)),
            configuration_mode=settings.configuration_mode,
        )
        return create_backend_for_execution(config, uuid.uuid4().hex)

    def state_store(self) -> RevisionedCalibrationStateStore:
        """The calibration database every process of the run shares."""
        return MongoCalibrationStateStore()

    def history(self) -> TaskHistoryRecorder:
        """The task history, recording provenance as every task run does."""
        return TaskHistoryRecorder(provenance_recorder=ProvenanceRecorder())

    def task_registry(self, spec: WorkerSpec) -> Mapping[str, type[BaseTask]]:
        """The tasks of ``spec``'s backend."""
        return dict(backend_tasks(spec.settings.backend_name))

    def task_result_provider(self, spec: WorkerSpec) -> TaskResultProvider | None:
        """The recorded parameters of the project's task results, as a backend reads them."""
        return HistoryTaskResultProvider(
            MongoTaskResultHistoryRepository(), spec.settings.project_id
        )
