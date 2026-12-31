"""Base classes for calibration steps.

This module defines the abstract base classes for all step types.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from qdash.datamodel.task_call import StepCalls, TaskCall

if TYPE_CHECKING:
    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.datamodel.step_record import TransformStepRecord
    from qdash.workflow.execution.barriers.step_runtime import StepRuntime
    from qdash.workflow.service.barriers.context import StepContext


@dataclass
class Step(ABC):
    """Abstract base class for calibration steps.

    Only the steps the scheduler does not run itself, the barriers, have one: the run
    builds it from the spec step when it reaches the barrier. What a step needs from the
    steps before it is the spec's
    (:data:`~qdash.datamodel.calibration_spec.STEP_CATALOG`).

    Subclasses must implement:
        - name: Step identifier
        - execute: Main execution logic
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Step name for identification."""
        ...

    @property
    def connect_parent_backend(self) -> bool:
        """Whether the owner runtime needs a hardware connection for this step."""
        return True

    def preflight(self, session: StepRuntime) -> None:
        """Reject what the step can never run, before any step of the run starts.

        Runs without hardware access. Default: no check.
        """

    def preflight_targets(
        self, session: StepRuntime, targets: CalibrationSpecTargets, qids: list[str]
    ) -> None:
        """Reject targets the step can never run, before any step starts.

        ``qids`` are the qubits ``targets`` name on the chip. Runs after :meth:`preflight`,
        without hardware access. Default: no check.
        """

    @abstractmethod
    def execute(
        self,
        session: StepRuntime,
        targets: CalibrationSpecTargets,
        ctx: StepContext,
    ) -> StepContext:
        """Execute the step.

        Args:
            session: The runtime of the step's Execution (provides execute_task, etc.)
            targets: The targets of the run
            ctx: Current run context

        Returns:
            Updated StepContext with results
        """
        ...


@dataclass
class CalibrationStep(Step):
    """Base class for steps that execute actual calibration on hardware.

    The run creates one Execution for each CalibrationStep (as for every
    step it reaches) and owns its completion, failure, and cancellation. Steps and their strategies use the
    supplied session without creating additional execution history entries.

    Examples: ConfigureAll, BringUp, OneQubit

    A calibration step that runs tasks lists them as ``TaskCall`` entries and
    exposes them through :meth:`calls`. ``step_id`` names the step in the plan;
    it defaults to the step's name and must be unique within a run, so set
    it when a run uses the same step type twice.
    """

    step_id: str | None = field(default=None, kw_only=True)

    @property
    def resolved_step_id(self) -> str:
        """Plan-scoped identifier of this step; filters reference it."""
        return self.name if self.step_id is None else self.step_id

    def calls(self) -> tuple[TaskCall, ...]:
        """The normalized calls the step runs on each target, in order."""
        return ()

    @property
    def continue_on_failure(self) -> bool:
        """Default for calls without on_failure: run a target's later calls after a failure."""
        return False

    def step_calls(self, session: StepRuntime) -> StepCalls:
        """The calls with step identity and failure policy, as workers receive them."""
        digest = getattr(session, "plan_digest", None)
        return StepCalls(
            step_id=self.resolved_step_id,
            calls=self.calls(),
            continue_on_failure=self.continue_on_failure,
            plan_digest=digest if isinstance(digest, str) else None,
        )


@dataclass(frozen=True)
class CandidateSnapshot:
    """Copies of the candidates a transform step started from."""

    qids: tuple[str, ...]
    couplings: tuple[str, ...]
    filter_count: int

    @classmethod
    def of(cls, ctx: StepContext) -> CandidateSnapshot:
        return cls(tuple(ctx.candidate_qids), tuple(ctx.candidate_couplings), len(ctx.filters))


@dataclass
class TransformStep(Step):
    """Base class for steps that select or plan without hardware execution.

    The run records each transform step it reaches in its own Execution,
    like a calibration step, but opens no backend, runs no task and publishes
    no calibration data: the Execution holds the step's
    :meth:`result_record` (``note.transform_result``). The run's
    hardware reservation is kept across it.

    Examples: FilterByMetric, FilterByStatus, GenerateCRSchedule
    """

    def result_record(self, before: CandidateSnapshot, ctx: StepContext) -> TransformStepRecord:
        """What the step decided, as recorded in its Execution.

        ``before`` holds the candidates the step started from; ``ctx`` is the
        context it returned. The default records the candidates before and
        after; built-in filters and schedules add their decisions.
        """
        from qdash.datamodel.step_record import TransformStepRecord

        return TransformStepRecord(
            kind="transform",
            input_qids=list(before.qids),
            output_qids=list(ctx.candidate_qids),
            input_couplings=list(before.couplings),
            output_couplings=list(ctx.candidate_couplings),
        )
