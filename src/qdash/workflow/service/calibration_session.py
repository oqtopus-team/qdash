"""``CalibrationSession`` inside a workflow: run calibrations in the launch's session.

A calibration session is a named, persistent objective on one chip that groups the runs
started for it. It holds no hardware, opens no connection and is not a transaction. A saved
workflow does not create one: the launch already belongs to one, either the session the
caller named or the automatic session QDash created for it (named by
``@calibration_flow(session_name=...)``). :meth:`CalibrationSession.from_context` binds to
that membership, and every :meth:`~CalibrationSession.run` of the flow run is recorded in
the same run of the same session.

The SDK's ``qdash.sdk.CalibrationSession`` is the remote counterpart: it creates or opens a
session by ID and launches runs into it over HTTP. Both take the same targets and steps from
:mod:`qdash.calibration` and return the same :class:`~qdash.calibration.CalibrationResult`.
Here, ``run`` executes in the current flow run and a failed step raises its own exception.

Example:
    ```python
    from qdash.calibration import MuxTargets, OneQubit, TaskCall
    from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context


    @calibration_flow(session_name="Rabi check")
    def rabi_check(username, chip_id, mux_ids, flow_name=None, project_id=None):
        context = resolve_calib_context(username, chip_id, project_id=project_id)
        session = CalibrationSession.from_context(context)
        return session.run(
            targets=MuxTargets(mux_ids),
            steps=[OneQubit(step_id="rabi", tasks=[TaskCall(name="CheckRabi")])],
        )
    ```

``flow_name`` and ``project_id`` are launch metadata QDash injects into every saved flow;
keep them in the signature so the launch is accepted. ``run`` reads the launch's flow name
itself, so the flow does not pass it on.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from typing_extensions import override

from qdash.calibration import CalibrationResult, CalibrationValidation
from qdash.workflow.engine.task_parameters import normalize_default_run_parameters
from qdash.workflow.service.context import CalibContext

if TYPE_CHECKING:
    from qdash.calibration import CalibrationTargets, ExecutionStep
    from qdash.workflow.service.steps.base import Step
    from qdash.workflow.service.targets import Target

    SessionTargets = CalibrationTargets | Target | Mapping[str, Any]
    """Targets a run accepts: a definition, a spec mapping or a runtime target."""

    SessionStep = ExecutionStep | Step | Mapping[str, Any]
    """A step a run is given: a definition or a spec mapping, which it runs, or a runtime
    step, which has no spec and is refused."""

__all__ = ["CalibrationSession"]


class CalibrationSession:
    """The calibration session of the running launch, for one validated context.

    Create it with :meth:`from_context`. It records nothing by itself and holds no
    hardware: each :meth:`run` reserves the hardware its targets and steps need, records every
    step it reaches in its own Execution (filters and schedules too, without hardware) and
    closes each one however the run ends.
    """

    def __init__(self, context: CalibContext, *, _token: object = None) -> None:
        if _token is not _FROM_CONTEXT:
            raise TypeError(
                "create a CalibrationSession with CalibrationSession.from_context(context)"
            )
        self._context = context
        self._calibration_session_id: str | None = None
        self._run_id: str | None = None

    @classmethod
    def from_context(cls, context: CalibContext) -> CalibrationSession:
        """Bind to the launch's calibration session for ``context``.

        ``context`` comes from :func:`~qdash.workflow.resolve_calib_context`, which checks
        the user's project permission. No session is created: a flow run launched by QDash
        already belongs to one, and a scheduled or directly started flow run is recorded in
        an automatic session of its own when its first run starts.
        """
        if not isinstance(context, CalibContext):
            raise TypeError("context must come from resolve_calib_context(...)")
        return cls(context, _token=_FROM_CONTEXT)

    @classmethod
    def open(
        cls,
        username: str,
        chip_id: str,
        *,
        project_id: str | None = None,
        backend: str | None = None,
    ) -> CalibrationSession:
        """Resolve the context of ``username`` on ``chip_id`` and bind to its session: the
        same as ``CalibrationSession.from_context(resolve_calib_context(...))``.

        Raises:
            CalibContextError: As :func:`~qdash.workflow.resolve_calib_context` raises.
        """
        from qdash.workflow.service.context import resolve_calib_context

        context = resolve_calib_context(username, chip_id, project_id=project_id, backend=backend)
        return cls.from_context(context)

    @property
    def context(self) -> CalibContext:
        """The validated user, chip, project and backend of every run."""
        return self._context

    @property
    def chip_id(self) -> str:
        return self._context.chip_id

    @property
    def calibration_session_id(self) -> str | None:
        """The persisted session the runs were recorded in; None before the first run, or
        when running outside a flow run (a local script or a test)."""
        return self._calibration_session_id

    @property
    def run_id(self) -> str | None:
        """The persisted run of this flow run, which every :meth:`run` shares."""
        return self._run_id

    @override
    def __repr__(self) -> str:
        return (
            f"CalibrationSession(chip_id={self.chip_id!r}, "
            f"calibration_session_id={self._calibration_session_id!r})"
        )

    def validate(
        self,
        targets: SessionTargets | None = None,
        steps: Sequence[SessionStep] | None = None,
        *,
        default_run_parameters: Mapping[str, Any] | None = None,
        name: str | None = None,
        tags: Sequence[str] | None = None,
    ) -> CalibrationValidation:
        """Check a calibration as :meth:`run` would before reserving anything.

        Takes the arguments of :meth:`run`. Converts the definitions with the server's spec
        model into the calibration spec :meth:`run` runs, normalizes
        ``default_run_parameters`` and checks the step order, step IDs and filter
        references. A runtime ``Step`` (a custom ``Step`` subclass, or a runtime
        ``OneQubit``/``TwoQubit``) has no spec and is reported, as :meth:`run` refuses it.
        Checks that need the chip (manual round layout, topology) run when the run starts.
        Reads and records nothing; ``name`` and ``tags`` are run metadata and are not
        checked.
        """
        from qdash.workflow.service._internal.definitions import (
            built_steps,
            runtime_target,
            validated_steps,
        )
        from qdash.workflow.service._internal.execution.v2_service_runner import spec_of_steps
        from qdash.workflow.service.steps import StepSequence

        del name, tags
        try:
            # Each step is validated once, so an iterator in a spec mapping is read once.
            validated = validated_steps(_step_list(steps))
            runtime_targets = runtime_target(_targets_or_rounds(targets, validated))
            spec_of_steps(runtime_targets, validated)
            StepSequence(built_steps(validated))
            if default_run_parameters is not None and len(default_run_parameters) > 0:
                normalize_default_run_parameters(dict(default_run_parameters))
        except (TypeError, ValueError) as exc:
            return CalibrationValidation(valid=False, problems=(str(exc),))
        return CalibrationValidation(valid=True)

    def run(
        self,
        targets: SessionTargets | None = None,
        steps: Sequence[SessionStep] | None = None,
        *,
        default_run_parameters: Mapping[str, Any] | None = None,
        name: str | None = None,
        tags: Sequence[str] | None = None,
        note: Mapping[str, Any] | None = None,
    ) -> CalibrationResult:
        """Run the steps on the targets in this flow run and return the completed result.

        Args:
            targets: ``QubitTargets``, ``MuxTargets`` or ``CouplingTargets`` from
                :mod:`qdash.calibration`. Targets selected in the QDash UI for this launch
                replace them. Omitted, they are the qubits or pairs the first step's
                ``rounds`` name.
            steps: Steps from :mod:`qdash.calibration` (or their spec mappings), run in
                order on Workflow Core V2. Runtime steps, custom ``Step`` subclasses
                included, have no spec and are refused.
            default_run_parameters: Run values every task call starts from, plain or as
                sweeps. When omitted, the saved flow's defaults apply.
            name: Optional display name of the run; each step's Execution is named
                ``<name>_<step name>``. Omit it: the run is named after the saved flow
                the launch came from (the Prefect flow's name for a flow run started
                without QDash; outside a flow run each Execution takes its step name).
                A name passed here takes precedence for display only; the saved flow's
                defaults are still those of the launch.
            tags: Tags recorded on every Execution.
            note: Extra JSON-serializable data recorded in every Execution's note.

        Returns:
            The completed run: its session and run IDs, the Execution of every step it
            reached in order, final candidates, the typed result of every calibration step by
            ``step_id``, and each transform step's recorded outcome under
            ``details["transforms"]``.

        The steps run on Workflow Core V2 (see
        :mod:`qdash.workflow.service._internal.execution.v2_service_runner`), which accepts
        only steps a calibration spec can express: built-in step definitions or spec
        mappings, never a custom ``Step`` subclass.

        Raises:
            ValueError: ``targets`` is omitted and the first step lists no rounds,
                ``QDASH_WORKFLOW_ENGINE`` is set to anything but ``v2`` (``v1`` is
                retired), or a step is a runtime ``Step`` (a custom ``Step`` subclass).
            Exception: A step that fails raises its own exception, after its Execution is
                closed; nothing is turned into a returned failure.
        """
        from qdash.repository.initialize import initialize_repository
        from qdash.repository.run_ledger import NOTE_RUN_KEY, NOTE_SESSION_KEY
        from qdash.workflow.service._internal.definitions import (
            built_steps,
            runtime_target,
            validated_steps,
        )
        from qdash.workflow.service._internal.execution.dask_runner import persistent_dask_cluster
        from qdash.workflow.service._internal.execution.v2_service_runner import (
            spec_of_steps,
            workflow_engine,
        )
        from qdash.workflow.service._internal.runs import (
            resolve_launch_names,
            run_spec_calibration_with_runtime,
            workflow_settings,
        )

        # A retired or unknown engine is refused before anything is validated, read or
        # reserved.
        workflow_engine()
        # Each step is validated once, so an iterator in a spec mapping is read once.
        validated = validated_steps(_step_list(steps))
        runtime_targets = runtime_target(_targets_or_rounds(targets, validated))
        spec = spec_of_steps(runtime_targets, validated)
        built = built_steps(validated)
        # The context may have been resolved in another process, such as the parent of a
        # Dask task. Connect before the saved defaults are read, which only warns on failure.
        initialize_repository()
        display_name, saved_flow_name = resolve_launch_names(name)
        settings = workflow_settings(
            self._context,
            flow_name=display_name,
            saved_flow_name=saved_flow_name,
            tags=list(tags) if tags is not None else None,
            note=copy.deepcopy(dict(note)) if note is not None else None,
            default_run_parameters=(
                normalize_default_run_parameters(dict(default_run_parameters))
                if default_run_parameters is not None and len(default_run_parameters) > 0
                else None
            ),
        )
        # Every parallel stage, round and CR group of the run shares one Dask cluster
        # instead of starting worker processes for each call.
        with persistent_dask_cluster():
            results, runtime = run_spec_calibration_with_runtime(
                settings, spec, runtime_targets, built
            )
        identity = runtime.run_identity
        self._calibration_session_id = identity.get(NOTE_SESSION_KEY, self._calibration_session_id)
        self._run_id = identity.get(NOTE_RUN_KEY, self._run_id)
        return CalibrationResult(
            status="completed",
            calibration_session_id=identity.get(NOTE_SESSION_KEY),
            run_id=identity.get(NOTE_RUN_KEY),
            execution_ids=tuple(runtime.run_execution_ids),
            candidate_qids=tuple(results.get("candidate_qids") or ()),
            candidate_couplings=tuple(results.get("candidate_couplings") or ()),
            steps=dict(results.get("steps") or {}),
            details=results,
        )


_FROM_CONTEXT = object()


def _step_list(steps: object) -> Sequence[SessionStep]:
    """``steps`` if it is a list of steps (never a mapping or a string).

    Raises:
        TypeError: It is not.
    """
    if isinstance(steps, str | bytes | Mapping) or not isinstance(steps, Sequence):
        raise TypeError(f"steps must be a list of steps, got {type(steps).__name__}")
    return cast("Sequence[SessionStep]", steps)


def _targets_or_rounds(targets: SessionTargets | None, steps: Sequence[Any]) -> SessionTargets:
    """``targets``, else the qubits or pairs the first step's ``rounds`` name. The steps are
    runtime steps, validated spec steps, definitions or spec mappings.

    Raises:
        ValueError: ``targets`` is omitted and the first step lists no rounds.
    """
    if targets is not None:
        return targets
    if not steps:
        raise ValueError("targets are omitted and there is no step to take them from")
    from qdash.calibration import CouplingTargets, QubitTargets, targets_from_rounds
    from qdash.datamodel.calibration_spec import OneQubitStep, TwoQubitStep
    from qdash.workflow.service.steps import OneQubit, TwoQubit

    first = steps[0]
    if isinstance(first, OneQubitStep | TwoQubitStep):
        return targets_from_rounds(first.model_dump(mode="json"))
    if isinstance(first, OneQubit) and first.rounds is not None:
        return QubitTargets(list(dict.fromkeys(q for round_ in first.rounds for q in round_)))
    if isinstance(first, TwoQubit) and first.rounds is not None:
        pairs = (tuple(pair) for round_ in first.rounds for pair in round_)
        return CouplingTargets(list(dict.fromkeys(pairs)))
    return targets_from_rounds(first)
