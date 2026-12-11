"""``BackendManifest`` keeps each optional behavior as one spec field."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import FrozenInstanceError, fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.plugin_sdk import (
    BackendManifest,
    ConfigPreset,
    ConfigTreeSpec,
    MuxLayoutSpec,
    ParameterYamlSyncSpec,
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
TREE = ConfigTreeSpec(root_resolver=root, wiring_path_resolver=wiring, presets=(PRESET,))
SYNC = ParameterYamlSyncSpec(file_names_resolver=file_names, applier=applier)
LAYOUT = MuxLayoutSpec(validator=validator, requirement=RULE)


def _manifest() -> BackendManifest:
    return BackendManifest(
        name="lab",
        label="Lab",
        config_tree=TREE,
        parameter_yaml_sync=SYNC,
        mux_layout=LAYOUT,
        session_readout_duration=True,
        source_dependencies=("lab_pkg",),
        bundled_task_module="lab_pkg.tasks",
        flow_templates_dir_resolver=templates,
        sdk_api_version="1.4.0",
    )


def test_the_specs_are_the_only_stored_behavior_fields() -> None:
    assert [field.name for field in fields(BackendManifest)] == [
        "name",
        "label",
        "config_tree",
        "parameter_yaml_sync",
        "mux_layout",
        "session_readout_duration",
        "source_dependencies",
        "bundled_task_module",
        "inherits_tasks_from",
        "flow_templates_dir_resolver",
        "sdk_api_version",
    ]


def test_a_manifest_reads_its_behaviors_from_its_specs() -> None:
    manifest = _manifest()

    assert manifest.config_tree == TREE
    assert manifest.parameter_yaml_sync == SYNC
    assert manifest.mux_layout == LAYOUT
    assert manifest.config_tree_base() == ROOT
    assert manifest.wiring_path("64Q") == ROOT / "64Q/config/wiring.yaml"
    assert manifest.config_presets == (PRESET,)
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == {"t1.yaml"}
    with manifest.apply_parameter_yaml_update(ROOT, "0", "Q00", {"t1": 1}):
        pass
    assert manifest.validate_mux_mapping(MAPPING) == ["MUX 0 lists qubit 5"]
    assert manifest.mux_layout_requirement == RULE
    assert manifest.resolve_flow_templates_dir() == ROOT / "templates"


def test_a_manifest_without_specs_leaves_the_behaviors_off() -> None:
    manifest = BackendManifest(name="lab")

    assert manifest.config_tree is None
    assert manifest.parameter_yaml_sync is None
    assert manifest.mux_layout is None
    assert manifest.config_tree_base() is None
    assert manifest.wiring_path("64Q") is None
    assert manifest.config_presets == ()
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == set()
    assert manifest.validate_mux_mapping(MAPPING) == []
    assert manifest.mux_layout_requirement == ""


def test_an_empty_spec_turns_its_behavior_on_without_resolvers() -> None:
    manifest = BackendManifest(
        name="lab",
        config_tree=ConfigTreeSpec(),
        parameter_yaml_sync=ParameterYamlSyncSpec(),
        mux_layout=MuxLayoutSpec(requirement=RULE),
    )

    assert manifest.config_tree is not None
    assert manifest.parameter_yaml_sync is not None
    assert manifest.config_tree_base() is None
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == set()
    assert manifest.validate_mux_mapping(MAPPING) == []
    assert manifest.mux_layout_requirement == RULE


def test_replace_swaps_a_whole_spec() -> None:
    manifest = replace(_manifest(), config_tree=ConfigTreeSpec(root_resolver=other_root))

    assert manifest.config_tree_base() == OTHER_ROOT
    assert manifest.wiring_path("64Q") is None
    assert manifest.config_presets == ()


def test_replace_turning_a_spec_off_turns_its_behavior_off() -> None:
    manifest = replace(_manifest(), config_tree=None, parameter_yaml_sync=None, mux_layout=None)

    assert manifest.config_tree_base() is None
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == set()
    assert manifest.validate_mux_mapping(MAPPING) == []
    assert manifest.mux_layout_requirement == ""


@pytest.mark.parametrize(
    ("field_name", "value", "expected"),
    [
        ("config_tree", True, "ConfigTreeSpec"),
        ("config_tree", MuxLayoutSpec(), "ConfigTreeSpec"),
        ("parameter_yaml_sync", ConfigTreeSpec(), "ParameterYamlSyncSpec"),
        ("mux_layout", {"requirement": "rule"}, "MuxLayoutSpec"),
    ],
)
def test_a_spec_of_another_type_is_rejected(field_name: str, value: Any, expected: str) -> None:
    with pytest.raises(TypeError, match=f"{field_name} is .*, not {expected}"):
        BackendManifest(name="lab", **{field_name: value})


def test_a_preset_of_another_backend_is_rejected() -> None:
    with pytest.raises(ValueError, match="may publish only its own presets"):
        BackendManifest(name="lab", config_tree=ConfigTreeSpec(presets=(_preset("other"),)))


def test_a_manifest_inherits_tasks_from_another_backend() -> None:
    assert BackendManifest(name="lab").inherits_tasks_from is None
    assert BackendManifest(name="lab_sim", inherits_tasks_from="lab").inherits_tasks_from == "lab"


@pytest.mark.parametrize("lender", ["", "lab"])
def test_a_manifest_cannot_inherit_tasks_from_nothing_or_itself(lender: str) -> None:
    with pytest.raises(ValueError, match="inherits_tasks_from must name another backend"):
        BackendManifest(name="lab", inherits_tasks_from=lender)


def test_specs_are_immutable() -> None:
    with pytest.raises(FrozenInstanceError):
        LAYOUT.requirement = "other"  # ty: ignore[invalid-assignment]
