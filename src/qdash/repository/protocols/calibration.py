"""Calibration data, note, qubit, and coupling repository protocols."""

from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

from qdash.datamodel.calibration_note import CalibrationNoteModel
from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.qubit import QubitModel

# Raw-data protocols live in the plugin SDK so plugins can produce raw data without the server.
from qdash.plugin_sdk import TaskWarning
from qdash.plugin_sdk.figures import FigureLike
from qdash.plugin_sdk.raw_data import NetCDFArtifact, RawDataArtifact


@runtime_checkable
class CalibDataSaver(Protocol):
    """Protocol for saving calibration artifacts (figures, raw data, JSON)."""

    def save_figures(
        self,
        figures: Sequence[FigureLike],
        task_name: str,
        task_type: str,
        qid: str,
        output_dir: str | None = None,
        warnings: list[TaskWarning] | None = None,
    ) -> tuple[list[str], list[str]]:
        """Save figures as image files and Plotly JSON.

        Images are PNG, or the SVG, WebP, or JPEG a ``FigureArtifact`` carries.
        A figure that cannot be rendered as PNG (for example a Plotly figure without an
        image renderer) is saved as JSON only, so the two lists can differ in length. A
        figure that cannot be saved at all is skipped so the others are still saved;
        each such degradation is reported to ``warnings`` when given.

        Parameters
        ----------
        figures : Sequence[FigureLike]
            Figures to save: Plotly figures, ``FigureArtifact`` instances, Plotly JSON
            mappings, PNG bytes, or Matplotlib-like figures
        task_name : str
            The name of the task
        task_type : str
            The type of task (qubit, coupling, global, system)
        qid : str
            The qubit identifier (empty for global/system tasks)
        output_dir : str | None
            Optional output directory override
        warnings : list[TaskWarning] | None
            Optional sink for a ``TaskWarning`` per skipped or degraded figure

        Returns
        -------
        tuple[list[str], list[str]]
            Tuple of (image_paths, json_paths)

        """
        ...

    def save_raw_data(
        self,
        raw_data: Sequence[RawDataArtifact | NetCDFArtifact],
        task_name: str,
        task_type: str,
        qid: str,
        output_dir: str | None = None,
        saved: list[str] | None = None,
    ) -> list[str]:
        """Save raw-data artifacts, each as one file named with its extension.

        Parameters
        ----------
        raw_data : Sequence[RawDataArtifact | NetCDFArtifact]
            Raw-data artifacts of any format, or objects with only ``save_netcdf``;
            callers wrap plain arrays first
        task_name : str
            The name of the task
        task_type : str
            The type of task
        qid : str
            The qubit identifier
        output_dir : str | None
            Optional output directory override
        saved : list[str] | None
            Optional sink that receives each file path once that file is written, so a
            caller keeps the written paths when a later artifact fails and the call raises

        Returns
        -------
        list[str]
            List of saved file paths

        """
        ...

    def save_task_json(self, task_id: str, task_data: dict[str, Any]) -> str:
        """Save task data as JSON.

        Parameters
        ----------
        task_id : str
            The task identifier
        task_data : dict
            The task data to save

        Returns
        -------
        str
            Path to the saved JSON file

        """
        ...


@runtime_checkable
class CalibrationNoteRepository(Protocol):
    """Protocol for calibration note persistence operations.

    This protocol abstracts the storage mechanism for calibration notes,
    allowing for different implementations (MongoDB, in-memory for testing, etc.).

    Example
    -------
        >>> repo = MongoCalibrationNoteRepository()
        >>> note = repo.find_latest_master(project_id="proj-1", chip_id="64Qv3")
        >>> if note:
        ...     print(note.note)

    """

    def find_one(
        self,
        *,
        project_id: str | None = None,
        username: str | None = None,
        chip_id: str | None = None,
        execution_id: str | None = None,
        task_id: str | None = None,
    ) -> CalibrationNoteModel | None:
        """Find a single calibration note by query parameters.

        All parameters are optional and used as filters. At least one
        parameter should be provided for meaningful results.

        Parameters
        ----------
        project_id : str, optional
            The project identifier
        username : str, optional
            The username who created the note
        chip_id : str, optional
            The chip identifier
        execution_id : str, optional
            The execution identifier
        task_id : str, optional
            The task identifier (e.g., "master" for master notes)

        Returns
        -------
        CalibrationNoteModel | None
            The found note or None if not found

        """
        ...

    def find_latest_master(
        self,
        *,
        chip_id: str | None = None,
        project_id: str | None = None,
        username: str | None = None,
    ) -> CalibrationNoteModel | None:
        """Find the latest master calibration note for a chip.

        Master notes (task_id="master") contain aggregated calibration data.
        This method returns the most recently updated master note.

        Parameters
        ----------
        chip_id : str, optional
            The chip identifier
        project_id : str, optional
            The project identifier
        username : str, optional
            The username who created the note

        Returns
        -------
        CalibrationNoteModel | None
            The latest master note or None if not found

        """
        ...

    def find_latest_master_by_project(
        self,
        project_id: str,
    ) -> CalibrationNoteModel | None:
        """Find the latest master calibration note for a project.

        Convenience method that finds the latest master note by project_id only.

        Parameters
        ----------
        project_id : str
            The project identifier

        Returns
        -------
        CalibrationNoteModel | None
            The latest master note or None if not found

        """
        ...

    def upsert(self, note: CalibrationNoteModel) -> CalibrationNoteModel:
        """Create or update a calibration note.

        If a note with matching identifiers (project_id, username, chip_id,
        execution_id, task_id) exists, it will be updated. Otherwise, a new
        note will be created.

        Parameters
        ----------
        note : CalibrationNoteModel
            The note to create or update

        Returns
        -------
        CalibrationNoteModel
            The saved note with updated timestamp

        """
        ...

    def upsert_on_insert(self, note: CalibrationNoteModel) -> CalibrationNoteModel:
        """Create a calibration note if absent without replacing an existing note.

        This is used when initializing workflow-local calibration note files.
        Parallel workers may initialize the same master note, so existing note
        content must not be overwritten by a stale snapshot.
        """
        ...

    def merge_note_fields(
        self,
        query_filter: dict[str, str],
        calib_note: dict[str, Any],
        max_retries: int = 3,
    ) -> None:
        """Atomically merge per-qubit fields into the master note.

        Uses dot-notation paths (e.g., "note.rabi_params.Q024") so each
        worker only touches its own qubit paths without read-modify-write.

        Parameters
        ----------
        query_filter : dict[str, str]
            Query filter to identify the document
        calib_note : dict[str, Any]
            The calibration note data, structured as {param_type: {qubit: data}}
        max_retries : int
            Maximum number of retry attempts (default: 3)

        """
        ...


