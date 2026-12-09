"""MongoDB implementation of QubitCalibrationRepository.

This module provides the concrete MongoDB implementation for qubit
calibration data persistence operations.
"""

import logging
from typing import Any

from qdash.datamodel.qubit import QubitModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.qubit import QubitDocument

logger = logging.getLogger(__name__)


class MongoQubitCalibrationRepository:
    """MongoDB implementation of QubitCalibrationRepository.

    This class encapsulates all MongoDB-specific logic for qubit calibration,
    delegating to the existing QubitDocument methods.

    Note
    ----
        Currently delegates to QubitDocument.update_calib_data() which handles:
        - Data merging
        - Chip document synchronization
        - History recording

        In future refactoring, these concerns may be separated into
        domain services for better testability.

    Example
    -------
        >>> repo = MongoQubitCalibrationRepository()
        >>> updated = repo.update_calib_data(
        ...     username="alice",
        ...     qid="0",
        ...     chip_id="64Qv3",
        ...     output_parameters={"qubit_frequency": {"value": 5.0}},
        ...     project_id="proj-1",
        ... )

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

        Parameters
        ----------
        username : str
            The username performing the update
        qid : str
            The qubit identifier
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
        # Delegate to existing QubitDocument method
        doc = QubitDocument.update_calib_data(
            username=username,
            qid=qid,
            chip_id=chip_id,
            output_parameters=output_parameters,
            project_id=project_id,
        )

        return self._to_model(doc, project_id)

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
        doc = QubitDocument.delete_calib_parameter(
            username=username,
            qid=qid,
            chip_id=chip_id,
            parameter_name=parameter_name,
            project_id=project_id,
        )
        return self._to_model(doc, project_id)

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

    def get_calibration_data_for_update(
        self,
        *,
        username: str,
        project_id: str | None,
        chip_id: str,
        qid: str,
    ) -> dict[str, Any]:
        """Get the data from the same document resolution path used by updates."""
        if project_id is not None:
            query = {"project_id": project_id, "chip_id": chip_id, "qid": qid}
        else:
            query = {"username": username, "chip_id": chip_id, "qid": qid}
        doc = QubitDocument.find_one(query).run()
        return dict(doc.data) if doc is not None else {}

    def upsert_parameters(
        self,
        *,
        project_id: str,
        chip_id: str,
        qid: str,
        user_id: str | None,
        username: str,
        parameters: dict[str, Any],
    ) -> bool:
        """Merge ``parameters`` into the project's qubit, creating the qubit when missing.

        Returns True when the qubit row was created. Unlike ``update_calib_data`` this writes
        no history snapshot and does not require the chip to exist, as a seed import needs.
        """
        doc = QubitDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "qid": qid}
        ).run()
        if doc is None:
            QubitDocument(
                project_id=project_id,
                user_id=user_id,
                username=username,
                chip_id=chip_id,
                qid=qid,
                status="active",
                data=parameters,
                system_info=SystemInfoModel(),
            ).insert()
            return True
        doc.user_id = user_id
        doc.data = QubitDocument.merge_calib_data(doc.data, parameters)
        doc.system_info.update_time()
        doc.save()
        return False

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
