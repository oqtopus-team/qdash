import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from qdash.common.config.calibration import DEFAULT_READOUT_DURATION
from qdash.datamodel.task import RunParameterModel, TaskTypes
from qdash.workflow.engine.backend.base import BackendSessionConfig, BaseBackend

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping
    from qdash.workflow.engine.backend.qubex import QubexBackend
    from qdash.workflow.engine.config import CalibConfig


def create_backend_for_execution(config: "CalibConfig", task_manager_id: str) -> BaseBackend:
    """Build the session backend for a calibration execution without connecting it.

    For Qubex, the MUX layout is validated and the calibration note is saved
    before the caller connects, because connecting loads parameter overrides
    from that note.
    """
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

    backend = create_backend(
        backend=config.backend_name,
        config=session_config,
        mux_mapping=config.mux_mapping,
    )

    if backend.name == "qubex":
        # Fail on an unsupported MUX layout before touching params files.
        cast("QubexBackend", backend).ensure_mux_mapping_compatible()
        backend.save_note(
            username=config.username,
            chip_id=config.chip_id,
            calib_dir=config.calib_data_path,
            execution_id=config.execution_id,
            task_manager_id=task_manager_id,
            project_id=config.project_id,
        )

    return backend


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
    """Return the appropriate backend based on the backend configuration.

    ``mux_mapping`` is the chip's MUX membership. The Qubex backend rejects a
    mapping it cannot drive (see ``QubexBackend.ensure_mux_mapping_compatible``);
    other backends accept any mapping and ignore it.
    """
    if backend == "qubex":
        return _load_qubex_backend(config, mux_mapping)
    if backend == "fake":
        return _load_fake_backend(config)
    raise ValueError(f"Unsupported BACKEND: {backend}. Supported backends are 'qubex' and 'fake'.")


def _load_qubex_backend(config: Mapping[str, Any], mux_mapping: "MuxMapping | None") -> BaseBackend:
    try:
        from qdash.workflow.engine.backend.qubex import QubexBackend

        return QubexBackend(config, mux_mapping=mux_mapping)
    except ImportError as e:
        msg = "QubexBackend is not available. Did you install qubex?"
        raise ImportError(msg) from e


def _load_fake_backend(config: Mapping[str, Any]) -> BaseBackend:
    from qdash.workflow.engine.backend.fake import FakeBackend

    return FakeBackend(config)
