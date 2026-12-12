"""QDash backend that runs Tergite Tuner calibration nodes in its dummy measurement mode.

The backend is database-only: chips live in MongoDB, and there is no configuration
repository or wiring file. ``tergite_tuner`` is imported only when
:meth:`TergiteEmulatorBackend.connect` opens a session, so QDash can import and inspect this
module, and the API can list its tasks, on Python versions tergite-tuner does not support.

The session behind the backend is pluggable: :class:`TergiteEmulatorBackend` takes an optional
``session_factory``, and the default one,
``qdash_tergite_emulator.backend.runtime.open_tergite_session``, calls
``tergite_tuner.run_node`` in ``MeasurementMode.dummy``. Tests substitute an in-memory double.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib import metadata
from typing import TYPE_CHECKING, Any, ClassVar, Final, Protocol

from typing_extensions import override

from qdash.plugin_sdk import BaseBackend
from qdash_tergite_emulator.units import to_tergite_state

if TYPE_CHECKING:
    import numpy as np

DUMMY_CLUSTER_MODE: Final = "dummy"
MISSING_TERGITE_MESSAGE: Final = (
    "The tergite_emulator backend needs tergite-tuner>=2026.10,<2027, which requires "
    "Python >=3.13,<3.14. Install the plugin with its backend extra, "
    "`uv pip install -e 'plugins/qdash-tergite-emulator[backend]'`, into a Python 3.13 "
    "environment. QDash itself requires Python <3.13; see the plugin README."
)

# Tergite sorts a node's elements by the number after the first character, so a qubit is
# always named ``q`` followed by digits.
_TERGITE_QUBIT: Final = re.compile(r"q\d+")
_OPTION_KEYS: Final = frozenset(
    {
        "cluster_mode",
        "device_config",
        "cluster_config",
        "node_config",
        "qubit_map",
        "save_plot",
        "keep_data_files",
        "data_dir",
    }
)


@dataclass(frozen=True)
class NodeExecutionOutput:
    """What one Tergite node run returns for one qubit.

    Attributes:
        node_name: The Tergite node, such as ``resonator_spectroscopy``.
        target: The Tergite qubit, such as ``q00``.
        transmon_result: The qubit's device state after the run, flattened to colon-separated
            Tergite paths (``clock_freqs:readout``) in Tergite units.
        calibration_status: ``calibrated`` or ``not_calibrated`` as the node recorded it, or
            ``None`` when it recorded nothing.
        coords: Each sweep's values, by sweep name without the qubit suffix, in Tergite units.
        dims: The sweep names in the order of the axes of ``s21``.
        s21: The complex S21 the node analysed, one axis per entry of ``dims``.
        figure_png: Tergite's own analysis plot, or ``None`` when plots are not saved.

    """

    node_name: str
    target: str
    transmon_result: Mapping[str, Any]
    calibration_status: str | None
    coords: Mapping[str, np.ndarray]
    dims: tuple[str, ...]
    s21: np.ndarray
    figure_png: bytes | None = None


class TergiteSession(Protocol):
    """A live Tergite Tuner context that runs one calibration node at a time."""

    def apply_parameters(self, target: str, state: Mapping[str, float]) -> None:
        """Replace the device state QDash supplies for ``target``.

        ``state`` maps Tergite transmon paths (``clock_freqs:readout``) to values in
        Tergite units.
        """
        ...

    def run_node(self, node_name: str, target: str) -> NodeExecutionOutput:
        """Run Tergite node ``node_name`` on qubit ``target``."""
        ...

    def version(self) -> str:
        """Version string of the software stack behind the session."""
        ...

    def close(self) -> None:
        """Release the session and any temporary files it owns."""
        ...


@dataclass(frozen=True)
class TergiteEmulatorOptions:
    """Settings of a Tergite session.

    They come from ``backend_options`` of the session config, where QDash merges the
    ``options`` under the backend's entry in ``config/app/plugins.yaml`` with a run's own
    ``backend_options``, which override them key by key.

    Attributes:
        cluster_mode: Tergite measurement mode; only ``dummy`` is supported.
        device_config: Tergite ``device_config.toml``; generated for the run's qubit if unset.
        cluster_config: quantify-scheduler hardware compilation config (JSON); generated for
            the run's qubit if unset.
        node_config: Tergite ``node_config.toml``; built-in defaults if unset.
        qubit_map: QDash qid to Tergite qubit name. Unmapped numeric qids become ``q`` plus
            two digits (``"6"`` is ``q06``), and ``qNN`` qids pass through.
        save_plot: Keep Tergite's analysis plot as each task's PNG figure.
        keep_data_files: Keep Tergite's run folders (datasets, plots, logs) after each run.
        data_dir: Folder for Tergite's run folders; a temporary folder if unset.

    """

    cluster_mode: str = DUMMY_CLUSTER_MODE
    device_config: str | None = None
    cluster_config: str | None = None
    node_config: str | None = None
    qubit_map: Mapping[str, str] = field(default_factory=dict)
    save_plot: bool = True
    keep_data_files: bool = False
    data_dir: str | None = None

    @classmethod
    def from_mapping(cls, options: Mapping[str, Any]) -> TergiteEmulatorOptions:
        """Validate ``backend_options`` and return the options they set.

        Raises:
            ValueError: If an option is unknown or has the wrong type or value.

        """
        unknown = set(options) - _OPTION_KEYS
        if unknown:
            raise ValueError(
                f"Unknown tergite_emulator backend_options: {', '.join(sorted(unknown))}; "
                f"supported: {', '.join(sorted(_OPTION_KEYS))}"
            )
        cluster_mode = options.get("cluster_mode", DUMMY_CLUSTER_MODE)
        if cluster_mode != DUMMY_CLUSTER_MODE:
            raise ValueError(
                f"backend_options.cluster_mode must be {DUMMY_CLUSTER_MODE!r}, got "
                f"{cluster_mode!r}; the tergite_emulator backend never drives real hardware"
            )
        try:
            entries = list(options.get("qubit_map", {}).items())
        except AttributeError as e:
            raise ValueError(
                "backend_options.qubit_map must map qids to Tergite qubit names"
            ) from e
        qubit_map: dict[str, str] = {}
        for qid, name in entries:
            if not isinstance(name, str) or not _TERGITE_QUBIT.fullmatch(name):
                raise ValueError(
                    f"backend_options.qubit_map[{qid!r}] must be a Tergite qubit name such as "
                    f"'q00', got {name!r}"
                )
            qubit_map[str(qid)] = name
        return cls(
            cluster_mode=DUMMY_CLUSTER_MODE,
            device_config=_optional_str(options, "device_config"),
            cluster_config=_optional_str(options, "cluster_config"),
            node_config=_optional_str(options, "node_config"),
            qubit_map=qubit_map,
            save_plot=_bool(options, "save_plot", default=True),
            keep_data_files=_bool(options, "keep_data_files", default=False),
            data_dir=_optional_str(options, "data_dir"),
        )


def _optional_str(options: Mapping[str, Any], key: str) -> str | None:
    value = options.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"backend_options.{key} must be a non-empty string")
    return value


def _bool(options: Mapping[str, Any], key: str, *, default: bool) -> bool:
    value = options.get(key, default)
    # Identity checks keep 0, 1, and "true" from passing as flags.
    if value is True or value is False:
        return value
    raise ValueError(f"backend_options.{key} must be true or false, got {value!r}")


SessionFactory = Callable[[TergiteEmulatorOptions], TergiteSession]

PROCESS_LOCK: Final = threading.RLock()
"""Serializes every Tergite call in the process, across backend instances.

