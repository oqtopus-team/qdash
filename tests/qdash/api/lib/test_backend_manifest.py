"""Tests for the API's per-backend manifest registry."""

import sys
from collections.abc import Callable, Iterator
from importlib.metadata import EntryPoint
from pathlib import Path
from types import ModuleType

import pytest

from qdash.api.lib import backend_manifest
from qdash.api.lib.backend_manifest import (
    MANIFEST_ENTRY_POINT_GROUP,
    BackendManifest,
    clear_backend_manifest_cache,
    get_backend_manifest,
    list_registered_backend_manifests,
    register_backend_manifest,
)
from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, PluginCompatibilityError, parse_semver
from qdash_qubex.manifest import MANIFEST as QUBEX
from qdash_qubex_emulator.manifest import MANIFEST as QUBEX_EMULATOR

# MUX 0 lists its qubits out of Qubex's slot order.
_REORDERED = MuxMapping.from_groups({0: ["1", "0", "2", "3"]})


def test_default_backend_resolves_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")

    assert get_backend_manifest() is QUBEX_EMULATOR


def test_qubex_keeps_its_file_tree_session_and_mux_rules() -> None:
    manifest = get_backend_manifest("qubex")

    assert manifest is QUBEX
    assert manifest.config_tree
    assert manifest.parameter_yaml_sync
    assert manifest.session_readout_duration
    assert manifest.source_dependencies == ("qdash_qubex", "qubex", "qubecalib")
    assert manifest.display_name == "Qubex"
    assert manifest.bundled_task_module == "qdash_qubex.tasks"
    assert manifest.validate_mux_mapping(_REORDERED)


def test_qubex_manifest_is_published_by_the_qdash_qubex_entry_point() -> None:
    entry_point = backend_manifest._entry_points_by_name()["qubex"]

    assert entry_point.value == "qdash_qubex.manifest:MANIFEST"
    assert entry_point.dist is not None
    assert entry_point.dist.name == "qdash-qubex"
    assert list_registered_backend_manifests()["qubex"] is QUBEX


def test_qubex_emulator_manifest_is_published_by_its_plugin_entry_point() -> None:
    entry_point = backend_manifest._entry_points_by_name()["qubex_emulator"]

    assert entry_point.value == "qdash_qubex_emulator.manifest:MANIFEST"
    assert entry_point.dist is not None
    assert entry_point.dist.name == "qdash-qubex-emulator"
    assert list_registered_backend_manifests()["qubex_emulator"] is QUBEX_EMULATOR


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
    assert manifest.config_tree
    assert not manifest.parameter_yaml_sync
    assert manifest.session_readout_duration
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
    assert not manifest.config_tree
    assert manifest.config_tree_base() is None
    assert manifest.wiring_path("chip-1") is None
    assert not manifest.parameter_yaml_sync
    assert not manifest.session_readout_duration
    assert manifest.source_dependencies == ()
    assert manifest.validate_mux_mapping(_REORDERED) == []


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator"])
def test_tree_backends_lock_against_the_same_wiring_as_the_workflow(backend: str) -> None:
    from qdash.workflow.backends.registry import backend_class
    from qdash_qubex.config.paths import resolve_qubex_config_dir

    manifest = get_backend_manifest(backend)

    assert manifest.wiring_path("chip-1") == backend_class(backend).resource_wiring_path("chip-1")
    assert (
        manifest.wiring_path("chip-1") == resolve_qubex_config_dir() / "chip-1/config/wiring.yaml"
    )


_LAB_MODULE = "tests_lab_manifest"
_LAB = BackendManifest(name="my_lab", label="My Lab", session_readout_duration=True)


@pytest.fixture(autouse=True)
def _fresh_registry() -> Iterator[None]:
    clear_backend_manifest_cache()
    yield
    clear_backend_manifest_cache()


def _publish(monkeypatch: pytest.MonkeyPatch, *claims: tuple[str, str, object]) -> None:
    """Install ``qdash.manifests`` entry points, one per ``(name, attribute, target)``.

    Each target is exposed as ``attribute`` on an in-memory module the entry point names.
    """
    module = ModuleType(_LAB_MODULE)
    published = []
    for name, attribute, target in claims:
        setattr(module, attribute, target)
        published.append(
            EntryPoint(
                name=name, value=f"{_LAB_MODULE}:{attribute}", group=MANIFEST_ENTRY_POINT_GROUP
            )
        )
    monkeypatch.setitem(sys.modules, _LAB_MODULE, module)

    def fake_entry_points(*, group: str) -> list[EntryPoint]:
        assert group == MANIFEST_ENTRY_POINT_GROUP
        return published

    monkeypatch.setattr(backend_manifest, "entry_points", fake_entry_points)


def test_entry_point_publishes_a_manifest_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, ("my_lab", "MANIFEST", _LAB))

    assert get_backend_manifest("my_lab") is _LAB
    assert list_registered_backend_manifests() == {"my_lab": _LAB}


def test_entry_point_publishes_a_manifest_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[None] = []

    def build() -> BackendManifest:
        calls.append(None)
        return _LAB

    _publish(monkeypatch, ("my_lab", "build", build))

    assert get_backend_manifest("my_lab") is _LAB
    assert get_backend_manifest("my_lab") is _LAB
    assert len(calls) == 1


def test_lookup_loads_only_the_requested_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, ("my_lab", "MANIFEST", _LAB), ("broken", "BROKEN", object()))

    assert get_backend_manifest("my_lab") is _LAB
    with pytest.raises(TypeError, match=r"'broken'.*object, not a BackendManifest"):
        list_registered_backend_manifests()


