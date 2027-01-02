"""Backend options and the QuAM state and wiring loader of the ``qm`` backend.

Nothing here imports ``qm`` or ``quam``. :class:`QMBackendOptions` validates the
``backend_options`` QDash merges from ``config/app/plugins.yaml`` and the run, and
:func:`load_quam_state` reads the QuAM state and wiring the options name into a
:class:`QuamState`, a read-only view the tasks use to check a qubit before measuring it. The
runtime builds the real QuAM machine from the same merged document.
"""

from __future__ import annotations

import functools
import json
import math
import re
from collections.abc import Hashable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Literal

from typing_extensions import override

if TYPE_CHECKING:
    import yaml

LockScope = Literal["execution", "session"]

LOCK_SCOPES: Final[frozenset[str]] = frozenset({"execution", "session"})
DEFAULT_LOCK_TIMEOUT_S: Final = 600.0
DEFAULT_QUEUE_TIMEOUT_S: Final = 600.0
DEFAULT_RESULT_TIMEOUT_S: Final = 600.0
DEFAULT_POLL_INTERVAL_S: Final = 1.0
# The QuAM channels a qubit needs for the tasks of this plugin.
REQUIRED_QUBIT_CHANNELS: Final[tuple[str, ...]] = ("xy", "resonator")

_IMPORT_PATH: Final = re.compile(r"[A-Za-z_][\w.]*:[A-Za-z_]\w*")
_OPTION_KEYS: Final = frozenset(
    {
        "host",
        "port",
        "cluster_name",
        "quam_state",
        "quam_wiring",
        "quam_root_class",
        "qubit_map",
        "max_batch_qubits",
        "lock_scope",
        "lock_dir",
        "lock_timeout_s",
        "queue_timeout_s",
        "result_timeout_s",
        "poll_interval_s",
    }
)
_STATE_SUFFIXES: Final = frozenset({".json", ".yaml", ".yml"})


