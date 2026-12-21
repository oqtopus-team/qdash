"""Backend options and the native Qblox configuration of the ``qblox`` backend.

Nothing here imports ``qblox_scheduler``. :class:`QbloxBackendOptions` validates the
``backend_options`` QDash merges from ``config/app/plugins.yaml`` and the run.
:func:`load_native_config` reads the two native files the options name, the
``hardware_config.json`` of a ``QbloxHardwareCompilationConfig`` and the ``quantum_device.json``
of a ``QuantumDevice``, into a :class:`NativeConfig`: a read-only view that the preflight
(:func:`preflight_problems`) checks before any instrument is touched. The runtime hands the
same documents to the ``HardwareAgent`` unchanged, so QDash never duplicates the wiring.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal

Mode = Literal["hardware", "dummy"]
LockScope = Literal["execution", "session"]

MODES: Final[frozenset[str]] = frozenset({"hardware", "dummy"})
LOCK_SCOPES: Final[frozenset[str]] = frozenset({"execution", "session"})
DEFAULT_LOCK_TIMEOUT_S: Final = 600.0
DEFAULT_CONNECT_TIMEOUT_S: Final = 60.0
DEFAULT_RESULT_TIMEOUT_S: Final = 600.0
DEFAULT_POLL_INTERVAL_S: Final = 1.0
# The module that defines BasicTransmonElement; importing it registers the element type, so a
# QuantumDevice document naming that element_type can be loaded.
DEFAULT_ELEMENT_MODULES: Final[tuple[str, ...]] = (
    "qblox_applications.qblox_scheduler.superconducting.transmon",
)
HARDWARE_CONFIG_TYPE: Final = "QbloxHardwareCompilationConfig"
# Module types a Cluster slot may hold, as the HardwareAgent names them.
MODULE_TYPES: Final[frozenset[str]] = frozenset(
    {"QCM", "QRM", "QCM_RF", "QRM_RF", "QTM", "QDM", "QRC", "QSM"}
)
MAX_CLUSTER_SLOT: Final = 20

_MODULE_PATH: Final = re.compile(r"[A-Za-z_][\w]*(\.[A-Za-z_]\w*)*")
_MODULE_PORT: Final = re.compile(r"^(?P<cluster>[^.\s]+)\.module(?P<slot>\d+)\.[A-Za-z_]\w*$")
_PLACEHOLDER: Final = re.compile(r"[<>]|REPLACE|CHANGE[_-]?ME|x\.x\.x\.x", re.IGNORECASE)
_OPTION_KEYS: Final = frozenset(
    {
        "mode",
        "hardware_config",
        "quantum_device",
        "qubit_map",
        "device_element_modules",
        "dummy_cluster",
        "replay_dir",
        "output_dir",
        "quantum_device_export",
        "lock_scope",
        "lock_dir",
        "lock_timeout_s",
        "connect_timeout_s",
        "result_timeout_s",
        "poll_interval_s",
    }
)
# Options that only make sense with the dummy mode; a hardware run that sets one is refused, so
# no replay setting can leak into a live acquisition. `dummy_cluster: false` asks for nothing
# dummy, so a hardware run accepts it, and one deployment file can carry it for either mode.
_DUMMY_ONLY_KEYS: Final = frozenset({"replay_dir"})


class NativeConfigError(ValueError):
    """A native Qblox configuration cannot be read, or fails the backend's preflight."""

    def __init__(self, message: str, problems: Iterable[str] = ()) -> None:
        """Describe the failure and list every problem found, one per line."""
        self.problems = tuple(problems)
        details = "".join(f"\n  - {problem}" for problem in self.problems)
        super().__init__(f"{message}{details}")


