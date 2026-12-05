"""Chip and chip history repository protocols."""

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from qdash.common.units import Unit
from qdash.datamodel.chip import ChipModel
from qdash.datamodel.task import CalibDataModel
from qdash.dbmodel.chip import ChipDocument
from qdash.repository.types import (
    CalibrationEntity,
    ChipMetricsSummaryDict,
    ChipSummaryDict,
    EntityBriefDict,
    EntityRecordDict,
    MetricHeatmapDict,
)


@runtime_checkable
class ChipRepository(Protocol):
    """Protocol for chip data access operations.

    This repository provides access to chip data, which contains qubit and coupling
    calibration parameters.

    Example
    -------
        >>> repo = MongoChipRepository()
        >>> chips = repo.list_by_project(project_id="proj-1")
        >>> chip = repo.find_by_id(project_id="proj-1", chip_id="64Qv3")

    """

    def list_by_project(self, project_id: str) -> list[ChipModel]:
        """List all chips in a project.

        Parameters
        ----------
        project_id : str
            The project identifier

        Returns
        -------
        list[ChipModel]
            List of chips in the project

        """
        ...

    def find_by_id(self, project_id: str, chip_id: str) -> ChipModel | None:
        """Find a chip by project_id and chip_id.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        ChipModel | None
            The chip if found, None otherwise

        """
        ...

    def create(self, chip: ChipModel) -> ChipModel:
        """Create a new chip.

        Parameters
        ----------
        chip : ChipModel
            The chip to create

        Returns
        -------
        ChipModel
            The created chip

        Raises
        ------
        ValueError
            If a chip with the same chip_id already exists in the project

        """
        ...

    def get_current_chip(self, username: str) -> ChipModel | None:
        """Get the most recently installed chip for a user.

        Parameters
        ----------
        username : str
            The username to look up the chip

        Returns
        -------
        ChipModel | None
            The current chip or None if not found

        """
        ...

    def get_chip_by_id(self, username: str, chip_id: str) -> ChipModel | None:
        """Get a specific chip by chip_id and username.

        Parameters
        ----------
        username : str
            The username of the chip owner
        chip_id : str
            The specific chip ID to retrieve

        Returns
        -------
        ChipModel | None
            The chip if found, None otherwise

        """
        ...

    def update_chip_data(
        self,
        chip_id: str,
        calib_data: CalibDataModel,
        username: str,
    ) -> None:
        """Update chip calibration data.

        Parameters
        ----------
        chip_id : str
            The chip identifier
        calib_data : CalibDataModel
            The calibration data to merge
        username : str
            The user performing the update

        """
        ...

    # Optimized methods for scalability

    def list_summary_by_project(self, project_id: str) -> list[ChipSummaryDict]:
        """List chips with summary info only."""
        ...

    def find_summary_by_id(self, project_id: str, chip_id: str) -> ChipSummaryDict | None:
        """Find chip summary by ID."""
        ...

    def list_qubits(
        self,
        project_id: str,
        chip_id: str,
        limit: int = 50,
        offset: int = 0,
        qids: list[str] | None = None,
    ) -> tuple[list[EntityRecordDict], int]:
        """List qubits with pagination."""
        ...

    def find_qubit(self, project_id: str, chip_id: str, qid: str) -> EntityRecordDict | None:
        """Find a single qubit."""
        ...

    def list_couplings(
        self,
        project_id: str,
        chip_id: str,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[EntityRecordDict], int]:
        """List couplings with pagination."""
        ...

    def find_coupling(
        self, project_id: str, chip_id: str, coupling_id: str
    ) -> EntityRecordDict | None:
        """Find a single coupling."""
        ...

    def aggregate_metrics_summary(
        self,
        project_id: str,
        chip_id: str,
        metric_keys: list[str] | None = None,
        target_units: Mapping[str, Unit | None] | None = None,
    ) -> ChipMetricsSummaryDict | None:
        """Aggregate metrics summary, converting values to ``target_units`` per metric."""
        ...

    def aggregate_metric_heatmap(
        self,
        project_id: str,
        chip_id: str,
        metric: str,
        is_coupling: bool = False,
        target_unit: Unit | None = None,
    ) -> MetricHeatmapDict | None:
        """Aggregate heatmap data for a single metric, converting values to ``target_unit``."""
        ...

    def get_qubit_ids(self, project_id: str, chip_id: str) -> list[str]:
        """Get all qubit IDs for a chip."""
        ...

    def get_coupling_ids(self, project_id: str, chip_id: str) -> list[str]:
        """Get all coupling IDs for a chip."""
        ...

    def get_qubits_by_ids(
        self, project_id: str, chip_id: str, qids: list[str]
    ) -> dict[str, EntityBriefDict]:
        """Get multiple qubits by their IDs."""
        ...

    def get_couplings_by_ids(
        self, project_id: str, chip_id: str, coupling_ids: list[str]
    ) -> dict[str, EntityBriefDict]:
        """Get multiple couplings by their IDs."""
        ...

    def get_all_qubit_models(
        self, project_id: str, chip_id: str, username: str | None = None
    ) -> Mapping[str, CalibrationEntity]:
        """Get all qubit documents as a dict keyed by qubit ID."""
        ...

    def get_all_coupling_models(
        self, project_id: str, chip_id: str, username: str | None = None
    ) -> Mapping[str, CalibrationEntity]:
        """Get all coupling documents as a dict keyed by coupling ID."""
        ...

    def get_qubit_count(self, project_id: str, chip_id: str) -> int:
        """Get the number of qubits for a chip."""
        ...

    def find_one_document(self, query: dict[str, Any]) -> ChipDocument | None:
        """Find a single chip document by query.

        Parameters
        ----------
        query : dict[str, Any]
            MongoDB-style query filter

        Returns
        -------
        ChipDocument | None
            The chip document if found, None otherwise

        """
        ...

    def get_historical_qubit_ids(
        self, project_id: str, chip_id: str, recorded_date: str
    ) -> list[str]:
        """Get historical qubit IDs for a chip at a specific date.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        recorded_date : str
            The date string (e.g., "20240115")

        Returns
        -------
        list[str]
            List of qubit IDs

        """
        ...

    def get_historical_coupling_ids(
        self, project_id: str, chip_id: str, recorded_date: str
    ) -> list[str]:
        """Get historical coupling IDs for a chip at a specific date.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        recorded_date : str
            The date string (e.g., "20240115")

        Returns
        -------
        list[str]
            List of coupling IDs

        """
        ...


@runtime_checkable
class ChipHistoryRepository(Protocol):
    """Protocol for chip history recording operations."""

    def create_history(
        self,
        username: str,
        chip_id: str | None = None,
        project_id: str | None = None,
    ) -> None:
        """Create a chip history snapshot.

        Parameters
        ----------
        username : str
            The username to look up the chip
        chip_id : str, optional
            The specific chip ID to create history for.
            If None, uses the current (most recently installed) chip.

        """
        ...