@dataclass(frozen=True)
class QMBackendOptions:
    """Settings of the ``qm`` backend, read from the session's ``backend_options``.

    Attributes:
        host: Address of the Quantum Machines Manager (QOP server). Required to connect to a
            cluster; the offline runners used in tests ignore it.
        port: QOP server port, or ``None`` for the QM SDK default.
        cluster_name: Cluster name on the QOP server, or ``None`` for its default cluster.
        quam_state: QuAM state: a directory of JSON files (``state.json`` and
            ``wiring.json``, as QuAM saves them), a single ``.json``/``.yaml`` file, or an
            inline mapping.
        quam_wiring: Optional extra QuAM document (path or mapping) merged into the state,
            for a wiring file kept apart from the state.
        quam_root_class: ``"module:Class"`` of the QuAM root class to load the state with.
            Without it, the runtime uses the ``__class__`` the state records.
        qubit_map: QDash qid to QuAM qubit name. An unmapped numeric qid ``"N"`` becomes
            ``"qN"``, and a qid that is already a QuAM qubit name passes through.
        max_batch_qubits: The most qubits one QUA program measures simultaneously, at
            least 2; ``None`` allows every qubit of the QuAM state.
        lock_scope: ``"execution"`` claims the cluster for each program and releases it
            after the results are fetched, so other users run between QDash tasks;
            ``"session"`` claims it from connect to disconnect.
        lock_dir: Directory on a filesystem every cluster user shares; QDash takes an
            exclusive ``flock`` on a lock file there, so runs in other processes and hosts
            wait for each other. Without it, only runs in the same process coordinate.
        lock_timeout_s: Longest wait for the cluster lock before giving up.
        queue_timeout_s: Longest wait for the QM queue to start a program (and for the
            controller ports a program needs to become free) before giving up.
        result_timeout_s: Longest wait for a running program's results.
        poll_interval_s: Interval between lock and port retries.

    """

    host: str | None = None
    port: int | None = None
    cluster_name: str | None = None
    quam_state: str | Mapping[str, Any] | None = None
    quam_wiring: str | Mapping[str, Any] | None = None
    quam_root_class: str | None = None
    qubit_map: Mapping[str, str] = field(default_factory=dict)
    max_batch_qubits: int | None = None
    lock_scope: LockScope = "execution"
    lock_dir: str | None = None
    lock_timeout_s: float = DEFAULT_LOCK_TIMEOUT_S
    queue_timeout_s: float = DEFAULT_QUEUE_TIMEOUT_S
    result_timeout_s: float = DEFAULT_RESULT_TIMEOUT_S
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S

    @classmethod
    def from_mapping(cls, options: Mapping[str, Any]) -> QMBackendOptions:
        """Validate ``backend_options`` and return the options they set.

        Raises:
            ValueError: If an option is unknown or has the wrong type or value.

        """
        unknown = set(options) - _OPTION_KEYS
        if unknown:
            raise ValueError(
                f"Unknown qm backend_options: {', '.join(sorted(unknown))}; "
                f"supported: {', '.join(sorted(_OPTION_KEYS))}"
            )
        lock_scope = options.get("lock_scope", "execution")
        if lock_scope not in LOCK_SCOPES:
            raise ValueError(
                f"backend_options.lock_scope must be one of {sorted(LOCK_SCOPES)}, "
                f"got {lock_scope!r}"
            )
        root_class = _optional_str(options, "quam_root_class")
        if root_class is not None and not _IMPORT_PATH.fullmatch(root_class):
            raise ValueError(
                f"backend_options.quam_root_class must be 'module:Class', got {root_class!r}"
            )
        return cls(
            host=_optional_str(options, "host"),
            port=_optional_port(options),
            cluster_name=_optional_str(options, "cluster_name"),
            quam_state=_document_source(options, "quam_state"),
            quam_wiring=_document_source(options, "quam_wiring"),
            quam_root_class=root_class,
            qubit_map=_qubit_map(options),
            max_batch_qubits=_optional_batch_bound(options),
            lock_scope="session" if lock_scope == "session" else "execution",
            lock_dir=_optional_str(options, "lock_dir"),
            lock_timeout_s=_seconds(options, "lock_timeout_s", DEFAULT_LOCK_TIMEOUT_S),
            queue_timeout_s=_seconds(options, "queue_timeout_s", DEFAULT_QUEUE_TIMEOUT_S),
            result_timeout_s=_seconds(options, "result_timeout_s", DEFAULT_RESULT_TIMEOUT_S),
            poll_interval_s=_seconds(options, "poll_interval_s", DEFAULT_POLL_INTERVAL_S),
        )

    @property
    def configured_target(self) -> ClusterTarget:
        """The cluster the options alone name, before QuAM's ``network`` fills the gaps.

        Locks and diagnostics use :func:`resolve_cluster_target` instead, which also reads
        the QuAM state, so a cluster named only there is still identified correctly.
        """
        return ClusterTarget(host=self.host, port=self.port, cluster_name=self.cluster_name)


@dataclass(frozen=True)
class ClusterTarget:
    """The Quantum Machines Manager address a backend actually connects to.

    Attributes:
        host: QOP server address, or ``None`` when neither the options nor QuAM set one.
        port: QOP server port, or ``None`` for the QM SDK default.
        cluster_name: Cluster on the QOP server, or ``None`` for its default cluster.

    """

    host: str | None
    port: int | None = None
    cluster_name: str | None = None

    @property
    def key(self) -> str:
        """Identify the cluster, for the cluster lock and diagnostics."""
        port = "" if self.port is None else f":{self.port}"
        return f"{self.host or 'unset-host'}{port}/{self.cluster_name or 'default'}"

    def manager_kwargs(self) -> dict[str, Any]:
        """Return the ``QuantumMachinesManager`` keyword arguments for this target.

        Raises:
            QuamStateError: If no host is known.

        """
        if self.host is None:
            raise QuamStateError(
                "The qm backend needs backend_options.host or a QuAM network.host to reach the "
                "Quantum Machines Manager"
            )
        kwargs: dict[str, Any] = {"host": self.host}
        if self.port is not None:
            kwargs["port"] = self.port
        if self.cluster_name is not None:
            kwargs["cluster_name"] = self.cluster_name
        return kwargs


