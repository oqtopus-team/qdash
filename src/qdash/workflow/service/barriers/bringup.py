"""The ``BringUp`` step in a hardware mode, a barrier of the run.

As for ``OneQubit`` (:mod:`qdash.workflow.service.barriers.one_qubit`), only the two hardware
modes, ``parallel_batch`` and ``simultaneous_spectroscopy``, get a runtime step: the scheduler
plans and runs a bring-up in any other mode straight from the spec, MUX-level tasks included.
What both share is here too: the step's metrics, and the checks and counts of a bring-up's
MUX-level tasks, which run once per MUX on its representative (local slot 0).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from prefect import get_run_logger
from typing_extensions import override

from qdash.datamodel.calibration_spec import BRINGUP_TASKS, HARDWARE_BATCH_MODES
from qdash.datamodel.one_qubit_execution_mode import (
    OneQubitExecutionMode,
    validate_max_parallel_workers,
)
from qdash.datamodel.task_call import TaskCall, normalize_calls
from qdash.workflow.execution.barriers import one_qubit_strategy
from qdash.workflow.execution.barriers.mux_execution import (
    check_parallel_batch_plan,
    check_parallel_batch_targets,
    check_simultaneous_spectroscopy_plan,
)
from qdash.workflow.execution.call_results import (
    NOT_MUX_REPRESENTATIVE,
    call_results,
    latest_call_output,
)
from qdash.workflow.planning.step_metrics import BRINGUP_METRIC_SOURCES
from qdash.workflow.service.barriers.base import CalibrationStep
from qdash.workflow.service.results import (
    build_one_qubit_result,
    normalize_metric_value,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.workflow.execution.barriers.step_runtime import StepRuntime
    from qdash.workflow.service.barriers.context import StepContext
    from qdash.workflow.service.results import OneQubitResult


def bringup_metrics(raw: dict[str, Any]) -> dict[str, float]:
    """The step-level metrics (``BRINGUP_METRICS``) of one qubit's recorded bring-up result,
    read from the latest call of each task as a ``FilterByMetric`` on the step reads them."""
    metrics: dict[str, float] = {}
    for metric, source in BRINGUP_METRIC_SOURCES.items():
        output = latest_call_output(raw, source.task_name)
        values = (normalize_metric_value(output.get(name)) for name in source.outputs)
        if (value := next((v for v in values if v is not None), None)) is not None:
            metrics[metric] = value
    return metrics


def processed_qids(result: OneQubitResult) -> list[str]:
    """The qubits of a bring-up that succeeded and ran every call themselves: one that left a
    MUX-level call to its MUX's representative is not a processed MUX."""
    return [
        qid
        for qid, data in result.qubits.items()
        if data.status == "success"
        and not any(call.get("reason") == NOT_MUX_REPRESENTATIVE for call in call_results(data.raw))
    ]


def refuse_standalone_qubits(mux_mapping: MuxMapping, qids: Sequence[str], *, step: str) -> None:
    """Refuse qubits in no MUX for a step that runs MUX-level tasks.

    Raises:
        ValueError: Some of ``qids`` are standalone.
    """
    _, standalone_qids = mux_mapping.partition_qids(list(qids))
    if standalone_qids:
        msg = (
            f"[{step}] MUX-level bring-up cannot target standalone qubits {standalone_qids}; "
            "target MUXes or multiplexed qubits only"
        )
        raise ValueError(msg)


