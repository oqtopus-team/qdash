"""The native LabOne Q device setup descriptor, read and checked without ``laboneq``.

A descriptor is the YAML ``DeviceSetup.from_descriptor`` reads: ``instruments`` (serials,
UIDs, options, interfaces per instrument type), ``connections`` (each instrument's physical
ports and the logical ``group/line`` signals or instruments they reach, including the
synchronization links), and optionally ``dataservers``, ``qubits``, and ``setup_name``. QDash
adds no wiring description of its own: the logical signals the quantum elements of the
serialized QPU name are checked against this file, and the runtime hands the same text to
``DeviceSetup.from_descriptor`` unchanged.

The checks here mirror the descriptor rules of LabOne Q (one of ``ports``/``port``, exactly one
connection keyword, ``group/line`` signal paths, known instrument UIDs in ``to``), so a broken
file fails in preflight, before the setup lock is claimed, rather than in the middle of a run.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from qdash_laboneq.backend.documents import LabOneQConfigError, parse_yaml, read_text

# The instrument types LabOne Q reads from a descriptor's `instruments` section.
INSTRUMENT_TYPES: Final[frozenset[str]] = frozenset(
    {"HDAWG", "UHFQA", "SHFQA", "SHFSG", "SHFQC", "SHFPPC", "PQSC", "QHUB"}
)
SYNCHRONIZERS: Final[frozenset[str]] = frozenset({"PQSC", "QHUB"})
SIGNAL_KEYWORDS: Final[dict[str, str]] = {
    "iq_signal": "iq",
    "rf_signal": "rf",
    "acquire_signal": "acquire",
}
_LINK_KEYWORDS: Final = frozenset({"to", "external_clock_signal", "internal_clock_signal"})
_TOP_LEVEL_KEYS: Final = frozenset(
    {"instruments", "connections", "dataservers", "qubits", "setup_name"}
)
_INSTRUMENT_KEYS: Final = frozenset({"address", "uid", "interface", "options"})
_SIGNAL_PATH: Final = re.compile(r"[^/\s]+/[^/\s]+")
_SERIAL: Final = re.compile(r"(?i)dev\d+")
# Text an example file leaves for a lab to fill in, such as "<DEV_SERIAL>" or "DEVXXXXX".
_PLACEHOLDER: Final = re.compile(r"<[^>]*>|(?i:xxxx)|(?i:changeme)|(?i:placeholder)")


@dataclass(frozen=True)
class Instrument:
    """One instrument of the descriptor.

    Attributes:
        uid: The instrument's UID, which ``connections`` and ``dataservers`` refer to.
        kind: Instrument type (``SHFQC``, ``HDAWG``, ``PQSC``, ...).
        address: Device serial, such as ``DEV12001``.
        options: Installed options, such as ``SHFQC/QC6CH``.

    """

    uid: str
    kind: str
    address: str
    options: str | None = None


@dataclass(frozen=True)
class SignalConnection:
    """A logical signal wired to physical ports of an instrument.

    Attributes:
        signal: The logical signal path, ``group/line``.
        kind: ``iq``, ``rf``, or ``acquire``.
        instrument: UID of the instrument whose ports carry it.
        ports: The instrument's physical ports, such as ``SGCHANNELS/0/OUTPUT``.

    """

    signal: str
    kind: str
    instrument: str
    ports: tuple[str, ...]


@dataclass(frozen=True)
class DeviceSetupDescriptor:
    """A checked LabOne Q descriptor and the text ``DeviceSetup.from_descriptor`` receives.

    Attributes:
        text: The YAML text, handed to LabOne Q unchanged.
        source: Where it came from, for messages.
        instruments: Each instrument by UID.
        signals: Each logical signal by path.
        links: Instrument-to-instrument and clock links (``to``, clock signals), by
            instrument UID.
        warnings: Findings that do not stop a run, such as a descriptor ``dataservers``
            section the backend options override.

    """

    text: str
    source: str
    instruments: Mapping[str, Instrument]
    signals: Mapping[str, SignalConnection]
    links: Mapping[str, tuple[str, ...]]
    warnings: tuple[str, ...] = ()

    @property
    def signal_groups(self) -> tuple[str, ...]:
        """The logical signal groups, usually one per qubit."""
        return tuple(sorted({path.split("/", 1)[0] for path in self.signals}))

    def placeholders(self) -> list[str]:
        """Return each instrument field that still holds an example placeholder."""
        found: list[str] = []
        for instrument in self.instruments.values():
            for name in ("uid", "address", "options"):
                value = getattr(instrument, name)
                if isinstance(value, str) and _PLACEHOLDER.search(value):
                    found.append(f"{instrument.kind} {instrument.uid} {name}={value!r}")
        return found

    def serial_problems(self) -> list[str]:
        """Return each instrument address that is not a ``DEVnnnn`` device serial."""
        return [
            f"{instrument.kind} {instrument.uid} address {instrument.address!r}"
            for instrument in self.instruments.values()
            if not _SERIAL.fullmatch(instrument.address)
        ]


def _ports(value: Any, where: str) -> tuple[str, ...]:
    if isinstance(value, str) and value.strip():
        return (value,)
    if isinstance(value, list) and value and all(isinstance(p, str) and p for p in value):
        return tuple(str(port) for port in value)
    raise LabOneQConfigError(f"{where}: ports must be a port name or a list of port names")


def _instruments(document: Mapping[str, Any], source: str) -> dict[str, Instrument]:
    section = document.get("instruments")
    if not isinstance(section, Mapping) or not section:
        raise LabOneQConfigError(f"Device setup {source} has no 'instruments' section")
    instruments: dict[str, Instrument] = {}
    for kind, entries in section.items():
        if kind not in INSTRUMENT_TYPES:
            raise LabOneQConfigError(
                f"Device setup {source} lists unknown instrument type {kind!r}; LabOne Q "
                f"reads {', '.join(sorted(INSTRUMENT_TYPES))}"
            )
        if not isinstance(entries, list) or not entries:
            raise LabOneQConfigError(f"Device setup {source} {kind} must be a list of instruments")
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise LabOneQConfigError(f"Device setup {source} {kind} entry must be a mapping")
            unknown = set(entry) - _INSTRUMENT_KEYS
            if unknown:
                raise LabOneQConfigError(
                    f"Device setup {source} {kind} entry has unknown keys {sorted(unknown)}"
                )
            uid, address = entry.get("uid"), entry.get("address")
            if not isinstance(uid, str) or not uid or not isinstance(address, str) or not address:
                raise LabOneQConfigError(
                    f"Device setup {source} {kind} entries need a uid and an address"
                )
            if uid in instruments:
                raise LabOneQConfigError(f"Device setup {source} defines instrument {uid!r} twice")
            options = entry.get("options")
            if options is not None and not isinstance(options, str):
                raise LabOneQConfigError(f"Device setup {source} {uid} options must be a string")
            instruments[uid] = Instrument(uid=uid, kind=kind, address=address, options=options)
    return instruments


def _connections(
    document: Mapping[str, Any], source: str, instruments: Mapping[str, Instrument]
) -> tuple[dict[str, SignalConnection], dict[str, tuple[str, ...]]]:
    section = document.get("connections") or {}
    if not isinstance(section, Mapping):
        raise LabOneQConfigError(f"Device setup {source} 'connections' must be a mapping")
    signals: dict[str, SignalConnection] = {}
    links: dict[str, list[str]] = {}
    for uid, entries in section.items():
        if uid not in instruments:
            raise LabOneQConfigError(
                f"Device setup {source} has connections for unknown instrument {uid!r}"
            )
        if not isinstance(entries, list):
            raise LabOneQConfigError(f"Device setup {source} connections of {uid} must be a list")
        for entry in entries:
            where = f"Device setup {source} connection {entry!r} of {uid}"
            if not isinstance(entry, Mapping):
                raise LabOneQConfigError(f"{where} must be a mapping")
            if "port" in entry and "ports" in entry:
                raise LabOneQConfigError(f"{where} sets both port and ports")
            keywords = [k for k in entry if k not in {"port", "ports"}]
            if len(keywords) != 1 or keywords[0] not in {*SIGNAL_KEYWORDS, *_LINK_KEYWORDS}:
                raise LabOneQConfigError(
                    f"{where} needs exactly one of "
                    f"{', '.join(sorted({*SIGNAL_KEYWORDS, *_LINK_KEYWORDS}))}"
                )
            keyword = keywords[0]
            target = entry[keyword]
            raw_ports = entry.get("ports", entry.get("port"))
            if keyword in _LINK_KEYWORDS:
                if keyword == "to" and target not in instruments:
                    raise LabOneQConfigError(f"{where} links to unknown instrument {target!r}")
                links.setdefault(uid, []).append(f"{keyword}:{target}")
                continue
            if not isinstance(target, str) or not _SIGNAL_PATH.fullmatch(target):
                raise LabOneQConfigError(f"{where} must name a logical signal as 'group/line'")
            if raw_ports is None:
                raise LabOneQConfigError(f"{where} names no physical port")
            connection = SignalConnection(
                signal=target,
                kind=SIGNAL_KEYWORDS[keyword],
                instrument=uid,
                ports=_ports(raw_ports, where),
            )
            previous = signals.get(target)
            if previous is not None and previous != connection:
                raise LabOneQConfigError(
                    f"Device setup {source} wires logical signal {target!r} twice"
                )
            signals[target] = connection
    return signals, {uid: tuple(items) for uid, items in links.items()}


def parse_descriptor(text: str, source: str) -> DeviceSetupDescriptor:
    """Parse and check a LabOne Q device setup descriptor.

    Raises:
        LabOneQConfigError: If the YAML is invalid or breaks a descriptor rule.

    """
    document = parse_yaml(text, f"Device setup {source}")
    unknown = set(document) - _TOP_LEVEL_KEYS
    if unknown:
        raise LabOneQConfigError(
            f"Device setup {source} has unknown top-level keys {sorted(unknown)}; a LabOne Q "
            f"descriptor has {', '.join(sorted(_TOP_LEVEL_KEYS))}"
        )
    instruments = _instruments(document, source)
    signals, links = _connections(document, source, instruments)
    if not signals:
        raise LabOneQConfigError(f"Device setup {source} wires no logical signal")
    warnings: list[str] = []
    if document.get("dataservers"):
        warnings.append(
            f"Device setup {source} defines dataservers; the backend options' server_host and "
            "server_port replace them, as DeviceSetup.from_descriptor does"
        )
    synchronizers = [i for i in instruments.values() if i.kind in SYNCHRONIZERS]
    if len(instruments) - len(synchronizers) > 1 and not synchronizers:
        warnings.append(
            f"Device setup {source} has several instruments and no PQSC or QHUB to synchronize them"
        )
    return DeviceSetupDescriptor(
        text=text,
        source=source,
        instruments=MappingProxyType(instruments),
        signals=MappingProxyType(signals),
        links=MappingProxyType(links),
        warnings=tuple(warnings),
    )


def load_descriptor(source: str | Mapping[str, Any]) -> DeviceSetupDescriptor:
    """Read the descriptor a path or an inline mapping names.

    Raises:
        LabOneQConfigError: If it cannot be read or breaks a descriptor rule.

    """
    if isinstance(source, Mapping):
        import yaml

        return parse_descriptor(yaml.safe_dump(dict(source), sort_keys=False), "<inline>")
    path = Path(source).expanduser()
    if path.suffix not in {".yaml", ".yml"}:
        raise LabOneQConfigError(f"Device setup descriptor {path} must be a .yaml or .yml file")
    return parse_descriptor(read_text(path, "device setup descriptor"), str(path))
