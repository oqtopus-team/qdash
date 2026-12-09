"""Translate resolved QDash inputs into the Qubex in-memory calibration context.

Qubex experiment methods read Rabi fits, pulse parameters, and CR parameters
implicitly from the session. ``QubexTask`` resolves the inputs and labels; the
functions here build and store the corresponding Qubex records and validate the
provenance of restored Rabi fits.
"""

import logging
import math
from collections.abc import Callable, Iterable, Mapping
from typing import Any, NamedTuple

from qubex.experiment.experiment_constants import HPI_RAMPTIME, PI_RAMPTIME
from qubex.experiment.models.rabi_param import RabiParam

from qdash.datamodel.parameter_spec import ParameterDef
from qdash.datamodel.task import InputParameterModel, InputParameterSpec
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex._runtime.validation import DEFAULT_RABI_R2_THRESHOLD

logger = logging.getLogger(__name__)

InputResolver = Callable[[tuple[str, ...]], dict[str, float] | None]

RABI_CONTEXT_PARAMETERS: tuple[ParameterDef, ...] = (
    params.control_amplitude,
    params.rabi_amplitude,
    params.rabi_phase,
    params.rabi_offset,
    params.rabi_angle,
    params.rabi_noise,
    params.rabi_distance,
    params.rabi_reference_phase,
    params.rabi_r2,
    params.maximum_rabi_frequency,
)

EF_RABI_CONTEXT_PARAMETERS: tuple[ParameterDef, ...] = (
    params.ef_rabi_amplitude,
    params.ef_rabi_frequency,
    params.ef_rabi_phase,
    params.ef_rabi_offset,
    params.ef_rabi_angle,
    params.ef_rabi_noise,
    params.ef_rabi_distance,
    params.ef_rabi_reference_phase,
    params.ef_rabi_r2,
)

ZX90_INPUTS: tuple[str, ...] = (
    "cr_duration",
    "cr_ramptime",
    "cr_amplitude",
    "cr_phase",
    "cr_beta",
    "cancel_amplitude",
    "cancel_phase",
    "cancel_beta",
    "rotary_amplitude",
)

CR_CONTEXT_INPUTS: tuple[str, ...] = (
    "cr_duration",
    "cr_amplitude",
    "cr_phase",
    "cr_beta",
    "cancel_amplitude",
    "cancel_phase",
    "cancel_beta",
    "rotary_amplitude",
    "zx_rotation_rate",
    "cr_ramptime",
)

_PULSE_INPUT_SUFFIXES = (
    "hpi_amplitude",
    "pi_amplitude",
    "drag_hpi_amplitude",
    "drag_pi_amplitude",
)


class RabiContextLabels(NamedTuple):
    """Human-readable names used in Rabi provenance errors."""

    context_name: str
    source_task_name: str


def role_qids(qid: str) -> dict[str, str]:
    """Map input-name prefixes to the qubit ID they describe."""
    if "-" in qid:
        control_qid, target_qid = qid.split("-", maxsplit=1)
        return {"control_": control_qid, "target_": target_qid}
    return {"": qid}


def resolved_input_values(
    task_name: str,
    input_parameters: Mapping[str, InputParameterModel],
    names: tuple[str, ...],
) -> dict[str, float] | None:
    """Return a complete group of numeric inputs, or None when it is undeclared."""
    if not all(name in input_parameters for name in names):
        return None
    values: dict[str, float] = {}
    missing: list[str] = []
    for name in names:
        value = input_parameters[name].value
        if value is None:
            missing.append(name)
        else:
            values[name] = float(value)
    if missing:
        raise ValueError(f"{task_name} requires resolved calibration inputs: " + ", ".join(missing))
    return values


def rabi_input_names(prefix: str) -> tuple[str, ...]:
    """Return the prefixed input names of a ground-state Rabi fit."""
    return tuple(f"{prefix}{parameter.name}" for parameter in RABI_CONTEXT_PARAMETERS)


def ef_rabi_input_names() -> tuple[str, ...]:
    """Return the input names of an EF Rabi fit."""
    return tuple(parameter.name for parameter in EF_RABI_CONTEXT_PARAMETERS)


def require_rabi_r2(task_name: str, prefix: str, r2: float) -> None:
    """Reject a Rabi fit whose R² is non-finite or below the acceptance threshold."""
    if not math.isfinite(r2) or r2 < DEFAULT_RABI_R2_THRESHOLD:
        raise ValueError(
            f"{task_name} requires finite {prefix}rabi_r2 greater than or equal to "
            f"{DEFAULT_RABI_R2_THRESHOLD}; got {r2}"
        )


