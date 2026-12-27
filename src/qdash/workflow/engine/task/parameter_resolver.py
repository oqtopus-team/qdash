"""Resolve a task's effective calibration inputs and run parameters.

The executor applies these steps in a fixed order around ``resolve_inputs``:
snapshot overrides before it, explicit input overrides after it, validation of
the resulting inputs, and finally run-parameter resolution.
"""

import logging
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from qdash.plugin_sdk import InputParameterModel, ParameterModel
from qdash.workflow.engine.task import snapshot_parameters

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.plugin_sdk import (
        BaseBackend,
        BatchRunner,
        RunParameterModel,
    )
    from qdash.workflow.engine.task.snapshot_loader import SnapshotParameterLoader
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import BackendProtocol, TaskProtocol

logger = logging.getLogger(__name__)


def copy_run_parameters(
    parameters: "Mapping[str, RunParameterModel]",
) -> "dict[str, RunParameterModel]":
    """An independent copy of run parameters, so changing it leaves ``parameters`` alone."""
    return {name: model.model_copy(deep=True) for name, model in parameters.items()}


def revalidate_input_parameters(parameters: "Mapping[str, Any]") -> None:
    """Validate each input model again, so a value changed after validation is refused.

    ``ParameterModel`` does not validate assignment, so a task or runner can leave a
    NaN, an infinity, a bool, or a string that parses to one in an input it already
    built. Each model is dumped and validated again as an ``InputParameterModel``
    before the inputs are recorded or measured with.

    Raises:
        ValueError: An input no longer satisfies the ``InputParameterModel`` invariants.
    """
    for name, parameter in parameters.items():
        if not isinstance(parameter, ParameterModel):
            continue
        try:
            InputParameterModel.model_validate(parameter.model_dump(warnings=False))
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                for error in e.errors()
            )
            msg = f"Input parameter {name!r} is invalid after it was resolved: {problems}"
            raise ValueError(msg) from e


def _has_unresolved_required_input(task: "TaskProtocol") -> bool:
    """Whether a declared input that must resolve has no value, as validation judges."""
    for name, declaration in task.input_spec.items():
        if declaration.resolution == "database_optional":
            continue
        parameter = task.input_parameters.get(name)
        if parameter is None or parameter.value is None:
            return True
    return False