@dataclass
class BringUp(CalibrationStep):
    """Bring-up calibration step for initial qubit characterization, in batches of qubits.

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

    ``execution_mode``, one of the hardware modes, is required. The modes are described in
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
    representative while the plan has a MUX-level call. MUXes that share a box run
    in one worker process, and each call runs once per chunk: a MUX-level task (such
    as ``CheckResonatorSpectroscopy``) over the chunk's MUX representatives, a
    qubit-level task (such as ``CheckQubitSpectroscopy``) over the running qubits of
    every MUX. ``max_parallel_workers`` caps the worker processes of such a step;
    ``None`` uses the server's ``QDASH_MAX_PARALLEL_WORKERS``, which also caps a
    larger value. ``simultaneous_spectroscopy`` rejects ``max_parallel_workers``.

    Provides: bringup

    Metrics extracted:
    - readout_frequency (GHz): From resonator spectroscopy
    - readout_amplitude (a.u.): From resonator spectroscopy optimal power
    - coarse_qubit_frequency (GHz): f01 estimate from qubit spectroscopy
    - qubit_frequency (GHz): Refined f01 transition frequency from adaptive Chevron

    Example:
        BringUp(
            tasks=[
                TaskCall(name="CheckResonatorSpectroscopy"),
                TaskCall(name="CheckQubitSpectroscopy"),
            ],
            execution_mode="parallel_batch",
        )
    """

    execution_mode: OneQubitExecutionMode
    tasks: list[TaskCall] = field(default_factory=lambda: list(BRINGUP_TASKS))
    resonator_assignment_order: list[int] | None = None
    continue_on_failure: bool = False
    max_parallel_workers: int | None = None

    def __post_init__(self) -> None:
        if self.execution_mode not in HARDWARE_BATCH_MODES:
            msg = (
                f"{self.name}: a BringUp step with execution_mode={self.execution_mode!r} "
                "runs on the scheduler, not as a barrier"
            )
            raise ValueError(msg)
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

    @override
    def preflight(self, session: StepRuntime) -> None:
        """Reject a batch plan its mode cannot run, before ConfigureAll or any hardware work.

        ``parallel_batch`` needs batch-capable tasks;
        ``simultaneous_spectroscopy`` needs batch-capable tasks that are not MUX-level.
        """
        if self.execution_mode == "parallel_batch":
            check_parallel_batch_plan(session, self.step_calls(session))
        else:
            check_simultaneous_spectroscopy_plan(session, self.step_calls(session))

    @override
    def preflight_targets(
        self, session: StepRuntime, targets: CalibrationSpecTargets, qids: list[str]
    ) -> None:
        """Reject targets the mode cannot run, before ConfigureAll: qubits in no MUX.

        ``parallel_batch`` needs MUX targets, and a MUX whose members stay
        selected needs its representative, which runs the MUX-level calls.
        """
        if self.execution_mode != "parallel_batch":
            refuse_standalone_qubits(session.mux_mapping, qids, step=self.name)
            return
        self._require_mux_targets(targets)
        check_parallel_batch_targets(session, self.step_calls(session), qids, step=self.name)

    def _require_mux_targets(self, targets: CalibrationSpecTargets) -> None:
        """Refuse other targets for ``parallel_batch``: explicit qubit targets run one process
        per qubit, which is not batch execution."""
        if targets.kind != "mux_ids":
            kind = "coupling pairs" if targets.kind == "pairs" else "qubits"
            raise ValueError(f"[{self.name}] parallel_batch needs MUX targets, got {kind}")

    @override
    def execute(
        self,
        session: StepRuntime,
        targets: CalibrationSpecTargets,
        ctx: StepContext,
    ) -> StepContext:
        """Run the step on the run's targets, a MUX-level call once per MUX."""
        logger = get_run_logger()
        plan = self.step_calls(session)

        logger.info(
            "[%s] Starting with execution_mode=%s, %s calls",
            self.name,
            self.execution_mode,
            len(plan.calls),
        )

        if self.execution_mode == "parallel_batch":
            self._require_mux_targets(targets)
        if targets.kind == "mux_ids":
            config = one_qubit_strategy.OneQubitConfig(
                mux_ids=targets.mux_ids or [],
                exclude_qids=targets.exclude_qids,
                plan=plan,
                max_parallel_workers=self.max_parallel_workers,
            )
        else:
            qids = targets.qids or targets.pair_qids()
            refuse_standalone_qubits(session.mux_mapping, qids, step=self.name)
            mux_ids, _ = session.mux_mapping.partition_qids(qids)
            config = one_qubit_strategy.OneQubitConfig(
                mux_ids=mux_ids, exclude_qids=[], qids=qids, plan=plan
            )
        raw_results = one_qubit_strategy.get_one_qubit_strategy(self.execution_mode).execute(
            session, config
        )

        result = build_one_qubit_result(raw_results, self.resolved_step_id, bringup_metrics)
        ctx.metadata["bringup"] = result
        ctx.record_step_result(self.resolved_step_id, result)

        total_muxes = len(targets.mux_ids or [])

        logger.info(
            "[%s] Completed. %s MUX(es) processed%s",
            self.name,
            len(processed_qids(result)),
            f" (out of {total_muxes} MUXes)" if total_muxes else "",
        )
        return ctx