def rabi_param_from_inputs(label: str, values: Mapping[str, float], prefix: str) -> RabiParam:
    """Build a Qubex Rabi fit from prefixed ground-state Rabi inputs."""
    return RabiParam(
        target=label,
        amplitude=values[f"{prefix}rabi_amplitude"],
        frequency=(
            values[f"{prefix}maximum_rabi_frequency"] * values[f"{prefix}control_amplitude"] / 1000
        ),
        phase=values[f"{prefix}rabi_phase"],
        offset=values[f"{prefix}rabi_offset"],
        noise=values[f"{prefix}rabi_noise"],
        angle=values[f"{prefix}rabi_angle"],
        distance=values[f"{prefix}rabi_distance"],
        r2=values[f"{prefix}rabi_r2"],
        reference_phase=values[f"{prefix}rabi_reference_phase"],
    )


def ef_rabi_param_from_inputs(ef_label: str, values: Mapping[str, float]) -> RabiParam:
    """Build a Qubex Rabi fit for the EF transition."""
    return RabiParam(
        target=ef_label,
        amplitude=values["ef_rabi_amplitude"],
        frequency=values["ef_rabi_frequency"] / 1000,
        phase=values["ef_rabi_phase"],
        offset=values["ef_rabi_offset"],
        noise=values["ef_rabi_noise"],
        angle=values["ef_rabi_angle"],
        distance=values["ef_rabi_distance"],
        r2=values["ef_rabi_r2"],
        reference_phase=values["ef_rabi_reference_phase"],
    )


def rabi_context_labels(prefix: str) -> RabiContextLabels:
    """Return the context and source-task names for a Rabi input prefix."""
    role = prefix.removesuffix("_")
    if role == "ef":
        return RabiContextLabels("EF Rabi", "CheckEFRabi")
    return RabiContextLabels(f"{role} Rabi" if role else "Rabi", "CheckRabi")


def rabi_source_task_id(
    task_name: str,
    labels: RabiContextLabels,
    input_parameters: Mapping[str, InputParameterModel],
    prefix: str,
    role_qid: str,
    names: Iterable[str],
) -> str:
    """Return the single task that produced the restored Rabi fit.

    ``control_amplitude`` is excluded because it is maintained separately from the fit.
    """
    control_amplitude_name = f"{prefix}control_amplitude"
    source_task_ids = {
        parameter.task_id
        for name in names
        if name != control_amplitude_name
        if (parameter := input_parameters[name]).task_id
    }
    if not source_task_ids:
        raise ValueError(
            f"{task_name} cannot validate {labels.context_name} parameters for qid {role_qid}: "
            f"the source task ID was not recorded. Run {labels.source_task_name} under the "
            "current readout conditions before retrying."
        )
    if len(source_task_ids) != 1:
        raise ValueError(
            f"{task_name} received {labels.context_name} parameters from multiple source tasks: "
            + ", ".join(sorted(source_task_ids))
        )
    return next(iter(source_task_ids))


def parameter_value(parameters: Mapping[str, Any], name: str) -> Any:
    """Return a persisted parameter value from either a model or a dictionary."""
    parameter = parameters.get(name)
    if isinstance(parameter, Mapping):
        return parameter.get("value")
    return getattr(parameter, "value", parameter)


def recorded_readout_duration(task_name: str, source_task_id: str, source_task: Any) -> float:
    """Return the readout duration recorded on a source task result.

    Results created before ``readout_duration`` became a run parameter record it as an input.
    """
    source_duration = parameter_value(source_task.run_parameters, "readout_duration")
    if source_duration is None:
        source_duration = parameter_value(source_task.input_parameters, "readout_duration")
    if source_duration is None:
        raise ValueError(
            f"{task_name} cannot validate Rabi parameters from task {source_task_id}: "
            "the source readout_duration was not recorded"
        )
    return float(source_duration)


def require_matching_readout_duration(
    task_name: str,
    labels: RabiContextLabels,
    role_qid: str,
    source_duration: float,
    current_duration: float,
) -> None:
    """Reject a Rabi fit measured under a different readout duration."""
    if not math.isclose(source_duration, current_duration):
        raise ValueError(
            f"{task_name} cannot use {labels.context_name} parameters for qid {role_qid}: "
            f"source readout_duration is {source_duration:g} ns, but the current "
            f"Qubex session uses {current_duration:g} ns. Run {labels.source_task_name} under "
            "the current readout conditions before retrying."
        )


