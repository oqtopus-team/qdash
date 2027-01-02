"""The QuAM wiring of a QM chip as a hardware-neutral ``WiringIR``.

A QuAM ``wiring`` section names the controller ports each qubit's channels use, as port
references such as ``#/ports/mw_outputs/con1/1/2`` (port 2 of FEM 1 of controller ``con1``)
or ``#/ports/analog_outputs/con1/3`` on an OPX+, or as bare paths such as ``con1/3``. Each
port becomes one resource of the qubit, ``<controller>[/<FEM>]/<port>:<direction>``, where the
direction is ``out``, ``in`` (a readout input) or ``dig`` (a digital marker), so an input and an
output with the same number stay apart. A Quantum Machines cluster has no readout MUX: every
resource is a qubit's own, and qubits that share a feedline share its input port.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any, Final

from qdash.plugin_sdk import WiringIR

if TYPE_CHECKING:
    from qdash_qm.backend.config import QMBackendOptions, QuamState

__all__ = ["QUAM_WIRING_SOURCE_FORMAT", "quam_wiring_ir"]

QUAM_WIRING_SOURCE_FORMAT: Final = "quam"
_CONTROLLER_FAMILY: Final = "qm"
_PORT_REFERENCE: Final = re.compile(r"#/ports/(?P<kind>[A-Za-z_]+)/(?P<path>.+)")
_PORT_PATH: Final = re.compile(r"[A-Za-z][\w-]*(?:/[0-9]+){1,2}")
_QUBIT_NAME: Final = re.compile(r"q(0|[1-9][0-9]*)")


def quam_wiring_ir(options: QMBackendOptions, state: QuamState) -> WiringIR | None:
    """The controller ports each qubit of ``state``'s ``wiring.qubits`` uses, keyed by qid.

    ``None`` when the state has no wiring section or it names no port.
    """
    wiring = state.document.get("wiring")
    qubits = wiring.get("qubits") if isinstance(wiring, Mapping) else None
    if not isinstance(qubits, Mapping):
        return None
    resources: dict[str, set[str]] = {}
    for name, channels in qubits.items():
        ports = set(_ports(channels, key=""))
        if ports:
            resources.setdefault(_qid(options, str(name)), set()).update(ports)
    if not resources:
        return None
    return WiringIR(
        qubit_resources=resources,
        metadata={
            "source_format": QUAM_WIRING_SOURCE_FORMAT,
            "controller_family": _CONTROLLER_FAMILY,
            "source": state.source,
        },
    )


def _ports(value: Any, *, key: str) -> Iterator[str]:
    """Every port resource ``value`` names, walking nested channels and lists."""
    if isinstance(value, Mapping):
        for name, item in value.items():
            yield from _ports(item, key=str(name))
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _ports(item, key=key)
    elif isinstance(value, str):
        reference = _PORT_REFERENCE.fullmatch(value)
        kind, path = (reference["kind"], reference["path"]) if reference else (key, value)
        if _PORT_PATH.fullmatch(path):
            yield f"{path}:{_direction(kind)}"


def _direction(kind: str) -> str:
    kind = kind.lower()
    if "digital" in kind:
        return "dig"
    return "in" if "input" in kind else "out"


def _qid(options: QMBackendOptions, name: str) -> str:
    """The QDash qid of QuAM qubit ``name``, as ``resolve_qubit_name`` maps it back."""
    for qid, mapped in options.qubit_map.items():
        if mapped == name:
            return qid
    match = _QUBIT_NAME.fullmatch(name)
    # A qid the map sends elsewhere never reaches "q<qid>".
    if match is not None and match[1] not in options.qubit_map:
        return str(match[1])
    return name
