from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, cast
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from qdash.api.schemas.device_topology import (
    Condition,
    DeviceTopologyRequest,
    FidelityCondition,
    parse_within,
)
from qdash.api.services.device_topology_gate_durations import (
    CouplingGateDurationEntry,
    DeviceGateDurations,
)
from qdash.api.services.device_topology_service import DeviceTopologyService

if TYPE_CHECKING:
    from qdash.repository.protocols import CalibrationNoteRepository, ChipRepository


def _service() -> DeviceTopologyService:
    return DeviceTopologyService(
        chip_repository=cast("ChipRepository", SimpleNamespace()),
        calibration_note_repository=cast("CalibrationNoteRepository", SimpleNamespace()),
    )


def _topology() -> SimpleNamespace:
    return SimpleNamespace(num_qubits=2, couplings=[[0, 1]])


def _couplings(*entries: tuple[str, str, float]) -> DeviceGateDurations:
    return DeviceGateDurations(
        couplings=tuple(
            CouplingGateDurationEntry(control=control, target=target, rzx90=rzx90)
            for control, target, rzx90 in entries
        )
    )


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
    couplings = _service()._build_couplings(
        request=request,
        gate_durations=_couplings(("0", "1", 20), ("1", "0", 30)),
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
        execution_id="exec-1",
        username="alice",
        note={"gates": {}},
        timestamp=None,
    )
    reader = MagicMock()
    reader.read_device_topology_gate_durations.return_value = {"qubits": {}, "couplings": []}
    service = DeviceTopologyService(
        chip_repo, note_repo, note_reader_provider=lambda _backend: reader
    )
    request = DeviceTopologyRequest(qubits=[])

    with (
        patch("qdash.api.services.device_topology_service.load_topology", return_value=_topology()),
        patch.object(service, "_build_qubits", return_value=[]),
        patch.object(service, "_build_couplings", return_value=[]),
        patch.object(service, "_apply_filters", return_value=([], [])),
    ):
        service.build_device_topology("proj-1", request)

    reader.read_device_topology_gate_durations.assert_called_once_with({"gates": {}})
    chip_repo.find_by_id.assert_called_once_with(project_id="proj-1", chip_id="chip-1")
    chip_repo.get_current_chip.assert_not_called()


_REFERENCE = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)


def _fidelity(**overrides: Any) -> FidelityCondition:
    return FidelityCondition.model_validate({"min": 0.0, "max": 1.0, **overrides})


@pytest.mark.parametrize(
    ("within", "expected_window"),
    [
        ("30m", timedelta(minutes=30)),
        ("6h", timedelta(hours=6)),
        ("48h", timedelta(hours=48)),
        ("3d", timedelta(days=3)),
        ("1w", timedelta(weeks=1)),
        ("2d12h", timedelta(days=2, hours=12)),
        ("1h30m", timedelta(hours=1, minutes=30)),
        ("90s", timedelta(seconds=90)),
        ("  72H  ", timedelta(hours=72)),
        ("1W2D", timedelta(weeks=1, days=2)),
    ],
)
def test_within_accepts_relative_durations(within: str, expected_window: timedelta) -> None:
    condition = _fidelity(within=within)

    assert condition.within == within.strip()
    assert parse_within(within) == expected_window
    assert condition.resolve_cutoff(_REFERENCE) == _REFERENCE - expected_window


@pytest.mark.parametrize("within", ["all", "none", "ALL", " None "])
def test_within_accepts_unlimited_keywords(within: str) -> None:
    condition = _fidelity(within=within)

    assert parse_within(within) is None
    assert condition.resolve_cutoff(_REFERENCE) is None


@pytest.mark.parametrize(
    ("within", "expected_cutoff"),
    [
        ("2026-12-08T09:00:00+09:00", datetime(2026, 12, 8, 0, 0, tzinfo=UTC)),
        ("2026-12-08T00:00:00Z", datetime(2026, 12, 8, 0, 0, tzinfo=UTC)),
        ("2026-12-08T09:00:00", datetime(2026, 12, 8, 9, 0, tzinfo=UTC)),
        ("2026-12-08", datetime(2026, 12, 8, 0, 0, tzinfo=UTC)),
    ],
)
def test_within_accepts_iso8601_cutoffs(within: str, expected_cutoff: datetime) -> None:
    cutoff = _fidelity(within=within).resolve_cutoff(_REFERENCE)

    assert cutoff == expected_cutoff
    assert cutoff is not None
    assert cutoff.tzinfo is not None


