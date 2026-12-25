"""Gate durations the device topology reads from a backend's master calibration note.

The layout of a calibration note belongs to the backend that writes it, so core never reads
its keys. A backend that can report gate durations lists, in its manifest's
``capabilities``, a ``BackendCapability`` that structurally satisfies
:class:`DeviceTopologyNoteReader`. The reader returns plain built-in values in the
:class:`GateDurationsPayload` shape, keyed by QDash qubit IDs such as ``"5"``, so the plugin
imports nothing from core.

This protocol is a QDash-internal extension point, not part of the ``qdash.plugin_sdk``
contract; promoting it to an SDK capability is a contract change.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Protocol, Required, TypedDict, runtime_checkable

from typing_extensions import ReadOnly

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.lib.errors import ValidationError

if TYPE_CHECKING:
    from qdash.plugin_sdk import BackendManifest

DEFAULT_GATE_DURATION: Final = 20
"""Duration, in ns, reported for a gate the calibration note gives no duration for."""


class QubitGateDurationsPayload(TypedDict, total=False):
    """Single-qubit gate durations in ns; a missing key falls back to the default."""

    sx: ReadOnly[float]
    x: ReadOnly[float]


class CouplingGateDurationPayload(TypedDict, total=False):
    """A calibrated coupling direction and its ``rzx90`` duration in ns, if known."""

    control: ReadOnly[Required[str]]
    target: ReadOnly[Required[str]]
    rzx90: ReadOnly[float]


class GateDurationsPayload(TypedDict):
    """The gate durations of one calibration note, keyed by QDash qubit IDs.

    ``couplings`` keeps the note's order; the topology lists couplings of one control qubit
    in that order. The items are read-only, so a reader may return any compatible
    ``TypedDict`` of its own with a ``dict`` and a ``list``.
    """

    qubits: ReadOnly[Mapping[str, QubitGateDurationsPayload]]
    couplings: ReadOnly[Sequence[CouplingGateDurationPayload]]


@runtime_checkable
class DeviceTopologyNoteReader(Protocol):
    """Reads gate durations from a backend's master calibration note."""

    def read_device_topology_gate_durations(self, note: Mapping[str, Any]) -> GateDurationsPayload:
        """Return the gate durations ``note`` records."""
        ...


@dataclass(frozen=True)
class CouplingGateDurationEntry:
    """A calibrated coupling direction between two QDash qubit IDs."""

    control: str
    target: str
    rzx90: float


@dataclass(frozen=True)
class DeviceGateDurations:
    """Gate durations by QDash qubit ID, with the default for anything not recorded."""

    sx: Mapping[str, float] = field(default_factory=dict)
    x: Mapping[str, float] = field(default_factory=dict)
    couplings: tuple[CouplingGateDurationEntry, ...] = ()

    @classmethod
    def from_payload(cls, payload: GateDurationsPayload) -> DeviceGateDurations:
        """Build the durations from a reader's payload."""
        sx: dict[str, float] = {}
        x: dict[str, float] = {}
        for qid, durations in payload["qubits"].items():
            if "sx" in durations:
                sx[qid] = durations["sx"]
            if "x" in durations:
                x[qid] = durations["x"]
        couplings = tuple(
            CouplingGateDurationEntry(
                control=entry["control"],
                target=entry["target"],
                rzx90=entry.get("rzx90", DEFAULT_GATE_DURATION),
            )
            for entry in payload["couplings"]
        )
        return cls(sx=sx, x=x, couplings=couplings)

    def qubit_sx(self, qid: str) -> float:
        """The ``sx`` duration of ``qid``."""
        return self.sx.get(qid, DEFAULT_GATE_DURATION)

    def qubit_x(self, qid: str) -> float:
        """The ``x`` duration of ``qid``."""
        return self.x.get(qid, DEFAULT_GATE_DURATION)

    def couplings_by_control(self) -> dict[str, list[CouplingGateDurationEntry]]:
        """Group the couplings by control qubit, keeping the note's order in each group."""
        indexed: dict[str, list[CouplingGateDurationEntry]] = {}
        for entry in self.couplings:
            indexed.setdefault(entry.control, []).append(entry)
        return indexed


NoteReaderProvider = Callable[[str | None], DeviceTopologyNoteReader]
"""Returns the reader of a backend's calibration notes, or raises when there is none.

``None`` names the deployment's default backend.
"""


def find_note_reader(manifest: BackendManifest) -> DeviceTopologyNoteReader | None:
    """Return the capability of ``manifest`` that reads gate durations, or ``None``."""
    for capability in manifest.capabilities:
        if isinstance(capability, DeviceTopologyNoteReader):
            return capability
    return None


def backend_note_reader(backend: str | None = None) -> DeviceTopologyNoteReader:
    """Return the gate duration reader of ``backend``, or of the default backend for ``None``.

    Raises:
        ValidationError: The backend's manifest provides no reader.
    """
    manifest = get_backend_manifest(backend)
    reader = find_note_reader(manifest)
    if reader is None:
        label = manifest.label or manifest.name
        msg = (
            f"Device topology is not available for backend {label!r}: its plugin does not "
            "describe the gate durations in its calibration notes"
        )
        raise ValidationError(msg)
    return reader
