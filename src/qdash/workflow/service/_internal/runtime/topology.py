"""The MUX topology an ``ExecutionRuntime`` schedules against, and the targets it admits.

The chip topology is resolved at most once per runtime (or pinned by the owner for
its workers), so the plan, the reservation, the workers and MUX result fan-out all
use one mapping. A failed resolution is final for the runtime.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.common.execution_resources import (
    ExecutionResourceScope,
    resolve_execution_resource_scope,
)
from qdash.common.mux_mapping import MuxMappingError
from qdash.plugin_sdk import WiringCapability
from qdash.repository.chip_mux_mapping import resolve_chip_mux_mapping
from qdash.workflow.backends.adapters import resolve_backend_class_capability, resource_wiring_path

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import BaseBackend, BaseTask


class RuntimeTopology:
    """MUX membership of one chip, and the admission checks that use it."""

    def __init__(
        self,
        *,
        project_id: str,
        chip_id: str,
        mux_mapping: MuxMapping | None,
        backend_name: str | None = None,
        project_tasks: Mapping[str, type[BaseTask]] | None = None,
    ) -> None:
        """Create the topology; ``mux_mapping`` pins it, as a worker receives it.

        ``backend_name`` selects the wiring file MUX targets resolve through; the
        default backend if None. ``project_tasks`` holds the classes of the tasks the
        runtime's project defines, consulted before the installed tasks.
        """
        self._project_tasks = project_tasks
        self._project_id = project_id
        self._chip_id = chip_id
        self._backend_name = backend_name
        self.resolved: MuxMapping | None = mux_mapping
        # A failed resolution is final, so a later caller (such as worker_spec)
        # cannot pick up a topology edited since.
        self.error: MuxMappingError | None = None

    @property
    def mux_mapping(self) -> MuxMapping:
        """The pinned or resolved mapping; a failed resolution raises the same error again.

        Raises:
            MuxMappingError: If the chip's configured topology cannot be used.
        """
        if self.resolved is None:
            if self.error is not None:
                raise self.error
            try:
                self.resolved = resolve_chip_mux_mapping(self._project_id, self._chip_id)
            except MuxMappingError as exc:
                self.error = exc
                raise
        return self.resolved

    def backend_mux_mapping(self, backend: type[BaseBackend]) -> MuxMapping | None:
        """The mapping an execution on ``backend`` schedules with.

        A backend whose ``WiringCapability`` ``requires_mux_mapping`` gets
        :attr:`mux_mapping` checked by its ``validate_mux_mapping``; any other
        backend gets :meth:`usable_mux_mapping`.

        Raises:
            MuxMappingError: If ``backend`` requires a mapping and it cannot be
                resolved, or the backend cannot drive it.
        """
        wiring = resolve_backend_class_capability(backend, WiringCapability)
        if wiring is None or not wiring.requires_mux_mapping:
            return self.usable_mux_mapping()
        mapping = self.mux_mapping
        wiring.validate_mux_mapping(mapping)
        return mapping

    def usable_mux_mapping(self) -> MuxMapping | None:
        """:attr:`mux_mapping`, or ``None`` when the chip topology is unusable."""
        try:
            return self.mux_mapping
        except MuxMappingError:
            return None

    def resource_scope(self, parameters: dict[str, Any]) -> ExecutionResourceScope:
        """Hardware scope of ``parameters``; the whole chip if the MUX mapping is unusable."""
        try:
            mapping = self.mux_mapping
        except MuxMappingError:
            return ExecutionResourceScope(self._chip_id.strip(), exclusive=True)
        return resolve_execution_resource_scope(
            self._chip_id,
            parameters,
            wiring_path=resource_wiring_path(self._chip_id, self._backend_name),
            mux_mapping=mapping,
        )

    def reject_unknown_targets(self, task_name: str, targets: list[str], backend_name: str) -> None:
        """Refuse qubit or coupling targets that a bounded chip topology does not define.

        A whole-chip reservation covers any qubit ID, so membership is checked
        here before any hardware work. System and global tasks address no qubit
        and may pass a placeholder target. Legacy chips without a topology keep
        the unbounded ``qid // 4`` convention and are not checked.

        Raises:
            MuxMappingError: A target is not defined in the chip topology.
        """
        from qdash.workflow.calibtasks.instances import find_task_class

        task_class = find_task_class(task_name, backend_name, self._project_tasks)
        if getattr(task_class, "task_type", None) in ("system", "global"):
            return
        mapping = self.mux_mapping
        if mapping.unbounded:
            return
        unknown = [
            str(target)
            for target in targets
            if not all(mapping.is_known(part.strip()) for part in str(target).split("-"))
        ]
        if unknown:
            raise MuxMappingError(
                f"{task_name} targets {unknown} are not defined in the chip topology"
            )

    @staticmethod
    def selects_muxes(
        task_name: str,
        backend_name: str,
        project_tasks: Mapping[str, type[BaseTask]] | None = None,
    ) -> bool:
        """Whether ``task_name`` is a system task whose ``mux_ids`` run parameter selects MUXes.

        Such a task addresses MUXes rather than its placeholder qubit target, so its
        reservation scope and admission check come from ``mux_ids``. ``project_tasks``
        holds the classes of the tasks the runtime's project defines.
        """
        from qdash.workflow.calibtasks.instances import find_task_class

        task_class = find_task_class(task_name, backend_name, project_tasks)
        if task_class is None or task_class.task_type != "system":
            return False
        return "mux_ids" in task_class.run_spec

    def reject_unknown_mux_ids(self, task_name: str, mux_ids: Any) -> None:
        """Refuse a MUX selection outside the chip topology before it reaches hardware.

        ``None`` or an empty list keeps the task's own default selection, which
        reserves the whole chip. Any other value must list MUX IDs of the
        mapping; a whole-chip reservation alone does not stop an undefined MUX
        from being configured.

        Raises:
            MuxMappingError: ``mux_ids`` is not a list or names an unknown MUX.
        """
        if mux_ids is None or mux_ids == []:
            return
        if not isinstance(mux_ids, list):
            raise MuxMappingError(f"{task_name} mux_ids must be a list, got {mux_ids!r}")
        self.mux_mapping.check_mux_ids(mux_ids)

    def reject_mux_task_on_standalone(
        self, task_name: str, qids: list[str], backend_name: str
    ) -> None:
        """Refuse a MUX-level task on qubits that the chip topology lists in no MUX.

        A MUX task drives and fans out to a whole MUX; a standalone qubit has
        none, and QDash must not pick an arbitrary one for it.

        Raises:
            MuxMappingError: A MUX-level task targets a standalone qubit.
        """
        from qdash.workflow.calibtasks.instances import is_mux_task

        if not is_mux_task(task_name, backend_name, self._project_tasks):
            return
        standalone = [qid for qid in qids if self.mux_mapping.is_standalone(qid)]
        if standalone:
            raise MuxMappingError(
                f"{task_name} is a MUX-level task and cannot run on standalone qubits "
                f"{standalone}; they are in no MUX of the chip topology"
            )
