"""Tests for the API's per-backend manifest registry."""

from collections.abc import Iterator
from importlib.metadata import EntryPoints
from pathlib import Path

import pytest

from qdash.api.lib.backend_manifest import (
    BackendManifest,
    clear_backend_manifest_cache,
    get_backend_manifest,
    list_registered_backend_manifests,
    register_backend_manifest,
)
from qdash.common.mux_mapping import MuxMapping
from qdash.common.plugins import clear_plugin_registry_cache, discover_plugins, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendSpec,
    ConfigTreeSpec,
    PluginCompatibilityError,
    PluginSpec,
    SessionRunPolicySpec,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible, parse_semver
from qdash_qubex import plugin as qubex_plugin
from qdash_qubex.manifest import MANIFEST as QUBEX
from qdash_qubex_emulator import plugin as emulator_plugin
from qdash_qubex_emulator.manifest import MANIFEST as QUBEX_EMULATOR

# MUX 0 lists its qubits out of Qubex's slot order.
_REORDERED = MuxMapping.from_groups({0: ["1", "0", "2", "3"]})


def test_default_backend_resolves_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")

    assert get_backend_manifest() is QUBEX_EMULATOR


def test_qubex_keeps_its_file_tree_session_and_mux_rules() -> None:
    manifest = get_backend_manifest("qubex")

    assert manifest is QUBEX
    assert manifest.config_tree is not None
    assert manifest.parameter_yaml_sync is not None
    assert manifest.session_run_policy is not None
    assert manifest.source_dependencies == ("qdash_qubex", "qubex", "qubecalib")
    assert manifest.display_name == "Qubex"
    assert manifest.bundled_task_module == "qdash_qubex.tasks"
    assert manifest.validate_mux_mapping(_REORDERED)


@pytest.mark.parametrize(
    ("plugin_id", "manifest"), [("qubex", QUBEX), ("qubex_emulator", QUBEX_EMULATOR)]
)
def test_workspace_plugins_publish_their_manifests(
    plugin_id: str, manifest: BackendManifest
) -> None:
    [spec] = [spec for spec in discover_plugins() if spec.id == plugin_id]

    assert [backend.manifest for backend in spec.backends] == [manifest]
    assert list_registered_backend_manifests()[manifest.name] is manifest


def test_core_builds_in_no_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch)

    assert list_registered_backend_manifests() == {}
    assert get_backend_manifest("qubex_emulator") == BackendManifest(name="qubex_emulator")


def test_emulator_reads_the_tree_but_never_writes_back_or_rejects_layouts() -> None:
    manifest = get_backend_manifest("qubex_emulator")

    assert manifest is QUBEX_EMULATOR
    assert manifest.display_name == "Qubex emulator"
    assert manifest.source_dependencies == ("qdash_qubex", "qdash_qubex_emulator")
    assert manifest.bundled_task_module == "qdash_qubex_emulator.tasks"
    assert manifest.config_tree is not None
    assert manifest.parameter_yaml_sync is None
    assert manifest.session_run_policy is not None
    assert manifest.validate_mux_mapping(_REORDERED) == []


def test_only_the_emulator_publishes_a_config_preset() -> None:
    from qdash_qubex_emulator import device

    [preset] = QUBEX_EMULATOR.config_presets
    assert preset.preset_id == "qubex_emulator"
    assert preset.deployment_backend == "qubex_emulator"
    assert preset.topology_id == device.EMULATOR_DEVICE_TOPOLOGY_ID
    assert preset.n_qubits == device.EMULATOR_DEVICE_QUBITS
    assert preset.mux_count == device.EMULATOR_DEVICE_MUXES
    assert QUBEX.config_presets == ()


def test_unknown_backend_is_database_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "my_backend")

    manifest = get_backend_manifest()

    assert manifest.name == "my_backend"
    assert manifest.display_name == "my_backend"
    assert manifest.config_tree is None
    assert manifest.config_tree_base() is None
    assert manifest.wiring_path("chip-1") is None
    assert manifest.parameter_yaml_sync is None
    assert manifest.session_run_policy is None
    assert manifest.source_dependencies == ()
    assert manifest.validate_mux_mapping(_REORDERED) == []


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator"])
def test_tree_backends_lock_against_the_same_wiring_as_the_workflow(backend: str) -> None:
    from qdash.workflow.backends.adapters import resource_wiring_path
    from qdash_qubex.config.paths import resolve_qubex_config_dir

    manifest = get_backend_manifest(backend)

    assert manifest.wiring_path("chip-1") == resource_wiring_path("chip-1", backend)
    assert (
        manifest.wiring_path("chip-1") == resolve_qubex_config_dir() / "chip-1/config/wiring.yaml"
    )


