"""MongoDB implementation of QubitCalibrationRepository.

This module provides the concrete MongoDB implementation for qubit
calibration data persistence operations.
"""

import logging
from typing import Any

from qdash.datamodel.qubit import QubitModel
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.repository._calib_target import save_status

logger = logging.getLogger(__name__)


class MongoQubitCalibrationRepository:
    """MongoDB reads of qubit calibration data.

    The current parameters are written only through
    ``qdash.repository.calibration_state.CalibrationStateStore``.

    Example
    -------
        >>> repo = MongoQubitCalibrationRepository()
        >>> data = repo.get_calibration_data(project_id="proj-1", chip_id="64Qv3", qid="0")

    """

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
        doc = QubitDocument.find_one({"username": username, "qid": qid, "chip_id": chip_id}).run()

        if doc is None:
            return None

        return self._to_model(doc, doc.project_id)

    def get_calibration_data(
        self,
        *,
        project_id: str,
        chip_id: str,
        qid: str,
    ) -> dict[str, Any]:
        """Get calibration data for a qubit.

        This method retrieves the calibration data dictionary for a specific qubit,
        which can be used to populate input_parameters in task preprocessing.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        qid : str
            The qubit identifier

        Returns
        -------
        dict[str, Any]
            The calibration data dictionary, or empty dict if not found.
            Format: {"param_name": {"value": ..., "unit": ..., ...}, ...}

        """
        doc = QubitDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "qid": qid}
        ).run()

        if doc is None:
            return {}

        return dict(doc.data)

    def get_calibration_data_by_chip(
        self, *, project_id: str, chip_id: str
    ) -> dict[str, dict[str, Any]]:
        """The calibration data of every stored qubit of the chip, keyed by qid."""
        docs = QubitDocument.find({"project_id": project_id, "chip_id": chip_id}).run()
        return {doc.qid: dict(doc.data or {}) for doc in docs}

    def _to_model(self, doc: QubitDocument, project_id: str | None) -> QubitModel:
        """Convert a document to a domain model.

        Parameters
        ----------
        doc : QubitDocument
            The MongoDB document
        project_id : str | None
            The project identifier

        Returns
        -------
        QubitModel
            The domain model

        """
        return QubitModel(
            project_id=project_id,
            user_id=doc.user_id,
            username=doc.username,
            qid=doc.qid,
            status=doc.status,
            chip_id=doc.chip_id,
            data=doc.data,
        )

    def update_status(self, qid: str, chip_id: str, status: str) -> QubitDocument:
        """Update the qubit's status and update time, leaving its data alone."""
        qubit_doc = QubitDocument.find_one({"qid": qid, "chip_id": chip_id}).run()
        if qubit_doc is None:
            raise ValueError(f"Qubit {qid} not found in chip {chip_id}")
        save_status(qubit_doc, status)
        return qubit_doc
