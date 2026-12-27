"""Tests for the size limit of an import plan."""

from typing import Any

import pytest

from qdash.api.schemas.project_import import MAX_IMPORT_ITEMS, ProjectImportRequest
from qdash.api.services.project_import import plan as plan_module
from qdash.api.services.project_import.plan import ImportSnapshot, build_plan
from qdash.api.services.project_import.source import ImportSource
from qdash.common.errors import ValidationError
from qdash.common.utils.datetime import now
from qdash.datamodel.chip import ChipModel
from qdash.datamodel.system_info import SystemInfoModel

IDS = [f"{index}" for index in range(2048)]
NAMES = [f"p{index}" for index in range(2048)]


def _snapshot(parameters: dict[str, Any]) -> ImportSnapshot:
    return ImportSnapshot(
        source=ImportSource(source_kind="project", source_project_id="src", source_chip_id="chipA"),
        source_chip=ChipModel(
            chip_id="chipA",
            username="alice",
            size=2048,
            installed_at=now(),
            system_info=SystemInfoModel(),
        ),
        destination_chip=None,
        source_targets={"qubit": dict.fromkeys(IDS, parameters), "coupling": {}},
        destination_targets={"qubit": {}, "coupling": {}},
        lineage={},
    )


def _request(**selection: Any) -> ProjectImportRequest:
    return ProjectImportRequest(source_project_id="src", source_chip_id="chipA", **selection)


@pytest.mark.parametrize("parameters", [{}, {name: {"value": 1.0} for name in NAMES}])
def test_a_huge_selection_stops_at_the_limit(
    monkeypatch: pytest.MonkeyPatch, parameters: dict[str, Any]
) -> None:
    created = 0
    planned_item = plan_module.PlannedItem

    def counting(**fields: Any) -> plan_module.PlannedItem:
        nonlocal created
        created += 1
        return planned_item(**fields)

    monkeypatch.setattr(plan_module, "PlannedItem", counting)

    with pytest.raises(ValidationError, match="more than the 10000 items") as raised:
        build_plan(
            _request(qids=IDS, parameter_names=NAMES),
            _snapshot(parameters),
            max_items=MAX_IMPORT_ITEMS,
        )

    assert raised.value.status_code == 422
    assert created == MAX_IMPORT_ITEMS + 1


def test_a_plan_may_hold_exactly_the_limit() -> None:
    request = _request(qids=["0"], parameter_names=["p0", "p1"])
    snapshot = _snapshot({})

    # The two parameters and the chip that would be created.
    assert len(build_plan(request, snapshot, max_items=3).items) == 3
    with pytest.raises(ValidationError):
        build_plan(request, snapshot, max_items=2)
