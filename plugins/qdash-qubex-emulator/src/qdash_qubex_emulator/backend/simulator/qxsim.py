"""Helpers for building qxsimulator systems and preparing pulse schedules."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .labels import _qid_to_label

if TYPE_CHECKING:
    from qxsimulator import QuantumSystem


def filter_pulse_schedule_for_simulation(
    schedule: Any,
    *,
    labels: list[str] | tuple[str, ...] | None = None,
    active_only: bool = True,
) -> Any:
    """Return a copy of a Qubex ``PulseSchedule`` with irrelevant channels removed."""
    filtered = schedule.copy() if hasattr(schedule, "copy") else schedule
    keep = (
        {str(label) for label in labels}
        if labels is not None
        else set(getattr(filtered, "labels", ()))
    )
    if active_only:
        pulse_ranges = filtered.get_pulse_ranges() if hasattr(filtered, "get_pulse_ranges") else {}
        active_labels = {
            label
            for label, ranges in pulse_ranges.items()
            if any(pulse_range.start != pulse_range.stop for pulse_range in ranges)
        }
        keep &= active_labels
    channels = getattr(filtered, "_channels", None)
    if isinstance(channels, dict):
        filtered._channels = {
            label: channel for label, channel in channels.items() if label in keep
        }
    offsets = getattr(filtered, "_offsets", None)
    if isinstance(offsets, dict):
        for label in list(offsets):
            if label not in keep:
                offsets.pop(label, None)
    return filtered


def materialize_pulse_schedule_for_simulation(
    schedule: Any,
    *,
    labels: list[str] | tuple[str, ...] | None = None,
) -> Any:
    """Convert a QUBEX pulse schedule into numeric waveforms for qxsimulator."""
    try:
        import numpy as np
        import qubex as qx
    except ImportError as exc:
        raise ImportError(
            "materialize_pulse_schedule_for_simulation requires qubex and numpy."
        ) from exc

    source_labels = list(labels or getattr(schedule, "labels", ()))
    schedule_labels = set(getattr(schedule, "labels", ()))
    channels = []
    final_frame_shifts: dict[str, float] = {}
    for label in source_labels:
        frequency = (
            schedule.get_frequency(label)
            if hasattr(schedule, "get_frequency") and label in schedule_labels
            else None
        )
        target = (
            schedule.get_target(label)
            if hasattr(schedule, "get_target") and label in schedule_labels
            else None
        )
        channels.append(qx.PulseChannel(label=label, frequency=frequency, target=target))
        if label in schedule_labels and hasattr(schedule, "get_final_frame_shift"):
            target_label = _simulation_target_label(target)
            frame_source = target_label if target_label in schedule_labels else label
            final_frame_shifts[label] = float(schedule.get_final_frame_shift(frame_source))

    with qx.PulseSchedule(channels) as materialized:
        for label in source_labels:
            if label not in schedule_labels:
                continue
            sequence = schedule._channels[label].sequence
            values = np.asarray(sequence.values, dtype=complex)
            values = np.nan_to_num(values, nan=0.0, posinf=0.0, neginf=0.0)
            materialized.add(
                label,
                qx.pulse.Arbitrary(
                    values=values,
                    sampling_period=getattr(sequence, "SAMPLING_PERIOD", None),
                ),
            )
            final_frame_shift = final_frame_shifts.get(label, 0.0)
            if abs(final_frame_shift) > 1e-12:
                materialized.add(label, qx.pulse.VirtualZ(-final_frame_shift))
    return materialized


def _simulation_target_label(target: Any) -> str | None:
    if target is None:
        return None
    if isinstance(target, str):
        return target
    label = getattr(target, "label", None)
    if label is not None:
        return str(label)
    obj = getattr(target, "object", None)
    obj_label = getattr(obj, "label", None)
    if obj_label is not None:
        return str(obj_label)
    return str(target)


def build_qxsimulator_system(
    model: str | Path | Mapping[str, Any],
    *,
    qubit_labels: list[str] | tuple[str, ...] | None = None,
    qubit_dimension: int = 3,
    include_decoherence: bool = True,
    include_resonators: bool = False,
    resonator_dimension: int = 2,
    default_coupling_strength: float | None = None,
) -> QuantumSystem:
    """Build a ``qxsimulator.QuantumSystem`` from an emulated experiment model.

    Frequencies and anharmonicities are interpreted in GHz. Qubit lifetimes in
    ``qubit_lifetime`` are interpreted in microseconds. Coupling strengths from
    ``coupling_strength_mhz`` are converted to GHz for qxsimulator.
    """
    try:
        from qxsimulator import Coupling, QuantumSystem, Resonator, Transmon
    except ImportError as exc:
        raise ImportError("build_qxsimulator_system requires qxsimulator to be installed.") from exc

    topology = _load_model(model)
    all_qubits = list(topology.get("qubits", ()))
    qubits = list(all_qubits)
    if qubit_labels is not None:
        selected = {str(label) for label in qubit_labels}
        qubits = [qubit for qubit in qubits if _qubit_label(qubit, all_qubits) in selected]
    if not qubits:
        raise ValueError("model must contain at least one qubit.")

    label_by_logical_id = {int(qubit["id"]): _qubit_label(qubit, all_qubits) for qubit in qubits}

    objects = []
    for qubit in qubits:
        label = _qubit_label(qubit, all_qubits)
        frequency = _required_float(qubit.get("frequency"), f"frequency for {label}")
        lifetime = qubit.get("qubit_lifetime") or {}
        relaxation_rate, dephasing_rate = _decoherence_rates(
            lifetime.get("t1"),
            lifetime.get("t2"),
            include_decoherence=include_decoherence,
        )
        objects.append(
            Transmon(
                label=label,
                dimension=qubit_dimension,
                frequency=frequency,
                anharmonicity=_optional_float(
                    qubit.get("qubit_anharmonicity", qubit.get("anharmonicity"))
                ),
                relaxation_rate=relaxation_rate,
                dephasing_rate=dephasing_rate,
            )
        )
        if include_resonators:
            resonator_frequency = _optional_float(
                qubit.get("resonator_frequency", qubit.get("readout_frequency"))
            )
            if resonator_frequency is not None:
                objects.append(
                    Resonator(
                        label=_readout_label(label),
                        dimension=resonator_dimension,
                        frequency=resonator_frequency,
                    )
                )

    couplings = []
    seen_coupling_pairs = set()
    for coupling in topology.get("couplings", ()):
        control = int(coupling["control"])
        target = int(coupling["target"])
        if control not in label_by_logical_id or target not in label_by_logical_id:
            continue
        pair = (label_by_logical_id[control], label_by_logical_id[target])
        pair_key = frozenset(pair)
        if pair_key in seen_coupling_pairs:
            continue
        strength = _coupling_strength_ghz(
            coupling,
            default_coupling_strength=default_coupling_strength,
        )
        if strength is None:
            continue
        seen_coupling_pairs.add(pair_key)
        couplings.append(Coupling(pair=pair, strength=strength))

    return QuantumSystem(objects=objects, couplings=couplings)


def _load_model(model: str | Path | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(model, Mapping):
        return model
    return json.loads(Path(model).read_text(encoding="utf-8"))


def _qubit_label(qubit: Mapping[str, Any], qubits: list[Mapping[str, Any]]) -> str:
    label = qubit.get("label")
    if label is not None:
        return str(label)
    physical_id = int(qubit.get("physical_id", qubit.get("id")))
    return _qid_to_label(physical_id, _label_width_base(qubits))


def _label_width_base(qubits: list[Mapping[str, Any]]) -> int:
    physical_ids = [
        int(qubit.get("physical_id", qubit.get("id", index))) for index, qubit in enumerate(qubits)
    ]
    return max(max(physical_ids, default=0) + 1, len(qubits))


def _readout_label(qubit_label: str) -> str:
    return f"R{qubit_label}"


def _required_float(value: Any, name: str) -> float:
    converted = _optional_float(value)
    if converted is None:
        raise ValueError(f"model is missing {name}.")
    return converted


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def _decoherence_rates(
    t1_us: Any,
    t2_us: Any,
    *,
    include_decoherence: bool,
) -> tuple[float, float]:
    if not include_decoherence:
        return 0.0, 0.0
    relaxation_rate = _lifetime_rate_per_ns(t1_us)
    t2_rate = _lifetime_rate_per_ns(t2_us)
    dephasing_rate = max(0.0, t2_rate - 0.5 * relaxation_rate)
    return relaxation_rate, dephasing_rate


def _lifetime_rate_per_ns(value_us: Any) -> float:
    value = _optional_float(value_us)
    if value is None or value <= 0.0:
        return 0.0
    return 1.0 / (value * 1000.0)


def _coupling_strength_ghz(
    coupling: Mapping[str, Any],
    *,
    default_coupling_strength: float | None,
) -> float | None:
    if coupling.get("coupling_strength_mhz") is not None:
        return float(coupling["coupling_strength_mhz"]) / 1000.0
    if coupling.get("coupling_strength") is not None:
        return float(coupling["coupling_strength"])
    return default_coupling_strength


def _simulation_dependencies() -> tuple[Any, ...]:
    try:
        import numpy as np
        import pandas as pd
        import qubex as qx
        import qutip as qt
        from qubex.experiment.models.result import Result
        from qubex.measurement.classifiers.state_classifier_gmm import (
            StateClassifierGMM,
        )
        from qxsimulator import Control, QuantumSimulator
    except ImportError as exc:
        raise ImportError(
            "QubexEmulatorExperiment calibration methods require qubex, qutip, "
            "qxsimulator, numpy, and pandas to be installed."
        ) from exc
    return np, pd, qx, qt, Result, StateClassifierGMM, Control, QuantumSimulator