_LAB = BackendManifest(name="my_lab", label="My Lab", capabilities=(SessionRunPolicySpec(),))


@pytest.fixture(autouse=True)
def _fresh_registry() -> Iterator[None]:
    clear_backend_manifest_cache()
    clear_plugin_registry_cache()
    yield
    clear_backend_manifest_cache()
    clear_plugin_registry_cache()


def _publish(monkeypatch: pytest.MonkeyPatch, *manifests: BackendManifest) -> None:
    """Replace the installed plugins with one plugin per manifest, in order."""
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    for index, manifest in enumerate(manifests):
        register_plugin(
            PluginSpec(
                id=f"lab-{index}",
                name=f"Lab {index}",
                version="1",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                backends=(
                    BackendSpec(
                        name=manifest.name, adapter="my_lab.backend:Backend", manifest=manifest
                    ),
                ),
            )
        )


def test_a_plugin_publishes_a_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, _LAB)

    assert get_backend_manifest("my_lab") is _LAB
    assert list_registered_backend_manifests() == {"my_lab": _LAB}


def test_two_plugins_may_not_publish_one_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, _LAB, BackendManifest(name="my_lab"))

    with pytest.raises(ValueError, match=r"plugin 'lab-0'.*plugin 'lab-1'"):
        get_backend_manifest("my_lab")
    with pytest.raises(ValueError, match="is published by"):
        list_registered_backend_manifests()


def test_registration_replaces_plugin_manifests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _publish(monkeypatch, _LAB)
    lab = BackendManifest(name="my_lab")
    qubex = BackendManifest(name="qubex")

    register_backend_manifest(lab)
    register_backend_manifest(qubex)

    assert get_backend_manifest("my_lab") is lab
    assert get_backend_manifest("qubex") is qubex
    assert list_registered_backend_manifests() == {"my_lab": lab, "qubex": qubex}


def test_registration_rejects_other_objects() -> None:
    with pytest.raises(TypeError, match="Expected BackendManifest"):
        register_backend_manifest(QUBEX.name)  # ty: ignore[invalid-argument-type]


def test_clearing_the_cache_drops_registrations(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, _LAB)
    register_backend_manifest(BackendManifest(name="my_lab", capabilities=(ConfigTreeSpec(),)))

    clear_backend_manifest_cache()

    assert get_backend_manifest("my_lab") is _LAB


def test_custom_resolvers_locate_a_plugin_config_tree(tmp_path: Path) -> None:
    register_backend_manifest(
        BackendManifest(
            name="my_lab",
            capabilities=(
                ConfigTreeSpec(
                    root_resolver=lambda: tmp_path,
                    wiring_path_resolver=lambda chip_id: tmp_path / chip_id / "wiring.yaml",
                ),
            ),
        )
    )

    manifest = get_backend_manifest("my_lab")

    assert manifest.config_tree_base() == tmp_path
    assert manifest.wiring_path("chip-1") == tmp_path / "chip-1/wiring.yaml"


def test_qubex_maps_and_writes_params_yaml(tmp_path: Path) -> None:
    from qdash_qubex.config.params_updater import resolve_param_yaml_file_names

    parameters = {"readout_frequency": {"value": 10.5, "unit": "GHz"}, "unmapped": {"value": 1}}
    params_dir = tmp_path / "params"
    params_dir.mkdir()
    path = params_dir / "readout_frequency.yaml"
    path.write_text("data:\n  Q04: 9.0\n")

    names = QUBEX.resolve_parameter_yaml_file_names(parameters)
    with QUBEX.apply_parameter_yaml_update(params_dir, "4", "Q04", parameters):
        pass

    assert names == resolve_param_yaml_file_names(parameters) == {"readout_frequency.yaml"}
    assert "Q04: 10.5" in path.read_text()


@pytest.mark.parametrize("manifest", [QUBEX_EMULATOR, BackendManifest(name="my_backend")])
def test_backends_without_yaml_sync_leave_params_yaml_alone(
    manifest: BackendManifest, tmp_path: Path
) -> None:
    parameters = {"readout_frequency": {"value": 10.5, "unit": "GHz"}}
    path = tmp_path / "readout_frequency.yaml"
    path.write_text("data:\n  Q04: 9.0\n")

    with manifest.apply_parameter_yaml_update(tmp_path, "4", "Q04", parameters):
        pass

    assert manifest.resolve_parameter_yaml_file_names(parameters) == set()
    assert path.read_text() == "data:\n  Q04: 9.0\n"