def _optional_str(options: Mapping[str, Any], key: str) -> str | None:
    value = options.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"backend_options.{key} must be a non-empty string")
    return value


def _optional_port(options: Mapping[str, Any]) -> int | None:
    value = options.get("port")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 65536:
        raise ValueError(f"backend_options.port must be an integer port number, got {value!r}")
    return value


def _optional_batch_bound(options: Mapping[str, Any]) -> int | None:
    value = options.get("max_batch_qubits")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 2:
        raise ValueError(
            f"backend_options.max_batch_qubits must be an integer of at least 2, got {value!r}"
        )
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


def _document_source(options: Mapping[str, Any], key: str) -> str | Mapping[str, Any] | None:
    value = options.get(key)
    if value is None or isinstance(value, Mapping):
        return value
    if isinstance(value, str) and value.strip():
        return value
    raise ValueError(f"backend_options.{key} must be a path or a mapping, got {value!r}")


def _qubit_map(options: Mapping[str, Any]) -> dict[str, str]:
    try:
        entries = list(options.get("qubit_map", {}).items())
    except AttributeError as e:
        raise ValueError("backend_options.qubit_map must map qids to QuAM qubit names") from e
    qubit_map: dict[str, str] = {}
    for qid, name in entries:
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                f"backend_options.qubit_map[{qid!r}] must be a QuAM qubit name, got {name!r}"
            )
        qubit_map[str(qid)] = name
    return qubit_map


class QuamStateError(ValueError):
    """The QuAM state or wiring cannot be read, or lacks what the backend needs."""


@dataclass(frozen=True)
class QuamState:
    """A read-only view of a merged QuAM state and wiring document.

    Attributes:
        document: The merged document, as QuAM would load it.
        source: Where it came from (paths, or ``<inline>``), for messages.

    """

    document: Mapping[str, Any]
    source: str

    def __post_init__(self) -> None:
        """Check the parts of the document the backend reads.

        Raises:
            QuamStateError: If the document has no ``qubits`` mapping of named qubits.

        """
        qubits = self.document.get("qubits")
        if not isinstance(qubits, Mapping) or not qubits:
            raise QuamStateError(f"QuAM state {self.source} has no 'qubits' mapping")
        for name, qubit in qubits.items():
            if not isinstance(name, str) or not isinstance(qubit, Mapping):
                raise QuamStateError(
                    f"QuAM state {self.source} qubit {name!r} must be a named mapping"
                )
        object.__setattr__(self, "document", MappingProxyType(dict(self.document)))

    @property
    def qubit_names(self) -> tuple[str, ...]:
        """Names of the qubits the state defines."""
        return tuple(str(name) for name in self.document["qubits"])

    @property
    def root_class(self) -> str | None:
        """The QuAM root class the state records under ``__class__``, if any."""
        value = self.document.get("__class__")
        return value if isinstance(value, str) else None

    def require_qubit(self, name: str) -> Mapping[str, Any]:
        """Return qubit ``name``, checking it has the channels the tasks drive.

        Raises:
            QuamStateError: If the qubit is missing or lacks an ``xy`` or ``resonator``
                channel.

        """
        qubit = self.document["qubits"].get(name)
        if qubit is None:
            known = ", ".join(self.qubit_names)
            raise QuamStateError(
                f"QuAM state {self.source} has no qubit {name!r}; it defines {known}"
            )
        missing = [
            channel
            for channel in REQUIRED_QUBIT_CHANNELS
            if not isinstance(qubit.get(channel), Mapping)
        ]
        if missing:
            raise QuamStateError(
                f"QuAM qubit {name!r} in {self.source} has no {', '.join(missing)} channel"
            )
        return qubit


