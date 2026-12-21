"""Backend options of the ``laboneq`` backend.

Nothing here imports ``laboneq``. :class:`LabOneQBackendOptions` validates the
``backend_options`` QDash merges from ``config/app/plugins.yaml`` and the run. The mode is
explicit and never inferred: ``hardware`` connects to a LabOne Q Data Server and measures, and
``emulation`` runs the same native experiments with ``Session.connect(do_emulation=True)`` and
analyzes deterministic replay data instead of the emulator's placeholder acquisitions. An option
that only makes sense in one mode is refused in the other, so a hardware run can never pick up
replay data.
"""

from __future__ import annotations

import ipaddress
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from qdash_laboneq.backend.documents import LabOneQConfigError

Mode = Literal["hardware", "emulation"]
LockScope = Literal["execution", "session"]

MODES: Final[frozenset[str]] = frozenset({"hardware", "emulation"})
LOCK_SCOPES: Final[frozenset[str]] = frozenset({"execution", "session"})
DEFAULT_SERVER_PORT: Final = 8004
DEFAULT_LOCK_TIMEOUT_S: Final = 600.0
DEFAULT_CONNECT_TIMEOUT_S: Final = 120.0
DEFAULT_RUN_TIMEOUT_S: Final = 900.0
DEFAULT_POLL_INTERVAL_S: Final = 1.0
# The host a descriptor is bound to in emulation; the emulator never contacts it.
EMULATION_SERVER_HOST: Final = "localhost"

_SETUP_NAME: Final = re.compile(r"[A-Za-z_][\w.-]*")
_OPTION_KEYS: Final = frozenset(
    {
        "mode",
        "device_setup",
        "qpu",
        "server_host",
        "server_port",
        "setup_name",
        "qubit_map",
        "replay_dir",
        "replay_seed",
        "export_dir",
        "lock_scope",
        "lock_dir",
        "lock_timeout_s",
        "connect_timeout_s",
        "run_timeout_s",
        "poll_interval_s",
    }
)
# Options that select replay data; a hardware run must never read them.
_EMULATION_ONLY: Final = frozenset({"replay_dir", "replay_seed"})


