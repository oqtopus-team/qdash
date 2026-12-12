"""Tests for chip deletion and its impact report over the chip admin repository."""

from unittest.mock import MagicMock

import pytest
from starlette.exceptions import HTTPException

from qdash.api.services.chip import ChipService
from qdash.datamodel.note import NoteModel
from qdash.repository.chip_admin import (
    ChipDeletionCounts,
    ChipEntityCounts,
    MongoChipAdminRepository,
)


def _service(admin: MagicMock) -> ChipService:
    return ChipService(MagicMock(), MagicMock(), MagicMock(), chip_admin_repository=admin)


def _admin(*, exists: bool = True) -> MagicMock:
    admin = MagicMock(spec=MongoChipAdminRepository)
    admin.find_global_note.return_value = NoteModel() if exists else None
    return admin


def test_missing_chip_is_reported_as_404_before_anything_is_counted() -> None:
    admin = _admin(exists=False)
    service = _service(admin)

    with pytest.raises(HTTPException) as impact:
        service.get_deletion_impact(project_id="p", chip_id="c")
    with pytest.raises(HTTPException) as deletion:
        service.delete_chip(project_id="p", chip_id="c", force=True)

    assert impact.value.status_code == deletion.value.status_code == 404
    admin.count_deletion_impact.assert_not_called()
    admin.delete_chip.assert_not_called()


def test_deletion_impact_reports_every_referencing_row() -> None:
    admin = _admin()
    admin.count_deletion_impact.return_value = ChipDeletionCounts(
        qubits=0,
        couplings=0,
        task_results=3,
        qubit_history_snapshots=4,
        coupling_history_snapshots=5,
        cooldowns_referencing=1,
    )

    impact = _service(admin).get_deletion_impact(project_id="p", chip_id="c")

    assert impact.model_dump() == {
        "chip_id": "c",
        "qubits": 0,
        "couplings": 0,
        "task_results": 3,
        "qubit_history_snapshots": 4,
        "coupling_history_snapshots": 5,
        "cooldowns_referencing": 1,
        "can_delete_safely": True,
    }


def test_delete_chip_with_rows_needs_force() -> None:
    admin = _admin()
    admin.count_entities.return_value = ChipEntityCounts(qubits=2, couplings=1)
    service = _service(admin)

    with pytest.raises(HTTPException) as refused:
        service.delete_chip(project_id="p", chip_id="c", force=False)

    assert refused.value.status_code == 409
    assert "2 qubit(s) and 1 coupling(s)" in refused.value.detail
    admin.delete_chip.assert_not_called()

    result = service.delete_chip(project_id="p", chip_id="c", force=True)

    assert result.message == "Chip c deleted"
    admin.delete_chip.assert_called_once_with("p", "c")


def test_delete_empty_chip_needs_no_force() -> None:
    admin = _admin()
    admin.count_entities.return_value = ChipEntityCounts(qubits=0, couplings=0)

    _service(admin).delete_chip(project_id="p", chip_id="c", force=False)

    admin.delete_chip.assert_called_once_with("p", "c")
