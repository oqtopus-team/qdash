from typing import Any

import pytest
from qdash_qubex_emulator.manifest import MANIFEST as EMULATOR_MANIFEST

from qdash.api.lib.backend_manifest import (
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.services.device_topology_gate_durations import (
    DEFAULT_GATE_DURATION,
    CouplingGateDurationEntry,
    DeviceGateDurations,
    backend_note_reader,
)
from qdash.plugin_sdk import BackendManifest
from qdash_qubex.device_topology import (
    DEVICE_TOPOLOGY_NOTE_READER,
    QubexDeviceTopologyNoteReader,
)
from qdash_qubex.manifest import MANIFEST

NOTE: dict[str, Any] = {
    "drag_hpi_params": {
        "Q00": {"duration": 16, "amplitude": 0.1},
        "Q01": {"duration": 24},
        "Q02": {"amplitude": 0.1},
        "Q03": {"duration": None},
        "Q04": {"duration": 0},
        "R0": {"duration": 99},
    },
    "drag_pi_params": {"Q00": {"duration": 32}, "Q031": {"duration": 40}},
    "cr_params": {
        "Q31-Q29": {"duration": 100, "cr_amplitude": 0.5},
        "Q00-Q01": {"duration": 80},
        "Q01-Q00": {},
        "Q02-Q03-Q04": {"duration": 1},
        "Q05": {"duration": 1},
        "QA-Q01": {"duration": 1},
    },
}


def test_reader_converts_labels_to_qids_and_keeps_note_order() -> None:
    payload = DEVICE_TOPOLOGY_NOTE_READER.read_device_topology_gate_durations(NOTE)

    assert payload == {
        "qubits": {
            "0": {"sx": 16, "x": 32},
            "1": {"sx": 24},
            "4": {"sx": 0},
            "31": {"x": 40},
        },
        "couplings": [
            {"control": "31", "target": "29", "rzx90": 100},
            {"control": "0", "target": "1", "rzx90": 80},
            {"control": "1", "target": "0"},
        ],
    }


@pytest.mark.parametrize("missing", ["cr_params", "drag_hpi_params", "drag_pi_params"])
def test_reader_rejects_a_note_without_a_gate_section(missing: str) -> None:
    note = {key: value for key, value in NOTE.items() if key != missing}

    with pytest.raises(ValueError, match=f"no '{missing}' section"):
        DEVICE_TOPOLOGY_NOTE_READER.read_device_topology_gate_durations(note)


@pytest.mark.parametrize("manifest", [MANIFEST, EMULATOR_MANIFEST], ids=lambda m: m.name)
def test_qubex_manifests_list_the_reader(manifest: Any) -> None:
    assert manifest.get_capability(QubexDeviceTopologyNoteReader) is DEVICE_TOPOLOGY_NOTE_READER


def test_reader_payload_feeds_the_core_device_topology() -> None:
    durations = DeviceGateDurations.from_payload(
        DEVICE_TOPOLOGY_NOTE_READER.read_device_topology_gate_durations(
            {
                "drag_hpi_params": {"Q00": {"duration": 16}},
                "drag_pi_params": {"Q01": {"duration": 40}},
                "cr_params": {"Q01-Q00": {"duration": 120}, "Q00-Q01": {}},
            }
        )
    )

    assert (durations.qubit_sx("0"), durations.qubit_x("0")) == (16, DEFAULT_GATE_DURATION)
    assert (durations.qubit_sx("1"), durations.qubit_x("1")) == (DEFAULT_GATE_DURATION, 40)
    assert durations.couplings == (
        CouplingGateDurationEntry("1", "0", 120),
        CouplingGateDurationEntry("0", "1", DEFAULT_GATE_DURATION),
    )


def test_core_resolves_the_qubex_reader_when_another_backend_is_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_lab")
    register_backend_manifest(BackendManifest(name="custom_lab"))
    register_backend_manifest(MANIFEST)
    try:
        assert backend_note_reader("qubex") is DEVICE_TOPOLOGY_NOTE_READER
    finally:
        clear_backend_manifest_cache()
