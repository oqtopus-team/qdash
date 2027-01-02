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
    ChipSetupRequest,
    ChipSetupSource,
    ChipSetupSpec,
    ConfigPreset,
    ConfigTreeSpec,
    MuxLayoutSpec,
    ParameterYamlSyncSpec,
    PreflightCallInfo,
    PreflightContext,
    PreflightProblem,
    PreflightTaskInfo,
    SeedImportSpec,
    SeedParameterFile,
    SessionRunPolicySpec,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from contextlib import AbstractContextManager

    from qdash.plugin_sdk import MuxMappingProtocol, TargetPlanKind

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


def write_chip(staging: Path, request: ChipSetupRequest) -> str:
    return request.controller_backend or "ctl_a"


def write_preset(staging: Path, request: ChipSetupRequest, preset: ConfigPreset) -> str:
    return "ctl_a"


def describe_source(directory: Path) -> ChipSetupSource | None:
    return ChipSetupSource(system_id=directory.name, controller_backend="ctl_a", mux_count=1)


def task_catalog() -> Path:
    return ROOT / "task_catalog.json"


def chip_setup(**overrides: Any) -> ChipSetupSpec:
    return ChipSetupSpec(writer=write_chip, **overrides)


def seed_import() -> SeedImportSpec:
    return SeedImportSpec(
        params_dir_resolver=lambda tree, chip_id: tree / chip_id / "params",
        parameter_lister=lambda params_dir: [],
        parameter_reader=lambda params_dir, name: SeedParameterFile(unit="", values={}),
        qid_parser=lambda label: label,
    )


PRESET = _preset("lab")
TREE = ConfigTreeSpec(root_resolver=root, wiring_path_resolver=wiring)
SETUP = ChipSetupSpec(
    writer=write_chip,
    source_describer=describe_source,
    preset_writer=write_preset,
    controller_backends=("ctl_a", "ctl_b"),
    default_controller_backend="ctl_a",
    presets=(PRESET,),
)
SEED_IMPORT = seed_import()
SYNC = ParameterYamlSyncSpec(file_names_resolver=file_names, applier=applier)
LAYOUT = MuxLayoutSpec(validator=validator, requirement=RULE)


def build_session_run_parameters(
    declared: Mapping[str, Any], overrides: Mapping[str, Any]
) -> Mapping[str, Any]:
    return {name: {"value": overrides.get(name, 1.0)} for name in declared}


def validate_preflight(context: PreflightContext) -> list[PreflightProblem]:
    return [
        PreflightProblem(f"default_run_parameters.{name}", "must be positive")
        for name, entry in context.default_run_parameters.items()
        if entry["value"] <= 0
    ]


POLICY = SessionRunPolicySpec(
    session_run_parameters_builder=build_session_run_parameters,
    preflight_validator=validate_preflight,
)


def _manifest() -> BackendManifest:
    return BackendManifest(
        name="lab",
        label="Lab",
        source_dependencies=("lab_pkg",),
        bundled_task_module="lab_pkg.tasks",
        bundled_task_catalog_resolver=task_catalog,
        flow_templates_dir_resolver=templates,
        inherits_tasks_from="qubex",
        capabilities=(TREE, SETUP, SEED_IMPORT, SYNC, LAYOUT, POLICY),
        sdk_api_version="1.4.0",
    )


def test_the_core_fields_are_backend_agnostic() -> None:
    assert [field.name for field in fields(BackendManifest)] == [
        "name",
        "label",
        "source_dependencies",
        "bundled_task_module",
        "bundled_task_catalog_resolver",
        "inherits_tasks_from",
        "flow_templates_dir_resolver",
        "capabilities",
        "sdk_api_version",
        "topologies_dir_resolver",
        "metrics_path_resolver",
        "default_target_planners",
    ]


