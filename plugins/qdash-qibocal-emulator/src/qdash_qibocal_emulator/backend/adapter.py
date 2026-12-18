"""QDash backend that runs Qibocal protocols on a Qibolab platform, by default an emulator.

The backend is database-only: chips live in MongoDB, there is no ``qubex-config``
tree, wiring file, or configuration repository. Qibocal and Qibolab are imported only
when :meth:`QibocalEmulatorBackend.connect` opens a session, so QDash can import and inspect
this module, and the API can list its tasks, without either package installed.

The session behind the backend is pluggable: :class:`QibocalEmulatorBackend` takes an optional
``session_factory``, and the default one,
``qdash_qibocal_emulator.backend.runtime.open_executor_session``, drives a Qibocal
``Executor``. Tests substitute an in-memory emulator double.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from importlib import metadata
from typing import Any, Final, Protocol

from typing_extensions import override

from qdash.plugin_sdk import BaseBackend
from qdash_qibocal_emulator.units import to_qibolab_parameters

DEFAULT_PLATFORM: Final = "emulator"
DEFAULT_NSHOTS: Final = 1024
MISSING_QIBOCAL_MESSAGE: Final = (
    "The qibocal_emulator backend needs qibocal and qibolab. Install the plugin with its "
    "backend extra into the worker environment: "
    "`uv pip install -e 'plugins/qdash-qibocal-emulator[backend]'`."
)

QubitTarget = int | str
_OPTION_KEYS: Final = frozenset({"platform", "runcard", "nshots", "relaxation_time", "qubit_map"})


@dataclass(frozen=True)
class ProtocolOutput:
    """What one Qibocal protocol run returns: its fit results and acquired data.

    ``results`` and ``data`` are the Qibocal ``Results`` and ``Data`` objects (or any
    object with the same attributes); tasks read them by attribute and qubit key.
    ``targets`` are the Qibolab qubits the protocol ran on, which
    :meth:`QibocalEmulatorBackend.run_protocol` records so a task can export the acquired
    data of its own qubit as raw data.
    """

    results: Any
    data: Any
    targets: tuple[QubitTarget, ...] = ()


class QibocalSession(Protocol):
    """A live connection to a Qibolab platform that runs Qibocal protocols."""

    def apply_parameters(self, target: QubitTarget, parameters: Mapping[str, float]) -> None:
        """Set platform parameters of one qubit; values are QDash names in Qibolab units."""
        ...

    def run_protocol(
        self, protocol_name: str, targets: list[QubitTarget], parameters: Mapping[str, Any]
    ) -> ProtocolOutput:
        """Run the Qibocal protocol ``protocol_name`` on ``targets``."""
        ...

    def version(self) -> str:
        """Version string of the software stack behind the session."""
        ...

    def close(self) -> None:
        """Release the platform."""
        ...


@dataclass(frozen=True)
class QibocalEmulatorOptions:
    """Settings of a Qibocal session.

    They come from ``backend_options`` of the session config, where QDash merges the
    ``options`` under the backend's entry in ``config/app/plugins.yaml`` with a run's own
    ``backend_options``, which override them key by key.

    Attributes:
        platform: Qibolab platform name (``emulator`` by default). Qibolab looks it up
            in ``runcard`` and ``$QIBOLAB_PLATFORMS``; ``dummy`` is built in.
        runcard: Directory holding Qibolab platform folders, searched before
            ``$QIBOLAB_PLATFORMS``.
        nshots: Default shots per protocol when a task does not set them.
        relaxation_time: Default wait between shots in ns; ``None`` keeps the platform's.
        qubit_map: QDash qid to Qibolab qubit name; unmapped numeric qids become ints.

    """

    platform: str = DEFAULT_PLATFORM
    runcard: str | None = None
    nshots: int = DEFAULT_NSHOTS
    relaxation_time: int | None = None
    qubit_map: Mapping[str, QubitTarget] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, options: Mapping[str, Any]) -> QibocalEmulatorOptions:
        """Validate ``backend_options`` and return the options they set.

        Raises:
            ValueError: If an option is unknown or has the wrong type or range.

        """
        unknown = set(options) - _OPTION_KEYS
        if unknown:
            raise ValueError(
                f"Unknown qibocal_emulator backend_options: {', '.join(sorted(unknown))}; "
                f"supported: {', '.join(sorted(_OPTION_KEYS))}"
            )
        platform = options.get("platform", DEFAULT_PLATFORM)
        if not isinstance(platform, str) or not platform.strip():
            raise ValueError("backend_options.platform must be a non-empty string")
        runcard = _optional_str(options, "runcard")
        nshots = _positive_int(options.get("nshots", DEFAULT_NSHOTS), "nshots")
        relaxation = options.get("relaxation_time")
        relaxation_time = (
            None if relaxation is None else _positive_int(relaxation, "relaxation_time")
        )
        raw_map = options.get("qubit_map", {})
        if not isinstance(raw_map, Mapping) or not all(
            isinstance(value, (int, str)) and not isinstance(value, bool)
            for value in raw_map.values()
        ):
            raise ValueError("backend_options.qubit_map must map qids to qubit names or ints")
        return cls(
            platform=platform.strip(),
            runcard=runcard,
            nshots=nshots,
            relaxation_time=relaxation_time,
            qubit_map={str(qid): target for qid, target in raw_map.items()},
        )


def _optional_str(options: Mapping[str, Any], key: str) -> str | None:
    value = options.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"backend_options.{key} must be a non-empty string")
    return value


def _positive_int(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"backend_options.{key} must be a positive integer, got {value!r}")
    return value


SessionFactory = Callable[[QibocalEmulatorOptions], QibocalSession]


def _default_session_factory(options: QibocalEmulatorOptions) -> QibocalSession:
    try:
        from qdash_qibocal_emulator.backend.runtime import open_executor_session

        return open_executor_session(options)
    except ImportError as e:
        raise ImportError(MISSING_QIBOCAL_MESSAGE) from e


class QibocalEmulatorBackend(BaseBackend):
    """Run Qibocal protocols for QDash tasks of the ``qibocal_emulator`` backend."""

    name: str = "qibocal_emulator"
    # A standalone plugin pins the contract it was built against as a literal.

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self._config: dict[str, Any] = dict(config)
        self.options = QibocalEmulatorOptions.from_mapping(
            self._config.get("backend_options") or {}
        )
        self._session_factory = session_factory or _default_session_factory
        self._session: QibocalSession | None = None

    @property
    def config(self) -> Mapping[str, Any]:
        """The session config this backend was created with."""
        return self._config

    @override
    def connect(self) -> None:
        if self._session is None:
            self._session = self._session_factory(self.options)

    @override
    def disconnect(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            session.close()

    @property
    @override
    def is_connected(self) -> bool:
        return self._session is not None

    @override
    def version(self) -> str:
        if self._session is not None:
            return self._session.version()
        try:
            return f"qibocal {metadata.version('qibocal')}"
        except metadata.PackageNotFoundError:
            return "qibocal (not installed)"

    @override
    def get_instance(self) -> QibocalSession:
        """Return the live session, connecting first when needed."""
        self.connect()
        if self._session is None:
            raise RuntimeError("Qibocal session failed to open")
        return self._session

    def target(self, qid: str) -> QubitTarget:
        """Return the Qibolab qubit name for QDash ``qid``."""
        mapped = self.options.qubit_map.get(qid)
        if mapped is not None:
            return mapped
        return int(qid) if qid.isdigit() else qid

    def apply_qubit_parameters(self, qid: str, parameters: Mapping[str, float]) -> None:
        """Set QDash-resolved values (QDash units) on the platform's qubit ``qid``.

        Raises:
            ValueError: If a parameter has no Qibolab counterpart or is not finite.
            TypeError: If a value is not a number.

        """
        if not parameters:
            return
        converted = to_qibolab_parameters(parameters)
        self.get_instance().apply_parameters(self.target(qid), converted)

    def run_protocol(
        self, protocol_name: str, targets: list[str], parameters: Mapping[str, Any]
    ) -> ProtocolOutput:
        """Run Qibocal ``protocol_name`` on QDash qids ``targets``.

        ``parameters`` are the protocol's own parameters in Qibocal units; the session
        defaults ``nshots`` and ``relaxation_time`` fill in the ones a task leaves out.
        """
        merged: dict[str, Any] = {"nshots": self.options.nshots}
        if self.options.relaxation_time is not None:
            merged["relaxation_time"] = self.options.relaxation_time
        merged.update({key: value for key, value in parameters.items() if value is not None})
        qubits = [self.target(qid) for qid in targets]
        output = self.get_instance().run_protocol(protocol_name, qubits, merged)
        return replace(output, targets=tuple(qubits))

    def calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Return the stored calibration parameters of ``qid``, keyed by parameter name.

        QDash binds the reader of the execution's project and chip; without one, such as
        outside an execution, there is no stored data.
        """
        return self.get_qubit_calibration_data(qid)
