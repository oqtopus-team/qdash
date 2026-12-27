"""Spec version, step identifier pattern, and the default bring-up and ConfigureAll calls."""

from __future__ import annotations

from qdash.datamodel.task_call import TaskCall

SPEC_VERSION = 3
STEP_ID_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"

# BringUp runs these calls unless its spec lists others; a OneQubit or TwoQubit
# step always lists the calls it runs. ``qdash.workflow.service.tasks``
# re-exports the list; keep the single copy here so both the worker and the API
# resolve a step's effective calls identically.

BRINGUP_TASKS: list[TaskCall] = [
    TaskCall(name="CheckResonatorSpectroscopy"),  # MUX-level: estimates readout_frequency
    TaskCall(name="CheckQubitSpectroscopy"),  # coarse_qubit_frequency, coarse_control_amplitude
    TaskCall(name="CheckControlAmplitude"),  # Refine coarse_control_amplitude from the seed
    TaskCall(name="CheckAdaptiveChevron"),
]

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
