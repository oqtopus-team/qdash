from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import override

from qdash.common.manual_rounds import load_wiring_entries
from qdash.common.mux_mapping import (
    MuxMapping,
    resolve_topology_mux_mapping,
)
from qdash.common.wiring_ir import wiring_rows_to_ir
from qdash.datamodel.calibration_note import CalibrationNoteModel
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BaseBackend,
    ConfigRepositoryLayout,
    ExecutionConfigProtocol,
    MuxMappingProtocol,
    TaskTypes,
)
from qdash.repository.chip_mux_mapping import resolve_chip_mux_mapping
from qdash_qubex.backend.configuration_mode import (
    TASK_CONFIGURATION_MODES,
    env_configuration_mode,
    session_configuration_mode,
)
from qdash_qubex.backend.params_overlay import (
    QubexParamsOverlay,
    prepare_qubex_params_overlay,
)
from qdash_qubex.backend.params_updater import QubexParamsUpdater
from qdash_qubex.config.mux_mapping import check_qubex_mux_mapping
from qdash_qubex.config.paths import get_qubex_paths, qubex_wiring_path

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from contextlib import AbstractContextManager

    from qubex import Experiment

    from qdash.plugin_sdk import ProgressPlan, ProgressReporter, WiringIR
    from qdash.repository.protocols import CalibrationNoteRepository

QUBEX_WIRING_SOURCE_FORMAT = "qubex-wiring-yaml"
"""``source_format`` of the ``WiringIR`` read from a Qubex ``wiring.yaml``."""
QUBEX_CONTROLLER_FAMILY = "quel1"
"""Controller family whose box and port layout a Qubex ``wiring.yaml`` describes."""

MISSING_QUBEX_MESSAGE = (
    "QubexBackend is not available. Did you install qubex? "
    "Install qdash-qubex with its backend extra (qdash-workflow's qubex extra)."
)


def _require_qubex() -> None:
    """Raise ImportError with install guidance when the qubex library is missing.

    qdash-qubex installs without qubex unless its backend extra is selected, so the
    backend checks for the library when it is constructed instead of when it is imported.
    """
    try:
        import qubex  # noqa: F401
    except ImportError as err:
        raise ImportError(MISSING_QUBEX_MESSAGE) from err


