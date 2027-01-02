"""The ``qubex`` backend: QDash's session lifecycle on a Qubex ``Experiment``.

The ``qubex`` library is reached only through :mod:`qdash_qubex.backend.runtime`, so this
module imports without it; constructing :class:`QubexBackend` checks that it is installed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import yaml
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BaseBackend,
    BatchCapability,
    CalibrationNoteStore,
    ExecutionConfigProtocol,
    MuxMappingProtocol,
    WiringCapability,
    get_services,
)
from qdash.plugin_sdk.wiring import wiring_rows, wiring_rows_to_ir
from qdash_qubex.backend.capabilities import (
    QubexCalibrationNotes,
    QubexConfigSync,
    QubexParameterExport,
    QubexSessionMode,
    QubexWiring,
)
from qdash_qubex.backend.configuration_mode import session_configuration_mode
from qdash_qubex.backend.params_overlay import (
    QubexParamsOverlay,
    prepare_qubex_params_overlay,
)
from qdash_qubex.backend.params_updater import QubexParamsUpdater
from qdash_qubex.backend.runtime import (
    MISSING_QUBEX_MESSAGE,
    experiment_class,
    load_qubex,
    qubex_version,
    session_qubits,
)
from qdash_qubex.backend.session_options import resolve_readout_duration, session_option
from qdash_qubex.config.mux_mapping import check_qubex_mux_mapping
from qdash_qubex.config.paths import get_qubex_paths

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from contextlib import AbstractContextManager

    from qubex import Experiment

    from qdash.plugin_sdk import (
        ProgressPlan,
        ProgressReporter,
        TargetPlanKind,
        TargetPlanner,
        WiringIR,
    )

# MISSING_QUBEX_MESSAGE stays importable from here for callers written before runtime.py.
__all__ = ["MISSING_QUBEX_MESSAGE", "QubexBackend"]

QUBEX_WIRING_SOURCE_FORMAT = "qubex-wiring-yaml"
"""``source_format`` of the ``WiringIR`` read from a Qubex ``wiring.yaml``."""
QUBEX_CONTROLLER_FAMILY = "quel1"
"""Controller family whose box and port layout a Qubex ``wiring.yaml`` describes."""


class QubexBackend(BaseBackend):
    """Backend management for Qubex experiments."""

    name: str = "qubex"
    # Qubex emulator tasks run on Qubex-compatible sessions and persist their outputs the same way.
    supported_task_backends: ClassVar[tuple[str, ...]] = ("qubex", "qubex_emulator")
    # Capabilities that need no instance; ``get_capabilities`` adds the instance-bound ones.
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (
        QubexWiring(),
        QubexSessionMode(),
        QubexConfigSync(),
        # One Qubex call measures up to 16 qubits or 8 couplings (each task's runner may
        # allow fewer). Nothing batches unasked: a step batches only with ``batch=true``,
        # so templates keep their per-qubit measurements.
        BatchCapability(
            max_one_qubit_batch=16, max_two_qubit_batch=8, auto_batch_modes=frozenset()
        ),
    )

    @override
    @classmethod
    def load_wiring_ir(cls, chip_id: str) -> WiringIR:
        """The chip's ``wiring.yaml`` as a ``WiringIR``.

        Raises:
            FileNotFoundError: The chip has no ``wiring.yaml``.
        """
        wiring = next(c for c in cls.capabilities if isinstance(c, WiringCapability))
        path = wiring.wiring_config_path(chip_id)
        if path is None or not path.exists():
            raise FileNotFoundError(f"Wiring config not found: {path}")
        rows = wiring_rows(
            yaml.safe_load(path.read_text(encoding="utf-8")), chip_id, source=str(path)
        )
        return wiring_rows_to_ir(
            rows,
            source_format=QUBEX_WIRING_SOURCE_FORMAT,
            controller_family=QUBEX_CONTROLLER_FAMILY,
        )

    @override
    @classmethod
    def default_target_planner(cls, kind: TargetPlanKind) -> TargetPlanner | None:
        """``qubex-cr`` for a two-qubit step, which selects and orients its CR couplings;
        QDash's ``identity`` planner for any other step."""
        # Imported here: the backend loads on a plugin SDK without target planning.
        from qdash_qubex.schedulers import QubexCRTargetPlanner

        return QubexCRTargetPlanner() if kind == "two_qubit" else None

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        """The class-level capabilities plus parameter files and notes bound to this backend."""
        return (
            *self.capabilities,
            QubexParameterExport(backend=self),
            QubexCalibrationNotes(backend=self),
        )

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
        calibration_note_store: CalibrationNoteStore | None = None,
        mux_mapping: MuxMappingProtocol | None = None,
    ) -> None:
        """Initialize the Qubex backend with a configuration dictionary.

        Parameters
        ----------
        config : Mapping[str, Any]
            Configuration mapping for the backend.
        calibration_note_store : CalibrationNoteStore, optional
            Store of the master calibration notes. If None, uses the store of
            the QDash services installed in the process.
        mux_mapping : MuxMappingProtocol, optional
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
        # qubex is an optional extra: fail at construction, not at import.
        load_qubex()

        self._config = config
        self._exp: Experiment | None = None
        self._params_overlay: QubexParamsOverlay | None = None
        self._params_dir: Path | None = None
        self._calibration_note_store = calibration_note_store
        self._mux_mapping = mux_mapping
        # Per-execution paths ``prepare_for_execution`` derives; explicit config keys win.
        self._note_path: str | None = None
        self._write_note: Callable[[Path], None] | None = None
        # The master note's entries as this session last loaded or published them.
        self._published_note: dict[str, Any] = {}
        self._classifier_dir: str | None = None
        if mux_mapping is not None:
            check_qubex_mux_mapping(mux_mapping)

    @property
    def calibration_note_store(self) -> CalibrationNoteStore:
        """The store of master calibration notes, QDash's own unless one was given."""
        if self._calibration_note_store is None:
            self._calibration_note_store = get_services().calibration_notes
        return self._calibration_note_store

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
        return qubex_version()

    @override
    def prepare_for_execution(self, config: ExecutionConfigProtocol, task_manager_id: str) -> None:
        """Validate the MUX layout, then create the calibration note and classifier directory.

        The note goes to ``<calib_data_path>/calib_note/<task_manager_id>.json`` and the
        readout classifiers to ``<shared_data_dir>/classifier`` unless the session config
        or its ``backend_options`` name a ``classifier_dir``. Core creates only the
        backend-neutral execution directories, so both directories are created here.
        """
        # QDash's ExecutionConfig rejects a missing project_id; narrow it for save_note.
        if config.project_id is None:
            raise ValueError("project_id is required for calibration paths")
        # Fail on an unsupported MUX layout before touching params files.
        self.ensure_mux_mapping_compatible()
        self._note_path = str(
            Path(config.calib_data_path) / "calib_note" / f"{task_manager_id}.json"
        )
        self.save_note(
            username=config.username,
            chip_id=config.chip_id,
            calib_dir=config.calib_data_path,
            execution_id=config.execution_id,
            task_manager_id=task_manager_id,
            project_id=config.project_id,
        )
        classifier_dir = session_option(self._config, "classifier_dir")
        if classifier_dir is None:
            classifier_dir = str(Path(config.shared_data_dir) / "classifier")
            self._classifier_dir = classifier_dir
        Path(classifier_dir).mkdir(parents=True, exist_ok=True)

    def create_params_updater(self, chip_id: str | None = None) -> QubexParamsUpdater:
        """Write calibrated values to the real params directory, not the session overlay."""
        return QubexParamsUpdater(self, chip_id)

    def ensure_mux_mapping_compatible(self) -> MuxMappingProtocol:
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

    def _resolve_mux_mapping(self) -> MuxMappingProtocol:
        return get_services().resolve_mux_mapping(
            project_id=self._config.get("project_id"),
            chip_id=self._config.get("chip_id"),
            topology_id=self._config.get("topology_id"),
        )

    @override
    def connect(self) -> None:
        if self._exp is None:
            experiment = experiment_class()
            self.ensure_mux_mapping_compatible()
            qubits = session_qubits(self._config)
            chip_id = self._config.get("chip_id", "64Q")
            qubex_paths = get_qubex_paths()
            classifier_dir = session_option(self._config, "classifier_dir") or self._classifier_dir
            if classifier_dir is None:
                msg = "classifier_dir must be provided in config"
                raise ValueError(msg)
            readout_duration = resolve_readout_duration(self._config)
            note_path = (
                session_option(self._config, "note_path")
                or self._note_path
                or str(qubex_paths.default_calib_note_path)
            )
            self._published_note = {}
            # The last session saved its own note there, with entries QDash may have refused.
            if self._write_note is not None:
                self._write_note(Path(note_path))
            muxes = session_option(self._config, "muxes")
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
                self._exp = experiment(
                    chip_id=chip_id,
                    qubits=qubits,
                    muxes=muxes,
                    config_dir=config_dir,
                    params_dir=str(overlay.path),
                    classifier_dir=classifier_dir,
                    readout_duration=readout_duration,
                    calib_note_path=note_path,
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
    def is_connected(self) -> bool:
        """Return whether an Experiment has been created and connected."""
        return self._exp is not None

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

    def save_note(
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
        Every later ``connect()`` writes the note of this execution again, to the file the
        session reads: ``note_path`` when the config or its ``backend_options`` name one.
        """

        # Initialize calibration note
        def write_note(note_path: Path) -> None:
            store = self.calibration_note_store
            existing_master = store.latest_master_note(project_id=project_id, chip_id=chip_id)
            master_note = store.create_master_note(
                project_id=project_id,
                username=username,
                chip_id=chip_id,
                execution_id=execution_id,
                note=existing_master if existing_master is not None else {},
            )
            text = json.dumps(master_note, indent=2)
            note_path.parent.mkdir(parents=True, exist_ok=True)
            note_path.write_text(text)
            self._published_note = json.loads(text)

        write_note(Path(f"{calib_dir}/calib_note/{task_manager_id}.json"))
        self._write_note = write_note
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

    def update_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str,
        qid: str | None = None,
    ) -> None:
        """Publish the session's note entries for ``qid`` to the master calibration note.

        ``calib_dir`` and ``task_manager_id`` are kept for backward compatibility but not used:
        only the master note is updated.
        """
        self.publish_note(
            note=self.extract_note(chip_id=chip_id, project_id=project_id, qid=qid),
            username=username,
            chip_id=chip_id,
            execution_id=execution_id,
            project_id=project_id,
        )

    def extract_note(
        self, *, chip_id: str, project_id: str, qid: str | None = None
    ) -> dict[str, Any]:
        """The entries of ``qid`` that the session's calibration note gained since it was loaded
        or last extracted.

        Publishing only these keeps a worker from overwriting another worker's fresh values with
        its own stale snapshot (TOCTOU), also those of a qubit both measured.
        """
        note: dict[str, Any] = json.loads(self.get_note())
        if qid is not None:
            from qdash_qubex.backend.labels import note_entries_for_label, qid_to_label_from_chip

            label = qid_to_label_from_chip(qid, project_id=project_id, chip_id=chip_id)
            note = note_entries_for_label(note, label)
        changed: dict[str, Any] = {}
        for category, entries in note.items():
            known = self._published_note.setdefault(category, {})
            new = {key: entry for key, entry in entries.items() if known.get(key) != entry}
            if new:
                changed[category] = new
                known.update(new)
        return changed

    def publish_note(
        self,
        *,
        note: Mapping[str, Any],
        username: str,
        chip_id: str,
        execution_id: str,
        project_id: str,
    ) -> None:
        """Merge ``note`` into the master calibration note in MongoDB.

        Each entry is set atomically at its own path (``note.rabi_params.Q024``), so workers
        publishing different qubits in parallel do not conflict. An empty note changes nothing.
        """
        if not note:
            return
        self.calibration_note_store.merge_master_note(
            project_id=project_id,
            username=username,
            chip_id=chip_id,
            execution_id=execution_id,
            note=note,
        )