@dataclass(frozen=True)
class QbloxBackendOptions:
    """Settings of the ``qblox`` backend, read from the session's ``backend_options``.

    Attributes:
        mode: ``"hardware"`` acquires on the Clusters the hardware configuration names;
            ``"dummy"`` runs against dummy Clusters and serves replay data. There is no
            default: a deployment must choose, and the backend never switches by itself.
        hardware_config: The ``QbloxHardwareCompilationConfig`` document, as a path to its
            JSON file or an inline mapping.
        quantum_device: The ``QuantumDevice`` document, as a path to its JSON file or an
            inline mapping.
        qubit_map: QDash qid to device-element name. An unmapped numeric qid ``"N"`` becomes
            ``"qN"``, and a qid that is already an element name passes through.
        device_element_modules: Modules imported before the quantum device is loaded, so its
            ``element_type`` classes are registered.
        dummy_cluster: Dummy mode only. Whether each schedule is compiled and executed on a
            dummy Cluster before its replay data are served. With ``False`` nothing from
            ``qblox_scheduler`` runs, and the results say so. Hardware mode refuses ``True``
            and ignores ``False``.
        replay_dir: Dummy mode only. Directory of replay datasets
            (``<element>/<program>.json``); the datasets shipped with the plugin by default.
        output_dir: Directory the ``HardwareAgent`` saves its datasets and snapshots in, or
            ``None`` to save nothing beyond QDash's own records.
        quantum_device_export: The ``quantum_device.json`` accepted parameters are written
            back to. ``None`` (the default) disables write-back: measuring never changes a
            native file.
        lock_scope: ``"execution"`` claims the instruments for each schedule; ``"session"``
            from connect to disconnect.
        lock_dir: Directory on a filesystem every instrument user shares, for a cross-process
            ``flock``. Without it, only runs in the same process coordinate.
        lock_timeout_s: Longest wait for the instrument lock.
        connect_timeout_s: Longest wait for the ``HardwareAgent`` to connect the Clusters.
        result_timeout_s: Longest wait for a schedule's acquisitions.
        poll_interval_s: Interval between lock retries.

    """

    mode: Mode
    hardware_config: str | Mapping[str, Any]
    quantum_device: str | Mapping[str, Any]
    qubit_map: Mapping[str, str] = field(default_factory=dict)
    device_element_modules: tuple[str, ...] = DEFAULT_ELEMENT_MODULES
    dummy_cluster: bool = True
    replay_dir: str | None = None
    output_dir: str | None = None
    quantum_device_export: str | None = None
    lock_scope: LockScope = "execution"
    lock_dir: str | None = None
    lock_timeout_s: float = DEFAULT_LOCK_TIMEOUT_S
    connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S
    result_timeout_s: float = DEFAULT_RESULT_TIMEOUT_S
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S

    @classmethod
    def from_mapping(cls, options: Mapping[str, Any]) -> QbloxBackendOptions:
        """Validate ``backend_options`` and return the options they set.

        Raises:
            ValueError: If an option is unknown, missing, or has an invalid value, or a
                dummy-only option is set in hardware mode.
            TypeError: If ``dummy_cluster``, ``qubit_map``, or ``device_element_modules``
                has the wrong type.

        """
        unknown = set(options) - _OPTION_KEYS
        if unknown:
            raise ValueError(
                f"Unknown qblox backend_options: {', '.join(sorted(unknown))}; "
                f"supported: {', '.join(sorted(_OPTION_KEYS))}"
            )
        mode = options.get("mode")
        if mode not in MODES:
            raise ValueError(
                "backend_options.mode must be set explicitly to 'hardware' (live Clusters) or "
                f"'dummy' (dummy Clusters with replay data), got {mode!r}"
            )
        if mode == "hardware":
            misplaced = sorted(_DUMMY_ONLY_KEYS & set(options))
            if options.get("dummy_cluster") is True:
                misplaced = sorted({*misplaced, "dummy_cluster"})
            if misplaced:
                raise ValueError(
                    f"backend_options {', '.join(misplaced)} apply only to mode 'dummy'; "
                    "a hardware run never replays data"
                )
        lock_scope = options.get("lock_scope", "execution")
        if lock_scope not in LOCK_SCOPES:
            raise ValueError(
                f"backend_options.lock_scope must be one of {sorted(LOCK_SCOPES)}, "
                f"got {lock_scope!r}"
            )
        dummy_cluster = options.get("dummy_cluster", True)
        if not isinstance(dummy_cluster, bool):
            raise TypeError("backend_options.dummy_cluster must be true or false")
        return cls(
            mode="hardware" if mode == "hardware" else "dummy",
            hardware_config=_required_document(options, "hardware_config"),
            quantum_device=_required_document(options, "quantum_device"),
            qubit_map=_qubit_map(options),
            device_element_modules=_module_list(options),
            dummy_cluster=dummy_cluster,
            replay_dir=_optional_str(options, "replay_dir"),
            output_dir=_optional_str(options, "output_dir"),
            quantum_device_export=_optional_str(options, "quantum_device_export"),
            lock_scope="session" if lock_scope == "session" else "execution",
            lock_dir=_optional_str(options, "lock_dir"),
            lock_timeout_s=_seconds(options, "lock_timeout_s", DEFAULT_LOCK_TIMEOUT_S),
            connect_timeout_s=_seconds(options, "connect_timeout_s", DEFAULT_CONNECT_TIMEOUT_S),
            result_timeout_s=_seconds(options, "result_timeout_s", DEFAULT_RESULT_TIMEOUT_S),
            poll_interval_s=_seconds(options, "poll_interval_s", DEFAULT_POLL_INTERVAL_S),
        )