Each run opens QCoDeS instruments under process-global names (the dummy cluster and the
``lab_ic`` instrument coordinator) and changes the working directory, so no two runs in one
process may overlap, whichever backend instance starts them.
"""


def _default_session_factory(options: TergiteEmulatorOptions) -> TergiteSession:
    try:
        from qdash_tergite_emulator.backend.runtime import open_tergite_session
    except ImportError as e:
        raise ImportError(MISSING_TERGITE_MESSAGE) from e
    return open_tergite_session(options)


class TergiteEmulatorBackend(BaseBackend):
    """Run Tergite Tuner nodes for QDash tasks of the ``tergite_emulator`` backend."""

    name: str = "tergite_emulator"
    # Each qubit is calibrated on its own; there is no MUX layout to enforce.
    requires_mux_mapping: ClassVar[bool] = False

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self._config: dict[str, Any] = dict(config)
        self.options = TergiteEmulatorOptions.from_mapping(
            self._config.get("backend_options") or {}
        )
        self._session_factory = session_factory or _default_session_factory
        self._session: TergiteSession | None = None

    @property
    def config(self) -> Mapping[str, Any]:
        """The session config this backend was created with."""
        return self._config

    @override
    def connect(self) -> None:
        with PROCESS_LOCK:
            if self._session is None:
                self._session = self._session_factory(self.options)

    @override
    def disconnect(self) -> None:
        with PROCESS_LOCK:
            session, self._session = self._session, None
            if session is not None:
                session.close()

    @property
    @override
    def is_connected(self) -> bool:
        return self._session is not None

    @override
    def version(self) -> str:
        session = self._session
        if session is not None:
            return session.version()
        try:
            return f"tergite-tuner {metadata.version('tergite-tuner')}"
        except metadata.PackageNotFoundError:
            return "tergite-tuner (not installed)"

    @override
    def get_instance(self) -> TergiteSession:
        """Return the live session, connecting first when needed."""
        with PROCESS_LOCK:
            self.connect()
            if self._session is None:
                raise RuntimeError("Tergite session failed to open")
            return self._session

    def resolve_qubit(self, qid: str) -> str:
        """Return the Tergite qubit name for QDash ``qid``.

        Raises:
            ValueError: If ``qid`` is not mapped, numeric, or already a Tergite name.

        """
        mapped = self.options.qubit_map.get(qid)
        if mapped is not None:
            return mapped
        if qid.isdigit():
            return f"q{int(qid):02d}"
        if _TERGITE_QUBIT.fullmatch(qid):
            return qid
        raise ValueError(
            f"qid {qid!r} has no Tergite qubit name; add it to backend_options.qubit_map"
        )

    def apply_parameters(self, qid: str, parameters: Mapping[str, float]) -> None:
        """Supply QDash-resolved values (QDash units) as the device state of qubit ``qid``.

        The values replace what an earlier task supplied for the qubit, so a node sees only the
        inputs its own task resolved from the QDash database.

        Raises:
            ValueError: If a parameter has no Tergite counterpart or is not finite.
            TypeError: If a value is a bool or not a number.

        """
        state = to_tergite_state(parameters)
        target = self.resolve_qubit(qid)
        with PROCESS_LOCK:
            self.get_instance().apply_parameters(target, state)

    def check_parameters(self, qid: str, parameters: Mapping[str, float]) -> None:
        """Check that QDash ``parameters`` can be supplied for ``qid``, without applying them.

        Raises:
            ValueError: If a parameter has no Tergite counterpart or is not finite, or ``qid``
                has no Tergite qubit name.
            TypeError: If a value is a bool or not a number.

        """
        to_tergite_state(parameters)
        self.resolve_qubit(qid)

    def run_node(
        self, node_name: str, qid: str, parameters: Mapping[str, float] | None = None
    ) -> NodeExecutionOutput:
        """Run Tergite node ``node_name`` on QDash qubit ``qid``.

        With ``parameters`` (QDash names and units), they replace the qubit's device state and
        the node runs under the same lock acquisition, so a concurrent task on the same qubit
        cannot swap in its own values in between. Without them, the node runs on the state
        :meth:`apply_parameters` last supplied.

        Raises:
            ValueError: If a parameter has no Tergite counterpart or is not finite.
            TypeError: If a value is a bool or not a number.

        """
        state = None if parameters is None else to_tergite_state(parameters)
        target = self.resolve_qubit(qid)
        with PROCESS_LOCK:
            session = self.get_instance()
            if state is not None:
                session.apply_parameters(target, state)
            return session.run_node(node_name, target)

    def calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Return the stored calibration parameters of ``qid``, keyed by parameter name.

        QDash binds the reader of the execution's project and chip; without one, such as
        outside an execution, there is no stored data.
        """
        return self.get_qubit_calibration_data(qid)