def test_a_manifest_names_its_default_target_planners_by_kind() -> None:
    planners = {"one_qubit": "identity", "two_qubit": "my-lab-cr"}

    assert BackendManifest(name="lab").default_target_planners == {}
    manifest = BackendManifest(name="lab", default_target_planners=planners)  # ty: ignore[invalid-argument-type]
    assert manifest.default_target_planners == planners


def test_a_manifest_keeps_its_own_read_only_default_target_planners() -> None:
    planners: dict[TargetPlanKind, str] = {"two_qubit": "my-lab-cr"}
    manifest = BackendManifest(name="lab", default_target_planners=planners)

    planners["two_qubit"] = "!"

    assert manifest.default_target_planners == {"two_qubit": "my-lab-cr"}
    with pytest.raises(TypeError):
        manifest.default_target_planners["two_qubit"] = "!"  # ty: ignore[invalid-assignment]


def test_a_manifest_is_hashable() -> None:
    planners: dict[TargetPlanKind, str] = {"two_qubit": "my-lab-cr"}
    manifest = BackendManifest(name="lab", default_target_planners=planners)

    assert hash(BackendManifest(name="lab")) == hash(BackendManifest(name="lab"))
    assert {manifest, BackendManifest(name="lab", default_target_planners=dict(planners))} == {
        manifest
    }
    assert manifest != BackendManifest(name="lab")


