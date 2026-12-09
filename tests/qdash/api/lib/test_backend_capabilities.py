"""Tests for the API's per-backend capability registry."""

import pytest

from qdash.api.lib.backend_capabilities import FAKE, QUBEX, get_backend_capabilities
from qdash.common.mux_mapping import MuxMapping

# MUX 0 lists its qubits out of Qubex's slot order.
_REORDERED = MuxMapping.from_groups({0: ["1", "0", "2", "3"]})


def test_default_backend_resolves_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "fake")

    assert get_backend_capabilities() is FAKE


def test_qubex_keeps_its_file_tree_session_and_mux_rules() -> None:
    caps = get_backend_capabilities("qubex")

    assert caps is QUBEX
    assert caps.config_tree
    assert caps.parameter_yaml_sync
    assert caps.session_readout_duration
    assert caps.source_dependencies == ("qubex", "qubecalib")
    assert caps.display_name == "Qubex"
    assert caps.validate_mux_mapping(_REORDERED)


def test_fake_reads_the_tree_but_never_writes_back_or_rejects_layouts() -> None:
    caps = get_backend_capabilities("fake")

    assert caps.config_tree
    assert not caps.parameter_yaml_sync
    assert caps.session_readout_duration
    assert caps.validate_mux_mapping(_REORDERED) == []


def test_unknown_backend_is_database_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "my_backend")

    caps = get_backend_capabilities()

    assert caps.name == "my_backend"
    assert caps.display_name == "my_backend"
    assert not caps.config_tree
    assert caps.config_tree_base() is None
    assert caps.wiring_path("chip-1") is None
    assert not caps.parameter_yaml_sync
    assert not caps.session_readout_duration
    assert caps.source_dependencies == ()
    assert caps.validate_mux_mapping(_REORDERED) == []


@pytest.mark.parametrize("backend", ["qubex", "fake"])
def test_tree_backends_lock_against_the_same_wiring_as_the_workflow(backend: str) -> None:
    from qdash.backends.qubex.paths import resolve_qubex_config_dir
    from qdash.workflow.backends.registry import backend_class

    caps = get_backend_capabilities(backend)

    assert caps.wiring_path("chip-1") == backend_class(backend).resource_wiring_path("chip-1")
    assert caps.wiring_path("chip-1") == resolve_qubex_config_dir() / "chip-1/config/wiring.yaml"
