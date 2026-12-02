"""Default task calls the calibration pipeline steps and workflow templates build on.

``qdash.datamodel.calibration_pipeline`` and ``qdash.workflow.service.tasks``
re-export these; keep the single copy here so both the worker and the API
resolve a step's effective calls identically.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.datamodel.task_call import TaskCall, normalize_calls

if TYPE_CHECKING:
    from collections.abc import Sequence

BRINGUP_TASKS: list[TaskCall] = [
    TaskCall(name="CheckResonatorSpectroscopy"),  # MUX-level: estimates readout_frequency
    TaskCall(name="CheckQubitSpectroscopy"),  # coarse_qubit_frequency, coarse_control_amplitude
    TaskCall(name="CheckControlAmplitude"),  # Refine coarse_control_amplitude from the seed
    TaskCall(name="CheckAdaptiveChevron"),
]

# Coarse one-qubit calibration: Rabi, then the HPI and PI pulses. DRAG pulses
# and coherence checks are their own steps so a pipeline can filter first.
CHECK_1Q_TASKS: list[TaskCall] = [
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse"),
    TaskCall(name="CreatePIPulse"),
]

FULL_1Q_TASKS_AFTER_CHECK: list[TaskCall] = [
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse"),
    TaskCall(name="CheckHPIPulse"),
    TaskCall(name="CreatePIPulse"),
    TaskCall(name="CheckPIPulse"),
    TaskCall(name="CreateDRAGHPIPulse"),
    TaskCall(name="CheckDRAGHPIPulse"),
    TaskCall(name="CreateDRAGPIPulse"),
    TaskCall(name="CheckDRAGPIPulse"),
    TaskCall(name="ReadoutClassification"),
    TaskCall(name="CheckT1Average"),
    TaskCall(name="CheckT2EchoAverage"),
    TaskCall(name="Check1QGateCoherenceLimit"),
    TaskCall(name="RandomizedBenchmarking"),
    TaskCall(
        name="X90InterleavedRandomizedBenchmarkingV2",
        run={"n_cliffords_range": (0, 32, 64, 128, 256, 512, 1024, 2048, 4096)},
    ),
]

# The check pass and the full pass both run Rabi and the HPI/PI pulse creation,
# so one list holding both names every occurrence of those tasks.
_REPEATED_IN_FULL_1Q = {
    "CheckRabi": ("rabi_check", "rabi"),
    "CreateHPIPulse": ("hpi_pulse_check", "hpi_pulse"),
    "CreatePIPulse": ("pi_pulse_check", "pi_pulse"),
}
FULL_1Q_TASKS: list[TaskCall] = [
    *(
        TaskCall(name=call.name, call_id=_REPEATED_IN_FULL_1Q[call.name][0])
        for call in CHECK_1Q_TASKS
    ),
    *(
        TaskCall(name=call.name, call_id=_REPEATED_IN_FULL_1Q[call.name][1])
        if call.name in _REPEATED_IN_FULL_1Q
        else call
        for call in FULL_1Q_TASKS_AFTER_CHECK
    ),
]

FULL_2Q_TASKS: list[TaskCall] = [
    TaskCall(name="CheckCrossResonance"),
    TaskCall(name="CreateZX90"),
    TaskCall(name="CheckZX90"),
    TaskCall(name="CheckBellState"),
    TaskCall(name="CheckBellStateTomography"),
    TaskCall(name="Check2QGateCoherenceLimit"),
    TaskCall(
        name="ZX90InterleavedRandomizedBenchmarkingV2",
        run={"n_cliffords_range": (0, 2, 4, 8, 16, 32, 64, 128, 256)},
    ),
]

CONFIGURE_CALL = TaskCall(name="Configure")

CONFIGURE_ALL_CALL = TaskCall(name="ConfigureAll")


def configure_all_call(call: TaskCall | None) -> TaskCall:
    """The single call a ConfigureAll step runs, with its call_id filled in.

    ``None`` means the default call without settings of its own. An explicit call
    must name the ConfigureAll task; its ``run.mux_ids`` is replaced at run time
    by the step's MUXes, which come from the step's ``mux_ids`` or its targets.
    """
    chosen = CONFIGURE_ALL_CALL if call is None else call
    if chosen.name != CONFIGURE_ALL_CALL.name:
        raise ValueError(
            f"a ConfigureAll step's call must name {CONFIGURE_ALL_CALL.name}, got {chosen.name!r}"
        )
    return chosen.model_copy(update={"call_id": chosen.resolved_call_id})


def calls_with_configure(
    calls: Sequence[Any], *, configure: bool, where: str = "tasks"
) -> tuple[TaskCall, ...]:
    """A one-qubit step's calls, with the Configure call ``configure=True`` prepends.

    The prepended call has call_id ``Configure``. A step that also lists a
    Configure call, or another call with that call_id, is rejected rather than
    renamed, so a call_id never depends on the ``configure`` flag. Paths in the
    error refer to the step's own ``tasks`` list.
    """
    own = normalize_calls(calls, where=where)
    if not configure:
        return own
    implicit = CONFIGURE_CALL.model_copy(update={"call_id": CONFIGURE_CALL.name})
    conflicts = [
        f"{where}[{index}]"
        for index, call in enumerate(own)
        if call.name == implicit.name or call.resolved_call_id == implicit.call_id
    ]
    if conflicts:
        raise ValueError(
            f"configure=True already runs Configure first with call_id {implicit.call_id!r}; "
            f"remove configure or the conflicting call at {', '.join(conflicts)}"
        )
    return (implicit, *own)
