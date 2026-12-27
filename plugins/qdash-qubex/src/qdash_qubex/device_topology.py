"""The gate durations the QDash device topology reads from a Qubex calibration note.

A Qubex master calibration note records the DRAG ``sx`` and ``x`` pulses of each qubit under
``drag_hpi_params`` and ``drag_pi_params``, keyed by qubit label such as ``"Q05"``, and the
cross-resonance pulse of each coupling direction under ``cr_params``, keyed by
``"<control>-<target>"`` labels such as ``"Q31-Q29"``. :data:`DEVICE_TOPOLOGY_NOTE_READER`
turns them into the plain payload the QDash API's device topology expects, keyed by QDash
qubit IDs such as ``"5"``.

This module imports only the plugin SDK, so the API loads it with the manifest.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Required, TypedDict

from qdash.plugin_sdk import BackendCapability

__all__ = ["DEVICE_TOPOLOGY_NOTE_READER", "QubexDeviceTopologyNoteReader"]

CR_PARAMS_KEY: Final = "cr_params"
DRAG_HPI_PARAMS_KEY: Final = "drag_hpi_params"
DRAG_PI_PARAMS_KEY: Final = "drag_pi_params"


class _QubitGateDurations(TypedDict, total=False):
    sx: float
    x: float


class _CouplingGateDuration(TypedDict, total=False):
    control: Required[str]
    target: Required[str]
    rzx90: float


class _GateDurations(TypedDict):
    qubits: dict[str, _QubitGateDurations]
    couplings: list[_CouplingGateDuration]


def _label_qid(label: str) -> str | None:
    """Return the QDash qubit ID of a Qubex label such as ``"Q05"``, or ``None``."""
    number = label.removeprefix("Q")
    return str(int(number)) if number.isdecimal() else None


def _coupling_qids(label: str) -> tuple[str, str] | None:
    """Return the control and target IDs of a label such as ``"Q31-Q29"``, or ``None``."""
    parts = label.split("-")
    if len(parts) != 2:
        return None
    control, target = _label_qid(parts[0]), _label_qid(parts[1])
    if control is None or target is None:
        return None
    return control, target


def _duration(entry: object) -> float | None:
    """Return the ``duration`` of a pulse entry, or ``None`` when it records none."""
    if not isinstance(entry, Mapping):
        return None
    value = entry.get("duration")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


def _section(note: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    section = note.get(key)
    if isinstance(section, Mapping):
        return section
    msg = f"Qubex calibration note has no {key!r} section"
    raise ValueError(msg)


@dataclass(frozen=True)
class QubexDeviceTopologyNoteReader(BackendCapability):
    """Reads the DRAG and cross-resonance gate durations of a Qubex calibration note.

    The QDash API finds this capability in the manifest by its
    ``read_device_topology_gate_durations`` method. A label that is not a Qubex qubit label
    is skipped, and a pulse without a numeric ``duration`` is reported without one, so QDash
    uses its default duration for it.
    """

    def read_device_topology_gate_durations(self, note: Mapping[str, Any]) -> _GateDurations:
        """Return the gate durations ``note`` records, keyed by QDash qubit ID.

        Raises:
            ValueError: ``note`` lacks the ``cr_params``, ``drag_hpi_params``, or
                ``drag_pi_params`` section.
        """
        cr_params = _section(note, CR_PARAMS_KEY)
        drag_hpi_params = _section(note, DRAG_HPI_PARAMS_KEY)
        drag_pi_params = _section(note, DRAG_PI_PARAMS_KEY)

        qubits: dict[str, _QubitGateDurations] = {}
        for gate, params in (("sx", drag_hpi_params), ("x", drag_pi_params)):
            for label, entry in params.items():
                qid = _label_qid(label)
                duration = _duration(entry)
                if qid is None or duration is None:
                    continue
                qubits.setdefault(qid, {})[gate] = duration

        couplings: list[_CouplingGateDuration] = []
        for label, entry in cr_params.items():
            pair = _coupling_qids(label)
            if pair is None:
                continue
            coupling: _CouplingGateDuration = {"control": pair[0], "target": pair[1]}
            duration = _duration(entry)
            if duration is not None:
                coupling["rzx90"] = duration
            couplings.append(coupling)
        return {"qubits": qubits, "couplings": couplings}


DEVICE_TOPOLOGY_NOTE_READER: Final = QubexDeviceTopologyNoteReader()
"""The reader the ``qubex`` and ``qubex_emulator`` manifests list."""
