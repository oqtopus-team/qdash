"""QDash backend that runs Qibocal protocols on a Qibolab platform, by default an emulator.

The backend is database-only: chips live in MongoDB, there is no ``qubex-config``
tree, wiring file, or configuration repository. Qibocal and Qibolab are imported only
when :meth:`QibocalBackend.connect` opens a session, so QDash can import and inspect
this module, and the API can list its tasks, without either package installed.

The session behind the backend is pluggable: :class:`QibocalBackend` takes an optional
``session_factory``, and the default one, ``qdash_qibocal.runtime.open_executor_session``,
drives a Qibocal ``Executor``. Tests substitute an in-memory emulator double.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib import metadata
from typing import Any, ClassVar, Final, Protocol

from typing_extensions import override

from qdash.common.config.loader import ConfigLoader
from qdash.workflow.backends.base import BaseBackend
from qdash_qibocal.units import to_qibolab_parameters

DEFAULT_PLATFORM: Final = "emulator"
DEFAULT_NSHOTS: Final = 1024
MISSING_QIBOCAL_MESSAGE: Final = (
    "The qibocal backend needs qibocal and qibolab. Install the experimental plugin with "
    "`uv pip install -e experimental/qdash-qibocal` into the worker environment."
)

QubitTarget = int | str
_OPTION_KEYS: Final = frozenset({"platform", "runcard", "nshots", "relaxation_time", "qubit_map"})


@dataclass(frozen=True)
class ProtocolOutput:
    """What one Qibocal protocol run returns: its fit results and acquired data.

    ``results`` and ``data`` are the Qibocal ``Results`` and ``Data`` objects (or any
    object with the same attributes); tasks read them by attribute and qubit key.
    """

    results: Any
    data: Any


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
class QibocalOptions:
    """Settings of a Qibocal session.

    They come from ``options`` under the backend's entry in ``config/app/backend.yaml``,
    overridden key by key by ``backend_options`` of the calibration session config.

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
    def from_mapping(cls, options: Mapping[str, Any]) -> QibocalOptions:
        """Validate ``backend_options`` and return the options they set.

        Raises:
            ValueError: If an option is unknown or has the wrong type or range.

        """
        unknown = set(options) - _OPTION_KEYS
        if unknown:
            raise ValueError(
                f"Unknown qibocal backend_options: {', '.join(sorted(unknown))}; "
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


def deployment_options(backend: str) -> Mapping[str, Any]:
    """Return the ``options`` mapping of ``backend``'s entry in ``config/app/backend.yaml``.

    QDash's own backend schema ignores the key, so the plugin reads the raw file.

    Raises:
        TypeError: If the entry's ``options`` is not a mapping.

    """
    backends = ConfigLoader.load_backend().get("backends") or {}
    entry = backends.get(backend) if isinstance(backends, Mapping) else None
    options = entry.get("options") if isinstance(entry, Mapping) else None
    if options is None:
        return {}
    if not isinstance(options, Mapping):
        raise TypeError(f"backend.yaml backends.{backend}.options must be a mapping")
    return options


SessionFactory = Callable[[QibocalOptions], QibocalSession]
CalibrationLoader = Callable[[str], Mapping[str, Any]]


def _default_session_factory(options: QibocalOptions) -> QibocalSession:
    try:
        from qdash_qibocal.runtime import open_executor_session

        return open_executor_session(options)
    except ImportError as e:
        raise ImportError(MISSING_QIBOCAL_MESSAGE) from e


class QibocalBackend(BaseBackend):
    """Run Qibocal protocols for QDash tasks of the ``qibocal`` backend."""

    name: str = "qibocal"
    # Each qubit is calibrated on its own; there is no MUX layout to enforce.
    requires_mux_mapping: ClassVar[bool] = False

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        session_factory: SessionFactory | None = None,
        calibration_loader: CalibrationLoader | None = None,
    ) -> None:
        self._config: dict[str, Any] = dict(config)
        # A run's backend_options override the deployment's backend.yaml options.
        self.options = QibocalOptions.from_mapping(
            {**deployment_options(self.name), **(self._config.get("backend_options") or {})}
        )
        self._session_factory = session_factory or _default_session_factory
        self._calibration_loader = calibration_loader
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
        return self.get_instance().run_protocol(
            protocol_name, [self.target(qid) for qid in targets], merged
        )

    def calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Return the stored calibration parameters of ``qid``, keyed by parameter name.

        Without an injected loader, the qubit document of the session's project and chip
        is read; a session without both returns no data.
        """
        if self._calibration_loader is not None:
            return self._calibration_loader(qid)
        project_id = self._config.get("project_id")
        chip_id = self._config.get("chip_id")
        if not project_id or not chip_id:
            return {}
        from qdash.repository.qubit import MongoQubitCalibrationRepository

        return MongoQubitCalibrationRepository().get_calibration_data(
            project_id=project_id, chip_id=chip_id, qid=qid
        )


def finite_or_none(value: Any) -> float | None:
    """Return ``value`` as a float when it is a finite number, else ``None``."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None
