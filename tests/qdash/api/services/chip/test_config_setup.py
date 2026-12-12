"""``ChipConfigSetup`` validates a new chip and commits the directory its backend writes.

The backend here is a lab adapter with a fake ``ChipSetupSpec``, so the tests cover what
QDash does around any backend's writer. The Qubex writer has its own tests in
``plugins/qdash-qubex/tests/config/test_chip_setup.py``.
"""

from __future__ import annotations

import errno
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.api.lib.backend_manifest import (
    BackendManifest,
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.services.chip import ChipConfigError, ChipConfigSetup
from qdash.plugin_sdk import (
    ChipSetupError,
    ChipSetupRequest,
    ChipSetupSource,
    ChipSetupSpec,
    ConfigPreset,
    ConfigTreeSpec,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

BACKEND = "my_lab"

PRESET = ConfigPreset(
    preset_id="lab_virtual",
    name="Virtual lab device",
    description="Eight simulated qubits on two MUXes.",
    deployment_backend=BACKEND,
    topology_id="lab-8",
    n_qubits=8,
    mux_count=2,
    workflow_template_id="lab_bring_up",
)


class FakeLabSetup:
    """A lab backend whose chip directory holds ``lab.txt`` and, from a source, its files."""

    def __init__(self) -> None:
        self.requests: list[ChipSetupRequest] = []

    def write_chip(self, staging: Path, request: ChipSetupRequest) -> str:
        self.requests.append(request)
        if request.chip_id == "broken":
            raise ChipSetupError("The lab writer refuses this chip")
        (staging / "lab.txt").write_text(f"{request.chip_id} {request.n_qubits}\n")
        if request.source_dir is not None:
            for path in sorted(request.source_dir.iterdir()):
                (staging / f"copied-{path.name}").write_bytes(path.read_bytes())
        return request.controller_backend or "ctl_a"

    def write_preset(self, staging: Path, request: ChipSetupRequest, preset: ConfigPreset) -> str:
        self.requests.append(request)
        (staging / "preset.txt").write_text(f"{preset.preset_id} {request.backend_label}\n")
        return "ctl_b"

    @staticmethod
    def describe_source(directory: Path) -> ChipSetupSource | None:
        if directory.name == "unreadable":
            raise OSError("cannot read")
        if not (directory / "lab.txt").is_file():
            return None
        return ChipSetupSource(
            system_id=directory.name,
            controller_backend="ctl_a",
            mux_count=1,
            files=("lab.txt",),
        )

    def spec(self, *, sources: bool = True, presets: bool = True) -> ChipSetupSpec:
        return ChipSetupSpec(
            writer=self.write_chip,
            source_describer=self.describe_source if sources else None,
            preset_writer=self.write_preset if presets else None,
            controller_backends=("ctl_a", "ctl_b"),
            default_controller_backend="ctl_a",
            presets=(PRESET,) if presets else (),
        )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "lab-config"
    for system in ("lab-1", "unreadable", "template"):
        (root / system).mkdir(parents=True)
        (root / system / "lab.txt").write_text("system\n")
    (root / "no-files").mkdir()
    return root


@pytest.fixture
def lab() -> FakeLabSetup:
    return FakeLabSetup()


def _register(tree: Path | None, spec: ChipSetupSpec | None, name: str = BACKEND) -> None:
    capabilities = (
        ()
        if spec is None
        else (ConfigTreeSpec(root_resolver=(lambda: tree) if tree is not None else None), spec)
    )
    register_backend_manifest(BackendManifest(name=name, label="Lab", capabilities=capabilities))


@pytest.fixture
def setup(tree: Path, lab: FakeLabSetup) -> Iterator[ChipConfigSetup]:
    clear_backend_manifest_cache()
    _register(tree, lab.spec())
    yield ChipConfigSetup(deployment_backend=lambda: BACKEND)
    clear_backend_manifest_cache()


def test_create_commits_what_the_writer_wrote(setup, tree, lab) -> None:
    result = setup.create(chip_id="chip-2", n_qubits=16)

    assert result.status == "created"
    assert result.backend == "ctl_a"
    assert result.files == ["chip-2/lab.txt"]
    assert (tree / "chip-2/lab.txt").read_text() == "chip-2 16\n"
    assert not list(tree.glob(".chip-2.*"))
    [request] = lab.requests
    assert request == ChipSetupRequest(chip_id="chip-2", n_qubits=16, backend_label="Lab")


def test_create_hands_the_source_and_controller_backend_to_the_writer(setup, tree, lab) -> None:
    result = setup.create(chip_id="chip-2", n_qubits=4, source_system_id="lab-1", backend="ctl_b")

    assert result.source_system_id == "lab-1"
    assert result.backend == "ctl_b"
    assert lab.requests[0].source_dir == tree / "lab-1"
    assert lab.requests[0].controller_backend == "ctl_b"
    assert (tree / "chip-2/copied-lab.txt").is_file()


def test_controller_backends_come_from_the_spec(setup) -> None:
    assert setup.controller_backends == ("ctl_a", "ctl_b")
    assert setup.default_controller_backend == "ctl_a"


def test_an_unknown_controller_backend_is_rejected(setup, tree) -> None:
    with pytest.raises(ChipConfigError, match="no controller backend 'ctl_z'"):
        setup.create(chip_id="chip-2", n_qubits=4, backend="ctl_z")
    assert not (tree / "chip-2").exists()


def test_a_writer_error_rolls_the_staging_directory_back(setup, tree) -> None:
    with pytest.raises(ChipSetupError, match="refuses"):
        setup.create(chip_id="broken", n_qubits=4)
    assert not (tree / "broken").exists()
    assert not list(tree.glob(".broken.*"))


def test_list_sources_skips_reserved_unreadable_and_undescribed_directories(setup) -> None:
    assert [source.system_id for source in setup.list_sources()] == ["lab-1"]


def test_without_a_source_describer_no_system_can_be_copied(tree, lab) -> None:
    clear_backend_manifest_cache()
    _register(tree, lab.spec(sources=False))
    try:
        setup = ChipConfigSetup(deployment_backend=lambda: BACKEND)
        assert setup.list_sources() == []
        with pytest.raises(ChipConfigError, match="cannot copy another system's files"):
            setup.create(chip_id="chip-2", n_qubits=4, source_system_id="lab-1")
    finally:
        clear_backend_manifest_cache()


@pytest.mark.parametrize("source", ["missing", "template", "../lab-1", "lab-1/sub", "src\n"])
def test_an_unusable_source_is_rejected(setup, tree, source) -> None:
    with pytest.raises(ChipConfigError, match="is not in the configuration tree"):
        setup.create(chip_id="chip-2", n_qubits=4, source_system_id=source)
    assert not (tree / "chip-2").exists()


def test_an_existing_directory_is_kept(setup, tree, lab) -> None:
    result = setup.create(chip_id="lab-1", n_qubits=4)

    assert result.status == "existing"
    assert (tree / "lab-1/lab.txt").read_text() == "system\n"
    assert lab.requests == []


@pytest.mark.parametrize("chip_id", ["my chip", "../escape", "template", "archive", "chip\n"])
def test_an_invalid_chip_id_is_rejected(setup, tree, chip_id) -> None:
    with pytest.raises(ChipConfigError):
        setup.create(chip_id=chip_id, n_qubits=4)
    assert sorted(path.name for path in tree.iterdir()) == [
        "lab-1",
        "no-files",
        "template",
        "unreadable",
    ]


def test_a_concurrently_created_directory_is_kept(setup, tree, monkeypatch) -> None:
    rename = Path.rename

    def concurrent_rename(staging, target):
        target.mkdir()
        (target / "sentinel").write_text("keep")
        return rename(staging, target)

    monkeypatch.setattr(Path, "rename", concurrent_rename)
    result = setup.create(chip_id="chip-2", n_qubits=4)

    assert result.status == "existing"
    assert (tree / "chip-2/sentinel").read_text() == "keep"
    assert not list(tree.glob(".chip-2.*"))


def test_other_rename_errors_are_not_hidden(setup, tree, monkeypatch) -> None:
    def fail_rename(staging, target):
        target.mkdir()
        raise PermissionError(errno.EACCES, "permission denied")

    monkeypatch.setattr(Path, "rename", fail_rename)
    with pytest.raises(PermissionError):
        setup.create(chip_id="chip-2", n_qubits=4)
    assert not list(tree.glob(".chip-2.*"))


def test_remove_rolls_back(setup, tree) -> None:
    setup.create(chip_id="chip-2", n_qubits=4)
    setup.remove("chip-2")

    assert not (tree / "chip-2").exists()


def test_without_a_mounted_tree_nothing_is_written(tmp_path, lab) -> None:
    clear_backend_manifest_cache()
    _register(tmp_path / "missing", lab.spec())
    try:
        setup = ChipConfigSetup(deployment_backend=lambda: BACKEND)
        result = setup.create(chip_id="chip-2", n_qubits=4)
        assert result.status == "skipped"
        assert "No Lab configuration tree is mounted" in result.message
        assert setup.list_sources() == []
        assert not (tmp_path / "missing").exists()
    finally:
        clear_backend_manifest_cache()


def test_a_database_only_backend_skips_the_directory(tree) -> None:
    clear_backend_manifest_cache()
    _register(None, None)
    try:
        setup = ChipConfigSetup(config_base=tree, deployment_backend=lambda: BACKEND)
        assert not setup.uses_config_tree
        assert not setup.available
        assert setup.controller_backends == ()
        assert setup.default_controller_backend is None
        assert setup.create(chip_id="chip-2", n_qubits=4).status == "skipped"
        assert not (tree / "chip-2").exists()
    finally:
        clear_backend_manifest_cache()


def test_explicit_config_base_wins_over_the_plugin_tree(setup, tmp_path, lab) -> None:
    other = ChipConfigSetup(config_base=tmp_path / "other", deployment_backend=lambda: BACKEND)

    assert other.chip_dir("lab-1") == tmp_path / "other" / "lab-1"
    assert not other.available


@pytest.mark.parametrize("resolves_none", [False, True], ids=["no-resolver", "returns-none"])
def test_an_unresolved_tree_is_unavailable(lab, resolves_none) -> None:
    clear_backend_manifest_cache()
    tree_spec = ConfigTreeSpec(root_resolver=lambda: None) if resolves_none else ConfigTreeSpec()
    register_backend_manifest(BackendManifest(name=BACKEND, capabilities=(tree_spec, lab.spec())))
    try:
        setup = ChipConfigSetup(deployment_backend=lambda: BACKEND)
        assert setup.uses_config_tree
        assert not setup.available
        assert setup.list_sources() == []
        assert setup.create(chip_id="lab_chip", n_qubits=16).status == "skipped"
        setup.remove("lab_chip")
        with pytest.raises(ChipConfigError, match="'my_lab' backend resolves no configuration"):
            setup.chip_dir("lab_chip")
    finally:
        clear_backend_manifest_cache()


def test_a_preset_is_listed_resolved_and_written(setup, tree, lab) -> None:
    assert setup.list_presets() == [PRESET]
    assert setup.resolve_preset("lab_virtual") is PRESET

    result = setup.create(chip_id="lab-8q", n_qubits=8, preset="lab_virtual")

    assert result.status == "created"
    assert result.preset == "lab_virtual"
    assert result.backend == "ctl_b"
    assert "lab_bring_up" in result.message
    assert (tree / "lab-8q/preset.txt").read_text() == "lab_virtual Lab\n"
    assert lab.requests[0].n_qubits == 8


def test_a_preset_needs_its_qubit_count(setup, tree) -> None:
    with pytest.raises(ChipConfigError, match="8-qubit"):
        setup.create(chip_id="lab-8q", n_qubits=16, preset="lab_virtual")
    assert not (tree / "lab-8q").exists()


def test_a_preset_keeps_an_existing_directory(setup, tree) -> None:
    result = setup.create(chip_id="lab-1", n_qubits=8, preset="lab_virtual")

    assert result.status == "existing"
    assert "preset was not applied" in result.message


def test_a_preset_without_a_mounted_tree_is_an_error(tmp_path, lab) -> None:
    clear_backend_manifest_cache()
    _register(tmp_path / "missing", lab.spec())
    try:
        setup = ChipConfigSetup(deployment_backend=lambda: BACKEND)
        assert setup.list_presets() == [PRESET]
        with pytest.raises(ChipConfigError, match="No Lab configuration tree is mounted"):
            setup.create(chip_id="lab-8q", n_qubits=8, preset="lab_virtual")
    finally:
        clear_backend_manifest_cache()


def test_a_preset_of_another_deployment_backend_is_rejected(tree, lab) -> None:
    clear_backend_manifest_cache()
    _register(tree, lab.spec())
    _register(tree, lab.spec(presets=False), name="other_lab")
    try:
        other = ChipConfigSetup(deployment_backend=lambda: "other_lab")
        assert other.list_presets() == []
        with pytest.raises(ChipConfigError, match="deployment backend is 'my_lab'"):
            other.create(chip_id="lab-8q", n_qubits=8, preset="lab_virtual")
        with pytest.raises(ChipConfigError, match="Unknown configuration preset"):
            other.create(chip_id="lab-8q", n_qubits=8, preset="nope")
        assert not (tree / "lab-8q").exists()
    finally:
        clear_backend_manifest_cache()


def test_the_emulator_publishes_its_device_preset() -> None:
    from qdash_qubex_emulator import device as emulator_device
    from qdash_qubex_emulator.manifest import EMULATOR_PRESET

    setup = ChipConfigSetup(deployment_backend=lambda: "qubex_emulator")

    assert setup.resolve_preset("qubex_emulator") is EMULATOR_PRESET
    assert EMULATOR_PRESET.topology_id == "square-lattice-mux-16"
    assert EMULATOR_PRESET.n_qubits == emulator_device.EMULATOR_DEVICE_QUBITS == 16
    assert EMULATOR_PRESET.mux_count == emulator_device.EMULATOR_DEVICE_MUXES == 4
    assert ChipConfigSetup(deployment_backend=lambda: "qubex").list_presets() == []


def test_for_backend_switches_to_that_backends_tree_and_presets(tree, lab, tmp_path) -> None:
    clear_backend_manifest_cache()
    _register(tmp_path / "other-tree", lab.spec(presets=False), name="other_lab")
    _register(tree, lab.spec())
    try:
        default = ChipConfigSetup(deployment_backend=lambda: "other_lab")
        switched = default.for_backend(BACKEND)
        assert switched.deployment_backend == BACKEND
        assert switched.list_presets() == [PRESET]
        assert switched.available
        assert [source.system_id for source in switched.list_sources()] == ["lab-1"]
        assert default.deployment_backend == "other_lab"
    finally:
        clear_backend_manifest_cache()


@pytest.mark.parametrize("backend", [None, "", "   "])
def test_for_backend_without_a_name_keeps_the_setup(setup, backend) -> None:
    assert setup.for_backend(backend) is setup


def test_for_backend_keeps_an_explicit_config_base(tmp_path) -> None:
    setup = ChipConfigSetup(config_base=tmp_path, deployment_backend=lambda: "other_lab")

    switched = setup.for_backend(BACKEND)

    assert switched.chip_dir("lab-1") == tmp_path / "lab-1"
    assert switched.deployment_backend == BACKEND


@pytest.mark.parametrize("backend", ["My_Lab", "lab-1", "../lab"])
def test_for_backend_rejects_an_invalid_name(setup, backend) -> None:
    with pytest.raises(ChipConfigError, match="Invalid backend name"):
        setup.for_backend(backend)