@pytest.mark.parametrize(
    ("planners", "error", "message"),
    [
        ({"coupling": "my-lab-cr"}, ValueError, "unknown kind 'coupling'"),
        ({"two_qubit": "My Lab"}, ValueError, "for 'two_qubit', .* not 'My Lab'"),
        ({"two_qubit": None}, ValueError, "for 'two_qubit', .* not None"),
        ("my-lab-cr", TypeError, "must be a mapping"),
    ],
)
def test_malformed_default_target_planners_are_refused(
    planners: object, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        BackendManifest(name="lab", default_target_planners=planners)  # ty: ignore[invalid-argument-type]


def test_a_manifest_resolves_the_metrics_file_it_contributes() -> None:
    metrics_file = ROOT / "metrics.yaml"
    positional = BackendManifest("lab", "Lab", (), None, None, None, None, (), None, None)
    contributing = BackendManifest(name="lab", metrics_path_resolver=lambda: metrics_file)

    assert positional.metrics_path_resolver is None
    assert positional.resolve_metrics_path() is None
    assert contributing.resolve_metrics_path() == metrics_file


def test_a_manifest_reads_its_behaviors_from_its_capabilities() -> None:
    manifest = _manifest()

    assert manifest.config_tree == TREE
    assert manifest.chip_setup == SETUP
    assert manifest.seed_import == SEED_IMPORT
    assert manifest.parameter_yaml_sync == SYNC
    assert manifest.mux_layout == LAYOUT
    assert manifest.session_run_policy is POLICY
    assert manifest.config_tree_base() == ROOT
    assert manifest.wiring_path("64Q") == ROOT / "64Q/config/wiring.yaml"
    assert manifest.config_presets == (PRESET,)
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == {"t1.yaml"}
    with manifest.apply_parameter_yaml_update(ROOT, "0", "Q00", {"t1": 1}):
        pass
    assert manifest.validate_mux_mapping(MAPPING) == ["MUX 0 lists qubit 5"]
    assert manifest.mux_layout_requirement == RULE
    assert manifest.resolve_flow_templates_dir() == ROOT / "templates"
    assert manifest.resolve_bundled_task_catalog() == ROOT / "task_catalog.json"
    assert manifest.inherits_tasks_from == "qubex"


def test_get_capability_returns_the_capability_of_a_type() -> None:
    manifest = _manifest()

    assert manifest.get_capability(MuxLayoutSpec) is LAYOUT
    assert manifest.has_capability(ConfigTreeSpec)
    assert not BackendManifest(name="lab").has_capability(ConfigTreeSpec)
    assert BackendManifest(name="lab").get_capability(SessionRunPolicySpec) is None


def test_a_custom_capability_is_found_by_its_type() -> None:
    @dataclass(frozen=True)
    class FridgeSpec(BackendCapability):
        model: str = "XLD"

    manifest = BackendManifest(name="lab", capabilities=(FridgeSpec(),))

    assert manifest.get_capability(FridgeSpec) == FridgeSpec()


def test_a_manifest_without_capabilities_leaves_the_behaviors_off() -> None:
    manifest = BackendManifest(name="lab")

    assert manifest.config_tree is None
    assert manifest.chip_setup is None
    assert manifest.seed_import is None
    assert manifest.resolve_bundled_task_catalog() is None
    assert manifest.parameter_yaml_sync is None
    assert manifest.mux_layout is None
    assert manifest.session_run_policy is None
    assert manifest.config_tree_base() is None
    assert manifest.wiring_path("64Q") is None
    assert manifest.config_presets == ()
    assert manifest.resolve_parameter_yaml_file_names({"t1": 1}) == set()
    assert manifest.validate_mux_mapping(MAPPING) == []
    assert manifest.mux_layout_requirement == ""


def test_a_session_run_policy_carries_the_backend_callbacks() -> None:
    context = PreflightContext(
        default_run_parameters={"duration": {"value": 0}},
        task_run_overrides={},
        explicit_calls=(PreflightCallInfo(path="steps[0].tasks[0]", task_name="T", run={}),),
        calibration_calls=(),
        target_qids=("0",),
        tasks={"T": PreflightTaskInfo("T", {}, {"duration": {"value_type": "float"}}, ())},
    )

    assert POLICY.session_run_parameters_builder is not None
    assert POLICY.preflight_validator is not None
    assert POLICY.session_run_parameters_builder({"duration": {}}, {}) == {
        "duration": {"value": 1.0}
    }
    assert POLICY.preflight_validator(context) == [
        PreflightProblem("default_run_parameters.duration", "must be positive")
    ]
    assert context.qubit_data is None
    assert context.source_run_parameters is None
    assert SessionRunPolicySpec() == SessionRunPolicySpec(None, None)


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


@pytest.mark.parametrize("capability", [chip_setup(), seed_import(), ParameterYamlSyncSpec()])
def test_tree_capabilities_require_a_config_tree(capability: BackendCapability) -> None:
    with pytest.raises(ValueError, match="requires ConfigTreeSpec"):
        BackendManifest(name="lab", capabilities=(capability,))


def test_a_preset_of_another_backend_is_rejected() -> None:
    with pytest.raises(ValueError, match="may publish only its own presets"):
        BackendManifest(
            name="lab",
            capabilities=(
                ConfigTreeSpec(),
                chip_setup(preset_writer=write_preset, presets=(_preset("other"),)),
            ),
        )


def test_presets_need_a_preset_writer() -> None:
    with pytest.raises(ValueError, match="presets need a preset_writer"):
        chip_setup(presets=(PRESET,))


@pytest.mark.parametrize(
    ("backends", "default"),
    [(("ctl_a", "ctl_b"), None), (("ctl_a", "ctl_b"), "ctl_c"), ((), "ctl_a")],
)
def test_the_default_controller_backend_must_be_one_of_the_listed(
    backends: tuple[str, ...], default: str | None
) -> None:
    with pytest.raises(ValueError, match="default_controller_backend"):
        chip_setup(controller_backends=backends, default_controller_backend=default)


def test_a_chip_setup_without_controller_backends_has_no_default() -> None:
    spec = chip_setup()

    assert spec.controller_backends == ()
    assert spec.default_controller_backend is None
    assert spec.source_describer is None


@pytest.mark.parametrize(
    "fields_set",
    [{"bundled_task_module": "lab.tasks"}, {"bundled_task_catalog_resolver": task_catalog}],
)
def test_a_bundled_task_module_and_its_catalog_go_together(fields_set: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="bundled_task_catalog_resolver together"):
        BackendManifest(name="lab", **fields_set)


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