class TaskParameterResolver:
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
        declarations = task.input_spec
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

    @staticmethod
    def run_resolve_inputs(task: "TaskProtocol", backend: "BackendProtocol", qid: str) -> bool:
        """Run the task's ``resolve_inputs``; ``False`` when it reported unresolved inputs.

        A task's ``resolve_inputs`` raises ``ValueError`` when the calibration database
        lacks a required input (``ResolvedInputs.raise_for_missing`` in the plugin SDK) and
        keeps whatever it did resolve. Only then, while a required declared input is
        still unresolved, is the error deferred: the executor applies the explicit input
        overrides, which may supply exactly the missing inputs, and effective-input
        validation fails the task before any hardware work if one is still missing.

        Every other error propagates and fails the task before ``prepare_run`` and
        ``run``: a Pydantic ``ValidationError``, a ``ValueError`` while every required
        input is resolved (or the task declares none), and any other exception, such
        as a database outage or a bug in the task. Inputs a successful ``resolve_inputs``
        left are validated again before the executor records them, so a value the task
        changed after its model was built (a NaN, an infinity, or a bool) fails the task.
        """
        try:
            task.resolve_inputs(backend, qid)
        except ValidationError:
            raise
        except ValueError as e:
            if not _has_unresolved_required_input(task):
                raise
            logger.warning(
                "resolve_inputs of %s left inputs unresolved for qid=%s: %s",
                task.get_name(),
                qid,
                e,
            )
            return False
        revalidate_input_parameters(task.input_parameters)
        return True

    def apply_input_overrides(
        self,
        task: "TaskProtocol",
        task_name: str,
        task_type: str,
        qid: str,
    ) -> None:
        """Re-apply explicit calibration input overrides after ``resolve_inputs``.

        ``resolve_inputs`` reads inputs from the database for a fresh execution. The
        task's ``input_overrides`` (from ``task_parameters`` or call-level
        ``parameters``) replace that baseline, while values ``resolve_inputs`` computed
        for other inputs (e.g. readout_amplitude from an SNR sweep) are preserved.

        The inputs are validated again before they are recorded. A ``resolve_inputs``
        that raised a deferred missing-input error skipped that check, and whatever it
        left in ``input_parameters`` must not reach task state or history.

        Raises:
            ValueError: An input no longer satisfies the ``InputParameterModel`` invariants.
        """
        from qdash.plugin_sdk import InputParameterSpec, ParameterModel

        if not task.input_overrides:
            return
        declarations = task.input_spec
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
        revalidate_input_parameters(task.input_parameters)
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

        The representative's inputs come from ``resolve_inputs``; a distributed member
        has none of its own, so it records the calibration stored for it. A
        re-execution records the member's own snapshot inputs instead and never
        reads current database values; without a snapshot for the member it
        records none. Unresolved inputs are left out, and the task's own
        ``input_parameters`` are not changed. Inputs the task resolves for the member are
        validated again, so one it changed after validation raises ``ValueError``.
        """
        from qdash.plugin_sdk import InputParameterModel

        task_name = task.get_name()
        if self.snapshot_loader is not None and self.snapshot_loader.requires_snapshot(task_name):
            snapshot = self.snapshot_loader.get_snapshot(task_name, qid, invocation)
            if snapshot is None:
                return {}
            declarations = task.input_spec
            snap_input = snapshot_parameters.normalize_snapshot_inputs(snapshot[0], declarations)
            reconstructed = snapshot_parameters.reconstruct_params(InputParameterModel, snap_input)
            return {name: model for name, model in reconstructed.items() if model.value is not None}
        resolve = getattr(task, "resolve_distributed_inputs", None)
        if not callable(resolve):
            return {}
        resolved = resolve(backend, qid)
        revalidate_input_parameters(resolved)
        return dict(resolved)

    @staticmethod
    def validate_effective_inputs(task: "TaskProtocol") -> None:
        """Validate the effective inputs without mutating task parameters.

        Each declared input is checked against its declaration, and then every input
        model is validated again, declared or not, which also covers its ``error``.
        """
        declarations = task.input_spec
        for name, declaration in declarations.items():
            parameter = task.input_parameters.get(name)
            value = parameter.value if parameter is not None else None
            declaration.validate_effective_value(name, value)
        revalidate_input_parameters(task.input_parameters)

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
        runner: "BatchRunner",
        backend: "BaseBackend",
        qid: str,
    ) -> dict[str, Any]:
        """Resolve and record one batch qid's run parameters after its own inputs.

        The task's batch ``runner`` resolves the qid's stored calibration inputs first, so
        run parameters that depend on them (such as a sweep narrowed by the qid's
        frequency window) are recorded as measured, and then keeps the run parameters
        recorded for the qid. A runner that resolves no inputs records only the qid's
        run parameters.
        """
        runner.resolve_inputs(backend, qid)
        inputs = runner.input_parameters(qid)
        if inputs is not None:
            revalidate_input_parameters(inputs)
            self.state_manager.put_input_parameters(
                task.get_name(), dict(inputs), task.get_task_type(), qid
            )
        run_params = self.resolve_and_record_run_parameters(task, backend, qid)
        runner.record_run_parameters(qid)
        return run_params

    def record_post_batch_run_parameters(
        self, task: "TaskProtocol", runner: "BatchRunner", qids: list[str]
    ) -> None:
        """Re-record the qids whose run parameters the batch run changed.

        Only the task's batch ``runner`` (its ``post_run_parameters``) changes a record,
        and only for the qids it returns parameters for, so sibling qids keep their own
        records.
        """
        for qid in qids:
            parameters = runner.post_run_parameters(qid)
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