@dataclass(frozen=True)
class LabOneQBackendOptions:
    """Settings of the ``laboneq`` backend, read from the session's ``backend_options``.

    Attributes:
        mode: ``hardware`` or ``emulation``; required, never defaulted.
        device_setup: The native LabOne Q device setup descriptor (YAML): a path or an
            inline mapping.
        qpu: The QPU serialized with ``laboneq.serializers.save`` (JSON): a path or an
            inline mapping. It holds the quantum elements, their logical signals, and their
            baseline calibration parameters.
        server_host: LabOne Data Server host. Required in ``hardware`` mode.
        server_port: LabOne Data Server port.
        setup_name: Name the device setup gets in LabOne Q and in the setup lock.
        qubit_map: QDash qid to quantum element UID. An unmapped numeric qid ``"N"`` becomes
            ``"qN"``, and a qid that already is a UID passes through.
        replay_dir: ``emulation`` only: recorded acquisitions to analyze instead of the
            synthetic response; a missing recording is an error, never a fallback.
        replay_seed: ``emulation`` only: seed of the synthetic response's noise.
        export_dir: Where accepted parameters are exported as versioned serialized QPUs.
            Without it the backend writes nothing back.
        lock_scope: ``execution`` claims the setup for each experiment, ``session`` from
            connect to disconnect.
        lock_dir: Shared directory for the cross-process setup lock file.
        lock_timeout_s: Longest wait for the setup lock.
        connect_timeout_s: Longest wait for ``Session.connect``.
        run_timeout_s: Longest wait for one experiment to compile and run.
        poll_interval_s: Interval between lock retries.

    """

    mode: Mode
    device_setup: str | Mapping[str, Any] | None = None
    qpu: str | Mapping[str, Any] | None = None
    server_host: str | None = None
    server_port: int = DEFAULT_SERVER_PORT
    setup_name: str = "qdash_laboneq"
    qubit_map: Mapping[str, str] = field(default_factory=dict)
    replay_dir: str | None = None
    replay_seed: int = 0
    export_dir: str | None = None
    lock_scope: LockScope = "execution"
    lock_dir: str | None = None
    lock_timeout_s: float = DEFAULT_LOCK_TIMEOUT_S
    connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S
    run_timeout_s: float = DEFAULT_RUN_TIMEOUT_S
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S

    @classmethod
    def from_mapping(cls, options: Mapping[str, Any]) -> LabOneQBackendOptions:
        """Validate ``backend_options`` and return the options they set.

        Raises:
            LabOneQConfigError: If an option is unknown, missing, has the wrong type or value,
                or does not belong to the selected mode.

        """
        unknown = set(options) - _OPTION_KEYS
        if unknown:
            raise LabOneQConfigError(
                f"Unknown laboneq backend_options: {', '.join(sorted(unknown))}; "
                f"supported: {', '.join(sorted(_OPTION_KEYS))}"
            )
        mode = options.get("mode")
        if mode not in MODES:
            raise LabOneQConfigError(
                "backend_options.mode must be set explicitly to 'hardware' or 'emulation', "
                f"got {mode!r}"
            )
        if mode == "hardware":
            misplaced = sorted(_EMULATION_ONLY & set(options))
            if misplaced:
                raise LabOneQConfigError(
                    f"backend_options {', '.join(misplaced)} select replay data and are "
                    "refused in hardware mode, which only reports measured data"
                )
        lock_scope = options.get("lock_scope", "execution")
        if lock_scope not in LOCK_SCOPES:
            raise LabOneQConfigError(
                f"backend_options.lock_scope must be one of {sorted(LOCK_SCOPES)}, "
                f"got {lock_scope!r}"
            )
        setup_name = _optional_str(options, "setup_name") or "qdash_laboneq"
        if not _SETUP_NAME.fullmatch(setup_name):
            raise LabOneQConfigError(
                f"backend_options.setup_name must be an identifier, got {setup_name!r}"
            )
        parsed = cls(
            mode="hardware" if mode == "hardware" else "emulation",
            device_setup=_document_source(options, "device_setup"),
            qpu=_document_source(options, "qpu"),
            server_host=_optional_str(options, "server_host"),
            server_port=_port(options),
            setup_name=setup_name,
            qubit_map=_qubit_map(options),
            replay_dir=_optional_str(options, "replay_dir"),
            replay_seed=_seed(options),
            export_dir=_optional_str(options, "export_dir"),
            lock_scope="session" if lock_scope == "session" else "execution",
            lock_dir=_optional_str(options, "lock_dir"),
            lock_timeout_s=_seconds(options, "lock_timeout_s", DEFAULT_LOCK_TIMEOUT_S),
            connect_timeout_s=_seconds(options, "connect_timeout_s", DEFAULT_CONNECT_TIMEOUT_S),
            run_timeout_s=_seconds(options, "run_timeout_s", DEFAULT_RUN_TIMEOUT_S),
            poll_interval_s=_seconds(options, "poll_interval_s", DEFAULT_POLL_INTERVAL_S),
        )
        if parsed.mode == "hardware" and parsed.server_host is None:
            raise LabOneQConfigError(
                "backend_options.server_host must name the LabOne Data Server in hardware mode"
            )
        return parsed

    @property
    def is_emulation(self) -> bool:
        """Whether the backend emulates the instruments and analyzes replay data."""
        return self.mode == "emulation"

    @property
    def bound_server_host(self) -> str:
        """The Data Server host the descriptor is bound to: the emulator's placeholder there."""
        return self.server_host or EMULATION_SERVER_HOST

    @property
    def setup_key(self) -> str:
        """Name the setup in diagnostics and provenance; the locks use :meth:`lock_keys`."""
        if self.is_emulation:
            return f"emulation/{self.setup_name}"
        return f"{normalize_host(self.bound_server_host)}:{self.server_port}/{self.setup_name}"

    def lock_keys(self, device_addresses: Iterable[str]) -> tuple[str, ...]:
        """Return the lock keys of the physical resources a session on this setup drives.

        In hardware mode that is the Data Server, by normalized ``host:port``, and every
        instrument of the descriptor, by normalized serial, each its own key. Two setups that
        share the Data Server or any one instrument therefore wait for each other, whatever
        their ``setup_name`` or the spelling of the host. Emulation touches no instrument, so
        its only key is ``emulation/<setup_name>`` and it never blocks a hardware run.
        """
        if self.is_emulation:
            return (f"emulation/{self.setup_name}",)
        keys = {f"dataserver/{normalize_host(self.bound_server_host)}:{self.server_port}"}
        keys.update(f"device/{normalize_device(address)}" for address in device_addresses)
        return tuple(sorted(keys))


def normalize_host(host: str) -> str:
    """Return ``host`` as one spelling: lowercase, without a trailing dot, IPs compressed."""
    name = host.strip().lower().rstrip(".")
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    try:
        return ipaddress.ip_address(name).compressed
    except ValueError:
        return name


def normalize_device(address: str) -> str:
    """Return a device serial as one spelling, such as ``dev12001``."""
    return address.strip().lower()


def _optional_str(options: Mapping[str, Any], key: str) -> str | None:
    value = options.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise LabOneQConfigError(f"backend_options.{key} must be a non-empty string")
    return value


def _port(options: Mapping[str, Any]) -> int:
    value = options.get("server_port", DEFAULT_SERVER_PORT)
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 65536:
        raise LabOneQConfigError(
            f"backend_options.server_port must be an integer port number, got {value!r}"
        )
    return value


def _seed(options: Mapping[str, Any]) -> int:
    value = options.get("replay_seed", 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LabOneQConfigError(
            f"backend_options.replay_seed must be a non-negative integer, got {value!r}"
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
        raise LabOneQConfigError(f"backend_options.{key} must be a positive number of seconds")
    return float(value)


def _document_source(options: Mapping[str, Any], key: str) -> str | Mapping[str, Any] | None:
    value = options.get(key)
    if value is None or isinstance(value, Mapping):
        return value
    if isinstance(value, str) and value.strip():
        return value
    raise LabOneQConfigError(f"backend_options.{key} must be a path or a mapping, got {value!r}")


def _qubit_map(options: Mapping[str, Any]) -> dict[str, str]:
    raw = options.get("qubit_map", {})
    if not isinstance(raw, Mapping):
        raise LabOneQConfigError("backend_options.qubit_map must map qids to quantum element UIDs")
    qubit_map: dict[str, str] = {}
    for qid, uid in raw.items():
        if not isinstance(uid, str) or not uid.strip():
            raise LabOneQConfigError(
                f"backend_options.qubit_map[{qid!r}] must be a quantum element UID, got {uid!r}"
            )
        qubit_map[str(qid)] = uid
    return qubit_map
