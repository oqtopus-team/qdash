"""``BackendManifest`` keeps each optional behavior as one opt-in capability."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import FrozenInstanceError, dataclass, fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.plugin_sdk import (
    BackendCapability,
    BackendManifest,
    ChipScaffoldSpec,
    ConfigPreset,
    ConfigTreeSpec,
    MuxLayoutSpec,
    ParameterYamlSyncSpec,
    SeedImportSpec,
    SessionReadoutSpec,
)

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from qdash.plugin_sdk import MuxMappingProtocol

ROOT = Path("/srv/lab/config")
OTHER_ROOT = Path("/elsewhere")
MAPPING = cast("MuxMappingProtocol", object())
RULE = "MUX N lists 4N..4N+3"


def root() -> Path:
    return ROOT


def other_root() -> Path:
    return OTHER_ROOT


def wiring(chip_id: str) -> Path:
    return ROOT / chip_id / "config/wiring.yaml"


def file_names(parameters: dict[str, Any]) -> set[str]:
    return {f"{name}.yaml" for name in parameters}


def applier(
    params_dir: Path, qid: str, label: str, parameters: dict[str, Any]
) -> AbstractContextManager[None]:
    return nullcontext()


def validator(mapping: MuxMappingProtocol) -> list[str]:
    return ["MUX 0 lists qubit 5"]


def templates() -> Path:
    return ROOT / "templates"


def _preset(backend: str) -> ConfigPreset:
    return ConfigPreset(
        preset_id="virtual",
        name="Virtual",
        description="A virtual chip",
        deployment_backend=backend,
        topology_id="square-lattice-16",
        n_qubits=16,
        mux_count=4,
        workflow_template_id="bring_up",
    )


PRESET = _preset("lab")
TREE = ConfigTreeSpec(root_resolver=root, wiring_path_resolver=wiring)
SCAFFOLD = ChipScaffoldSpec(presets=(PRESET,))
SYNC = ParameterYamlSyncSpec(file_names_resolver=file_names, applier=applier)
LAYOUT = MuxLayoutSpec(validator=validator, requirement=RULE)


def _manifest() -> BackendManifest:
    return BackendManifest(
        name="lab",
        label="Lab",
        source_dependencies=("lab_pkg",),
        bundled_task_module="lab_pkg.tasks",
        flow_templates_dir_resolver=templates,
        inherits_tasks_from="qubex",
        capabilities=(TREE, SCAFFOLD, SeedImportSpec(), SYNC, LAYOUT, SessionReadoutSpec()),
        sdk_api_version="1.4.0",
    )


def test_the_core_fields_are_backend_agnostic() -> None:
    assert [field.name for field in fields(BackendManifest)] == [
        "name",
        "label",
        "source_dependencies",
        "bundled_task_module",
        "inherits_tasks_from",
        "flow_templates_dir_resolver",
        "capabilities",
        "sdk_api_version",
    ]


def test_a_manifest_reads_its_behaviors_from_its_capabilities() -> None:
    manifest = _manifest()

    assert manifest.config_tree == TREE
    assert manifest.chip_scaffold == SCAFFOLD
    assert manifest.seed_import == SeedImportSpec()
    assert manifest.parameter_yaml_sync == SYNC
    assert manifest.mux_layout == LAYOUT
    assert manifest.session_readout_duration
    assert manifest.config_tree_base() == ROOT
    assert manifest.wiring_path("64Q") == ROOT / "64Q/config/wiring.yaml"
    assert manifest.config_presets == (PRESET,)
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == {"t1.yaml"}
    with manifest.apply_parameter_yaml_update(ROOT, "0", "Q00", {"t1": 1}):
        pass
    assert manifest.validate_mux_mapping(MAPPING) == ["MUX 0 lists qubit 5"]
    assert manifest.mux_layout_requirement == RULE
    assert manifest.resolve_flow_templates_dir() == ROOT / "templates"
    assert manifest.inherits_tasks_from == "qubex"


def test_get_capability_returns_the_capability_of_a_type() -> None:
    manifest = _manifest()

    assert manifest.get_capability(MuxLayoutSpec) is LAYOUT
    assert manifest.has_capability(ConfigTreeSpec)
    assert not BackendManifest(name="lab").has_capability(ConfigTreeSpec)
    assert BackendManifest(name="lab").get_capability(SessionReadoutSpec) is None


def test_a_custom_capability_is_found_by_its_type() -> None:
    @dataclass(frozen=True)
    class FridgeSpec(BackendCapability):
        model: str = "XLD"

    manifest = BackendManifest(name="lab", capabilities=(FridgeSpec(),))

    assert manifest.get_capability(FridgeSpec) == FridgeSpec()


def test_a_manifest_without_capabilities_leaves_the_behaviors_off() -> None:
    manifest = BackendManifest(name="lab")

    assert manifest.config_tree is None
    assert manifest.chip_scaffold is None
    assert manifest.seed_import is None
    assert manifest.parameter_yaml_sync is None
    assert manifest.mux_layout is None
    assert not manifest.session_readout_duration
    assert manifest.config_tree_base() is None
    assert manifest.wiring_path("64Q") is None
    assert manifest.config_presets == ()
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == set()
    assert manifest.validate_mux_mapping(MAPPING) == []
    assert manifest.mux_layout_requirement == ""


def test_session_readout_spec_can_turn_the_shared_duration_off() -> None:
    manifest = BackendManifest(
        name="lab", capabilities=(SessionReadoutSpec(session_readout_duration=False),)
    )

    assert not manifest.session_readout_duration


def test_an_empty_capability_turns_its_behavior_on_without_resolvers() -> None:
    manifest = BackendManifest(
        name="lab",
        capabilities=(
            ConfigTreeSpec(),
            ParameterYamlSyncSpec(),
            MuxLayoutSpec(requirement=RULE),
        ),
    )

    assert manifest.config_tree is not None
    assert manifest.parameter_yaml_sync is not None
    assert manifest.config_tree_base() is None
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == set()
    assert manifest.validate_mux_mapping(MAPPING) == []
    assert manifest.mux_layout_requirement == RULE


def test_replace_swaps_the_capabilities() -> None:
    manifest = replace(_manifest(), capabilities=(ConfigTreeSpec(root_resolver=other_root),))

    assert manifest.config_tree_base() == OTHER_ROOT
    assert manifest.wiring_path("64Q") is None
    assert manifest.config_presets == ()
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == set()
    assert manifest.validate_mux_mapping(MAPPING) == []


@pytest.mark.parametrize("value", [True, MuxLayoutSpec(), {"requirement": "rule"}])
def test_capabilities_must_be_a_tuple(value: Any) -> None:
    with pytest.raises(TypeError, match="capabilities must be a tuple"):
        BackendManifest(name="lab", capabilities=value)


def test_a_capability_of_another_type_is_rejected() -> None:
    with pytest.raises(TypeError, match="capability dict is not a BackendCapability"):
        BackendManifest(name="lab", capabilities=({"requirement": "rule"},))  # ty: ignore[invalid-argument-type]


def test_a_capability_type_may_appear_once() -> None:
    with pytest.raises(ValueError, match="lists capability MuxLayoutSpec more than once"):
        BackendManifest(name="lab", capabilities=(MuxLayoutSpec(), MuxLayoutSpec()))


@pytest.mark.parametrize(
    "capability", [ChipScaffoldSpec(), SeedImportSpec(), ParameterYamlSyncSpec()]
)
def test_tree_capabilities_require_a_config_tree(capability: BackendCapability) -> None:
    with pytest.raises(ValueError, match="requires ConfigTreeSpec"):
        BackendManifest(name="lab", capabilities=(capability,))


def test_a_preset_of_another_backend_is_rejected() -> None:
    with pytest.raises(ValueError, match="may publish only its own presets"):
        BackendManifest(
            name="lab",
            capabilities=(ConfigTreeSpec(), ChipScaffoldSpec(presets=(_preset("other"),))),
        )


def test_a_manifest_inherits_tasks_from_another_backend() -> None:
    assert BackendManifest(name="lab").inherits_tasks_from is None
    assert BackendManifest(name="lab_sim", inherits_tasks_from="lab").inherits_tasks_from == "lab"


@pytest.mark.parametrize("lender", ["", "lab", "Qubex"])
def test_a_manifest_cannot_inherit_tasks_from_nothing_or_itself(lender: str) -> None:
    with pytest.raises(ValueError, match="inherits_tasks_from must name another backend"):
        BackendManifest(name="lab", inherits_tasks_from=lender)


def test_specs_are_immutable() -> None:
    with pytest.raises(FrozenInstanceError):
        LAYOUT.requirement = "other"  # ty: ignore[invalid-assignment]