@pytest.mark.parametrize("target", [object(), lambda: "my_lab"])
def test_entry_point_must_publish_manifest(monkeypatch: pytest.MonkeyPatch, target: object) -> None:
    _publish(monkeypatch, ("my_lab", "MANIFEST", target))

    with pytest.raises(TypeError, match=r"qdash\.manifests entry point"):
        get_backend_manifest("my_lab")


def test_entry_point_name_must_match_the_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, ("other_lab", "MANIFEST", _LAB))

    with pytest.raises(
        ValueError, match="named 'my_lab', but the entry point is named 'other_lab'"
    ):
        get_backend_manifest("other_lab")


def test_entry_point_that_cannot_be_imported_names_its_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _publish(monkeypatch, ("my_lab", "MANIFEST", _LAB))
    monkeypatch.setattr(
        backend_manifest,
        "entry_points",
        lambda *, group: [EntryPoint(name="my_lab", value=f"{_LAB_MODULE}:MISSING", group=group)],
    )

    with pytest.raises(ImportError, match=r"could not be loaded from the qdash\.manifests"):
        get_backend_manifest("my_lab")


def test_two_entry_points_may_not_claim_one_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, ("my_lab", "MANIFEST", _LAB), ("my_lab", "AGAIN", _LAB))

    with pytest.raises(ValueError, match="claimed by several entry points"):
        get_backend_manifest("my_lab")


def test_registration_replaces_entry_point_manifests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _publish(monkeypatch, ("my_lab", "MANIFEST", _LAB))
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


def test_clearing_the_cache_drops_registrations_and_rediscovers_entry_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_backend_manifest(BackendManifest(name="my_lab", config_tree=True))
    _publish(monkeypatch, ("my_lab", "MANIFEST", _LAB))

    clear_backend_manifest_cache()

    assert get_backend_manifest("my_lab") is _LAB
    replacement = BackendManifest(name="my_lab")
    _publish(monkeypatch, ("my_lab", "MANIFEST", replacement))
    assert get_backend_manifest("my_lab") is _LAB
    clear_backend_manifest_cache()
    assert get_backend_manifest("my_lab") is replacement


def test_custom_resolvers_locate_a_plugin_config_tree(tmp_path: Path) -> None:
    register_backend_manifest(
        BackendManifest(
            name="my_lab",
            config_tree=True,
            config_tree_resolver=lambda: tmp_path,
            wiring_path_resolver=lambda chip_id: tmp_path / chip_id / "wiring.yaml",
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


def _raise(error: Exception) -> Callable[[], BackendManifest]:
    def build() -> BackendManifest:
        raise error

    return build


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ImportError("no module named my_lab_driver"), ImportError),
        (RuntimeError("driver offline"), RuntimeError),
    ],
)
def test_factory_failure_names_its_entry_point(
    monkeypatch: pytest.MonkeyPatch, error: Exception, expected: type[Exception]
) -> None:
    _publish(monkeypatch, ("my_lab", "build", _raise(error)))

    with pytest.raises(expected) as raised:
        get_backend_manifest("my_lab")

    message = str(raised.value)
    assert "'my_lab'" in message
    assert f"{MANIFEST_ENTRY_POINT_GROUP} entry point '{_LAB_MODULE}:build'" in message
    assert "an unknown distribution" in message
    assert raised.value.__cause__ is error


@pytest.mark.parametrize("name", ["", " ", "my lab", "My_Lab", "1lab", "my-lab"])
def test_registration_rejects_invalid_backend_names(name: str) -> None:
    with pytest.raises(ValueError, match="Invalid backend name"):
        register_backend_manifest(BackendManifest(name=name))

    assert name not in list_registered_backend_manifests()


@pytest.mark.parametrize("name", ["", " ", "my lab", "My_Lab", "1lab", "my-lab"])
def test_entry_point_rejects_invalid_backend_names(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _publish(monkeypatch, (name, "MANIFEST", BackendManifest(name=name)))

    with pytest.raises(ValueError, match=r"Invalid backend name .*declared by the qdash\."):
        list_registered_backend_manifests()


def _bumped(*, major: int = 0, minor: int = 0, patch: int = 0) -> str:
    """``PLUGIN_SDK_API_VERSION`` with each part raised by the given amount."""
    cur_major, cur_minor, cur_patch = parse_semver(PLUGIN_SDK_API_VERSION)
    return f"{cur_major + major}.{cur_minor + minor}.{cur_patch + patch}"


_INCOMPATIBLE_SDK_API_VERSIONS = [
    pytest.param(_bumped(major=1), id="newer-major"),
    pytest.param(_bumped(minor=1), id="newer-minor"),
    pytest.param(_bumped(patch=1), id="newer-patch"),
]


def test_workspace_manifests_declare_the_current_sdk_api_version() -> None:
    assert QUBEX.sdk_api_version == PLUGIN_SDK_API_VERSION
    assert QUBEX_EMULATOR.sdk_api_version == PLUGIN_SDK_API_VERSION


@pytest.mark.parametrize("version", _INCOMPATIBLE_SDK_API_VERSIONS)
def test_entry_point_rejects_an_incompatible_sdk_api_version(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    _publish(
        monkeypatch, ("my_lab", "MANIFEST", BackendManifest("my_lab", sdk_api_version=version))
    )

    with pytest.raises(PluginCompatibilityError) as info:
        get_backend_manifest("my_lab")

    assert "my_lab" in str(info.value)
    assert version in str(info.value)
    assert PLUGIN_SDK_API_VERSION in str(info.value)


@pytest.mark.parametrize("version", [None, PLUGIN_SDK_API_VERSION])
def test_entry_point_accepts_a_compatible_or_missing_sdk_api_version(
    monkeypatch: pytest.MonkeyPatch, version: str | None
) -> None:
    manifest = BackendManifest("my_lab", sdk_api_version=version)
    _publish(monkeypatch, ("my_lab", "MANIFEST", manifest))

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
