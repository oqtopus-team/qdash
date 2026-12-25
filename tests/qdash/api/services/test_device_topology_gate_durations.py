from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest

from qdash.api.lib.backend_manifest import (
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.lib.errors import ValidationError
from qdash.api.schemas.device_topology import DeviceTopologyRequest
from qdash.api.services import device_topology_gate_durations, device_topology_service
from qdash.api.services.device_topology_gate_durations import (
    DEFAULT_GATE_DURATION,
    CouplingGateDurationEntry,
    DeviceGateDurations,
    GateDurationsPayload,
    backend_note_reader,
    find_note_reader,
)
from qdash.api.services.device_topology_service import DeviceTopologyService
from qdash.plugin_sdk import BackendCapability, BackendManifest

PAYLOAD: GateDurationsPayload = {
    "qubits": {"0": {"sx": 16, "x": 32}, "1": {"x": 48}},
    "couplings": [
        {"control": "1", "target": "0", "rzx90": 100},
        {"control": "0", "target": "1"},
        {"control": "1", "target": "2", "rzx90": 0},
    ],
}


@dataclass(frozen=True)
class _Reader(BackendCapability):
    payload: Any = None

    def read_device_topology_gate_durations(self, note: Mapping[str, Any]) -> Any:
        return self.payload


@pytest.mark.parametrize(
    "module", [device_topology_service, device_topology_gate_durations], ids=lambda m: m.__name__
)
def test_core_device_topology_reads_no_backend_note_keys(module: object) -> None:
    source = Path(cast("Any", module).__file__).read_text(encoding="utf-8")

    for key in ("cr_params", "drag_hpi_params", "drag_pi_params", "qubex", "Qubex"):
        assert key not in source


def test_from_payload_keeps_recorded_durations_and_defaults_missing_ones() -> None:
    durations = DeviceGateDurations.from_payload(PAYLOAD)

    assert (durations.qubit_sx("0"), durations.qubit_x("0")) == (16, 32)
    assert (durations.qubit_sx("1"), durations.qubit_x("1")) == (DEFAULT_GATE_DURATION, 48)
    assert durations.qubit_x("7") == DEFAULT_GATE_DURATION
    assert durations.couplings_by_control() == {
        "1": [
            CouplingGateDurationEntry("1", "0", 100),
            CouplingGateDurationEntry("1", "2", 0),
        ],
        "0": [CouplingGateDurationEntry("0", "1", DEFAULT_GATE_DURATION)],
    }


def test_find_note_reader_matches_a_capability_by_its_method() -> None:
    reader = _Reader()

    assert find_note_reader(BackendManifest(name="lab", capabilities=(reader,))) is reader
    assert find_note_reader(BackendManifest(name="lab")) is None


@pytest.fixture
def lab_backends(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Reader]:
    """``custom_lab`` is the default backend and has no reader; ``lab_reader`` has one."""
    reader = _Reader(PAYLOAD)
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_lab")
    register_backend_manifest(BackendManifest(name="custom_lab", label="Custom lab"))
    register_backend_manifest(BackendManifest(name="lab_reader", capabilities=(reader,)))
    yield reader
    clear_backend_manifest_cache()


def test_backend_note_reader_resolves_the_named_backend(lab_backends: _Reader) -> None:
    assert backend_note_reader("lab_reader") is lab_backends


@pytest.mark.parametrize("backend", [None, "custom_lab"])
def test_backend_note_reader_rejects_a_backend_without_reader(
    lab_backends: _Reader, backend: str | None
) -> None:
    with pytest.raises(ValidationError, match="not available for backend 'Custom lab'") as raised:
        backend_note_reader(backend)

    assert raised.value.status_code == 400


def _topology_repos(
    backend: str | None, execution_id: str = "exec-1"
) -> tuple[Any, Any, Any, list[tuple[str, ...]]]:
    """Chip, note, and execution repositories for a two-qubit chip ``chip-1``."""
    lookups: list[tuple[str, ...]] = []

    def find_on_chip(project_id: str, chip_id: str, execution_id: str) -> Any:
        lookups.append((project_id, chip_id, execution_id))
        return None if backend is None else SimpleNamespace(backend=backend)

    chip_repo = SimpleNamespace(
        find_by_id=lambda **_: SimpleNamespace(chip_id="chip-1", topology_id="test"),
        get_all_qubit_models=lambda *_: {
            "0": SimpleNamespace(data={}),
            "1": SimpleNamespace(data={}),
        },
        get_all_coupling_models=lambda *_: {},
    )
    note_repo = SimpleNamespace(
        find_latest_master_by_project=lambda **_: SimpleNamespace(
            chip_id="chip-1", execution_id=execution_id, note={}, timestamp=None
        )
    )
    execution_repo = SimpleNamespace(find_on_chip=find_on_chip)
    return chip_repo, note_repo, execution_repo, lookups


_TOPOLOGY = SimpleNamespace(
    num_qubits=2,
    couplings=[[0, 1]],
    qubits={0: SimpleNamespace(row=0, col=0), 1: SimpleNamespace(row=0, col=1)},
)
_OPEN_REQUEST = {
    "qubits": ["0", "1"],
    "condition": {
        "coupling_fidelity": {"min": 0.0, "max": 1.0},
        "qubit_fidelity": {"min": 0.0, "max": 1.0},
        "readout_fidelity": {"min": 0.0, "max": 1.0},
        "only_maximum_connected": False,
    },
}


def _build(service: DeviceTopologyService) -> Any:
    request = DeviceTopologyRequest.model_validate(_OPEN_REQUEST)
    with patch.object(device_topology_service, "load_topology", return_value=_TOPOLOGY):
        return service.build_device_topology("proj-1", request)


def test_build_device_topology_reads_the_note_with_its_execution_backend(
    lab_backends: _Reader,
) -> None:
    chip_repo, note_repo, execution_repo, lookups = _topology_repos("lab_reader")
    service = DeviceTopologyService(chip_repo, note_repo, execution_repository=execution_repo)

    device = _build(service)

    assert lookups == [("proj-1", "chip-1", "exec-1")]
    assert [c.gate_duration.rzx90 for c in device.couplings] == [DEFAULT_GATE_DURATION, 100]


@pytest.mark.parametrize(
    ("backend", "execution_id"),
    [("custom_lab", "exec-1"), (None, "exec-1"), ("", "exec-1"), ("lab_reader", "")],
    ids=["unsupported-backend", "execution-missing", "backend-unrecorded", "no-execution-id"],
)
def test_build_device_topology_rejects_a_note_whose_backend_has_no_reader(
    lab_backends: _Reader, backend: str | None, execution_id: str
) -> None:
    chip_repo, note_repo, execution_repo, _ = _topology_repos(backend, execution_id)
    service = DeviceTopologyService(chip_repo, note_repo, execution_repository=execution_repo)

    # Without a recorded backend the default backend, custom_lab, is used.
    with pytest.raises(ValidationError, match="not available for backend 'Custom lab'"):
        _build(service)


def test_build_device_topology_uses_the_reader_gate_durations() -> None:
    chip_repo = SimpleNamespace(
        find_by_id=lambda **_: SimpleNamespace(chip_id="chip-1", topology_id="test"),
        get_all_qubit_models=lambda *_: {
            "0": SimpleNamespace(data={}),
            "1": SimpleNamespace(data={}),
        },
        get_all_coupling_models=lambda *_: {},
    )
    note_repo = SimpleNamespace(
        find_latest_master_by_project=lambda **_: SimpleNamespace(
            chip_id="chip-1", execution_id="exec-1", note={}, timestamp=None
        )
    )
    service = DeviceTopologyService(
        cast("Any", chip_repo),
        cast("Any", note_repo),
        note_reader_provider=lambda _backend: _Reader(PAYLOAD),
    )
    topology = SimpleNamespace(
        num_qubits=2,
        couplings=[[0, 1]],
        qubits={0: SimpleNamespace(row=0, col=0), 1: SimpleNamespace(row=0, col=1)},
    )
    request = DeviceTopologyRequest.model_validate(
        {
            "qubits": ["0", "1"],
            "condition": {
                "coupling_fidelity": {"min": 0.0, "max": 1.0},
                "qubit_fidelity": {"min": 0.0, "max": 1.0},
                "readout_fidelity": {"min": 0.0, "max": 1.0},
                "only_maximum_connected": False,
            },
        }
    )

    with patch.object(device_topology_service, "load_topology", return_value=topology):
        device = service.build_device_topology("proj-1", request)

    assert [(q.physical_id, q.gate_duration.sx, q.gate_duration.x) for q in device.qubits] == [
        (0, 16, 32),
        (1, DEFAULT_GATE_DURATION, 48),
    ]
    assert [(c.control, c.target, c.gate_duration.rzx90) for c in device.couplings] == [
        (0, 1, DEFAULT_GATE_DURATION),
        (1, 0, 100),
    ]


def test_build_device_topology_reports_missing_note_before_the_reader() -> None:
    note_repo = SimpleNamespace(find_latest_master_by_project=lambda **_: None)

    def _no_reader(_backend: str | None) -> Any:
        raise AssertionError

    service = DeviceTopologyService(
        cast("Any", SimpleNamespace()), cast("Any", note_repo), note_reader_provider=_no_reader
    )

    with pytest.raises(ValueError, match="No master calibration note found for project p"):
        service.build_device_topology("p", DeviceTopologyRequest(qubits=[]))
