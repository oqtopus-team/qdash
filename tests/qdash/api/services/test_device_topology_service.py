from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, cast
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from qdash.api.schemas.device_topology import Condition, DeviceTopologyRequest
from qdash.api.services.device_topology_service import DeviceTopologyService
from qdash.common.utils.datetime import now

if TYPE_CHECKING:
    from qdash.repository.protocols import CalibrationNoteRepository, ChipRepository


def _service() -> DeviceTopologyService:
    return DeviceTopologyService(
        chip_repository=cast("ChipRepository", SimpleNamespace()),
        calibration_note_repository=cast("CalibrationNoteRepository", SimpleNamespace()),
    )


def _topology() -> SimpleNamespace:
    return SimpleNamespace(num_qubits=2, couplings=[[0, 1]])


@pytest.mark.parametrize(
    ("cr_direction", "expected_pairs"),
    [
        (None, [(0, 1), (1, 0)]),
        ("mix", [(0, 1), (1, 0)]),
        ("forward", [(0, 1)]),
        ("inverse", [(1, 0)]),
    ],
)
def test_build_couplings_filters_by_cr_direction(
    cr_direction: Literal["forward", "inverse", "mix"] | None,
    expected_pairs: list[tuple[int, int]],
) -> None:
    request = DeviceTopologyRequest(qubits=["0", "1"])
    request.condition.cr_direction = cr_direction
    cr_params: dict[str, dict[str, Any]] = {
        "Q00-Q01": {"duration": 20},
        "Q01-Q00": {"duration": 30},
    }

    couplings = _service()._build_couplings(
        request=request,
        cr_params=cr_params,
        coupling_models={},
        topology=_topology(),
        id_mapping={"0": 0, "1": 1},
    )

    assert [(c.control, c.target) for c in couplings] == expected_pairs


def _condition_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "coupling_fidelity": {"min": 0.8, "max": 1.0, "is_within_24h": True},
        "qubit_fidelity": {"min": 0.9, "max": 1.0, "is_within_24h": True},
        "readout_fidelity": {"min": 0.7, "max": 1.0, "is_within_24h": True},
        "only_maximum_connected": True,
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(
    ("metric", "v2_age_hours", "expected"),
    [
        (None, 1, 0.99),
        (None, 25, 0.95),
        ("zx90_gate_fidelity", 1, 0.95),
        ("zx90_gate_fidelity_v2", 25, 0.25),
    ],
)
def test_build_couplings_uses_fresh_v2_fidelity_by_default(
    metric: str | None, v2_age_hours: int, expected: float
) -> None:
    request = DeviceTopologyRequest(qubits=["0", "1"])
    request.condition.coupling_fidelity.metric = metric
    timestamp = now()
    coupling = SimpleNamespace(
        data={
            "zx90_gate_fidelity": {"value": 0.95, "calibrated_at": timestamp},
            "zx90_gate_fidelity_v2": {
                "value": 0.99,
                "calibrated_at": timestamp - timedelta(hours=v2_age_hours),
            },
        }
    )

    [result] = _service()._build_couplings(
        request, {"Q00-Q01": {}}, {"0-1": coupling}, _topology(), {"0": 0, "1": 1}
    )

    assert result.fidelity == expected


@pytest.mark.parametrize("invalid_v2", [float("nan"), 1.1, -0.1])
def test_build_couplings_falls_back_to_v1_when_v2_fidelity_is_invalid(
    invalid_v2: float,
) -> None:
    request = DeviceTopologyRequest(qubits=["0", "1"])
    timestamp = now()
    coupling = SimpleNamespace(
        data={
            "zx90_gate_fidelity": {"value": 0.95, "calibrated_at": timestamp},
            "zx90_gate_fidelity_v2": {"value": invalid_v2, "calibrated_at": timestamp},
        }
    )

    [result] = _service()._build_couplings(
        request, {"Q00-Q01": {}}, {"0-1": coupling}, _topology(), {"0": 0, "1": 1}
    )

    assert result.fidelity == 0.95


def test_condition_accepts_camel_case_cr_direction() -> None:
    condition = Condition.model_validate(_condition_payload(crDirection="forward"))

    assert condition.cr_direction == "forward"


def test_condition_rejects_unknown_direction_key() -> None:
    with pytest.raises(ValidationError):
        Condition.model_validate(_condition_payload(crDirectionTypo="forward"))


def test_condition_rejects_misspelled_forward_value() -> None:
    with pytest.raises(ValidationError):
        Condition.model_validate(_condition_payload(cr_direction="foward"))


def test_device_topology_request_rejects_top_level_cr_direction() -> None:
    with pytest.raises(ValidationError):
        DeviceTopologyRequest.model_validate({"cr_direction": "forward"})


def test_device_topology_request_accepts_condition_cr_direction() -> None:
    request = DeviceTopologyRequest.model_validate(
        {"condition": _condition_payload(cr_direction="forward")}
    )

    assert request.condition.cr_direction == "forward"


def test_build_device_topology_resolves_chip_with_project_scope() -> None:
    chip_repo = MagicMock()
    chip_repo.find_by_id.return_value = SimpleNamespace(chip_id="chip-1", topology_id="test")
    chip_repo.get_all_qubit_models.return_value = {}
    chip_repo.get_all_coupling_models.return_value = {}
    note_repo = MagicMock()
    note_repo.find_latest_master_by_project.return_value = SimpleNamespace(
        chip_id="chip-1",
        username="alice",
        note={"cr_params": {}, "drag_hpi_params": {}, "drag_pi_params": {}},
        timestamp=None,
    )
    service = DeviceTopologyService(chip_repo, note_repo)
    request = DeviceTopologyRequest(qubits=[])

    with (
        patch("qdash.api.services.device_topology_service.load_topology", return_value=_topology()),
        patch.object(service, "_build_qubits", return_value=[]),
        patch.object(service, "_build_couplings", return_value=[]),
        patch.object(service, "_apply_filters", return_value=([], [])),
    ):
        service.build_device_topology("proj-1", request)

    chip_repo.find_by_id.assert_called_once_with(project_id="proj-1", chip_id="chip-1")
    chip_repo.get_current_chip.assert_not_called()