def _optional_str(options: Mapping[str, Any], key: str) -> str | None:
    value = options.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"backend_options.{key} must be a non-empty string")
    return value


def _seconds(options: Mapping[str, Any], key: str, default: float) -> float:
    value = options.get(key, default)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"backend_options.{key} must be a positive number of seconds")
    return float(value)


def _required_document(options: Mapping[str, Any], key: str) -> str | Mapping[str, Any]:
    value = options.get(key)
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str) and value.strip():
        return value
    raise ValueError(
        f"backend_options.{key} must be the path of the native JSON file or a mapping, "
        f"got {value!r}"
    )


def _qubit_map(options: Mapping[str, Any]) -> dict[str, str]:
    raw = options.get("qubit_map", {})
    if not isinstance(raw, Mapping):
        raise TypeError("backend_options.qubit_map must map qids to device-element names")
    qubit_map: dict[str, str] = {}
    for qid, name in raw.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                f"backend_options.qubit_map[{qid!r}] must be a device-element name, got {name!r}"
            )
        qubit_map[str(qid)] = name
    return qubit_map


def _module_list(options: Mapping[str, Any]) -> tuple[str, ...]:
    raw = options.get("device_element_modules", DEFAULT_ELEMENT_MODULES)
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise TypeError("backend_options.device_element_modules must be a list of modules")
    modules = tuple(raw)
    for module in modules:
        if not isinstance(module, str) or not _MODULE_PATH.fullmatch(module):
            raise ValueError(
                f"backend_options.device_element_modules entry {module!r} is not a module path"
            )
    return tuple(str(module) for module in modules)


@dataclass(frozen=True)
class ClusterDescription:
    """One Cluster of the hardware configuration's ``hardware_description``.

    Attributes:
        name: The instrument name, such as ``cluster0``.
        ip: The address the ``HardwareAgent`` connects to, or ``None``.
        modules: Each configured slot and its module type, such as ``{2: "QCM_RF"}``.

    """

    name: str
    ip: str | None
    modules: Mapping[int, str]

    @property
    def key(self) -> str:
        """Identify the Cluster for diagnostics, such as ``cluster0@192.0.2.10``."""
        return f"{self.name}@{self.ip or 'no-ip'}"

    def lock_key(self, mode: Mode) -> str:
        """Name the physical Cluster for the instrument lock.

        A live Cluster is its address, not its name, so two configurations that call the same
        Cluster differently still share one lock: ``cluster0@192.0.2.10`` and
        ``alias@192.0.2.10`` both claim ``ip-192.0.2.10``. A dummy Cluster has no hardware
        behind it; it is named after the configuration's instrument name.
        """
        if mode == "hardware" and self.ip is not None and self.ip.strip():
            return canonical_address(self.ip)
        return f"{mode}-{self.name}"