def has_pulse_inputs(input_parameters: Iterable[str]) -> bool:
    """Return whether any declared input carries a pulse amplitude Qubex reads implicitly."""
    return any(name.endswith(_PULSE_INPUT_SUFFIXES) for name in input_parameters)


def restore_qubit_pulse_params(
    exp: Any,
    role_labels: Mapping[str, str],
    resolve: InputResolver,
    input_spec: Mapping[str, InputParameterSpec],
) -> None:
    """Store resolved HPI, PI, DRAG, and EF pulse inputs in the Qubex calibration note."""
    calib_note = exp.calib_note
    for prefix, label in role_labels.items():
        _restore_ramped_pulse(calib_note, label, resolve, prefix, "hpi", HPI_RAMPTIME)
        _restore_ramped_pulse(calib_note, label, resolve, prefix, "pi", PI_RAMPTIME)
        for pulse_type in ("drag_hpi", "drag_pi"):
            _restore_drag_pulse(calib_note, label, resolve, input_spec, prefix, pulse_type)
        if prefix:
            continue
        ef_label = exp.ctx.resolve_ef_label(label)
        _restore_ramped_pulse(calib_note, ef_label, resolve, "ef_", "hpi", HPI_RAMPTIME)
        _restore_ramped_pulse(calib_note, ef_label, resolve, "ef_", "pi", PI_RAMPTIME)


def _restore_ramped_pulse(
    calib_note: Any,
    label: str,
    resolve: InputResolver,
    prefix: str,
    pulse_type: str,
    tau: float,
) -> None:
    amplitude_name = f"{prefix}{pulse_type}_amplitude"
    duration_name = f"{prefix}{pulse_type}_duration"
    values = resolve((amplitude_name, duration_name))
    if values is None:
        return
    getattr(calib_note, f"update_{pulse_type}_param")(
        label,
        {
            "target": label,
            "duration": values[duration_name],
            "amplitude": values[amplitude_name],
            "tau": tau,
        },
    )


def _restore_drag_pulse(
    calib_note: Any,
    label: str,
    resolve: InputResolver,
    input_spec: Mapping[str, InputParameterSpec],
    prefix: str,
    pulse_type: str,
) -> None:
    amplitude_name = f"{prefix}{pulse_type}_amplitude"
    duration_name = f"{prefix}{pulse_type}_duration"
    beta_name = f"{prefix}{pulse_type}_beta"
    drag_names = (amplitude_name, duration_name, beta_name)
    drag = resolve(drag_names)
    if drag is None:
        return
    optional_group = all(
        (declaration := input_spec.get(name)) is not None
        and declaration.resolution == "database_or_default"
        for name in drag_names
    )
    # Optional pulse groups use zero-valued fallbacks when no complete
    # calibration exists. Leave the Qubex session untouched in that case.
    if optional_group and (
        not all(math.isfinite(value) for value in drag.values())
        or drag[amplitude_name] <= 0
        or drag[duration_name] <= 0
    ):
        return
    getattr(calib_note, f"update_{pulse_type}_param")(
        label,
        {
            "target": label,
            "duration": drag[duration_name],
            "amplitude": drag[amplitude_name],
            "beta": drag[beta_name],
        },
    )


def restore_cr_param(calib_note: Any, label: str, values: Mapping[str, float]) -> None:
    """Store resolved CR inputs, logging any Qubex values they replace."""
    restored = {
        "target": label,
        "duration": values["cr_duration"],
        "ramptime": values["cr_ramptime"],
        "cr_amplitude": values["cr_amplitude"],
        "cr_phase": values["cr_phase"],
        "cr_beta": values["cr_beta"],
        "cancel_amplitude": values["cancel_amplitude"],
        "cancel_phase": values["cancel_phase"],
        "cancel_beta": values["cancel_beta"],
        "rotary_amplitude": values["rotary_amplitude"],
        "zx_rotation_rate": values["zx_rotation_rate"],
    }
    existing = calib_note.get_cr_param(label)
    if existing is not None:
        differences = {
            name: {"qubex": existing.get(name), "qdash": value}
            for name, value in restored.items()
            if existing.get(name) != value
        }
        if differences:
            logger.warning(
                "Replacing Qubex CR context for %s with QDash inputs: %s",
                label,
                differences,
            )
    calib_note.update_cr_param(label, restored)
