"""Bring-up calibration steps.

This module defines steps for initial qubit characterization:
- BringUp: Resonator and qubit spectroscopy for frequency estimation

Tasks include:
- MUX-level tasks: Executed once per MUX for representative qubit (local slot 0)
- Qubit-level tasks: Executed for each qubit individually
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from prefect import get_run_logger
from typing_extensions import override

from qdash.datamodel.calibration_spec import BRINGUP_METRICS
from qdash.datamodel.one_qubit_execution_mode import (
    BringUpExecutionMode,
    scheduled_one_qubit_mode,
    validate_max_parallel_workers,
    validate_one_qubit_execution_mode,
)
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.service._internal.execution.call_results import (
    NOT_MUX_REPRESENTATIVE,
    call_results,
    latest_call_output,
)
from qdash.workflow.service.results import (
    build_one_qubit_result,
    normalize_metric_value,
)
from qdash.workflow.service.steps.base import CalibrationStep
from qdash.workflow.service.tasks import BRINGUP_TASKS

if TYPE_CHECKING:
    from qdash.workflow.service._internal.runtime_protocol import StepRuntime
    from qdash.workflow.service.steps.context import StepContext
    from qdash.workflow.service.targets import Target


@dataclass
class BringUp(CalibrationStep):
    """Bring-up calibration step for initial qubit characterization.

    Executes BRINGUP_TASKS:
    - CheckResonatorSpectroscopy (MUX-level): Estimates readout_frequency
    - CheckQubitSpectroscopy: Estimates coarse_qubit_frequency and coarse_control_amplitude
    - CheckControlAmplitude: Refines coarse_control_amplitude via sqrt-Lorentzian fit
    - CheckAdaptiveChevron: Adaptive rough/fine search for qubit_frequency
    - CheckRabi: Refines control_amplitude (Rabi-rate-derived)

    Hardware reconfiguration is intentionally kept outside bring-up so intermediate
    task outputs are passed through QDash state without reloading backend params
    between tasks.

    MUX-level tasks run once per MUX for the representative qubit (local slot 0).
    Qubit-level tasks run for each qubit individually.

    A bring-up with a MUX-level task, in any execution mode, and one in a hardware mode
    (``parallel_batch``, ``simultaneous_spectroscopy``) run on the step runtime
    (:meth:`execute`) as barriers; the scheduler runs any other bring-up itself.

    ``execution_mode`` applies to MUX targets and defaults to ``parallel_by_mux``;
    explicit qubit targets run directly in parallel. The modes are described in
    :mod:`qdash.datamodel.one_qubit_execution_mode`.

    ``continue_on_failure`` keeps a qubit's later calls running after one of its
    calls fails. Bring-up calls usually feed each other, so the default stays
    fail-fast; a call's ``on_failure`` overrides the step's policy for that call.
    Under a continuing policy, a MUX member records a MUX call its representative
    failed as skipped and runs its own later calls; set ``on_failure="stop"`` on
    the MUX call to keep the members fail-fast.

    ``execution_mode="parallel_batch"`` needs MUX targets and calls whose tasks
    all provide a ``batch_runner``; the run rejects any other plan before it
    starts, and also targets that keep members of a MUX but exclude its
    representative while the plan has a MUX-level call. MUXes that share a box run in one worker process, and each call runs
    once per chunk: a MUX-level task (such as ``CheckResonatorSpectroscopy``)
    over the chunk's MUX representatives, a qubit-level task (such as
    ``CheckQubitSpectroscopy``) over the running qubits of every MUX. ``max_parallel_workers`` caps the worker processes of such
    a step; ``None`` uses the server's ``QDASH_MAX_PARALLEL_WORKERS``, which also
    caps a larger value. Other modes reject ``max_parallel_workers``.

    Provides: bringup

    Metrics extracted:
    - readout_frequency (GHz): From resonator spectroscopy
    - readout_amplitude (a.u.): From resonator spectroscopy optimal power
    - coarse_qubit_frequency (GHz): f01 estimate from qubit spectroscopy
    - qubit_frequency (GHz): Refined f01 transition frequency from adaptive Chevron

    Example:
        # Basic usage
        BringUp()

        # With custom tasks
        BringUp(tasks=[
            TaskCall(name="CheckResonatorSpectroscopy"),
            TaskCall(name="CheckQubitSpectroscopy"),
        ])
    """

    execution_mode: BringUpExecutionMode = "parallel_by_mux"
    tasks: list[TaskCall] = field(default_factory=lambda: list(BRINGUP_TASKS))
    resonator_assignment_order: list[int] | None = None
    continue_on_failure: bool = False
    max_parallel_workers: int | None = None

    step_metrics: ClassVar[tuple[str, ...]] = BRINGUP_METRICS

    def __post_init__(self) -> None:
        # "auto" is the scheduler's choice, which this runtime makes as parallel_by_mux.
        self.execution_mode = validate_one_qubit_execution_mode(
            scheduled_one_qubit_mode(self.execution_mode, default="parallel_by_mux")
        )
        self.max_parallel_workers = validate_max_parallel_workers(
            self.execution_mode, self.max_parallel_workers, step=self.name
        )
        self.tasks = list(normalize_calls(self.tasks, where=f"{self.name}.tasks"))

    @property
    @override
    def name(self) -> str:
        return self.step_id or "bringup"

    @override
    def calls(self) -> tuple[TaskCall, ...]:
        """The calls, with ``resonator_assignment_order`` on resonator spectroscopy.

        A call's own ``run`` value for the order takes precedence.
        """
        if self.resonator_assignment_order is None:
            return tuple(self.tasks)
        order = list(self.resonator_assignment_order)
        return tuple(
            TaskCall.model_validate(
                {
                    **call.model_dump(),
                    "run": {"resonator_assignment_order": order, **(call.run or {})},
                }
            )
            if call.name == "CheckResonatorSpectroscopy"
            and "resonator_assignment_order" not in (call.run or {})
            else call
            for call in self.tasks
        )

    @property
    @override
    def provides(self) -> set[str]:
        return {"bringup"}

    @override
    def preflight(self, session: StepRuntime) -> None:
        """Reject a batch plan its mode cannot run, before ConfigureAll or any hardware work.

        ``parallel_batch`` needs batch-capable tasks;
        ``simultaneous_spectroscopy`` needs batch-capable tasks that are not MUX-level.
        """
        if self.execution_mode == "parallel_batch":
            from qdash.workflow.service._internal.execution.mux_execution import (
                check_parallel_batch_plan,
            )

            check_parallel_batch_plan(session, self.step_calls(session))
        elif self.execution_mode == "simultaneous_spectroscopy":
            from qdash.workflow.service._internal.execution.mux_execution import (
                check_simultaneous_spectroscopy_plan,
            )

            check_simultaneous_spectroscopy_plan(session, self.step_calls(session))

    @override
    def preflight_targets(self, session: StepRuntime, targets: Target) -> None:
        """Reject ``parallel_batch`` targets it cannot run, before ConfigureAll.

        ``parallel_batch`` needs MUX targets, and a MUX whose members stay
        selected needs its representative, which runs the MUX-level calls.
        """
        if self.execution_mode != "parallel_batch":
            return
        from qdash.workflow.service._internal.execution.mux_execution import (
            check_parallel_batch_targets,
        )
        from qdash.workflow.service.targets import MuxTargets

        if isinstance(targets, MuxTargets):
            qids = targets.to_qids(
                session.chip_id, mux_mapping=session.mux_mapping, backend_name=session.backend_name
            )
            check_parallel_batch_targets(session, self.step_calls(session), qids, step=self.name)
            return
        # Explicit qubit targets run one process per qubit, which is not batch execution.
        msg = f"[{self.name}] parallel_batch needs MUX targets, got {type(targets).__name__}"
        raise ValueError(msg)

    @override
    def execute(
        self,
        session: StepRuntime,
        targets: Target,
        ctx: StepContext,
    ) -> StepContext:
        """Execute MUX-level bring-up calibration.

        Note: MUX tasks are automatically skipped for non-representative qubits
        by the scheduling infrastructure.
        """
        logger = get_run_logger()
        plan = self.step_calls(session)

        logger.info(
            "[%s] Starting with execution_mode=%s, %s calls",
            self.name,
            self.execution_mode,
            len(plan.calls),
        )

        from qdash.workflow.service._internal.execution.one_qubit_strategy import (
            OneQubitConfig,
            get_one_qubit_strategy,
        )
        from qdash.workflow.service.targets import MuxTargets

        if isinstance(targets, MuxTargets):
            config = OneQubitConfig(
                mux_ids=targets.mux_ids,
                exclude_qids=targets.exclude_qids,
                plan=plan,
                max_parallel_workers=self.max_parallel_workers,
            )
            strategy = get_one_qubit_strategy(self.execution_mode)
            raw_results = strategy.execute(session, config)
        elif self.execution_mode == "parallel_batch":
            # Explicit qubit targets run one process per qubit, which is not batch execution.
            msg = f"[{self.name}] parallel_batch needs MUX targets, got {type(targets).__name__}"
            raise ValueError(msg)
        else:
            qids = targets.to_qids(
                session.chip_id,
                mux_mapping=session.mux_mapping,
                backend_name=session.backend_name,
            )
            _, standalone_qids = session.mux_mapping.partition_qids(qids)
            if standalone_qids:
                # Bring-up runs MUX-level tasks; a standalone qubit has no MUX.
                msg = (
                    f"[{self.name}] MUX-level bring-up cannot target standalone qubits "
                    f"{standalone_qids}; target MUXes or multiplexed qubits only"
                )
                raise ValueError(msg)
            raw_results = self._execute_direct(session, qids, plan)

        result = build_one_qubit_result(raw_results, self.resolved_step_id, self._extract_metrics)
        ctx.metadata["bringup"] = result
        ctx.record_step_result(self.resolved_step_id, result)

        # A qubit that skipped a MUX task (not the MUX representative) is not a
        # processed MUX.
        executed_count = sum(
            1
            for data in result.qubits.values()
            if data.status == "success"
            and not any(
                call.get("reason") == NOT_MUX_REPRESENTATIVE for call in call_results(data.raw)
            )
        )
        total_muxes = len(targets.mux_ids) if isinstance(targets, MuxTargets) else 0

        logger.info(
            "[%s] Completed. %s MUX(es) processed%s",
            self.name,
            executed_count,
            f" (out of {total_muxes} MUXes)" if total_muxes else "",
        )
        return ctx

    def _execute_direct(
        self,
        session: StepRuntime,
        qids: list[str],
        plan: StepCalls | None = None,
    ) -> dict[str, Any]:
        """Direct execution for QubitTargets using multiprocess parallelism."""
        from qdash.workflow.service._internal.execution.parallel_tasks import (
            run_qubit_calibrations_parallel,
        )

        results = run_qubit_calibrations_parallel(
            qids=qids,
            plan=plan or self.step_calls(session),
            worker=session.worker_spec(),
        )
        return {"direct": results}

    def extract_metrics(self, raw: dict[str, Any]) -> dict[str, float]:
        """The step-level metrics (:attr:`step_metrics`) of one qubit's recorded result, as
        the step derives them; a runner that runs the step's calls itself uses it."""
        return self._extract_metrics(raw)

    def _extract_metrics(self, raw: dict[str, Any]) -> dict[str, float]:
        """Extract metrics from the latest call of each task in the step."""
        metrics: dict[str, float] = {}

        # Readout parameters from CheckResonatorSpectroscopy
        reso_result = latest_call_output(raw, "CheckResonatorSpectroscopy")
        freq_param = reso_result.get("readout_frequency") or reso_result.get(
            "estimated_resonator_frequency"
        )
        if (value := normalize_metric_value(freq_param)) is not None:
            metrics["readout_frequency"] = value
        if (value := normalize_metric_value(reso_result.get("readout_amplitude"))) is not None:
            metrics["readout_amplitude"] = value

        # Coarse qubit frequency (f01) from CheckQubitSpectroscopy. The proper
        # qubit_frequency comes from CheckAdaptiveChevron's adaptive chevron fit.
        qubit_result = latest_call_output(raw, "CheckQubitSpectroscopy")
        coarse = normalize_metric_value(qubit_result.get("coarse_qubit_frequency"))
        if coarse is not None:
            metrics["coarse_qubit_frequency"] = coarse

        chevron_result = latest_call_output(raw, "CheckAdaptiveChevron")
        if (value := normalize_metric_value(chevron_result.get("qubit_frequency"))) is not None:
            metrics["qubit_frequency"] = value

        return metrics