_SLOT_SUFFIX: Final = re.compile(r"/[0-9]+$")


def canonical_address(address: str) -> str:
    """Return the lock key of the Cluster an address names, the same for every spelling of it.

    It follows the identifier forms ``qblox_instruments.resolve`` accepts,
    ``[ip://|pnp://]<address>[/<slot>]``, without touching the network. A ``/<slot>`` suffix
    restricts a connection to one module of the same Cluster, and the ``ip://`` or
    ``pnp://`` hint only chooses how the same identifier is looked up, so both are dropped.
    An IP address is normalized (``ip-192.0.2.10``, IPv6 compressed and lowercased); any
    other identifier, a host name or a plug-and-play device name or serial number, is
    lowercased without a trailing dot (``host-cluster-a.lab``). A host name and the IP
    address it resolves to are still different keys; name each Cluster the same way in every
    configuration.
    """
    text = _SLOT_SUFFIX.sub("", address.strip())
    hint, separator, rest = text.partition("://")
    if separator and hint.lower() in ("ip", "pnp"):
        text = rest.strip()
    try:
        return f"ip-{ipaddress.ip_address(text)}"
    except ValueError:
        return f"host-{text.rstrip('.').lower()}"


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document: dict[str, Any] = {}
    for key, value in pairs:
        if key in document:
            raise NativeConfigError(f"Duplicate key {key!r} in a native configuration file")
        document[key] = value
    return document


