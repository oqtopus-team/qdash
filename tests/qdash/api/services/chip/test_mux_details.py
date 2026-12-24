"""Tests for listing every multiplexer of a chip."""

from unittest.mock import MagicMock

import pytest
from starlette.exceptions import HTTPException

from qdash.api.services.chip import ChipService
from qdash.api.services.chip import service as chip_service_module
from qdash.datamodel.chip import ChipModel
from qdash.datamodel.system_info import SystemInfoModel


def _service(chip: ChipModel | None) -> tuple[ChipService, MagicMock, MagicMock]:
    chips = MagicMock()
    chips.find_by_id.return_value = chip
    results = MagicMock()
    results.find_latest_mux_tasks.return_value = []
    return ChipService(chips, MagicMock(), results), chips, results


def test_list_mux_details_reads_the_chip_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chip_service_module, "get_task_names", lambda: ["CheckRabi"])
    chip = ChipModel(
        chip_id="chip-1",
        username="alice",
        size=8,
        topology_id=None,
        installed_at="2026-12-01",
        system_info=SystemInfoModel(),
    )
    service, chips, results = _service(chip)

    muxes = service.list_mux_details("project-1", "chip-1")

    chips.find_by_id.assert_called_once_with("project-1", "chip-1")
    # Without a topology, MUX membership is the legacy ``qid // 4``.
    assert {mux_id: detail.qids for mux_id, detail in muxes.items()} == {
        0: ["0", "1", "2", "3"],
        1: ["4", "5", "6", "7"],
    }
    results.find_latest_mux_tasks.assert_called_once()


def test_list_mux_details_of_missing_chip_is_not_found() -> None:
    service, _, results = _service(None)

    with pytest.raises(HTTPException) as raised:
        service.list_mux_details("project-1", "missing")

    assert raised.value.status_code == 404
    assert raised.value.detail == "Chip missing not found in project project-1"
    results.find_latest_mux_tasks.assert_not_called()
