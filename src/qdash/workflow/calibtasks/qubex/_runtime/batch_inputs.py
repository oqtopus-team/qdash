"""Per-qubit inputs and MUX units for Qubex tasks that run one batch over several qubits.

Batch execution skips ``preprocess``, so a task's shared ``input_parameters``
hold no qubit's calibration. A batch task resolves each qubit's declared
inputs here instead, from that qubit's stored calibration, with the same
fallbacks, unit conversions and checks ``preprocess`` and the executor apply.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from qdash.workflow.calibtasks.qubex._runtime.input_loading import (
    populate_input_parameters,
    qubit_role_data_sources,
)
from qdash.workflow.calibtasks.qubex._runtime.validation import finite_value_error

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.datamodel.task import InputParameterSpec
    from qdash.workflow.backends.qubex import QubexBackend


def stored_calibration(backend: QubexBackend, qid: str) -> Mapping[str, Any]:
    """The qubit's stored calibration values, or an empty mapping without a chip."""
    project_id = backend.config.get("project_id")
    chip_id = backend.config.get("chip_id")
    if not project_id or not chip_id:
        return {}
    from qdash.repository.qubit import MongoQubitCalibrationRepository

    return MongoQubitCalibrationRepository().get_calibration_data(
        project_id=project_id, chip_id=chip_id, qid=qid
    )


def resolve_batch_inputs(
    declarations: Mapping[str, InputParameterSpec],
    backend: QubexBackend,
    qid: str,
    *,
    from_snapshot: bool,
) -> dict[str, float | None]:
    """Resolve and validate one qubit's declared inputs from its stored calibration.

    Returns each input in its declared unit; an optional input that is not
    stored is ``None``.

    Raises:
        ValueError: If the inputs come from a snapshot, or a required input is
            missing or a value is not finite or out of its declared bounds.
    """
    if from_snapshot:
        raise ValueError(
            "batch execution cannot replay per-qubit snapshot inputs; "
            "re-execute one qubit at a time"
        )
    resolved = {name: declaration.create_model() for name, declaration in declarations.items()}
    populate_input_parameters(
        resolved, declarations, qubit_role_data_sources(dict(stored_calibration(backend, qid)))
    )
    values: dict[str, float | None] = {}
    for name, declaration in declarations.items():
        value = resolved[name].value
        declaration.validate_effective_value(name, value)
        if value is None:
            values[name] = None
            continue
        error = finite_value_error(value, name)
        if error is not None:
            raise ValueError(error)
        values[name] = float(cast("int | float | str", value))
    return values


def required(values: Mapping[str, float | None], name: str) -> float:
    """A resolved required input; ``resolve_batch_inputs`` already rejected a missing one."""
    value = values[name]
    if value is None:
        raise ValueError(f"Input parameter '{name}' was not resolved")
    return value


def mux_units(backend: QubexBackend, qids: list[str]) -> tuple[list[list[str]], dict[str, int]]:
    """The batch's qids grouped by MUX, and each grouped qid's local MUX slot.

    A qid outside the pinned MUX mapping forms a unit of its own with no slot.
    """
    mapping = backend.ensure_mux_mapping_compatible()
    units: dict[str, list[str]] = {}
    slots: dict[str, int] = {}
    for qid in qids:
        mux_id = mapping.find_mux(qid)
        if mux_id is None:
            units[f"qid:{qid}"] = [qid]
            continue
        units.setdefault(f"mux:{mux_id}", []).append(qid)
        slots[qid] = mapping.slot_of(qid)
    return list(units.values()), slots
