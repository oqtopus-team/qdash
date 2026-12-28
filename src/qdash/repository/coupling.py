"""MongoDB implementation of CouplingCalibrationRepository.

This module provides the concrete MongoDB implementation for coupling
calibration data persistence operations.
"""

import logging
from typing import Any

from qdash.datamodel.coupling import CouplingModel
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.repository._calib_target import save_status

logger = logging.getLogger(__name__)


class MongoCouplingCalibrationRepository:
    """MongoDB reads of coupling calibration data.

    The current parameters are written only through
    ``qdash.repository.calibration_state.CalibrationStateStore``.

    Example
    -------
        >>> repo = MongoCouplingCalibrationRepository()
        >>> data = repo.get_calibration_data(project_id="proj-1", chip_id="64Qv3", qid="0-1")

    """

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
        doc = CouplingDocument.find_one(
            {"username": username, "qid": qid, "chip_id": chip_id}
        ).run()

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
        """Get calibration data for a coupling.

        This method retrieves the calibration data dictionary for a specific coupling,
        which can be used to populate input_parameters in task preprocessing.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        qid : str
            The coupling identifier (e.g., "0-1")

        Returns
        -------
        dict[str, Any]
            The calibration data dictionary, or empty dict if not found.
            Format: {"param_name": {"value": ..., "unit": ..., ...}, ...}

        """
        doc = CouplingDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "qid": qid}
        ).run()

        if doc is None:
            return {}

        return dict(doc.data)

    def _to_model(self, doc: CouplingDocument, project_id: str | None) -> CouplingModel:
        """Convert a document to a domain model.

        Parameters
        ----------
        doc : CouplingDocument
            The MongoDB document
        project_id : str | None
            The project identifier

        Returns
        -------
        CouplingModel
            The domain model

        """
        return CouplingModel(
            project_id=project_id,
            user_id=doc.user_id,
            username=doc.username,
            qid=doc.qid,
            status=doc.status,
            chip_id=doc.chip_id,
            data=doc.data,
        )

    def update_status(self, qid: str, chip_id: str, status: str) -> CouplingDocument:
        """Update the coupling's status and update time, leaving its data alone."""
        coupling_doc = CouplingDocument.find_one({"qid": qid, "chip_id": chip_id}).run()
        if coupling_doc is None:
            raise ValueError(f"Coupling {qid} not found in chip {chip_id}")
        save_status(coupling_doc, status)
        return coupling_doc
