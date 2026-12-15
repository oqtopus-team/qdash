import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from qdash.common.config.plugins import get_backend_options
from qdash.plugin_sdk import BackendSessionConfig, BaseBackend, RunParameterModel, TaskTypes
from qdash.plugin_sdk.calibration import DEFAULT_READOUT_DURATION
from qdash.workflow.backends.adapters import to_execution_config_view
from qdash.workflow.backends.calibration_data import MongoCalibrationDataProvider
from qdash.workflow.backends.registry import build_backend

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping
    from qdash.workflow.engine.config import CalibConfig


def create_backend_for_execution(config: "CalibConfig", task_manager_id: str) -> BaseBackend:
    """Build the session backend for a calibration execution without connecting it.

    The backend's ``prepare_for_execution`` hook runs before the caller
    connects; Qubex uses it to validate the MUX layout and save the calibration
    note, because connecting loads parameter overrides from that note.

    When the execution names a project and a chip, the backend reads their stored
    calibration through ``get_qubit_calibration_data`` and
    ``get_coupling_calibration_data`` from ``prepare_for_execution`` on.
    """
    # create_backend merges the plugins.yaml options under the run's own, once.
    session_config = _base_session_config(config, task_manager_id)
    if config.backend_options:
        session_config["backend_options"] = dict(config.backend_options)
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
    # The backend sees the five ExecutionConfigProtocol fields, never the mutable CalibConfig.
    backend.prepare_for_execution(to_execution_config_view(config), task_manager_id)
    return backend


def build_session_config(config: "CalibConfig", task_manager_id: str) -> BackendSessionConfig:
    """Build the backend session config for a calibration execution.

    ``backend_options`` starts from the backend's deployment-level ``options``
    in ``config/app/plugins.yaml``; keys in ``config.backend_options`` override
    them. The key is omitted when the merged options are empty.
    """
    session_config = _base_session_config(config, task_manager_id)
    backend_options = merge_backend_options(config.backend_name, config.backend_options)
    if backend_options:
        session_config["backend_options"] = backend_options
    return session_config


def _base_session_config(config: "CalibConfig", task_manager_id: str) -> BackendSessionConfig:
    """The session config of an execution, without ``backend_options``."""
    note_path = f"{config.calib_data_path}/calib_note/{task_manager_id}.json"
    task_type = TaskTypes.COUPLING if any("-" in qid for qid in config.qids) else TaskTypes.QUBIT

    session_config: BackendSessionConfig = {
        "task_type": task_type,
        "username": config.username,
        "qids": config.qids,
        "note_path": note_path,
        "chip_id": config.chip_id,
        "classifier_dir": config.classifier_dir,
        "project_id": config.project_id,
        "readout_duration": _session_readout_duration(config),
    }
    if config.muxes is not None:
        session_config["muxes"] = config.muxes
    if config.configuration_mode is not None:
        session_config["configuration_mode"] = config.configuration_mode
    return session_config


def merge_backend_options(backend: str, options: Mapping[str, Any] | None) -> dict[str, Any]:
    """Merge ``options`` over the backend's deployment-level ``plugins.yaml`` options.

    Top-level keys in ``options`` win. The result is a new dict, so neither
    ``options`` nor the cached configuration is mutated.
    """
    return {**get_backend_options(backend), **(options or {})}


def _session_readout_duration(config: "CalibConfig") -> float:
    # readout_duration is session-scoped in Qubex. Every task that declares it
    # defaults to DEFAULT_READOUT_DURATION, so the session must start from the
    # same value when no shared default is given; otherwise Qubex falls back to
    # its own default (or the chip's measurement_defaults.yaml) and every such
    # task fails its session check before acquiring data.
    readout_duration = config.default_run_parameters.get("readout_duration")
    if not isinstance(readout_duration, dict) or (
        "value" not in readout_duration and "value_type" not in readout_duration
    ):
        return float(DEFAULT_READOUT_DURATION)
    value = RunParameterModel.model_validate(readout_duration).get_value()
    if value is None:
        return float(DEFAULT_READOUT_DURATION)
    numeric_value = float(value)
    if not math.isfinite(numeric_value) or numeric_value <= 0:
        raise ValueError("readout_duration must be finite and positive")
    return numeric_value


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