class QubexBackend(BaseBackend):
    """Backend management for Qubex experiments."""

    name: str = "qubex"
    # Qubex emulator tasks run on Qubex-compatible sessions and persist their outputs the same way.
    supported_task_backends: ClassVar[tuple[str, ...]] = ("qubex", "qubex_emulator")
    requires_mux_mapping: ClassVar[bool] = True
    sdk_api_version: ClassVar[str | None] = PLUGIN_SDK_API_VERSION

    @override
    @classmethod
    def validate_mux_mapping(cls, mapping: MuxMappingProtocol) -> None:
        """Reject a MUX layout that Qubex would drive differently than QDash schedules."""
        check_qubex_mux_mapping(mapping)

    @override
    @classmethod
    def default_wiring_config_path(cls, chip_id: str) -> Path:
        """The chip's ``wiring.yaml`` in the Qubex configuration directory."""
        return get_qubex_paths().wiring_yaml(chip_id)

    @override
    @classmethod
    def load_wiring_ir(cls, chip_id: str) -> WiringIR:
        """The chip's ``wiring.yaml`` as a ``WiringIR``.

        Raises:
            FileNotFoundError: The chip has no ``wiring.yaml``.
        """
        return wiring_rows_to_ir(
            load_wiring_entries(cls.default_wiring_config_path(chip_id), chip_id),
            source_format=QUBEX_WIRING_SOURCE_FORMAT,
            controller_family=QUBEX_CONTROLLER_FAMILY,
        )

    @override
    @classmethod
    def resource_wiring_path(cls, chip_id: str) -> Path:
        """The chip's ``wiring.yaml`` in the resolved Qubex configuration tree."""
        return qubex_wiring_path(chip_id)

    @override
    @classmethod
    def config_repository_layout(cls) -> ConfigRepositoryLayout:
        """The Qubex configuration directory, a checkout of the configuration repository."""
        return get_qubex_paths()

    @override
    @classmethod
    def default_configuration_mode(cls) -> str | None:
        """The layout ``QUBEX_CONFIGURATION_MODE`` sets for the deployment."""
        return env_configuration_mode()

    @override
    @classmethod
    def task_configuration_mode(cls, task_name: str) -> str | None:
        """The chevron checks need the layout that drives their transition."""
        return TASK_CONFIGURATION_MODES.get(task_name)

    @override
    def capture_progress(
        self,
        reporter: ProgressReporter,
        *,
        task_name: str,
        plan: ProgressPlan | None = None,
    ) -> AbstractContextManager[None]:
        """Capture qubex tqdm sweeps for the current task."""
        from qdash_qubex.backend.progress import capture_qubex_progress

        return capture_qubex_progress(reporter, task_name=task_name, plan=plan)

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        calibration_note_repo: CalibrationNoteRepository | None = None,
        mux_mapping: MuxMapping | None = None,
    ) -> None:
        """Initialize the Qubex backend with a configuration dictionary.

        Parameters
        ----------
        config : Mapping[str, Any]
            Configuration mapping for the backend.
        calibration_note_repo : CalibrationNoteRepository, optional
            Repository for calibration notes. If None, uses the default
            MongoDB implementation.
        mux_mapping : MuxMapping, optional
            The chip's MUX membership as QDash schedules it. If None, it is
            resolved from ``config`` before the first hardware access; see
            :meth:`ensure_mux_mapping_compatible`.

        Raises
        ------
        ImportError
            If the ``qubex`` library is not installed; the message names the
            extra that installs it.
        MuxMappingError
            If ``mux_mapping`` places a qubit in a MUX or slot that Qubex
            does not drive.

        """
        _require_qubex()

        self._config = config
        self._exp: Experiment | None = None
        self._params_overlay: QubexParamsOverlay | None = None
        self._params_dir: Path | None = None
        self._calibration_note_repo = calibration_note_repo
        self._mux_mapping = mux_mapping
        if mux_mapping is not None:
            check_qubex_mux_mapping(mux_mapping)

    @property
    def calibration_note_repo(self) -> CalibrationNoteRepository:
        """Get the calibration note repository, creating default if needed."""
        if self._calibration_note_repo is None:
            from qdash.repository import MongoCalibrationNoteRepository

            self._calibration_note_repo = MongoCalibrationNoteRepository()
        return self._calibration_note_repo

    @property
    def params_dir(self) -> Path | None:
        """The real params directory resolved by the last ``connect()``.

        Qubex itself may read a temporary overlay (``Experiment.params_path``),
        so calibrated values must be written here instead.
        """
        return self._params_dir

    @property
    def config(self) -> Mapping[str, Any]:
        """Return the configuration dictionary for the Qubex backend."""
        return self._config

    @override
    def version(self) -> str:
        """Return the version of the Qubex backend."""
        from qubex.version import get_version

        return str(get_version())

    @override
    def prepare_for_execution(self, config: ExecutionConfigProtocol, task_manager_id: str) -> None:
        """Validate the MUX layout, then save the calibration note ``connect()`` reads."""
        # QDash's CalibConfig rejects a missing project_id; narrow it for save_note.
        if config.project_id is None:
            raise ValueError("project_id is required for calibration paths")
        # Fail on an unsupported MUX layout before touching params files.
        self.ensure_mux_mapping_compatible()
        self.save_note(
            username=config.username,
            chip_id=config.chip_id,
            calib_dir=config.calib_data_path,
            execution_id=config.execution_id,
            task_manager_id=task_manager_id,
            project_id=config.project_id,
        )

    @override
    def create_params_updater(self, chip_id: str | None = None) -> QubexParamsUpdater:
        """Write calibrated values to the real params directory, not the session overlay."""
        return QubexParamsUpdater(self, chip_id)

    def ensure_mux_mapping_compatible(self) -> MuxMapping:
        """Return the chip's MUX mapping after checking that Qubex can drive it.

        Qubex derives MUX membership and control slots from qubit indices
        (MUX ``i // 4``, slot ``i % 4``) and ignores QDash topologies. Every
        code path that builds or connects a Qubex ``Experiment`` calls this
        first, so an incompatible ``muxes`` layout fails before any hardware
        access. The mapping comes from, in order: the ``mux_mapping`` given
        at construction, a non-empty ``config["topology_id"]``, or the chip document for
        ``config["project_id"]`` and ``config["chip_id"]``. Without any of
        these the legacy layout, which is Qubex's own, is assumed.

        Raises
        ------
        MuxMappingError
            If the mapping cannot be resolved, or Qubex would drive different
            MUXes or slots than QDash schedules.

        """
        if self._mux_mapping is None:
            self._mux_mapping = self._resolve_mux_mapping()
        check_qubex_mux_mapping(self._mux_mapping)
        return self._mux_mapping

    def _resolve_mux_mapping(self) -> MuxMapping:
        # Only a non-empty topology ID overrides the chip; ``None`` or ``""``
        # means "not given", never "use the legacy layout".
        topology_id = self._config.get("topology_id")
        if topology_id:
            return resolve_topology_mux_mapping(topology_id)
        project_id = self._config.get("project_id")
        chip_id = self._config.get("chip_id")
        if project_id and chip_id:
            return resolve_chip_mux_mapping(project_id, chip_id)
        logger.warning(
            "QubexBackend has no project_id or topology_id for chip %r; assuming the "
            "legacy MUX layout (qid // 4, slot qid %% 4)",
            chip_id,
        )
        return MuxMapping.legacy()

    @override
    def connect(self) -> None:
        if self._exp is None:
            from qubex import Experiment

            self.ensure_mux_mapping_compatible()

            if self._config.get("task_type") == TaskTypes.QUBIT:
                qubits = [
                    int(qid) for qid in self._config.get("qids", [])
                ]  # e.g. : ["0", "1", "2"] → [0, 1, 2]
            elif self._config.get("task_type") == TaskTypes.COUPLING:
                qubits = sorted(
                    {int(q) for qid in self._config.get("qids", []) for q in qid.split("-")}
                )  # e.g. : ["0-1", "1-2"] → [0, 1, 2]
            else:
                # Default to all qubits if task_type is not specified
                qubits = []

            chip_id = self._config.get("chip_id", "64Q")
            qubex_paths = get_qubex_paths()
            classifier_dir = self._config.get("classifier_dir")
            if classifier_dir is None:
                msg = "classifier_dir must be provided in config"
                raise ValueError(msg)
            muxes = self._config.get("muxes", None)
            config_dir = self._config.get("config_dir", str(qubex_paths.config_dir(chip_id)))
            params_dir = self._config.get("params_dir", str(qubex_paths.params_dir(chip_id)))
            # Qubex reads the overlay, which only adds frequencies for wired qubits the
            # files omit; params_updater keeps writing to the real params_dir.
            overlay = prepare_qubex_params_overlay(
                config_dir, params_dir, chip_id=chip_id, qubits=qubits, muxes=muxes
            )
            self._params_dir = Path(params_dir)
            configuration_mode = session_configuration_mode(self._config)
            layout_kwargs: dict[str, Any] = (
                {"configuration_mode": configuration_mode} if configuration_mode is not None else {}
            )
            self._params_overlay = overlay
            try:
                self._exp = Experiment(
                    chip_id=chip_id,
                    qubits=qubits,
                    muxes=muxes,
                    config_dir=config_dir,
                    params_dir=str(overlay.path),
                    classifier_dir=classifier_dir,
                    readout_duration=self._config.get("readout_duration"),
                    calib_note_path=self._config.get(
                        "note_path", str(qubex_paths.default_calib_note_path)
                    ),
                    **layout_kwargs,
                )
                self._exp.connect()
            except BaseException:
                self._exp = None
                self._close_params_overlay()
                raise

    @override
    def disconnect(self) -> None:
        """Release the Experiment's hardware connections if it was created."""
        try:
            if self._exp is not None:
                self._exp.disconnect()
                self._exp = None
        finally:
            self._close_params_overlay()

    def _close_params_overlay(self) -> None:
        if self._params_overlay is not None:
            self._params_overlay.close()
            self._params_overlay = None

    @property
    @override
    def is_connected(self) -> bool:
        """Return whether an Experiment has been created and connected."""
        return self._exp is not None

    @override
    def get_instance(self) -> Experiment | None:
        if self._exp is None:
            self.connect()
        if self._exp is None:
            msg = "Experiment instance is not initialized. Please call connect() first."
            raise RuntimeError(msg)
        return self._exp or None

    def get_note(self) -> str:
        """Get the calibration note from the experiment."""
        exp = self.get_instance()
        if exp is None:
            msg = "Experiment instance is not initialized. Please call connect() first."
            raise RuntimeError(msg)
        return str(exp.calib_note)

    # Qubex notes are project-scoped, so this backend requires the project_id the base
    # signature leaves optional.
    @override
    def save_note(  # ty: ignore[incompatible-method-override]
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str,
    ) -> None:
        """Save the calibration note to the experiment.

        Always creates a new master document for the current execution_id,
        copying the latest master note content if one exists. This ensures
        the document is ready before parallel workers start updating it.
        """
        # Initialize calibration note
        note_path = Path(f"{calib_dir}/calib_note/{task_manager_id}.json")
        note_path.parent.mkdir(parents=True, exist_ok=True)

        repo = self.calibration_note_repo
        existing_master = repo.find_latest_master(chip_id=chip_id, project_id=project_id)
        initial_note = existing_master.note if existing_master is not None else {}

        master_note = repo.upsert_on_insert(
            CalibrationNoteModel(
                project_id=project_id,
                username=username,
                chip_id=chip_id,
                execution_id=execution_id,
                task_id="master",
                note=initial_note,
            )
        )

        note_path.write_text(json.dumps(master_note.note, indent=2))
        self._sync_qubit_params_from_db(chip_id=chip_id)

    def _sync_qubit_params_from_db(self, *, chip_id: str) -> None:
        """Write the stored qubit calibration bound to this backend to Qubex params files.

        Qubex loads params YAML during Experiment construction. Keep those files
        in sync before connect(), especially for two-qubit sessions that depend
        on one-qubit calibration results from previous workflow steps.
        """
        qids = self._config.get("qids", [])
        if not qids:
            return

        updater = self.create_params_updater(chip_id)
        qubit_ids = sorted({qubit for qid in qids for qubit in str(qid).split("-")})
        for qid in qubit_ids:
            calib_data = self.get_qubit_calibration_data(qid)
            if calib_data:
                updater.update(qid, dict(calib_data))

    @override
    def update_note(  # ty: ignore[incompatible-method-override]
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str,
        qid: str | None = None,
    ) -> None:
        """Update the master calibration note in MongoDB atomically.

        Uses per-qubit atomic $set operations to avoid TOCTOU race conditions
        when multiple Dask workers update different qubits in parallel. Each
        worker only touches its own qubit paths via dot-notation
        (e.g., "note.rabi_params.Q024"), so concurrent updates don't conflict.

        When ``qid`` is provided, only note entries whose key matches the qid
        are written.  This prevents a worker from overwriting another worker's
        freshly-calibrated data with its own stale snapshot.

        Note:
        ----
            task_manager_id is kept as a parameter for backward compatibility but not used.
            Only the master note (task_id="master") is updated.
        """
        raw_note = self.get_note()
        calib_note = json.loads(raw_note)

        # Filter to only the calibrated qubit/coupling to avoid TOCTOU.
        # Each param_type dict is keyed by qubit label (e.g. "Q16", "Q016"),
        # transition label (e.g. "Q16-ef"), or coupling label (e.g. "Q16-Q22").
        # We keep only entries that belong to the qid that was just calibrated.
        # Note: qid is numeric (e.g. "16") but keys use label format (e.g. "Q16").
        if qid is not None:
            from qdash_qubex.backend.labels import qid_to_label_from_chip

            label = qid_to_label_from_chip(qid, project_id=project_id, chip_id=chip_id)

            transition_labels = {
                f"{label}-ef",
                f"{label}-fh",
            }
            filtered: dict[str, Any] = {}
            for param_type, qubits in calib_note.items():
                if not isinstance(qubits, dict):
                    continue
                matching = {
                    key: value
                    for key, value in qubits.items()
                    if key == label or key in transition_labels
                }
                if matching:
                    filtered[param_type] = matching
            calib_note = filtered

        repo = self.calibration_note_repo

        query_filter = {
            "task_id": "master",
            "chip_id": chip_id,
            "project_id": project_id,
            "username": username,
            "execution_id": execution_id,
        }

        repo.merge_note_fields(
            query_filter=query_filter,
            calib_note=calib_note,
        )