def test_tree_backends_resolve_the_qubex_config_tree() -> None:
    from qdash_qubex.config.paths import resolve_qubex_config_dir

    assert QUBEX.config_tree_base() == resolve_qubex_config_dir()
    assert QUBEX_EMULATOR.config_tree_base() == resolve_qubex_config_dir()


@pytest.mark.parametrize("name", ["", " ", "my lab", "My_Lab", "1lab", "my-lab"])
def test_registration_rejects_invalid_backend_names(name: str) -> None:
    with pytest.raises(ValueError, match="Invalid backend name"):
        register_backend_manifest(BackendManifest(name=name))

    assert name not in list_registered_backend_manifests()


def _bumped(*, major: int = 0, minor: int = 0, patch: int = 0) -> str:
    """``PLUGIN_SDK_API_VERSION`` with each part raised by the given amount."""
    cur_major, cur_minor, cur_patch = parse_semver(PLUGIN_SDK_API_VERSION)
    return f"{cur_major + major}.{cur_minor + minor}.{cur_patch + patch}"


_INCOMPATIBLE_SDK_API_VERSIONS = [
    pytest.param(_bumped(major=1), id="newer-major"),
    pytest.param(_bumped(minor=1), id="newer-minor"),
    pytest.param(_bumped(patch=1), id="newer-patch"),
]


def test_workspace_manifests_inherit_their_plugins_sdk_api_version() -> None:
    # The PluginSpec declares the contract once; a manifest it publishes leaves it unset.
    # A plugin pins the contract it was built against, which may be older than the current one.
    assert QUBEX.sdk_api_version is None
    assert QUBEX_EMULATOR.sdk_api_version is None
    assert is_sdk_api_compatible(qubex_plugin.PLUGIN.sdk_api_version)
    assert is_sdk_api_compatible(emulator_plugin.PLUGIN.sdk_api_version)


@pytest.mark.parametrize("version", _INCOMPATIBLE_SDK_API_VERSIONS)
def test_a_plugin_manifest_with_an_incompatible_sdk_api_version_is_rejected(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    _publish(monkeypatch, BackendManifest("my_lab", sdk_api_version=version))

    with pytest.raises(PluginCompatibilityError) as info:
        get_backend_manifest("my_lab")

    assert "my_lab" in str(info.value)
    assert version in str(info.value)
    assert PLUGIN_SDK_API_VERSION in str(info.value)


def test_an_incompatible_manifest_of_another_backend_does_not_break_a_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = BackendManifest("other_lab", sdk_api_version=_bumped(major=1))
    _publish(monkeypatch, _LAB, broken)

    assert get_backend_manifest("my_lab") is _LAB
    with pytest.raises(PluginCompatibilityError, match="other_lab"):
        get_backend_manifest("other_lab")
    with pytest.raises(PluginCompatibilityError, match="other_lab"):
        list_registered_backend_manifests()


@pytest.mark.parametrize("version", [None, PLUGIN_SDK_API_VERSION])
def test_a_plugin_manifest_with_a_compatible_or_missing_sdk_api_version_is_accepted(
    monkeypatch: pytest.MonkeyPatch, version: str | None
) -> None:
    manifest = BackendManifest("my_lab", sdk_api_version=version)
    _publish(monkeypatch, manifest)

    assert get_backend_manifest("my_lab") is manifest


@pytest.mark.parametrize("version", _INCOMPATIBLE_SDK_API_VERSIONS)
def test_registration_rejects_an_incompatible_sdk_api_version(version: str) -> None:
    with pytest.raises(PluginCompatibilityError, match="'my_lab'"):
        register_backend_manifest(BackendManifest("my_lab", sdk_api_version=version))

    assert list_registered_backend_manifests().get("my_lab") is None


@pytest.mark.parametrize("version", [None, PLUGIN_SDK_API_VERSION])
def test_registration_accepts_a_compatible_or_missing_sdk_api_version(
    version: str | None,
) -> None:
    manifest = BackendManifest("my_lab", sdk_api_version=version)

    register_backend_manifest(manifest)

    assert get_backend_manifest("my_lab") is manifest