def read_json_document(path: Path) -> dict[str, Any]:
    """Read a native JSON file, refusing duplicate keys; ``NaN`` stays ``NaN``.

    Raises:
        NativeConfigError: If the file cannot be read or is not a JSON object.

    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise NativeConfigError(f"Cannot read native configuration {path}: {e}") from e
    try:
        document = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except ValueError as e:
        raise NativeConfigError(f"Native configuration {path} is not valid JSON: {e}") from e
    if not isinstance(document, dict):
        raise NativeConfigError(f"Native configuration {path} must hold a JSON object")
    return document


def _load_document(source: str | Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    if isinstance(source, Mapping):
        return copy.deepcopy(dict(source)), "<inline>"
    path = Path(source).expanduser()
    return read_json_document(path), str(path)


@dataclass(frozen=True)
class NativeConfig:
    """The native hardware configuration and quantum device documents, read-only.

    Attributes:
        hardware_config: The ``QbloxHardwareCompilationConfig`` document.
        quantum_device: The ``QuantumDevice`` document.
        hardware_source: Where the hardware configuration came from, for messages.
        device_source: Where the quantum device came from, for messages.

    """

    hardware_config: Mapping[str, Any]
    quantum_device: Mapping[str, Any]
    hardware_source: str = "<inline>"
    device_source: str = "<inline>"

    def __post_init__(self) -> None:
        """Check the parts of both documents everything else reads.

        Raises:
            NativeConfigError: If the hardware configuration has no ``hardware_description``
                mapping or the quantum device no ``elements`` mapping of named elements.

        """
        description = self.hardware_config.get("hardware_description")
        if not isinstance(description, Mapping) or not description:
            raise NativeConfigError(
                f"Hardware configuration {self.hardware_source} has no 'hardware_description'"
            )
        elements = self.quantum_device.get("elements")
        if not isinstance(elements, Mapping) or not elements:
            raise NativeConfigError(
                f"Quantum device {self.device_source} has no 'elements' mapping"
            )
        for name, element in elements.items():
            if not isinstance(element, Mapping):
                raise NativeConfigError(
                    f"Quantum device {self.device_source} element {name!r} must be a mapping"
                )
        object.__setattr__(self, "hardware_config", MappingProxyType(dict(self.hardware_config)))
        object.__setattr__(self, "quantum_device", MappingProxyType(dict(self.quantum_device)))

    @property
    def element_names(self) -> tuple[str, ...]:
        """Names of the device elements the quantum device defines."""
        return tuple(str(name) for name in self.quantum_device["elements"])

    def element(self, name: str) -> Mapping[str, Any]:
        """Return device element ``name``.

        Raises:
            NativeConfigError: If the quantum device has no such element.

        """
        element = self.quantum_device["elements"].get(name)
        if element is None:
            raise NativeConfigError(
                f"Quantum device {self.device_source} has no element {name!r}; it defines "
                f"{', '.join(self.element_names)}"
            )
        return element

    def clusters(self) -> tuple[ClusterDescription, ...]:
        """The Clusters of the hardware description, in file order.

        Raises:
            NativeConfigError: If a Cluster's ``modules`` is not a mapping of slots.

        """
        clusters: list[ClusterDescription] = []
        for name, description in self.hardware_config["hardware_description"].items():
            if not isinstance(description, Mapping):
                continue
            if description.get("instrument_type") != "Cluster":
                continue
            ip = description.get("ip")
            modules: dict[int, str] = {}
            raw_modules = description.get("modules") or {}
            if not isinstance(raw_modules, Mapping):
                raise NativeConfigError(f"hardware_description.{name}.modules must be a mapping")
            for slot, module in raw_modules.items():
                kind = module.get("instrument_type") if isinstance(module, Mapping) else None
                try:
                    modules[int(slot)] = str(kind)
                except ValueError as e:
                    raise NativeConfigError(
                        f"hardware_description.{name}.modules slot {slot!r} is not a number"
                    ) from e
            clusters.append(
                ClusterDescription(
                    name=str(name),
                    ip=ip if isinstance(ip, str) else None,
                    modules=MappingProxyType(modules),
                )
            )
        return tuple(clusters)

    def lock_keys(self, mode: Mode) -> tuple[str, ...]:
        """Return one lock key per physical Cluster this configuration drives, sorted.

        The lease claims each of them in this order, so configurations that share any
        Cluster exclude each other (``{A}`` and ``{A, B}`` both claim ``A``) and never
        deadlock.
        """
        try:
            clusters = self.clusters()
        except NativeConfigError:
            clusters = ()
        return tuple(sorted({cluster.lock_key(mode) for cluster in clusters})) or (
            f"{mode}-no-cluster",
        )

    def connected_ports(self) -> frozenset[str]:
        """Every device port (such as ``q0:mw``) the connectivity graph wires to a module.

        Qblox Scheduler reads the connectivity graph as undirected, and an edge may pass
        through other instruments (an IQ mixer's ``if`` and ``rf``, a local oscillator), whose
        ports belong to one node. A device port counts as wired only when it is connected,
        through any such path, to a port of a module the hardware description declares; an
        edge between two device ports, or to an undeclared module, wires nothing.
        """
        try:
            declared = {(c.name, slot) for c in self.clusters() for slot in c.modules}
        except NativeConfigError:
            declared = set()
        parent: dict[str, str] = {}

        def root(node: str) -> str:
            parent.setdefault(node, node)
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        def join(a: str, b: str) -> None:
            parent[root(a)] = root(b)

        for edge in _graph_edges(self.hardware_config):
            nodes = [_graph_node(endpoint) for endpoint in edge]
            for node in nodes[1:]:
                join(nodes[0], node)
        modules = {
            root(f"module:{cluster}.{slot}")
            for cluster, slot in declared
            if f"module:{cluster}.{slot}" in parent
        }
        return frozenset(
            node.removeprefix("port:")
            for node in list(parent)
            if node.startswith("port:") and root(node) in modules
        )

    def element_ports(self, name: str) -> tuple[str, str]:
        """Return the drive and readout ports of element ``name``."""
        ports = self.element(name).get("ports")
        ports = ports if isinstance(ports, Mapping) else {}
        microwave = ports.get("microwave")
        readout = ports.get("readout")
        return (
            microwave if isinstance(microwave, str) else f"{name}:mw",
            readout if isinstance(readout, str) else f"{name}:res",
        )

    def element_number(self, name: str, path: str) -> float | None:
        """Return the finite number at dotted ``path`` of element ``name``, else ``None``."""
        node: Any = self.element(name)
        for part in path.split("."):
            if not isinstance(node, Mapping) or part not in node:
                return None
            node = node[part]
        if isinstance(node, bool) or not isinstance(node, (int, float)):
            return None
        return float(node) if math.isfinite(node) else None


def _graph_node(endpoint: str) -> str:
    """The node of the connectivity graph an endpoint belongs to.

    A module port (``cluster0.module4.complex_output_0``) is its module, a device port
    (``q0:res``) is itself, and another instrument's port (``iq_mixer_lo.rf``) is that
    instrument, so the paths through it connect.
    """
    match = _MODULE_PORT.match(endpoint)
    if match:
        return f"module:{match['cluster']}.{int(match['slot'])}"
    if ":" in endpoint:
        return f"port:{endpoint}"
    return f"instrument:{endpoint.rsplit('.', 1)[0]}"


def _graph_edges(hardware_config: Mapping[str, Any]) -> list[tuple[str, ...]]:
    connectivity = hardware_config.get("connectivity")
    graph = connectivity.get("graph") if isinstance(connectivity, Mapping) else None
    edges: list[tuple[str, ...]] = []
    if not isinstance(graph, list):
        return edges
    for edge in graph:
        if not isinstance(edge, (list, tuple)) or len(edge) != 2:
            continue
        source, targets = edge
        target_list = targets if isinstance(targets, (list, tuple)) else [targets]
        edges.append(tuple(str(item) for item in (source, *target_list)))
    return edges


def load_native_config(options: QbloxBackendOptions) -> NativeConfig:
    """Read the hardware configuration and quantum device the options name.

    Raises:
        NativeConfigError: If a document cannot be read or lacks what the backend reads.

    """
    hardware, hardware_source = _load_document(options.hardware_config)
    device, device_source = _load_document(options.quantum_device)
    return NativeConfig(
        hardware_config=hardware,
        quantum_device=device,
        hardware_source=hardware_source,
        device_source=device_source,
    )


def resolve_element_name(options: QbloxBackendOptions, config: NativeConfig, qid: str) -> str:
    """Return the device-element name of QDash target ``qid``.

    ``qubit_map`` wins; a qid that is already an element name passes through; a numeric
    qid ``"N"`` becomes ``"qN"``.

    Raises:
        NativeConfigError: If ``qid`` maps to no element of the quantum device.

    """
    mapped = options.qubit_map.get(qid)
    if mapped is not None:
        name = mapped
    elif qid in config.element_names:
        name = qid
    elif qid.isdigit():
        name = f"q{int(qid)}"
    else:
        name = qid
    if name not in config.element_names:
        raise NativeConfigError(
            f"QDash target {qid!r} maps to device element {name!r}, which quantum device "
            f"{config.device_source} does not define; it defines {', '.join(config.element_names)}"
        )
    return name


# The element fields the tasks read: (dotted path, must be positive).
_ELEMENT_FIELDS: Final[tuple[tuple[str, bool], ...]] = (
    ("clock_freqs.f01", True),
    ("clock_freqs.readout", True),
    ("rxy.amp180", False),
    ("rxy.duration", True),
    ("measure.pulse_amp", False),
    ("measure.pulse_duration", True),
    ("measure.integration_time", True),
    ("measure.acq_delay", False),
    ("reset.duration", True),
)


def _cluster_problems(config: NativeConfig, mode: Mode) -> list[str]:
    problems: list[str] = []
    if config.hardware_config.get("config_type") != HARDWARE_CONFIG_TYPE:
        problems.append(
            f"{config.hardware_source}: config_type must be {HARDWARE_CONFIG_TYPE!r}, got "
            f"{config.hardware_config.get('config_type')!r}"
        )
    try:
        clusters = config.clusters()
    except NativeConfigError as e:
        return [*problems, str(e)]
    if not clusters:
        problems.append(f"{config.hardware_source}: hardware_description defines no Cluster")
    for cluster in clusters:
        where = f"{config.hardware_source}: hardware_description.{cluster.name}"
        if not cluster.modules:
            problems.append(
                f"{where}.modules must list each slot and its instrument_type, so the preflight "
                "and the HardwareAgent can check the installed modules"
            )
        for slot, kind in cluster.modules.items():
            if not 1 <= slot <= MAX_CLUSTER_SLOT:
                problems.append(f"{where}.modules slot {slot} is outside 1..{MAX_CLUSTER_SLOT}")
            if kind not in MODULE_TYPES:
                problems.append(
                    f"{where}.modules.{slot}.instrument_type {kind!r} is not one of "
                    f"{', '.join(sorted(MODULE_TYPES))}"
                )
        if mode == "hardware":
            if cluster.ip is None or not cluster.ip.strip():
                problems.append(
                    f"{where}.ip is not set; hardware mode needs the Cluster's address and "
                    "never falls back to a dummy Cluster"
                )
            elif _PLACEHOLDER.search(cluster.ip):
                problems.append(
                    f"{where}.ip {cluster.ip!r} is a template placeholder; set the lab's Cluster "
                    "address"
                )
            elif "://" in cluster.ip and cluster.ip.strip().split("://", 1)[0] not in (
                "ip",
                "pnp",
            ):
                problems.append(
                    f"{where}.ip {cluster.ip!r} has a protocol prefix qblox-instruments does not "
                    "accept; use ip://, pnp://, or none"
                )
    declared = {(cluster.name, slot) for cluster in clusters for slot in cluster.modules}
    for edge in _graph_edges(config.hardware_config):
        for endpoint in edge:
            match = _MODULE_PORT.match(endpoint)
            if match and (match["cluster"], int(match["slot"])) not in declared:
                problems.append(
                    f"{config.hardware_source}: connectivity uses {endpoint}, but "
                    f"{match['cluster']} declares no module in slot {match['slot']}"
                )
    return problems


def _element_problems(config: NativeConfig, name: str, ports: frozenset[str]) -> list[str]:
    where = f"{config.device_source}: elements.{name}"
    try:
        element = config.element(name)
    except NativeConfigError as e:
        return [str(e)]
    problems: list[str] = []
    if not isinstance(element.get("element_type"), str):
        problems.append(f"{where}.element_type must name the device element class")
    for path, positive in _ELEMENT_FIELDS:
        value = config.element_number(name, path)
        if value is None:
            problems.append(f"{where}.{path} must be a finite number")
        elif positive and value <= 0:
            problems.append(f"{where}.{path} must be positive, got {value}")
    problems.extend(
        f"{where} uses port {port!r}, which the hardware configuration's connectivity "
        "does not wire to any module output"
        for port in config.element_ports(name)
        if port not in ports
    )
    return problems


def preflight_problems(
    config: NativeConfig, mode: Mode, elements: Iterable[str] | None = None
) -> list[str]:
    """Return every problem that would make a run on ``elements`` fail or misbehave.

    It checks, without touching an instrument: the hardware configuration type; that each
    Cluster lists valid module types in valid slots; in hardware mode, that each Cluster has
    a real address (never a placeholder, never none); that the connectivity uses only
    declared modules; and that each element exists, has the frequencies, pulse, and readout
    settings the tasks read, and is wired. ``elements`` defaults to every element.
    """
    problems = _cluster_problems(config, mode)
    ports = config.connected_ports()
    for name in config.element_names if elements is None else elements:
        problems.extend(_element_problems(config, name, ports))
    return problems


def require_preflight(
    config: NativeConfig, mode: Mode, elements: Iterable[str] | None = None
) -> None:
    """Raise if :func:`preflight_problems` finds anything.

    Raises:
        NativeConfigError: Listing every problem.

    """
    problems = preflight_problems(config, mode, elements)
    if problems:
        raise NativeConfigError(
            f"The native Qblox configuration fails the {mode}-mode preflight", problems
        )


__all__ = [
    "DEFAULT_ELEMENT_MODULES",
    "HARDWARE_CONFIG_TYPE",
    "MODULE_TYPES",
    "ClusterDescription",
    "LockScope",
    "Mode",
    "NativeConfig",
    "NativeConfigError",
    "QbloxBackendOptions",
    "load_native_config",
    "preflight_problems",
    "read_json_document",
    "require_preflight",
    "resolve_element_name",
]
