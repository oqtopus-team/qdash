"""Configuration preflight: everything the backend can check before it claims the setup.

:func:`load_setup` reads the device setup descriptor and the serialized QPU the options name and
checks them against each other and against the mode, without ``laboneq``:

- every quantum element's logical signals are wired in the descriptor, with a port type that
  fits the role (``acquire`` on an acquire port, ``drive`` and ``measure`` on output ports);
- every ``qubit_map`` entry names a quantum element;
- ``hardware`` mode refuses example placeholders (``<DEV_SERIAL>``, ``DEVXXXX``), addresses that
  are not device serials, and a serialized QPU that a QDash export recorded as derived from
  emulation, so synthetic calibration never reaches the instruments;
- ``replay_dir`` and ``export_dir`` are usable.

Every problem is collected and reported at once in a :class:`PreflightError`.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qdash_laboneq.backend.descriptor import DeviceSetupDescriptor, load_descriptor
from qdash_laboneq.backend.documents import LabOneQConfigError
from qdash_laboneq.backend.qpu import TRANSMON_CLASS, QpuDocument, load_qpu

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash_laboneq.backend.config import LabOneQBackendOptions

# The descriptor port kinds each quantum element signal role may use.
_ROLE_KINDS: Final[dict[str, frozenset[str]]] = {
    "drive": frozenset({"iq", "rf"}),
    "drive_ef": frozenset({"iq", "rf"}),
    "measure": frozenset({"iq"}),
    "acquire": frozenset({"acquire"}),
    "flux": frozenset({"rf"}),
}
PROVENANCE_SUFFIX: Final = ".provenance.json"


class PreflightError(LabOneQConfigError):
    """The configuration has problems that would stop or corrupt a run."""

    def __init__(self, problems: list[str]) -> None:
        """List every problem found."""
        super().__init__(
            "The laboneq backend configuration failed preflight:\n- " + "\n- ".join(problems)
        )
        self.problems = tuple(problems)


@dataclass(frozen=True)
class LabOneQSetup:
    """The checked configuration a backend connects with.

    Attributes:
        descriptor: The device setup descriptor.
        qpu: The serialized QPU holding the baseline calibration.
        warnings: Findings that do not stop a run.

    """

    descriptor: DeviceSetupDescriptor
    qpu: QpuDocument
    warnings: tuple[str, ...] = ()


def provenance_path(qpu_path: str | Path) -> Path:
    """Return the sidecar a QDash export writes next to a serialized QPU.

    The path is expanded as ``load_qpu`` expands it, so ``~/exports/qpu.json`` finds the
    sidecar of the file that is actually loaded.
    """
    path = Path(qpu_path).expanduser()
    return path.with_name(path.name + PROVENANCE_SUFFIX)


def read_provenance(qpu_path: str | Path) -> Mapping[str, object] | None:
    """Return the export provenance recorded next to ``qpu_path``, or ``None`` without one."""
    sidecar = provenance_path(qpu_path)
    if not sidecar.is_file():
        return None
    try:
        loaded = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise LabOneQConfigError(f"Cannot read the export provenance {sidecar}: {e}") from e
    if not isinstance(loaded, dict):
        return None
    return {str(key): value for key, value in loaded.items()}


def _signal_problems(descriptor: DeviceSetupDescriptor, qpu: QpuDocument) -> list[str]:
    problems: list[str] = []
    for element in qpu.elements.values():
        for role, path in element.signals.items():
            connection = descriptor.signals.get(path)
            if connection is None:
                problems.append(
                    f"quantum element {element.uid} signal {role} -> {path} is not wired in "
                    f"{descriptor.source}"
                )
                continue
            allowed = _ROLE_KINDS.get(role)
            if allowed is not None and connection.kind not in allowed:
                problems.append(
                    f"quantum element {element.uid} signal {role} -> {path} is an "
                    f"{connection.kind} connection; {role} needs {' or '.join(sorted(allowed))}"
                )
    return problems


def _hardware_problems(
    options: LabOneQBackendOptions, descriptor: DeviceSetupDescriptor
) -> list[str]:
    problems = [
        f"hardware mode needs real instrument settings, not the placeholder {item}"
        for item in descriptor.placeholders()
    ]
    if not problems:
        problems.extend(
            f"hardware mode needs a device serial (DEVnnnn): {item}"
            for item in descriptor.serial_problems()
        )
    if options.server_host is not None and "<" in options.server_host:
        problems.append(f"server_host {options.server_host!r} is a placeholder")
    if isinstance(options.qpu, str):
        provenance = read_provenance(options.qpu)
        if provenance is not None and provenance.get("mode") != "hardware":
            problems.append(
                f"the serialized QPU {options.qpu} was exported from a session in "
                f"{provenance.get('mode')} mode; hardware mode loads only hardware-derived or "
                "hand-written calibration"
            )
    return problems


def _directory_problems(options: LabOneQBackendOptions) -> list[str]:
    problems: list[str] = []
    if options.replay_dir is not None and not Path(options.replay_dir).expanduser().is_dir():
        problems.append(f"replay_dir {options.replay_dir} is not a directory")
    if options.export_dir is not None:
        export_dir = Path(options.export_dir).expanduser().absolute()
        # The exporter creates missing directories, so a new export_dir needs only its nearest
        # existing ancestor to be a writable directory. Nothing is created here.
        existing = export_dir
        while not existing.exists() and existing != existing.parent:
            existing = existing.parent
        if not existing.is_dir() or not os.access(existing, os.W_OK):
            problems.append(f"export_dir {options.export_dir} is not a writable directory")
    return problems


def check_setup(
    options: LabOneQBackendOptions, descriptor: DeviceSetupDescriptor, qpu: QpuDocument
) -> LabOneQSetup:
    """Check a descriptor and a QPU against each other and the options.

    Raises:
        PreflightError: Listing every problem found.

    """
    problems = _signal_problems(descriptor, qpu)
    problems.extend(
        f"qubit_map[{qid!r}] names {uid!r}, which the QPU does not define"
        for qid, uid in options.qubit_map.items()
        if uid not in qpu.elements
    )
    if options.mode == "hardware":
        problems.extend(_hardware_problems(options, descriptor))
    problems.extend(_directory_problems(options))
    if problems:
        raise PreflightError(problems)
    warnings = list(descriptor.warnings)
    warnings.extend(
        f"quantum element {element.uid} is a {element.element_class}; the tasks only run on "
        f"{TRANSMON_CLASS}"
        for element in qpu.elements.values()
        if element.element_class != TRANSMON_CLASS
    )
    return LabOneQSetup(descriptor=descriptor, qpu=qpu, warnings=tuple(warnings))


def load_setup(options: LabOneQBackendOptions) -> LabOneQSetup:
    """Read the descriptor and the QPU the options name and run the preflight checks.

    Raises:
        LabOneQConfigError: If a file is missing or malformed.
        PreflightError: If the files do not fit each other, the mode, or the options.

    """
    if options.device_setup is None or options.qpu is None:
        raise LabOneQConfigError(
            "The laboneq backend needs backend_options.device_setup (a LabOne Q device setup "
            "descriptor) and backend_options.qpu (a QPU saved with laboneq.serializers.save)"
        )
    return check_setup(options, load_descriptor(options.device_setup), load_qpu(options.qpu))


def resolve_element_uid(options: LabOneQBackendOptions, qpu: QpuDocument, qid: str) -> str:
    """Return the quantum element UID of QDash ``qid``.

    Raises:
        LabOneQConfigError: If ``qid`` is not mapped and neither ``q<qid>`` nor ``qid`` is a
            quantum element of the QPU.

    """
    mapped = options.qubit_map.get(qid)
    if mapped is not None:
        return mapped
    if qid.isdigit() and f"q{qid}" in qpu.elements:
        return f"q{qid}"
    if qid in qpu.elements:
        return qid
    raise LabOneQConfigError(
        f"qid {qid!r} has no quantum element; add it to backend_options.qubit_map "
        f"(the QPU defines {', '.join(qpu.elements)})"
    )