class DuplicateKeyError(ValueError):
    """A mapping in a QuAM file defines the same key twice."""

    def __init__(self, key: object, location: str = "") -> None:
        """Record the repeated ``key`` and, for YAML, where it appears."""
        super().__init__(f"duplicate key {key!r} {location}".strip())
        self.key = key
        self.location = location


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, refusing a key ``json.loads`` would otherwise silently overwrite."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(key)
        result[key] = value
    return result


@functools.cache
def _unique_key_yaml_loader() -> type[yaml.SafeLoader]:
    """Return a ``yaml.SafeLoader`` subclass that refuses a key repeated in one mapping.

    It is built on first use so importing this module does not import PyYAML.
    """
    import yaml

    merge_tag = "tag:yaml.org,2002:merge"

    class UniqueKeySafeLoader(yaml.SafeLoader):
        def __init__(self, stream: str) -> None:
            super().__init__(stream)
            # Mapping nodes already checked in this document. flatten_mapping() rewrites a
            # node in place, moving inherited keys in among its explicit ones, so a node must
            # be checked once, in its original form, and skipped when an alias reaches it.
            self._checked_nodes: set[int] = set()

        def _check_unique_keys(self, node: yaml.MappingNode, deep: bool) -> None:
            """Refuse a repeated explicit key in ``node`` and in every mapping it merges.

            SafeLoader's ``flatten_mapping`` copies the keys of a merge source (``<<:`` a
            mapping, or a sequence of mappings) without constructing that mapping, so its
            keys are checked here, each source on its own. A key a mapping inherits through
            ``<<`` may still be overridden, and sources in one merge sequence may share keys,
            as YAML allows.
            """
            if id(node) in self._checked_nodes:
                return
            self._checked_nodes.add(id(node))
            seen: set[Any] = set()
            for key_node, value_node in node.value:
                if key_node.tag == merge_tag:
                    sources = (
                        value_node.value
                        if isinstance(value_node, yaml.SequenceNode)
                        else [value_node]
                    )
                    for source in sources:
                        if isinstance(source, yaml.MappingNode):
                            self._check_unique_keys(source, deep)
                    continue
                key = self.construct_object(key_node, deep=deep)
                if not isinstance(key, Hashable):
                    continue  # SafeLoader reports the unhashable key itself.
                if key in seen:
                    raise DuplicateKeyError(key, f"at line {key_node.start_mark.line + 1}")
                seen.add(key)

        @override
        def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
            # Check before SafeLoader flattens the merges, which loses their duplicates.
            self._check_unique_keys(node, deep)
            return super().construct_mapping(node, deep=deep)

    return UniqueKeySafeLoader


def _read_document(path: Path) -> dict[str, Any]:
    if path.suffix not in _STATE_SUFFIXES:
        raise QuamStateError(f"QuAM file {path} must be .json, .yaml, or .yml")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise QuamStateError(f"Cannot read QuAM file {path}: {e}") from e
    if path.suffix == ".json":
        try:
            loaded = json.loads(text, object_pairs_hook=_unique_json_object)
        except DuplicateKeyError as e:
            raise QuamStateError(f"QuAM file {path} defines key {e.key!r} twice") from e
        except json.JSONDecodeError as e:
            raise QuamStateError(f"QuAM file {path} is not valid JSON: {e}") from e
    else:
        import yaml

        try:
            loaded = yaml.load(text, Loader=_unique_key_yaml_loader())  # noqa: S506
        except DuplicateKeyError as e:
            raise QuamStateError(
                f"QuAM file {path} defines key {e.key!r} twice ({e.location})"
            ) from e
        except yaml.YAMLError as e:
            raise QuamStateError(f"QuAM file {path} is not valid YAML: {e}") from e
    if not isinstance(loaded, dict):
        raise QuamStateError(f"QuAM file {path} must hold a mapping at the top level")
    return loaded