@pytest.mark.parametrize(
    "within",
    [
        "",
        "   ",
        "0h",
        "0d0h",
        "-5h",
        "abc",
        "12345",
        "20261208",
        "24x",
        "h",
        "6h3d",
        "6h6h",
        "2026-13-40",
        "0001-01-01T00:00:00+01:00",
        "9999-12-31T23:59:59-01:00",
        "\uff16h",
        "\u0666h",
        "\uff12\uff10\uff12\uff16-12-08",
    ],
)
def test_within_rejects_invalid_values(within: str) -> None:
    with pytest.raises(ValidationError, match="within"):
        _fidelity(within=within)


def test_within_rejects_invalid_value_in_request_payload() -> None:
    payload = _condition_payload(
        qubit_fidelity={"min": 0.9, "max": 1.0, "within": "24x"},
    )

    with pytest.raises(ValidationError):
        DeviceTopologyRequest.model_validate({"condition": payload})


@pytest.mark.parametrize(
    ("overrides", "expected_cutoff"),
    [
        ({}, _REFERENCE - timedelta(hours=24)),
        ({"is_within_24h": True}, _REFERENCE - timedelta(hours=24)),
        ({"is_within_24h": False}, None),
        ({"is_within_24h": True, "within": "72h"}, _REFERENCE - timedelta(hours=72)),
        ({"is_within_24h": True, "within": "all"}, None),
        ({"is_within_24h": False, "within": "6h"}, _REFERENCE - timedelta(hours=6)),
    ],
)
def test_resolve_cutoff_precedence(
    overrides: dict[str, Any], expected_cutoff: datetime | None
) -> None:
    assert _fidelity(**overrides).resolve_cutoff(_REFERENCE) == expected_cutoff


def _measured(value: float, age: timedelta) -> dict[str, Any]:
    return {"value": value, "calibrated_at": (_REFERENCE - age).isoformat()}


def _request_with(
    *,
    qubit: dict[str, Any] | None = None,
    readout: dict[str, Any] | None = None,
    coupling: dict[str, Any] | None = None,
) -> DeviceTopologyRequest:
    return DeviceTopologyRequest(
        qubits=["0", "1"],
        condition=Condition(
            qubit_fidelity=_fidelity(**(qubit or {})),
            readout_fidelity=_fidelity(**(readout or {})),
            coupling_fidelity=_fidelity(**(coupling or {})),
        ),
    )


def _qubit_model(age: timedelta) -> SimpleNamespace:
    return SimpleNamespace(
        data={
            "x90_gate_fidelity": _measured(0.99, age),
            "t1": _measured(50.0, age),
            "t2_echo": _measured(40.0, age),
            "readout_fidelity_0": _measured(0.95, age),
            "readout_fidelity_1": _measured(0.85, age),
        }
    )


def _build_qubit(request: DeviceTopologyRequest, age: timedelta) -> Any:
    topology = SimpleNamespace(
        num_qubits=2,
        couplings=[[0, 1]],
        qubits={0: SimpleNamespace(row=0, col=0), 1: SimpleNamespace(row=0, col=1)},
    )
    qubits = _service()._build_qubits(
        request=request,
        qubit_models=cast("Any", {"0": _qubit_model(age)}),
        topology=topology,
        id_mapping={"0": 0, "1": 1},
        gate_durations=DeviceGateDurations(),
        reference=_REFERENCE,
    )
    assert len(qubits) == 1
    return qubits[0]


def _is_fresh_qubit(qubit: Any) -> bool:
    return bool(qubit.fidelity == 0.99 and qubit.qubit_lifetime.t1 == 50.0)


def _is_fresh_readout(qubit: Any) -> bool:
    return bool(qubit.meas_error.prob_meas1_prep0 == pytest.approx(0.05))


