"""The QPU serialized by ``laboneq.serializers.save``, read and edited without ``laboneq``.

The serialized QPU is the baseline calibration: each quantum element's UID, its logical
signals (``drive``, ``measure``, ``acquire`` mapped to ``group/line`` paths of the device setup
descriptor), its quantum element and parameter classes, and its native parameters in SI units
(``resonance_frequency_ge`` in Hz, ``ge_T1`` in seconds, ``ge_drive_amplitude_pi`` as a fraction
of the output range). It is plain JSON, so the API, preflight, and export read it without
LabOne Q, and :meth:`QpuDocument.with_parameters` changes the named parameters only: every
other field, including ones this plugin does not know, is written back exactly as it was read.
The worker loads the same file with ``laboneq.serializers.load``.
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from qdash_laboneq.backend.documents import LabOneQConfigError, parse_json, read_text

QPU_SERIALIZER: Final = "laboneq.serializers.implementations.QPUSerializer"
ELEMENT_SERIALIZER: Final = "laboneq.serializers.implementations.QuantumElementSerializer"
# The quantum element class the tune-up experiments of laboneq-applications drive.
TRANSMON_CLASS: Final = (
    "laboneq_applications.qpu_types.tunable_transmon.qubit_types.TunableTransmonQubit"
)
TRANSMON_PARAMETERS_CLASS: Final = (
    "laboneq_applications.qpu_types.tunable_transmon.qubit_types.TunableTransmonQubitParameters"
)
REQUIRED_SIGNALS: Final[tuple[str, ...]] = ("drive", "measure", "acquire")


@dataclass(frozen=True)
class QuantumElementView:
    """A read-only view of one serialized quantum element.

    Attributes:
        uid: The element's UID, such as ``q0``.
        element_class: Its quantum element class path.
        parameter_class: Its parameter class path.
        signals: Signal role (``drive``, ``measure``...) to logical signal path.
        parameters: Native parameters by name, in SI units.

    """

    uid: str
    element_class: str
    parameter_class: str
    signals: Mapping[str, str]
    parameters: Mapping[str, Any]

    def number(self, name: str) -> float | None:
        """Return native parameter ``name`` as a finite float, or ``None`` when it is unset.

        Raises:
            LabOneQConfigError: If the value is set but not a finite number.

        """
        value = self.parameters.get(name)
        if value is None:
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise LabOneQConfigError(
                f"Quantum element {self.uid} parameter {name} must be a finite number, "
                f"got {value!r}"
            )
        return float(value)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise LabOneQConfigError(message)


def _element(entry: Any, source: str) -> QuantumElementView:
    _require(isinstance(entry, Mapping), f"QPU {source} holds a quantum element that is no object")
    _require(
        entry.get("__serializer__") == ELEMENT_SERIALIZER,
        f"QPU {source} holds a quantum element not written by the LabOne Q serializer",
    )
    data = entry.get("__data__")
    _require(isinstance(data, Mapping), f"QPU {source} quantum element has no __data__")
    uid = data.get("uid")
    _require(isinstance(uid, str) and bool(uid), f"QPU {source} quantum element has no uid")
    signals = data.get("signals")
    _require(
        isinstance(signals, Mapping)
        and all(isinstance(k, str) and isinstance(v, str) for k, v in signals.items()),
        f"QPU {source} element {uid} signals must map roles to logical signal paths",
    )
    parameters = data.get("parameters")
    _require(
        isinstance(parameters, Mapping), f"QPU {source} element {uid} has no parameters object"
    )
    element_class = data.get("quantum_element_class")
    parameter_class = data.get("parameter_class")
    _require(
        isinstance(element_class, str) and isinstance(parameter_class, str),
        f"QPU {source} element {uid} records no quantum element or parameter class",
    )
    return QuantumElementView(
        uid=str(uid),
        element_class=str(element_class),
        parameter_class=str(parameter_class),
        signals=MappingProxyType(dict(signals)),
        parameters=MappingProxyType(copy.deepcopy(dict(parameters))),
    )


@dataclass(frozen=True)
class QpuDocument:
    """A serialized LabOne Q QPU.

    Attributes:
        document: The JSON document, as ``laboneq.serializers.save`` wrote it.
        source: Where it came from, for messages.
        elements: Each quantum element by UID, indexed from the document.

    """

    document: Mapping[str, Any]
    source: str
    elements: Mapping[str, QuantumElementView] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Check the document is a serialized QPU and index its quantum elements.

        Raises:
            LabOneQConfigError: If it is not a serialized QPU or an element is malformed.

        """
        _require(
            self.document.get("__serializer__") == QPU_SERIALIZER,
            f"{self.source} is not a QPU serialized with laboneq.serializers.save "
            f"(expected __serializer__ {QPU_SERIALIZER!r})",
        )
        data = self.document.get("__data__")
        if not isinstance(data, Mapping):
            raise LabOneQConfigError(f"QPU {self.source} has no __data__")
        entries = data.get("quantum_elements")
        _require(
            isinstance(entries, list) and bool(entries),
            f"QPU {self.source} has no quantum_elements",
        )
        elements: dict[str, QuantumElementView] = {}
        for entry in entries:
            element = _element(entry, self.source)
            _require(
                element.uid not in elements,
                f"QPU {self.source} defines quantum element {element.uid} twice",
            )
            elements[element.uid] = element
        object.__setattr__(self, "document", copy.deepcopy(dict(self.document)))
        object.__setattr__(self, "elements", MappingProxyType(elements))

    @property
    def creator(self) -> str:
        """The LabOne Q release that wrote the file, as ``laboneq x.y.z``."""
        creator = self.document.get("__creator__")
        if isinstance(creator, list) and len(creator) == 2:
            return f"{creator[0]} {creator[1]}"
        return "unknown"

    def element(self, uid: str) -> QuantumElementView:
        """Return quantum element ``uid``.

        Raises:
            LabOneQConfigError: If the QPU has no such element.

        """
        element = self.elements.get(uid)
        if element is None:
            raise LabOneQConfigError(
                f"QPU {self.source} has no quantum element {uid!r}; it defines "
                f"{', '.join(self.elements)}"
            )
        return element

    def require_transmon(self, uid: str) -> QuantumElementView:
        """Return element ``uid`` if the tune-up experiments can drive it.

        Raises:
            LabOneQConfigError: If it is not a ``TunableTransmonQubit`` or lacks a drive,
                measure, or acquire signal.

        """
        element = self.element(uid)
        if element.element_class != TRANSMON_CLASS:
            raise LabOneQConfigError(
                f"Quantum element {uid} is a {element.element_class}; the tasks drive "
                f"{TRANSMON_CLASS}"
            )
        missing = [role for role in REQUIRED_SIGNALS if role not in element.signals]
        if missing:
            raise LabOneQConfigError(
                f"Quantum element {uid} in {self.source} has no {', '.join(missing)} signal"
            )
        return element

    def with_parameters(self, uid: str, changes: Mapping[str, Any]) -> QpuDocument:
        """Return a copy with the named native parameters of ``uid`` replaced, nothing else.

        Raises:
            LabOneQConfigError: If the element does not exist or does not declare a parameter.

        """
        element = self.element(uid)
        unknown = sorted(set(changes) - set(element.parameters))
        if unknown:
            raise LabOneQConfigError(
                f"Quantum element {uid} declares no parameter {', '.join(unknown)}"
            )
        document = copy.deepcopy(dict(self.document))
        for entry in document["__data__"]["quantum_elements"]:
            if entry["__data__"]["uid"] == uid:
                entry["__data__"]["parameters"].update(copy.deepcopy(dict(changes)))
        return QpuDocument(document=document, source=self.source)

    def to_json(self) -> str:
        """Serialize the document as ``laboneq.serializers.save`` lays it out."""
        return json.dumps(self.document, separators=(",", ":"), allow_nan=False)


def parse_qpu(text: str, source: str) -> QpuDocument:
    """Parse a serialized QPU.

    Raises:
        LabOneQConfigError: If the JSON is invalid or not a serialized QPU.

    """
    return QpuDocument(document=parse_json(text, f"QPU {source}"), source=source)


def load_qpu(source: str | Mapping[str, Any]) -> QpuDocument:
    """Read the serialized QPU a path or an inline mapping names.

    Raises:
        LabOneQConfigError: If it cannot be read or is not a serialized QPU.

    """
    if isinstance(source, Mapping):
        return QpuDocument(document=copy.deepcopy(dict(source)), source="<inline>")
    path = Path(source).expanduser()
    if path.suffix != ".json":
        raise LabOneQConfigError(f"Serialized QPU {path} must be a .json file")
    return parse_qpu(read_text(path, "serialized QPU"), str(path))