@runtime_checkable
class QubitCalibrationRepository(Protocol):
    """Protocol for qubit calibration data operations.

    This repository handles updating qubit calibration data, which involves:
    - Merging new calibration parameters into existing data
    - Synchronizing data with the chip document
    - Recording history

    Note
    ----
        The update operation affects multiple collections (qubit, chip, history).
        In the future, this may be refactored to separate the business logic
        into a domain service.

    """

    def update_calib_data(
        self,
        *,
        username: str,
        qid: str,
        chip_id: str,
        output_parameters: dict[str, Any],
        project_id: str | None,
    ) -> QubitModel:
        """Update qubit calibration data with new measurement results.

        This method:
        1. Merges new parameters into existing qubit data
        2. Updates the qubit data in the chip document
        3. Records a history snapshot

        Parameters
        ----------
        username : str
            The username performing the update
        qid : str
            The qubit identifier (e.g., "0", "1")
        chip_id : str
            The chip identifier
        output_parameters : dict[str, Any]
            The new calibration parameters to merge
        project_id : str
            The project identifier

        Returns
        -------
        QubitModel
            The updated qubit model

        Raises
        ------
        ValueError
            If the qubit or chip is not found

        """
        ...

    def delete_calib_parameter(
        self,
        *,
        username: str,
        qid: str,
        chip_id: str,
        parameter_name: str,
        project_id: str | None,
    ) -> QubitModel:
        """Delete one current calibration parameter."""
        ...

    def find_one(
        self,
        *,
        username: str,
        qid: str,
        chip_id: str,
    ) -> QubitModel | None:
        """Find a qubit by identifiers.

        Parameters
        ----------
        username : str
            The username
        qid : str
            The qubit identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        QubitModel | None
            The qubit model if found, None otherwise

        """
        ...


@runtime_checkable
class CouplingCalibrationRepository(Protocol):
    """Protocol for coupling calibration data operations.

    This repository handles updating coupling calibration data between qubits.
    Similar to QubitCalibrationRepository, updates affect multiple collections.

    """

    def update_calib_data(
        self,
        *,
        username: str,
        qid: str,
        chip_id: str,
        output_parameters: dict[str, Any],
        project_id: str | None,
    ) -> CouplingModel:
        """Update coupling calibration data with new measurement results.

        Parameters
        ----------
        username : str
            The username performing the update
        qid : str
            The coupling identifier (e.g., "0-1" for coupling between qubits 0 and 1)
        chip_id : str
            The chip identifier
        output_parameters : dict[str, Any]
            The new calibration parameters to merge
        project_id : str
            The project identifier

        Returns
        -------
        CouplingModel
            The updated coupling model

        Raises
        ------
        ValueError
            If the coupling or chip is not found

        """
        ...

    def delete_calib_parameter(
        self,
        *,
        username: str,
        qid: str,
        chip_id: str,
        parameter_name: str,
        project_id: str | None,
    ) -> CouplingModel:
        """Delete one current calibration parameter."""
        ...

    def find_one(
        self,
        *,
        username: str,
        qid: str,
        chip_id: str,
    ) -> CouplingModel | None:
        """Find a coupling by identifiers.

        Parameters
        ----------
        username : str
            The username
        qid : str
            The coupling identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        CouplingModel | None
            The coupling model if found, None otherwise

        """
        ...