@pytest.mark.parametrize(
    ("qubit_condition", "age", "expected_fresh"),
    [
        ({"within": "6h"}, timedelta(hours=5), True),
        ({"within": "6h"}, timedelta(hours=7), False),
        ({"within": "3d"}, timedelta(hours=48), True),
        ({"within": "3d"}, timedelta(days=4), False),
        ({}, timedelta(hours=23), True),
        ({}, timedelta(hours=25), False),
        ({"is_within_24h": False}, timedelta(days=365), True),
        ({"within": "all"}, timedelta(days=365), True),
        ({"within": "none"}, timedelta(days=365), True),
        ({"within": "2026-12-08"}, timedelta(hours=11), True),
        ({"within": "2026-12-08"}, timedelta(hours=13), False),
        ({"within": "2026-12-08T18:00:00+09:00"}, timedelta(hours=2), True),
        ({"within": "2026-12-08T18:00:00+09:00"}, timedelta(hours=4), False),
    ],
)
def test_build_qubits_applies_qubit_freshness_window(
    qubit_condition: dict[str, Any], age: timedelta, expected_fresh: bool
) -> None:
    qubit = _build_qubit(_request_with(qubit=qubit_condition, readout={"within": "all"}), age)

    assert _is_fresh_qubit(qubit) is expected_fresh
    if not expected_fresh:
        assert qubit.fidelity == 0.25
        assert qubit.qubit_lifetime.t1 == 100.0
        assert qubit.qubit_lifetime.t2 == 100.0


def test_build_qubits_uses_readout_condition_independently() -> None:
    age = timedelta(hours=48)

    stale_readout = _build_qubit(
        _request_with(qubit={"within": "all"}, readout={"within": "24h"}), age
    )
    fresh_readout = _build_qubit(
        _request_with(qubit={"within": "24h"}, readout={"within": "72h"}), age
    )

    assert _is_fresh_qubit(stale_readout)
    assert not _is_fresh_readout(stale_readout)
    assert stale_readout.meas_error.readout_assignment_error == pytest.approx(0.75)
    assert not _is_fresh_qubit(fresh_readout)
    assert _is_fresh_readout(fresh_readout)
    assert fresh_readout.meas_error.readout_assignment_error == pytest.approx(0.1)


@pytest.mark.parametrize(
    ("coupling_condition", "age", "expected_fidelity"),
    [
        ({"within": "1h30m"}, timedelta(hours=1), 0.97),
        ({"within": "1h30m"}, timedelta(hours=2), 0.25),
        ({}, timedelta(hours=30), 0.25),
        ({"within": "all"}, timedelta(days=30), 0.97),
        ({"within": "2026-12-01T00:00:00Z"}, timedelta(days=3), 0.97),
        ({"within": "2026-12-08T00:00:00Z"}, timedelta(days=3), 0.25),
    ],
)
def test_build_couplings_applies_coupling_freshness_window(
    coupling_condition: dict[str, Any], age: timedelta, expected_fidelity: float
) -> None:
    request = _request_with(qubit={"within": "1h"}, coupling=coupling_condition)
    coupling_models = {
        "0-1": SimpleNamespace(data={"zx90_gate_fidelity": _measured(0.97, age)}),
    }

    couplings = _service()._build_couplings(
        request=request,
        gate_durations=_couplings(("0", "1", 20)),
        coupling_models=cast("Any", coupling_models),
        topology=_topology(),
        id_mapping={"0": 0, "1": 1},
        reference=_REFERENCE,
    )

    assert [c.fidelity for c in couplings] == [expected_fidelity]


def test_build_couplings_indexes_cr_params_and_applies_exclusions_once() -> None:
    request = DeviceTopologyRequest(
        qubits=["0", "1", "2"],
        exclude_couplings=["2-1"],
    )
    gate_durations = _couplings(
        ("0", "1", 20),
        ("1", "2", 30),
        ("1", "0", 40),
        ("2", "1", 50),
        ("3", "2", 60),
    )

    couplings = _service()._build_couplings(
        request=request,
        gate_durations=gate_durations,
        coupling_models={},
        topology=SimpleNamespace(num_qubits=4, couplings=[[0, 1], [1, 2], [2, 3]]),
        id_mapping={"0": 0, "1": 1, "2": 2},
    )

    # Grouped by control in request order, note order within a control; 1-2 and 2-1 are
    # excluded in either direction, and qubit 3 is not requested.
    assert [(c.control, c.target, c.gate_duration.rzx90) for c in couplings] == [
        (0, 1, 20),
        (1, 0, 40),
    ]


def test_build_couplings_parses_exclusions_only_when_a_coupling_is_built() -> None:
    malformed = DeviceTopologyRequest(qubits=["0"], exclude_couplings=["0-1-2"])

    # No candidate coupling: the malformed exclusion is never parsed, as before.
    assert (
        _service()._build_couplings(
            request=malformed,
            gate_durations=_couplings(("1", "0", 20)),
            coupling_models={},
            topology=_topology(),
            id_mapping={"0": 0, "1": 1},
        )
        == []
    )
