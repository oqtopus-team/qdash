"""Qubex reads a params overlay that adds frequencies wired qubits lack.

Qubex activates a qubit only when both frequency files resolve it, and
``meta.default`` does not cover qubits missing from ``data``. The overlay fills
those qubits at runtime without touching any file on disk.
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

from qdash.common.config.params_updater import YamlParamsUpdater
from qdash.common.mux_mapping import MuxMapping
from qdash.workflow.engine.backend.qubex import QubexBackend
from qdash.workflow.engine.backend.qubex_params_overlay import prepare_qubex_params_overlay

CHIP_ID = "64Qv4"
MUX09 = ["Q36", "Q37", "Q38", "Q39"]


def _write(path: Path, payload: Any) -> None:
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


def _read(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


CONTROL = {"Q36": 7.1, "Q37": 7.2, "Q39": 7.3}
READOUT = {"Q36": 10.1, "Q37": 10.2, "Q38": 10.3, "Q39": 10.4}


@pytest.fixture
def chip(tmp_path: Path) -> tuple[Path, Path]:
    """The a1-dev layout: MUX 9 is wired, control_frequency.yaml omits Q38."""
    config_dir = tmp_path / "config"
    params_dir = tmp_path / "params"
    config_dir.mkdir()
    params_dir.mkdir()
    _write(config_dir / "chip.yaml", {CHIP_ID: {"name": CHIP_ID, "n_qubits": 64}})
    _write(
        config_dir / "wiring.yaml",
        {CHIP_ID: [{"mux": 9, "ctrl": ["B1:1", "B1:2", "B1:3", "B1:4"], "read_out": "B1:0"}]},
    )
    _write(config_dir / "box.yaml", {"B1": {"type": "quel1-a"}})
    _write(params_dir / "control_frequency.yaml", {"meta": {"unit": "GHz"}, "data": CONTROL})
    _write(params_dir / "readout_frequency.yaml", {"meta": {"unit": "GHz"}, "data": READOUT})
    _write(params_dir / "control_amplitude.yaml", {"meta": {}, "data": {"Q36": 0.1}})
    return config_dir, params_dir


def test_no_overlay_when_every_target_resolves(
    chip: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir, params_dir = chip
    data = _read(params_dir / "control_frequency.yaml")["data"]
    data["Q38"] = 7.5
    _write(params_dir / "control_frequency.yaml", {"meta": {"unit": "GHz"}, "data": data})
    temp_dirs = MagicMock(side_effect=AssertionError("no temporary directory expected"))
    monkeypatch.setattr(tempfile, "TemporaryDirectory", temp_dirs)

    with prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID) as overlay:
        assert overlay.path == params_dir
        assert not overlay.is_active


def test_missing_qubit_is_filled_without_touching_the_real_files(
    chip: tuple[Path, Path], caplog: pytest.LogCaptureFixture
) -> None:
    config_dir, params_dir = chip
    original = (params_dir / "control_frequency.yaml").read_text(encoding="utf-8")

    with (
        caplog.at_level(logging.INFO),
        prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID) as overlay,
    ):
        assert overlay.path != params_dir
        control = _read(overlay.path / "control_frequency.yaml")
        assert control["data"] == {**CONTROL, "Q38": 8.0}
        assert control["meta"] == {"unit": "GHz"}
        assert overlay.filled == {"control_frequency.yaml": ["Q38"]}
        for name in ("readout_frequency.yaml", "control_amplitude.yaml"):
            link = overlay.path / name
            assert link.is_symlink()
            assert link.resolve() == (params_dir / name).resolve()

    assert (params_dir / "control_frequency.yaml").read_text(encoding="utf-8") == original
    assert "Q38" in caplog.text
    assert "control_frequency.yaml" in caplog.text


@pytest.mark.parametrize("box_type", ["quel3", "quel1se-riken8"])
def test_low_band_boxes_use_the_low_band_default(chip: tuple[Path, Path], box_type: str) -> None:
    config_dir, params_dir = chip
    _write(config_dir / "box.yaml", {"B1": {"type": box_type}})

    with prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID) as overlay:
        assert _read(overlay.path / "control_frequency.yaml")["data"]["Q38"] == 4.0


def test_missing_qubit_uses_meta_default_when_present(chip: tuple[Path, Path]) -> None:
    config_dir, params_dir = chip
    data = _read(params_dir / "control_frequency.yaml")["data"]
    _write(params_dir / "control_frequency.yaml", {"meta": {"default": 7.25}, "data": data})

    with prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID) as overlay:
        control = _read(overlay.path / "control_frequency.yaml")
        assert control["data"]["Q38"] == 7.25
        assert control["meta"] == {"default": 7.25, "unit": "GHz"}


def test_null_entry_with_meta_default_is_left_to_qubex(chip: tuple[Path, Path]) -> None:
    config_dir, params_dir = chip
    data = {**_read(params_dir / "control_frequency.yaml")["data"], "Q38": None}
    _write(params_dir / "control_frequency.yaml", {"meta": {"default": 7.25}, "data": data})

    with prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID) as overlay:
        assert overlay.path == params_dir


@pytest.mark.parametrize("value", [None, float("nan")])
def test_null_entry_without_default_gets_the_band_default(
    chip: tuple[Path, Path], value: float | None
) -> None:
    config_dir, params_dir = chip
    data = {**_read(params_dir / "readout_frequency.yaml")["data"], "Q37": value}
    _write(params_dir / "readout_frequency.yaml", {"meta": {"unit": "GHz"}, "data": data})

    with prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID) as overlay:
        readout = _read(overlay.path / "readout_frequency.yaml")["data"]
        assert readout["Q37"] == 10.25
        assert readout["Q36"] == 10.1
        assert overlay.filled == {
            "control_frequency.yaml": ["Q38"],
            "readout_frequency.yaml": ["Q37"],
        }


def test_band_default_follows_the_file_unit(chip: tuple[Path, Path]) -> None:
    config_dir, params_dir = chip
    _write(params_dir / "control_frequency.yaml", {"meta": {"unit": "MHz"}, "data": {}})

    with prepare_qubex_params_overlay(
        config_dir, params_dir, chip_id=CHIP_ID, qubits=[38]
    ) as overlay:
        control = _read(overlay.path / "control_frequency.yaml")
        assert control == {"meta": {"unit": "MHz"}, "data": {"Q38": 8000.0}}


def test_legacy_props_value_counts_as_resolved(chip: tuple[Path, Path]) -> None:
    config_dir, params_dir = chip
    _write(params_dir / "props.yaml", {CHIP_ID: {"control_frequency": {"Q38": 7.4}}})

    with prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID) as overlay:
        assert overlay.path == params_dir


def test_unwired_qubits_are_never_added(chip: tuple[Path, Path]) -> None:
    config_dir, params_dir = chip

    with prepare_qubex_params_overlay(
        config_dir, params_dir, chip_id=CHIP_ID, qubits=[0, 38], muxes=[10]
    ) as overlay:
        control = _read(overlay.path / "control_frequency.yaml")["data"]
        assert set(control) == {*MUX09}
        assert overlay.filled == {"control_frequency.yaml": ["Q38"]}


def test_requested_qubits_outside_the_gap_need_no_overlay(chip: tuple[Path, Path]) -> None:
    config_dir, params_dir = chip

    with prepare_qubex_params_overlay(
        config_dir, params_dir, chip_id=CHIP_ID, qubits=[36, 37]
    ) as overlay:
        assert overlay.path == params_dir


def test_labels_follow_the_chip_qubit_count(chip: tuple[Path, Path]) -> None:
    config_dir, params_dir = chip
    _write(config_dir / "chip.yaml", {CHIP_ID: {"n_qubits": 144}})
    for name in ("control_frequency.yaml", "readout_frequency.yaml"):
        _write(params_dir / name, {"meta": {"unit": "GHz"}, "data": {}})

    with prepare_qubex_params_overlay(
        config_dir, params_dir, chip_id=CHIP_ID, qubits=[38]
    ) as overlay:
        assert _read(overlay.path / "control_frequency.yaml")["data"] == {"Q038": 8.0}


def test_missing_params_dir_is_returned_unchanged(tmp_path: Path) -> None:
    params_dir = tmp_path / "absent"

    overlay = prepare_qubex_params_overlay(tmp_path, params_dir, chip_id=CHIP_ID)

    assert overlay.path == params_dir
    assert not overlay.is_active


def test_close_removes_the_temporary_directory(chip: tuple[Path, Path]) -> None:
    config_dir, params_dir = chip
    overlay = prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID)
    overlay_path = overlay.path
    assert overlay_path.is_dir()

    overlay.close()
    overlay.close()

    assert not overlay_path.exists()
    assert (params_dir / "readout_frequency.yaml").is_file()


@pytest.fixture
def experiment(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    factory = MagicMock()
    monkeypatch.setattr("qubex.Experiment", factory)
    return factory


def _backend(config_dir: Path, params_dir: Path) -> QubexBackend:
    return QubexBackend(
        {
            "task_type": "qubit",
            "qids": ["38"],
            "chip_id": CHIP_ID,
            "classifier_dir": "classifiers",
            "config_dir": str(config_dir),
            "params_dir": str(params_dir),
        },
        mux_mapping=MuxMapping.from_groups({9: [36, 37, 38, 39]}),
    )


def test_backend_hands_qubex_the_overlay_and_removes_it_on_disconnect(
    chip: tuple[Path, Path], experiment: MagicMock
) -> None:
    config_dir, params_dir = chip
    backend = _backend(config_dir, params_dir)

    backend.connect()

    overlay_path = Path(experiment.call_args.kwargs["params_dir"])
    assert overlay_path != params_dir
    assert _read(overlay_path / "control_frequency.yaml")["data"]["Q38"] == 8.0
    assert backend.config["params_dir"] == str(params_dir)

    backend.disconnect()

    assert not overlay_path.exists()
    assert not backend.is_connected


def test_backend_removes_the_overlay_when_connecting_fails(
    chip: tuple[Path, Path], experiment: MagicMock
) -> None:
    config_dir, params_dir = chip
    experiment.return_value.connect.side_effect = RuntimeError("box unreachable")
    backend = _backend(config_dir, params_dir)

    with pytest.raises(RuntimeError, match="box unreachable"):
        backend.connect()

    assert not Path(experiment.call_args.kwargs["params_dir"]).exists()
    assert not backend.is_connected


def test_configure_all_builds_its_experiment_on_the_overlay(
    chip: tuple[Path, Path], experiment: MagicMock
) -> None:
    from qdash.workflow.calibtasks.qubex.box_setup.configure_all import ConfigureAll

    config_dir, params_dir = chip
    seen: dict[str, Any] = {}

    def record_load(**kwargs: Any) -> None:
        overlay_path = Path(experiment.call_args.kwargs["params_dir"])
        seen["path"] = overlay_path
        seen["control"] = _read(overlay_path / "control_frequency.yaml")["data"]

    experiment.return_value.system_manager.load.side_effect = record_load
    experiment.return_value.targets = {}
    task = ConfigureAll()
    task.run_parameters["mux_ids"].value = [9]
    backend = _backend(config_dir, params_dir)

    task.run(backend, "")

    assert seen["path"] != params_dir
    assert seen["control"]["Q38"] == 8.0
    assert not seen["path"].exists()
    assert backend.config["params_dir"] == str(params_dir)


def test_malformed_frequency_yaml_is_not_replaced_with_defaults(chip: tuple[Path, Path]) -> None:
    config_dir, params_dir = chip
    (params_dir / "control_frequency.yaml").write_text("data: {Q36: 7.1\n", encoding="utf-8")

    with pytest.raises(yaml.YAMLError):
        prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID)


@pytest.mark.parametrize(
    "payload",
    [
        {"Q36": 7.1},
        ["Q36"],
        {"meta": {"unit": "GHz"}, "data": ["Q36"]},
        {"meta": "GHz", "data": {"Q36": 7.1}},
    ],
)
def test_frequency_yaml_with_an_invalid_structure_is_rejected(
    chip: tuple[Path, Path], payload: Any
) -> None:
    config_dir, params_dir = chip
    _write(params_dir / "control_frequency.yaml", payload)

    with pytest.raises(TypeError, match=r"control_frequency\.yaml"):
        prepare_qubex_params_overlay(config_dir, params_dir, chip_id=CHIP_ID)


def test_params_updater_writes_to_the_real_dir_when_config_omits_it(
    chip: tuple[Path, Path], experiment: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The production config resolves params_dir from QubexPaths, not the config."""
    from qdash.workflow.engine.backend import qubex as qubex_module
    from qdash.workflow.engine.params_updater import get_params_updater

    config_dir, params_dir = chip
    paths = MagicMock()
    paths.config_dir.return_value = config_dir
    paths.params_dir.return_value = params_dir
    monkeypatch.setattr(qubex_module, "get_qubex_paths", lambda: paths)
    backend = QubexBackend(
        {"task_type": "qubit", "qids": ["38"], "chip_id": CHIP_ID, "classifier_dir": "c"},
        mux_mapping=MuxMapping.from_groups({9: [36, 37, 38, 39]}),
    )
    backend.connect()
    overlay_path = Path(experiment.call_args.kwargs["params_dir"])
    experiment.return_value.params_path = str(overlay_path)
    assert overlay_path != params_dir

    updater = get_params_updater(backend, CHIP_ID)

    assert isinstance(updater, YamlParamsUpdater)
    assert updater._resolve_params_dir() == params_dir
    backend.disconnect()
