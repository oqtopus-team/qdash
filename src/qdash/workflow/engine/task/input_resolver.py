"""Resolve a task's effective calibration inputs and run parameters.

The executor applies these steps in a fixed order around preprocess:
snapshot overrides before preprocess, explicit input overrides after it,
validation of the resulting inputs, and finally run-parameter resolution.
"""

import logging
from typing import TYPE_CHECKING, Any

from qdash.workflow.engine.task import snapshot_parameters
from qdash.workflow.engine.task.types import (
    BatchInputParametersTask,
    PostBatchRunParametersTask,
    batch_runner_of,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.plugin_sdk import BaseBackend, InputParameterModel, RunParameterModel
    from qdash.workflow.engine.task.snapshot_loader import SnapshotParameterLoader
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import TaskProtocol

logger = logging.getLogger(__name__)


def copy_run_parameters(
    parameters: "Mapping[str, RunParameterModel]",
) -> "dict[str, RunParameterModel]":
    """An independent copy of run parameters, so changing it leaves ``parameters`` alone."""
    return {name: model.model_copy(deep=True) for name, model in parameters.items()}


class TaskInputResolver:
    """Apply snapshot and explicit overrides and record the effective task inputs."""

    def __init__(
        self,
        state_manager: "TaskStateManager",
        snapshot_loader: "SnapshotParameterLoader | None" = None,
    ) -> None:
        self.state_manager = state_manager
        self.snapshot_loader = snapshot_loader

    def apply_snapshot_if_configured(
        self,
        task: "TaskProtocol",
        qid: str,
        *,
        baseline_run_parameters: "Mapping[str, RunParameterModel] | None" = None,
    ) -> None:
        """Apply re-execution snapshot overrides when a snapshot loader is set.

        A batch applies each qid's snapshot to one shared task in turn. Given the
        task's run parameters from before the first qid, every qid starts from a
        copy of them, so a qid whose snapshot recorded no run parameters gets the
        task's own, never those the previous qid's snapshot set.
        """
        if self.snapshot_loader is None:
            return
        if baseline_run_parameters is not None:
            task.run_parameters = copy_run_parameters(baseline_run_parameters)
        self.apply_snapshot_overrides(task, task.get_name(), task.get_task_type(), qid)

    def snapshot_baseline_run_parameters(
        self, task: "TaskProtocol"
    ) -> "dict[str, RunParameterModel] | None":
        """A copy of ``task``'s run parameters before any snapshot, or None without one."""
        if self.snapshot_loader is None:
            return None
        return copy_run_parameters(task.run_parameters)

    def apply_snapshot_overrides(
        self,
        task: "TaskProtocol",
        task_name: str,
        task_type: str,
        qid: str,
    ) -> None:
        """Apply snapshot parameter overrides from a previous execution.

        Replaces the task's input_parameters and run_parameters with values
        from the snapshot, and updates state_manager accordingly. The snapshot
        data itself is resolved by :mod:`snapshot_parameters`.
        """
        from qdash.plugin_sdk import InputParameterModel, RunParameterModel

        if self.snapshot_loader is None:
            raise RuntimeError("snapshot_loader is not set")
        invocation = self.state_manager.get_task(task_name, task_type, qid).invocation
        snapshot = self.snapshot_loader.get_snapshot(task_name, qid, invocation)
        if snapshot is None:
            if self.snapshot_loader.requires_snapshot(task_name):
                raise ValueError(
                    f"Snapshot inputs for task '{task_name}' and qid '{qid}' were not found"
                )
            logger.warning(
                "No snapshot found for task=%s, qid=%s - continuing with default parameters",
                task_name,
                qid,
            )
            return

        snap_input, snap_run = snapshot
        task.validate_run_snapshot(snap_run)

        # Explicit overrides are part of the requested execution conditions, so
        # they replace the recorded values before the snapshot is applied.
        snap_input = snapshot_parameters.merge_overrides(snap_input, task.input_overrides)
        snap_run = snapshot_parameters.apply_run_overrides(
            snap_run, task.run_overrides, task.run_parameters
        )
        declarations = getattr(task.__class__, "input_spec", {})
        requires_snapshot = self.snapshot_loader.requires_snapshot(task_name)
        if snap_input or requires_snapshot:
            snap_input = snapshot_parameters.normalize_snapshot_inputs(snap_input, declarations)
        if requires_snapshot:
            snapshot_parameters.ensure_snapshot_inputs_compatible(
                task_name, qid, snap_input, declarations
            )
        logger.info(
            "Applying snapshot overrides for task=%s, qid=%s (input_params=%d, run_params=%d)",
            task_name,
            qid,
            len(snap_input),
            len(snap_run),
        )

        # A required snapshot replaces the inputs even when it recorded none, so a
        # batch never carries the previous qid's snapshot inputs over to this one.
        if snap_input or requires_snapshot:
            reconstructed_input = snapshot_parameters.reconstruct_params(
                InputParameterModel, snap_input
            )
            task.input_parameters = reconstructed_input
            self.state_manager.put_input_parameters(task_name, reconstructed_input, task_type, qid)

        if requires_snapshot:
            task.input_parameters_from_snapshot = True

        if snap_run:
            reconstructed_run = snapshot_parameters.reconstruct_params(RunParameterModel, snap_run)
            task.run_parameters = reconstructed_run
            run_params_dict = {k: v.model_dump() for k, v in reconstructed_run.items()}
            self.state_manager.put_run_parameters(task_name, run_params_dict, task_type, qid)

    def apply_input_overrides(
        self,
        task: "TaskProtocol",
        task_name: str,
        task_type: str,
        qid: str,
    ) -> None:
        """Re-apply explicit calibration input overrides after preprocess.

        Preprocess resolves inputs from the database for a fresh execution. The
        task's ``input_overrides`` (from ``task_parameters`` or call-level
        ``parameters``) replace that baseline, while values preprocess computed for
        other inputs (e.g. readout_amplitude from an SNR sweep) are preserved.
        """
        from qdash.plugin_sdk import InputParameterSpec, ParameterModel

        if not task.input_overrides:
            return
        declarations = getattr(task.__class__, "input_spec", {})
        for key, new_value in task.input_overrides.items():
            declaration = declarations.get(key)
            converted_value = (
                declaration.coerce_override(key, new_value)
                if isinstance(declaration, InputParameterSpec)
                else new_value
            )
            param = task.input_parameters.get(key)
            if isinstance(param, ParameterModel):
                param.value = converted_value
                logger.info("User override applied: input.%s = %s", key, converted_value)
        self.state_manager.put_input_parameters(
            task_name,
            task.input_parameters,
            task_type,
            qid,
        )

    def resolve_distributed_inputs(
        self,
        task: "TaskProtocol",
        backend: "BaseBackend",
        qid: str,
        invocation: "TaskInvocation | None" = None,
    ) -> dict[str, "InputParameterModel"]:
        """Resolve the inputs to record for one member of a MUX-level task's fan-out.

        The representative's inputs come from preprocess; a distributed member
        has none of its own, so it records the calibration stored for it. A
        re-execution records the member's own snapshot inputs instead and never
        reads current database values; without a snapshot for the member it
        records none. Unresolved inputs are left out, and the task's own
        ``input_parameters`` are not changed.
        """
        from qdash.plugin_sdk import InputParameterModel

        task_name = task.get_name()
        if self.snapshot_loader is not None and self.snapshot_loader.requires_snapshot(task_name):
            snapshot = self.snapshot_loader.get_snapshot(task_name, qid, invocation)
            if snapshot is None:
                return {}
            declarations = getattr(task.__class__, "input_spec", {})
            snap_input = snapshot_parameters.normalize_snapshot_inputs(snapshot[0], declarations)
            reconstructed = snapshot_parameters.reconstruct_params(InputParameterModel, snap_input)
            return {name: model for name, model in reconstructed.items() if model.value is not None}
        resolve = getattr(task, "resolve_distributed_inputs", None)
        if not callable(resolve):
            return {}
        return dict(resolve(backend, qid))

    @staticmethod
    def validate_effective_inputs(task: "TaskProtocol") -> None:
        """Validate declared effective inputs without mutating task parameters."""
        declarations = getattr(task.__class__, "input_spec", {})
        for name, declaration in declarations.items():
            parameter = task.input_parameters.get(name)
            value = parameter.value if parameter is not None else None
            declaration.validate_effective_value(name, value)

    def resolve_and_record_run_parameters(
        self,
        task: "TaskProtocol",
        backend: "BaseBackend",
        qid: str,
    ) -> dict[str, Any]:
        """Resolve backend- and input-dependent run parameters and record them.

        Returns the recorded values so the executor can re-record them when the
        task changes them while running.
        """
        task.resolve_run_parameters(backend, qid)
        run_params = {k: v.model_dump() for k, v in task.run_parameters.items()}
        if run_params:
            self.state_manager.put_run_parameters(
                task.get_name(), run_params, task.get_task_type(), qid
            )
        return run_params

    def resolve_and_record_batch_run_parameters(
        self,
        task: "TaskProtocol",
        backend: "BaseBackend",
        qid: str,
    ) -> dict[str, Any]:
        """Resolve and record one batch qid's run parameters after its own inputs.

        The task's ``batch_runner`` resolves the qid's stored calibration inputs
        first, so run parameters that depend on them (such as a sweep narrowed by the
        qid's frequency window) are recorded as measured, and then keeps the run
        parameters recorded for the qid. A task without a runner uses its optional
        legacy ``prepare_batch_inputs`` and ``batch_input_parameters`` hooks instead.
        """
        runner = batch_runner_of(task)
        if runner is not None:
            runner.prepare_inputs(backend, qid)
            inputs = runner.input_parameters(qid)
            if inputs is not None:
                self.state_manager.put_input_parameters(
                    task.get_name(), dict(inputs), task.get_task_type(), qid
                )
            run_params = self.resolve_and_record_run_parameters(task, backend, qid)
            runner.record_run_parameters(qid)
            return run_params
        prepare_batch_inputs = getattr(task, "prepare_batch_inputs", None)
        prepared = callable(prepare_batch_inputs)
        if prepared:
            prepare_batch_inputs(backend, qid)
        self.record_batch_input_parameters(task, qid, prepared=prepared)
        return self.resolve_and_record_run_parameters(task, backend, qid)

    def record_batch_input_parameters(
        self, task: "TaskProtocol", qid: str, *, prepared: bool = False
    ) -> None:
        """Record the inputs a batch task resolved for ``qid`` on ``qid``'s result.

        A task implementing ``batch_input_parameters`` records what it returns. A
        task that only resolves its inputs in ``prepare_batch_inputs`` (``prepared``)
        records the resolved values that hook left in its ``input_parameters``.
        Either way the qid's record names the calibration it ran with, as a single
        run's does, so provenance gets its USED edges and a re-execution can replay
        it from the snapshot.
        """
        from qdash.plugin_sdk import ParameterModel

        if isinstance(task, BatchInputParametersTask):
            parameters = task.batch_input_parameters(qid)
            if parameters is None:
                return
        elif prepared:
            parameters = {
                name: parameter
                for name, parameter in task.input_parameters.items()
                if isinstance(parameter, ParameterModel) and parameter.value is not None
            }
            if not parameters:
                return
        else:
            return
        self.state_manager.put_input_parameters(
            task.get_name(), dict(parameters), task.get_task_type(), qid
        )

    def record_post_batch_run_parameters(self, task: "TaskProtocol", qids: list[str]) -> None:
        """Re-record the qids whose run parameters the batch run changed.

        Only the task's ``batch_runner`` (its ``post_run_parameters``), or for a task
        without one its legacy ``post_batch_run_parameters``, changes a record, and only
        for the qids it returns parameters for, so sibling qids keep their own records.
        """
        runner = batch_runner_of(task)
        if runner is not None:
            post_run_parameters = runner.post_run_parameters
        elif isinstance(task, PostBatchRunParametersTask):
            post_run_parameters = task.post_batch_run_parameters
        else:
            return
        for qid in qids:
            parameters = post_run_parameters(qid)
            if parameters is None:
                continue
            self.state_manager.put_run_parameters(
                task.get_name(),
                {name: parameter.model_dump() for name, parameter in parameters.items()},
                task.get_task_type(),
                qid,
            )

    def record_changed_run_parameters(
        self,
        task: "TaskProtocol",
        qid: str,
        initial_run_parameters: dict[str, Any],
    ) -> None:
        """Re-record run parameters when the task changed them while running."""
        effective_run_parameters = {
            name: parameter.model_dump() for name, parameter in task.run_parameters.items()
        }
        if effective_run_parameters != initial_run_parameters:
            self.state_manager.put_run_parameters(
                task.get_name(), effective_run_parameters, task.get_task_type(), qid
            )
