from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol

from qdash.common.config.plugins import get_backend_options
from qdash.plugin_sdk import (
    BackendSessionConfig,
    BaseBackend,
    ExecutionConfigProtocol,
    TaskTypes,
)
from qdash.workflow.backends.adapters import to_execution_config_view
from qdash.workflow.backends.calibration_data import MongoCalibrationDataProvider
from qdash.workflow.backends.registry import build_backend

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping


class BackendExecutionConfig(ExecutionConfigProtocol, Protocol):
    """What :func:`create_backend_for_execution` reads of an execution's configuration: the
    fields a backend sees of it, and those its session is built from."""

    @property
    def backend_name(self) -> str: ...

    @property
    def qids(self) -> list[str]: ...

    @property
    def muxes(self) -> list[int] | None: ...

    @property
    def configuration_mode(self) -> str | None: ...

    @property
    def backend_options(self) -> Mapping[str, Any]: ...

    @property
    def default_run_parameters(self) -> Mapping[str, Any]: ...

    @property
    def mux_mapping(self) -> "MuxMapping | None": ...


def create_backend_for_execution(
    config: BackendExecutionConfig, task_manager_id: str
) -> BaseBackend:
    """Build the session backend for a calibration execution without connecting it.

    The backend's ``prepare_for_execution`` hook runs before the caller
    connects; Qubex uses it to validate the MUX layout and save the calibration
    note, because connecting loads parameter overrides from that note.

    When the execution names a project and a chip, the backend reads their stored
    calibration through ``get_qubit_calibration_data`` and
    ``get_coupling_calibration_data`` from ``prepare_for_execution`` on.
    """
    # create_backend merges the plugins.yaml options under the run's own, once.
    session_config = _base_session_config(config)
    backend_options = _execution_backend_options(config)
    if backend_options:
        session_config["backend_options"] = backend_options
    backend = create_backend(
        backend=config.backend_name,
        config=session_config,
        mux_mapping=config.mux_mapping,
    )

    # An empty project id is as unset as None: no provider can be scoped to it.
    if bool(config.project_id) and config.chip_id:
        backend.bind_calibration_data_provider(
            MongoCalibrationDataProvider(project_id=config.project_id, chip_id=config.chip_id)
        )
    # The backend sees the ExecutionConfigProtocol fields, never the rest of the config.
    backend.prepare_for_execution(to_execution_config_view(config), task_manager_id)
    return backend


def _base_session_config(config: BackendExecutionConfig) -> BackendSessionConfig:
    """The session config of an execution, without ``backend_options``.

    Per-execution files such as a calibration note are the backend's to derive in
    ``prepare_for_execution``.
    """
    task_type = TaskTypes.COUPLING if any("-" in qid for qid in config.qids) else TaskTypes.QUBIT

    session_config: BackendSessionConfig = {
        "task_type": task_type,
        "username": config.username,
        "qids": config.qids,
        "chip_id": config.chip_id,
        "project_id": config.project_id,
    }
    if config.default_run_parameters:
        session_config["default_run_parameters"] = dict(config.default_run_parameters)
    return session_config


def _execution_backend_options(config: BackendExecutionConfig) -> dict[str, Any]:
    """The run's ``backend_options`` with its own ``muxes`` and ``configuration_mode`` on top."""
    options = dict(config.backend_options)
    if config.muxes is not None:
        options["muxes"] = config.muxes
    if config.configuration_mode is not None:
        options["configuration_mode"] = config.configuration_mode
    return options


def merge_backend_options(backend: str, options: Mapping[str, Any] | None) -> dict[str, Any]:
    """Merge ``options`` over the backend's deployment-level ``plugins.yaml`` options.

    Top-level keys in ``options`` win. The result is a new dict, so neither
    ``options`` nor the cached configuration is mutated.
    """
    return {**get_backend_options(backend), **(options or {})}


def create_backend(
    backend: str, config: Mapping[str, Any], *, mux_mapping: "MuxMapping | None" = None
) -> BaseBackend:
    """Create the backend registered as ``backend``.

    ``backend`` names a backend from :mod:`qdash.workflow.backends.registry`.
    ``mux_mapping`` is the chip's MUX membership, passed to backends that
    declare a ``mux_mapping`` parameter. A backend may reject a mapping it cannot
    drive before it touches hardware, as the Qubex plugin's backend does.

    The backend's ``options`` from ``config/app/plugins.yaml`` become defaults
    for ``config["backend_options"]``; the key is omitted when both are empty.
    ``config`` itself is never mutated.
    """
    session_config = dict(config)
    backend_options = merge_backend_options(backend, session_config.pop("backend_options", None))
    if backend_options:
        session_config["backend_options"] = backend_options
    return build_backend(backend, session_config, mux_mapping=mux_mapping)
