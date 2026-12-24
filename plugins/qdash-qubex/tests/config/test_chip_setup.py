"""Qubex chip setup: the files a new chip's directory gets in the Qubex configuration tree.

The tests drive QDash's ``ChipConfigSetup`` with the Qubex manifests, so the plugin's writer
runs in the staging directory QDash gives it.
"""

import errno
import ipaddress
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
import yaml

from qdash.api.lib.backend_manifest import (
    BackendManifest,
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.services.chip import ChipConfigSetup
from qdash.plugin_sdk import ChipSetupError, ConfigPreset, ConfigTreeSpec
from qdash_qubex.config.chip_setup import (
    CHIP_TEMPLATES_DIR,
    VIRTUAL_BOX_ADDRESS_CAPACITY,
    QubexChipSetup,
    qubex_chip_setup_spec,
)


def _load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")


@pytest.fixture
def params_only_templates(tmp_path: Path) -> Path:
    """Chip templates with the shipped parameter templates and no config templates."""
    templates = tmp_path / "templates"
    (templates / "config").mkdir(parents=True)
    shutil.copytree(CHIP_TEMPLATES_DIR / "params", templates / "params")
    return templates


def _custom_templates_setup(tree: Path, templates: Path) -> ChipConfigSetup:
    clear_backend_manifest_cache()
    register_backend_manifest(
        BackendManifest(
            name="qubex_custom",
            capabilities=(
                ConfigTreeSpec(root_resolver=lambda: tree),
                QubexChipSetup(templates).spec(),
            ),
        )
    )
    return ChipConfigSetup(deployment_backend=lambda: "qubex_custom")


@pytest.fixture(autouse=True)
def _clear_manifests() -> Iterator[None]:
    yield
    clear_backend_manifest_cache()


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A per-chip configuration tree with one quel1 system and one quel3 system."""
    root = tmp_path / "qubex-config"
    rows = [{"mux": 0, "ctrl": ["S1R-7"], "read_out": "S1R-1", "read_in": "S1R-0"}]
    _write(
        root / "64Qv3/config/chip.yaml",
        {"64Qv3": {"name": "old", "n_qubits": 64, "clock_master": "10.0.0.1"}},
    )
    _write(root / "64Qv3/config/wiring.yaml", {"64Qv3": rows})
    (root / "64Qv3/config/box.yaml").write_text(
        "# boxes\nS1R:\n  type: quel1se-riken8\n", encoding="utf-8"
    )
    _write(root / "64Qv3/config/skew.yaml", {"box_setting": {}})
    _write(
        root / "144Q-quel3/config/system.yaml",
        {
            "144Q-quel3": {
                "chip_id": "144Q-quel3",
                "backend": "quel3",
                "quel3": {"endpoint": "1.2.3.4"},
            }
        },
    )
    _write(root / "144Q-quel3/config/chip.yaml", {"144Q-quel3": {"name": "q3", "n_qubits": 144}})
    _write(root / "144Q-quel3/config/wiring.yaml", {"144Q-quel3": rows * 2})
    _write(root / "144Q-quel3/config/cable_delay.yaml", {"quel3-a": {"tx_p02": 818.0}})
    _write(root / "template/config/wiring.yaml", {"x": []})
    return root


@pytest.fixture
def chip_setup(tree: Path) -> ChipConfigSetup:
    return ChipConfigSetup(config_base=tree, deployment_backend=lambda: "qubex")


def test_list_sources_reports_backend_and_mux_count(chip_setup):
    sources = {source.system_id: source for source in chip_setup.list_sources()}

    assert set(sources) == {"144Q-quel3", "64Qv3"}
    assert sources["64Qv3"].controller_backend == "quel1"
    assert sources["64Qv3"].mux_count == 1
    assert sources["144Q-quel3"].controller_backend == "quel3"
    assert sources["144Q-quel3"].mux_count == 2
    assert "cable_delay.yaml" in sources["144Q-quel3"].files


def test_setup_without_source_uses_chip_id_as_system_id(chip_setup, tree):
    result = chip_setup.create(chip_id="64Qv4", n_qubits=64)

    assert result.status == "created"
    config = tree / "64Qv4" / "config"
    assert _load(config / "chip.yaml") == {"64Qv4": {"name": "64Qv4", "n_qubits": 64}}
    assert _load(config / "system.yaml") == {"64Qv4": {"chip_id": "64Qv4", "backend": "quel1"}}
    assert _load(config / "wiring.yaml") == {"64Qv4": []}
    assert _load(config / "box.yaml") == {}
    assert (tree / "64Qv4/params/capture_delay_word.yaml").is_file()
    assert _load(tree / "64Qv4/params/t1.yaml")["data"] == {}
    assert (tree / "64Qv4/calibration/calib_note.json").read_text().strip() == "{}"
    assert not list(tree.glob(".64Qv4.*"))


def test_setup_copies_wiring_and_hardware_from_legacy_source(chip_setup, tree):
    result = chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id="64Qv3")

    config = tree / "64Qv4" / "config"
    assert result.source_system_id == "64Qv3"
    assert _load(config / "wiring.yaml") == {
        "64Qv4": _load(tree / "64Qv3/config/wiring.yaml")["64Qv3"]
    }
    assert _load(config / "system.yaml") == {
        "64Qv4": {"chip_id": "64Qv4", "backend": "quel1", "quel1": {"clock_master": "10.0.0.1"}}
    }
    assert (config / "box.yaml").read_text().startswith("# boxes")
    assert (config / "skew.yaml").read_bytes() == (tree / "64Qv3/config/skew.yaml").read_bytes()
    assert "old" not in (config / "chip.yaml").read_text()


def test_setup_from_quel3_source_uses_quel3_params(chip_setup, tree):
    result = chip_setup.create(chip_id="144Qv4", n_qubits=144, source_system_id="144Q-quel3")

    assert result.backend == "quel3"
    system = _load(tree / "144Qv4/config/system.yaml")["144Qv4"]
    assert system == {"chip_id": "144Qv4", "backend": "quel3", "quel3": {"endpoint": "1.2.3.4"}}
    assert (tree / "144Qv4/config/cable_delay.yaml").is_file()
    assert _load(tree / "144Qv4/params/capture_delay.yaml")["meta"]["unit"] == "ns"
    assert not (tree / "144Qv4/params/capture_delay_word.yaml").exists()


def test_setup_keeps_existing_directory(chip_setup, tree):
    before = (tree / "64Qv3/config/wiring.yaml").read_text()

    result = chip_setup.create(chip_id="64Qv3", n_qubits=64, source_system_id="144Q-quel3")

    assert result.status == "existing"
    assert (tree / "64Qv3/config/wiring.yaml").read_text() == before


@pytest.mark.parametrize("chip_id", ["64Qv4", "chip-01.v2_test"])
def test_setup_skips_without_tree(tmp_path, chip_id):
    chip_setup = ChipConfigSetup(
        config_base=tmp_path / "missing", deployment_backend=lambda: "qubex"
    )

    assert chip_setup.create(chip_id=chip_id, n_qubits=64).status == "skipped"
    assert chip_setup.list_sources() == []
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize("chip_id", ["my chip", "../escape", "template", "64Qv4\n"])
def test_setup_rejects_invalid_id_without_tree(tmp_path, chip_id):
    chip_setup = ChipConfigSetup(
        config_base=tmp_path / "missing", deployment_backend=lambda: "qubex"
    )
    with pytest.raises(ChipSetupError):
        chip_setup.create(chip_id=chip_id, n_qubits=64)
    assert not (tmp_path / "missing").exists()


def test_setup_rejects_trailing_newline_in_chip_id(chip_setup, tree):
    with pytest.raises(ChipSetupError):
        chip_setup.create(chip_id="64Qv4\n", n_qubits=64)
    assert not (tree / "64Qv4\n").exists()


def test_setup_rejects_trailing_newline_in_existing_source(chip_setup, tree):
    source_id = "source\n"
    _write(tree / source_id / "config/wiring.yaml", {source_id: []})
    assert source_id not in [source.system_id for source in chip_setup.list_sources()]
    with pytest.raises(ChipSetupError):
        chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id=source_id)
    assert not (tree / "64Qv4").exists()


@pytest.mark.parametrize("chip_id", ["template", "archive", "schemas", "scripts"])
def test_setup_rejects_reserved_chip_id(chip_setup, chip_id):
    with pytest.raises(ChipSetupError, match="reserved"):
        chip_setup.create(chip_id=chip_id, n_qubits=64)


@pytest.mark.parametrize("filename", ["wiring.yaml", "system.yaml", "chip.yaml"])
def test_setup_rejects_unrelated_single_entry(chip_setup, tree, filename):
    _write(tree / "64Qv3/config" / filename, {"unrelated": {"backend": "quel3"}})
    with pytest.raises(ChipSetupError, match="Cannot find system"):
        chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id="64Qv3")
    assert not (tree / "64Qv4").exists()
    assert "64Qv3" not in [source.system_id for source in chip_setup.list_sources()]


def test_source_without_system_or_chip_uses_default_backend(chip_setup, tree):
    _write(tree / "minimal/config/wiring.yaml", {"minimal": []})
    result = chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id="minimal")
    assert result.backend == "quel1"
    assert "minimal" in [source.system_id for source in chip_setup.list_sources()]


def test_setup_keeps_concurrently_created_directory(chip_setup, tree, monkeypatch):
    rename = Path.rename

    def concurrent_rename(staging, target):
        target.mkdir()
        (target / "sentinel").write_text("keep")
        return rename(staging, target)

    monkeypatch.setattr(Path, "rename", concurrent_rename)
    result = chip_setup.create(chip_id="64Qv4", n_qubits=64)
    assert result.status == "existing"
    assert (tree / "64Qv4/sentinel").read_text() == "keep"
    assert not list(tree.glob(".64Qv4.*"))


def test_setup_does_not_hide_other_rename_errors(chip_setup, tree, monkeypatch):
    def fail_rename(staging, target):
        target.mkdir()
        raise PermissionError(errno.EACCES, "permission denied")

    monkeypatch.setattr(Path, "rename", fail_rename)
    with pytest.raises(PermissionError):
        chip_setup.create(chip_id="64Qv4", n_qubits=64)
    assert not list(tree.glob(".64Qv4.*"))


@pytest.mark.parametrize("source", ["missing", "template", "../64Qv3", "64Qv3/config"])
def test_setup_rejects_unusable_source(chip_setup, tree, source):
    with pytest.raises(ChipSetupError):
        chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id=source)
    assert not (tree / "64Qv4").exists()


def test_setup_rejects_backend_mismatch(chip_setup):
    with pytest.raises(ChipSetupError, match="quel1"):
        chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id="64Qv3", backend="quel3")


def test_setup_rejects_path_like_chip_id(chip_setup):
    with pytest.raises(ChipSetupError):
        chip_setup.create(chip_id="../escape", n_qubits=64)


def test_remove_rolls_back(chip_setup, tree):
    chip_setup.create(chip_id="64Qv4", n_qubits=64)
    chip_setup.remove("64Qv4")

    assert not (tree / "64Qv4").exists()


def _seeded(path: Path) -> tuple[float, dict[str, None]]:
    payload = _load(path)
    return cast("float", payload["meta"]["default"]), cast("dict[str, None]", payload["data"])


def test_setup_lists_qubits_as_null_with_high_band_defaults(chip_setup, tree):
    chip_setup.create(chip_id="64Qv4", n_qubits=64)

    params = tree / "64Qv4" / "params"
    for name, default in (("readout_frequency.yaml", 10.25), ("control_frequency.yaml", 8.0)):
        meta_default, data = _seeded(params / name)
        assert meta_default == default
        assert list(data) == [f"Q{index:02d}" for index in range(64)]
        assert set(data.values()) == {None}
    assert "description" in _load(params / "control_frequency.yaml")["meta"]
    # Measured physical frequencies are left for calibration to fill.
    for name in ("qubit_frequency.yaml", "resonator_frequency.yaml"):
        assert _load(params / name)["data"] == {}


def test_setup_uses_low_band_defaults_for_low_band_readout_boxes(chip_setup, tree):
    chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id="64Qv3")
    chip_setup.create(chip_id="144Qv4", n_qubits=144, source_system_id="144Q-quel3")

    assert _seeded(tree / "64Qv4/params/readout_frequency.yaml")[0] == 6.25
    assert _seeded(tree / "64Qv4/params/control_frequency.yaml")[0] == 4.0
    default, data = _seeded(tree / "144Qv4/params/readout_frequency.yaml")
    assert default == 6.25
    assert list(data)[:2] == ["Q000", "Q001"]


@pytest.mark.parametrize("read_out", ["S1R:1", "S1R:", "S1R-1"])
def test_setup_reads_box_id_from_readout_port(chip_setup, tree, read_out):
    _write(
        tree / "64Qv3/config/wiring.yaml",
        {"64Qv3": [{"mux": 0, "read_out": read_out}]},
    )

    chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id="64Qv3")

    assert _seeded(tree / "64Qv4/params/readout_frequency.yaml")[0] == 6.25


def test_setup_uses_only_configured_box_when_wiring_has_no_readout(chip_setup, tree):
    _write(tree / "64Qv3/config/wiring.yaml", {"64Qv3": []})

    chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id="64Qv3")

    assert _seeded(tree / "64Qv4/params/readout_frequency.yaml")[0] == 6.25


def test_setup_rejects_readout_boxes_in_both_bands(chip_setup, tree):
    rows = [
        {"mux": 0, "read_out": "S1R-1", "read_in": "S1R-0"},
        {"mux": 1, "read_out": "Q2A-1", "read_in": "Q2A-0"},
    ]
    _write(tree / "64Qv3/config/wiring.yaml", {"64Qv3": rows})
    _write(
        tree / "64Qv3/config/box.yaml",
        {"S1R": {"type": "quel1se-riken8"}, "Q2A": {"type": "quel1-a"}},
    )

    with pytest.raises(ChipSetupError, match="mix"):
        chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id="64Qv3")
    assert not (tree / "64Qv4").exists()


@pytest.mark.parametrize("backend", ["quel1", "quel3"])
@pytest.mark.parametrize("chip_id", ["64Qv4", "123", "true"])
def test_config_templates_preserve_examples_and_string_ids(chip_setup, tree, backend, chip_id):
    result = chip_setup.create(chip_id=chip_id, n_qubits=64, backend=backend)
    config = tree / chip_id / "config"
    assert result.backend == backend
    assert _load(config / "system.yaml") == {chip_id: {"chip_id": chip_id, "backend": backend}}
    assert _load(config / "wiring.yaml") == {chip_id: []}
    assert _load(config / "box.yaml") == {}
    for name in ("system.yaml", "wiring.yaml", "box.yaml"):
        text = (config / name).read_text()
        assert "TODO:" in text
        assert "$chip_id" not in text
        assert f"{chip_id}/config/{name}" in result.files
    connection_key = "clock_master" if backend == "quel1" else "endpoint"
    assert connection_key in (config / "system.yaml").read_text()
    assert "read_out:" in (config / "wiring.yaml").read_text()
    assert (tree / chip_id / "params/qubit_frequency.yaml").is_file()


def test_missing_config_template_rolls_back(tree, params_only_templates):
    chip_setup = _custom_templates_setup(tree, params_only_templates)
    with pytest.raises(ChipSetupError, match="Missing configuration template"):
        chip_setup.create(chip_id="64Qv4", n_qubits=64)
    assert not (tree / "64Qv4").exists()
    assert not list(tree.glob(".64Qv4.*"))


def test_copy_does_not_require_config_templates(tree, params_only_templates):
    chip_setup = _custom_templates_setup(tree, params_only_templates)
    result = chip_setup.create(chip_id="64Qv4", n_qubits=64, source_system_id="64Qv3")
    assert result.status == "created"
    assert (tree / "64Qv4/config/box.yaml").read_bytes() == (
        tree / "64Qv3/config/box.yaml"
    ).read_bytes()


@pytest.mark.parametrize("backend", ["quel1", "quel3"])
def test_skew_template_is_only_created_for_quel1(chip_setup, tree, backend):
    result = chip_setup.create(chip_id="new-chip", n_qubits=64, backend=backend)
    skew = tree / "new-chip/config/skew.yaml"
    if backend == "quel3":
        assert not skew.exists()
        assert "new-chip/config/skew.yaml" not in result.files
        return
    assert "new-chip/config/skew.yaml" in result.files
    assert _load(skew) == {"box_setting": {}}
    # Follow the template instructions to verify the commented example is usable YAML.
    example = skew.read_text().replace("box_setting: {}", "box_setting:")
    example = "\n".join(
        line.removeprefix("# ")
        for line in example.splitlines()
        if not line.startswith("# ")
        or line.startswith(
            (
                "#   ",
                "# monitor_port:",
                "# reference_port:",
                "# scale:",
                "# target_port:",
                "# time_to_start:",
                "# trigger_nport:",
            )
        )
    )
    settings = yaml.safe_load(example)
    assert settings["box_setting"]["BOX_A"]["port_wait"] == {1: 0}
    assert settings["target_port"] == {"BOX_A-1", "BOX_B-8"}
    assert settings["reference_port"] == "BOX_A-1"


# ------------------------------------------------------------------ emulator preset


def _emulator_setup(tree: Path, backend: str = "qubex_emulator") -> ChipConfigSetup:
    return ChipConfigSetup(config_base=tree, deployment_backend=lambda: backend)


def test_emulator_preset_is_offered_only_on_an_emulator_deployment(tree, tmp_path):
    assert [preset.preset_id for preset in _emulator_setup(tree).list_presets()] == [
        "qubex_emulator"
    ]
    assert _emulator_setup(tree, backend="qubex").list_presets() == []
    # Listed without a mounted tree too, so the client can tell the deployment runs the emulator.
    unmounted = _emulator_setup(tmp_path / "missing")
    assert not unmounted.available
    assert [preset.preset_id for preset in unmounted.list_presets()] == ["qubex_emulator"]
    assert unmounted.deployment_backend == "qubex_emulator"


def test_emulator_preset_describes_the_16_qubit_4_mux_device(tree):
    from qdash_qubex_emulator import device as emulator_device
    from qdash_qubex_emulator.manifest import EMULATOR_PRESET

    assert _emulator_setup(tree).resolve_preset("qubex_emulator") is EMULATOR_PRESET
    assert EMULATOR_PRESET.topology_id == "square-lattice-mux-16"
    assert EMULATOR_PRESET.n_qubits == emulator_device.EMULATOR_DEVICE_QUBITS == 16
    assert EMULATOR_PRESET.mux_count == emulator_device.EMULATOR_DEVICE_MUXES == 4


def test_emulator_preset_writes_a_complete_virtual_configuration(tree):
    from qdash_qubex_emulator import device as emulator_device

    result = _emulator_setup(tree).create(chip_id="emu-16q", n_qubits=16, preset="qubex_emulator")

    assert result.status == "created"
    assert result.preset == "qubex_emulator"
    assert result.backend == "quel1"
    config = tree / "emu-16q" / "config"
    assert _load(config / "chip.yaml") == {"emu-16q": {"name": "emu-16q", "n_qubits": 16}}
    system = _load(config / "system.yaml")["emu-16q"]
    assert system["backend"] == "quel1"
    assert system["quel1"]["clock_master"].startswith("192.0.2.")

    rows = _load(config / "wiring.yaml")["emu-16q"]
    assert [row["mux"] for row in rows] == list(range(4))
    boxes = _load(config / "box.yaml")
    assert len(boxes) == 4
    specifiers: set[str] = set()
    for row in rows:
        ports = [*row["ctrl"], row["read_out"], row["read_in"]]
        assert len(row["ctrl"]) == 4
        # Each MUX is served by one box of its own, which box.yaml defines.
        [box_id] = {port.rsplit("-", 1)[0] for port in ports}
        assert box_id in boxes
        assert box_id.endswith("A")
        specifiers.update(ports)
    assert len(specifiers) == 4 * 6
    addresses = [box["address"] for box in boxes.values()]
    assert len(set(addresses)) == 4
    assert all(address.startswith("192.0.2.") for address in addresses)
    assert all(
        "Qubex emulator backend" in box["name"] and box["type"] == "quel1-a"
        for box in boxes.values()
    )
    skew = _load(config / "skew.yaml")["box_setting"]
    assert set(skew) == set(boxes)
    assert sorted(setting["slot"] for setting in skew.values()) == list(range(4))
    for name in ("chip.yaml", "system.yaml", "wiring.yaml", "box.yaml", "skew.yaml"):
        assert "VIRTUAL HARDWARE" in (config / name).read_text()

    params = tree / "emu-16q" / "params"
    labels = [f"Q{index:02d}" for index in range(16)]
    readout = _load(params / "readout_frequency.yaml")["data"]
    control = _load(params / "control_frequency.yaml")["data"]
    assert list(readout) == labels
    assert list(control) == labels
    for index, label in enumerate(labels):
        # The four-value device pattern repeats by physical qubit number.
        assert readout[label] == emulator_device.EMULATOR_READOUT_FREQUENCIES[index % 4]
        assert control[label] == emulator_device.EMULATOR_QUBIT_FREQUENCIES[index % 4]
    assert set(_load(params / "control_amplitude.yaml")["data"].values()) == {
        emulator_device.EMULATOR_CONTROL_AMPLITUDE
    }
    assert len(_load(params / "readout_amplitude.yaml")["data"]) == 16
    # Measured values are left for QubexEmulatorBringUp and the calibration chain.
    assert _load(params / "qubit_frequency.yaml")["data"] == {}
    assert _load(params / "t1.yaml")["data"] == {}
    assert (tree / "emu-16q/calibration/calib_note.json").read_text().strip() == "{}"
    assert not list(tree.glob(".emu-16q.*"))


def test_emulator_preset_is_rejected_outside_an_emulator_deployment(tree):
    with pytest.raises(ChipSetupError, match="deployment backend is 'qubex_emulator'"):
        _emulator_setup(tree, backend="qubex").create(
            chip_id="emu-16q", n_qubits=16, preset="qubex_emulator"
        )
    assert not (tree / "emu-16q").exists()


@pytest.mark.parametrize("n_qubits", [4, 64, 144])
def test_emulator_preset_needs_its_qubit_count(tree, n_qubits):
    with pytest.raises(ChipSetupError, match="16-qubit"):
        _emulator_setup(tree).create(chip_id="emu-chip", n_qubits=n_qubits, preset="qubex_emulator")
    assert not (tree / "emu-chip").exists()


def test_emulator_preset_without_a_mounted_tree_is_an_error(tmp_path):
    with pytest.raises(ChipSetupError, match="No Qubex emulator configuration tree is mounted"):
        _emulator_setup(tmp_path / "missing").create(
            chip_id="emu-16q", n_qubits=16, preset="qubex_emulator"
        )


def test_emulator_preset_keeps_an_existing_directory(tree):
    before = {path: path.read_bytes() for path in (tree / "64Qv3").rglob("*") if path.is_file()}

    result = _emulator_setup(tree).create(chip_id="64Qv3", n_qubits=16, preset="qubex_emulator")

    assert result.status == "existing"
    assert "preset was not applied" in result.message
    after = {path: path.read_bytes() for path in (tree / "64Qv3").rglob("*") if path.is_file()}
    assert after == before


def test_unknown_preset_is_rejected(tree):
    with pytest.raises(ChipSetupError, match="Unknown configuration preset"):
        _emulator_setup(tree).create(chip_id="x-chip", n_qubits=64, preset="nope")


_LAB_PRESET = ConfigPreset(
    preset_id="lab_virtual",
    name="Virtual lab device",
    description="Eight simulated qubits on two MUXes.",
    deployment_backend="my_lab",
    topology_id="lab-8",
    n_qubits=8,
    mux_count=2,
    workflow_template_id="lab_bring_up",
    param_value_generators=(("readout_amplitude.yaml", lambda qubit: 0.1 + qubit / 100),),
)


@pytest.fixture
def lab_preset_setup(tree: Path) -> Iterator[ChipConfigSetup]:
    """Chip setup of a plugin backend that writes its own preset with the Qubex writer."""
    clear_backend_manifest_cache()
    register_backend_manifest(
        BackendManifest(
            name="my_lab",
            capabilities=(
                ConfigTreeSpec(root_resolver=lambda: tree),
                qubex_chip_setup_spec(presets=(_LAB_PRESET,)),
            ),
        )
    )
    yield ChipConfigSetup(deployment_backend=lambda: "my_lab")
    clear_backend_manifest_cache()


def test_plugin_preset_is_listed_resolved_and_written(
    lab_preset_setup: ChipConfigSetup, tree: Path
) -> None:
    assert lab_preset_setup.list_presets() == [_LAB_PRESET]
    assert lab_preset_setup.resolve_preset("lab_virtual") is _LAB_PRESET

    result = lab_preset_setup.create(chip_id="lab-8q", n_qubits=8, preset="lab_virtual")

    assert result.status == "created"
    assert result.preset == "lab_virtual"
    assert "lab_bring_up" in result.message
    config = tree / "lab-8q" / "config"
    assert _load(config / "chip.yaml") == {"lab-8q": {"name": "lab-8q", "n_qubits": 8}}
    assert [row["mux"] for row in _load(config / "wiring.yaml")["lab-8q"]] == [0, 1]
    assert len(_load(config / "box.yaml")) == 2
    params = tree / "lab-8q" / "params"
    amplitudes = _load(params / "readout_amplitude.yaml")["data"]
    assert amplitudes == {f"Q{index}": pytest.approx(0.1 + index / 100) for index in range(8)}
    # Files the preset does not generate keep the template's empty data.
    assert not _load(params / "control_amplitude.yaml").get("data")
    for path in [*config.iterdir(), params / "readout_amplitude.yaml"]:
        text = path.read_text()
        assert "VIRTUAL HARDWARE for the QDash my_lab backend" in text
        assert "Qubex emulator" not in text
    assert "lab_virtual preset" in (config / "chip.yaml").read_text()
    assert all(
        "(my_lab backend; no hardware)" in box["name"]
        for box in _load(config / "box.yaml").values()
    )


def test_plugin_preset_is_rejected_on_another_deployment(
    lab_preset_setup: ChipConfigSetup, tree: Path
) -> None:
    other = _emulator_setup(tree)

    assert [preset.preset_id for preset in other.list_presets()] == ["qubex_emulator"]
    with pytest.raises(ChipSetupError, match="deployment backend is 'my_lab'"):
        other.create(chip_id="lab-8q", n_qubits=8, preset="lab_virtual")
    assert not (tree / "lab-8q").exists()


def test_the_spec_lists_the_controller_backends_with_templates() -> None:
    spec = qubex_chip_setup_spec()

    assert spec.controller_backends == ("quel1", "quel3")
    assert spec.default_controller_backend == "quel1"
    for backend in spec.controller_backends:
        assert (CHIP_TEMPLATES_DIR / "config" / backend / "system.yaml").is_file()
        assert (CHIP_TEMPLATES_DIR / "params" / backend).is_dir()
    assert (CHIP_TEMPLATES_DIR / "params" / "common").is_dir()


def test_a_directory_without_wiring_is_no_source(tree: Path) -> None:
    (tree / "empty/config").mkdir(parents=True)

    assert QubexChipSetup().describe_source(tree / "empty") is None


def _large_preset_setup(tree: Path, mux_count: int) -> ChipConfigSetup:
    preset = ConfigPreset(
        preset_id="lab_large",
        name="Large virtual lab device",
        description="A simulated chip with one virtual box per MUX.",
        deployment_backend="my_lab",
        topology_id="lab-large",
        n_qubits=4 * mux_count,
        mux_count=mux_count,
        workflow_template_id="lab_bring_up",
    )
    register_backend_manifest(
        BackendManifest(
            name="my_lab",
            capabilities=(
                ConfigTreeSpec(root_resolver=lambda: tree),
                qubex_chip_setup_spec(presets=(preset,)),
            ),
        )
    )
    return ChipConfigSetup(deployment_backend=lambda: "my_lab")


@pytest.fixture
def clean_manifest_cache() -> Iterator[None]:
    clear_backend_manifest_cache()
    yield
    clear_backend_manifest_cache()


@pytest.mark.usefixtures("clean_manifest_cache")
def test_a_1024_qubit_preset_spreads_box_addresses_over_the_rfc_5737_blocks(tree: Path) -> None:
    setup = _large_preset_setup(tree, mux_count=256)

    setup.create(chip_id="lab-1024q", n_qubits=1024, preset="lab_large")

    boxes = _load(tree / "lab-1024q" / "config" / "box.yaml")
    addresses = [ipaddress.IPv4Address(boxes[f"EMU{mux:02d}A"]["address"]) for mux in range(256)]
    # MUXes that fit in TEST-NET-1 keep the addresses smaller presets have always written.
    assert [str(address) for address in addresses[:4]] == [f"192.0.2.{10 + m}" for m in range(4)]
    assert len(set(addresses)) == 256
    documentation_blocks = [
        ipaddress.IPv4Network(block)
        for block in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
    ]
    assert all(any(address in block for block in documentation_blocks) for address in addresses)
    assert ipaddress.IPv4Address("192.0.2.1") not in addresses
    assert str(addresses[244]) == "192.0.2.254"
    assert str(addresses[245]) == "198.51.100.1"


@pytest.mark.usefixtures("clean_manifest_cache")
def test_a_preset_with_more_muxes_than_documentation_addresses_is_rejected(tree: Path) -> None:
    setup = _large_preset_setup(tree, mux_count=VIRTUAL_BOX_ADDRESS_CAPACITY + 1)

    with pytest.raises(ChipSetupError, match="at most 753 MUXes"):
        setup.create(
            chip_id="lab-huge",
            n_qubits=4 * (VIRTUAL_BOX_ADDRESS_CAPACITY + 1),
            preset="lab_large",
        )
    assert not (tree / "lab-huge").exists()


@pytest.mark.usefixtures("clean_manifest_cache")
def test_a_preset_with_a_negative_mux_count_is_rejected(tree: Path) -> None:
    setup = _large_preset_setup(tree, mux_count=-1)

    with pytest.raises(ChipSetupError, match="non-negative MUX count"):
        setup.create(chip_id="lab-negative", n_qubits=-4, preset="lab_large")
    assert not (tree / "lab-negative").exists()