def _read_source(source: str | Mapping[str, Any]) -> tuple[list[tuple[str, dict[str, Any]]], str]:
    """Return the named documents of ``source`` and a description of where they came from."""
    if isinstance(source, Mapping):
        return [("<inline>", dict(source))], "<inline>"
    path = Path(source).expanduser()
    if path.is_dir():
        # QuAM saves a machine as several JSON files in one folder and merges them on load.
        files = sorted(path.glob("*.json"))
        if not files:
            raise QuamStateError(f"QuAM state directory {path} holds no .json files")
        return [(str(file), _read_document(file)) for file in files], str(path)
    if not path.is_file():
        raise QuamStateError(f"QuAM state path {path} does not exist")
    return [(str(path), _read_document(path))], str(path)


def _merge(documents: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    owners: dict[str, str] = {}
    for name, document in documents:
        for key, value in document.items():
            if key in merged and key != "__class__":
                raise QuamStateError(
                    f"QuAM key {key!r} is defined in both {owners[key]} and {name}"
                )
            if key == "__class__" and key in merged and merged[key] != value:
                raise QuamStateError(
                    f"QuAM documents {owners[key]} and {name} record different root classes"
                )
            merged[key] = value
            owners.setdefault(key, name)
    return merged


def load_quam_state(options: QMBackendOptions) -> QuamState:
    """Read and merge the QuAM state and wiring the options name.

    Top-level keys are merged as QuAM merges the files of a saved machine; a key defined twice
    is an error rather than a silent override.

    Raises:
        QuamStateError: If no state is configured, a file cannot be read, or the merged
            document lacks a ``qubits`` mapping.

    """
    if options.quam_state is None:
        raise QuamStateError(
            "The qm backend needs backend_options.quam_state: a QuAM state directory, a "
            ".json/.yaml file, or an inline mapping"
        )
    documents, source = _read_source(options.quam_state)
    if options.quam_wiring is not None:
        wiring, wiring_source = _read_source(options.quam_wiring)
        documents.extend(wiring)
        source = f"{source} + {wiring_source}"
    return QuamState(document=_merge(documents), source=source)


def resolve_cluster_target(options: QMBackendOptions, state: QuamState) -> ClusterTarget:
    """Return the cluster the backend connects to: each option, else QuAM's ``network`` value.

    This is the one place the address is resolved, so the runtime connects to the same
    cluster the cluster lock and ``SharedClusterCapability`` name.

    Raises:
        QuamStateError: If QuAM's ``network`` section holds a value of the wrong type.

    """
    network = state.document.get("network")
    if network is None:
        network = {}
    if not isinstance(network, Mapping):
        raise QuamStateError(f"QuAM state {state.source} 'network' must be a mapping")
    host = options.host
    if host is None:
        host = network.get("host")
        if host is not None and (not isinstance(host, str) or not host.strip()):
            raise QuamStateError(f"QuAM network.host in {state.source} must be a non-empty string")
    port = options.port
    if port is None:
        port = network.get("port")
        if port is not None and (
            isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536
        ):
            raise QuamStateError(f"QuAM network.port in {state.source} must be a port number")
    cluster_name = options.cluster_name
    if cluster_name is None:
        cluster_name = network.get("cluster_name")
        if cluster_name is not None and (
            not isinstance(cluster_name, str) or not cluster_name.strip()
        ):
            raise QuamStateError(
                f"QuAM network.cluster_name in {state.source} must be a non-empty string"
            )
    return ClusterTarget(host=host, port=port, cluster_name=cluster_name)


def resolve_qubit_name(options: QMBackendOptions, state: QuamState, qid: str) -> str:
    """Return the QuAM qubit name of QDash ``qid``.

    Raises:
        QuamStateError: If ``qid`` is not mapped and neither ``q<qid>`` nor ``qid`` is a
            qubit of the state.

    """
    mapped = options.qubit_map.get(qid)
    if mapped is not None:
        return mapped
    names = state.qubit_names
    if qid.isdigit() and f"q{qid}" in names:
        return f"q{qid}"
    if qid in names:
        return qid
    raise QuamStateError(
        f"qid {qid!r} has no QuAM qubit; add it to backend_options.qubit_map "
        f"(the state defines {', '.join(names)})"
    )
