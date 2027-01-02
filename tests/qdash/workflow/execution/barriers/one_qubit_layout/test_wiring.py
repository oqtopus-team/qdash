"""The scheduler loads ``wiring.yaml`` through the shared loader.

The loader supports the chip-keyed and the group-keyed formats, an explicit
path or the wiring file the backend declares.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
import yaml
from typing_extensions import override

from qdash.plugin_sdk import BackendCapability, BaseBackend, WiringCapability
from qdash.workflow.planning.wiring import (
    declared_wiring_path,
    load_optional_wiring_config,
)

if TYPE_CHECKING:
    from pathlib import Path

MUX_0 = {"mux": 0, "ctrl": [f"Q73A-{i}" for i in range(4)], "read_out": "Q73A-8"}
MUX_1 = {"mux": 1, "ctrl": [f"R21B-{i}" for i in range(4)], "read_out": "R21B-8"}
MUX_2 = {"mux": 2, "ctrl": [f"S159A-{i}" for i in range(4)], "read_out": "S159A-8"}


def _write(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def test_chip_keyed_format_selects_only_that_chip(tmp_path: Path) -> None:
    path = _write(tmp_path / "wiring.yaml", {"other": [MUX_2], "chip-x": [MUX_0, MUX_1]})

    assert load_optional_wiring_config("chip-x", path) == [MUX_0, MUX_1]
    assert load_optional_wiring_config("chip-x", str(path)) == [MUX_0, MUX_1]


def test_group_keyed_format_flattens_groups_in_file_order(tmp_path: Path) -> None:
    path = _write(tmp_path / "wiring.yaml", {"B1": [MUX_2], "A2": [MUX_0, MUX_1]})

    assert load_optional_wiring_config("chip-x", path) == [MUX_2, MUX_0, MUX_1]


def test_default_path_comes_from_the_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "wiring.yaml", {"chip-x": [MUX_0]})
    requested: list[str] = []

    @dataclass(frozen=True)
    class RecordingWiring(WiringCapability):
        @override
        def wiring_config_path(self, chip_id: str) -> Path:
            requested.append(chip_id)
            return path

    class WiredBackend(BaseBackend):
        capabilities: ClassVar[tuple[BackendCapability, ...]] = (RecordingWiring(),)

    monkeypatch.setattr(
        "qdash.workflow.backends.registry.backend_class",
        lambda name=None: WiredBackend if name == "wired" else BaseBackend,
    )

    assert declared_wiring_path("chip-x", backend_name="wired") == path
    assert load_optional_wiring_config("chip-x", None, backend_name="wired") == [MUX_0]
    assert requested == ["chip-x", "chip-x"]


def test_backend_without_wiring_declares_no_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "qdash.workflow.backends.registry.backend_class", lambda name=None: BaseBackend
    )

    assert declared_wiring_path("chip-x", backend_name="custom") is None
    assert load_optional_wiring_config("chip-x", None, backend_name="custom") is None


def test_qubex_and_fake_default_to_the_qubex_wiring_file() -> None:
    from qdash.workflow.backends.adapters import resolve_backend_class_capability
    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.config.paths import get_qubex_paths
    from qdash_qubex_emulator.backend import QubexEmulatorBackend

    expected = get_qubex_paths().wiring_yaml("chip-x")
    for backend in (QubexBackend, QubexEmulatorBackend):
        wiring = resolve_backend_class_capability(backend, WiringCapability)
        assert wiring is not None
        assert wiring.wiring_config_path("chip-x") == expected


def test_missing_file_raises_file_not_found(tmp_path: Path) -> None:
    missing = tmp_path / "absent.yaml"

    with pytest.raises(FileNotFoundError, match="Wiring config not found"):
        load_optional_wiring_config("chip-x", missing)
