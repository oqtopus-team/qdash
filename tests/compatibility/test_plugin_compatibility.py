"""QDash core keeps loading, running, and safely rejecting plugins built for older SDK contracts.

The plugins under ``tests/compatibility/plugins/sdk_v1_0/`` are frozen copies of what a plugin
written for ``qdash-plugin-sdk`` API 1.0.0 looks like. Each test publishes some of them as
``qdash.plugins`` entry points and drives them through the same core code a deployment runs:
discovery, backend construction, task loading and listing, task execution, result handling,
figure saving, events, capabilities, knowledge, shutdown, and rejection of plugins this QDash
cannot honor. A failure here means a change in core breaks plugins already in the field.
"""

from __future__ import annotations

import ast
import importlib
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.lib.task_catalog import PluginTaskCatalog, declared_catalog_tasks
from qdash.api.lib.task_catalog.plugins import plugin_task_layers
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config.metrics import load_metrics_config
from qdash.common.config.topology import load_topology
from qdash.common.plugins import (
    PluginRegistrationError,
    PluginTargetError,
    collect_plugin_diagnostics,
    discover_plugins,
    discover_plugins_with_errors,
    emit_event,
    get_event_bus,
    get_plugin,
    iter_backend_specs,
    register_plugin,
    run_before_hooks,
)
from qdash.datamodel.task_knowledge import get_task_knowledge
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendManifest,
    BaseBackend,
    BaseTask,
    BeforeTaskEvent,
    BeforeTaskRunHook,
    CalibrationNoteCapability,
    ConfigSyncCapability,
    ConfigTreeSpec,
    ExecutionStartedEvent,
    FigureArtifact,
    InputParameterModel,
    OutputParameterModel,
    ParameterExportCapability,
    PluginCompatibilityError,
    PluginEvent,
    PluginSpec,
    PostProcessResult,
    RunParameterModel,
    SessionModeCapability,
    SharedResourceCapability,
    TaskCompletedEvent,
    TaskWarning,
    Unit,
    WiringCapability,
    build_plugin_task_catalog,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash.plugin_sdk.testing import (
    ConformanceReport,
    assert_plugin_entry_point_isolation,
    run_plugin_conformance,
)
from qdash.repository import FilesystemCalibDataSaver
from qdash.workflow.backends.adapters import (
    backend_config_sync,
    backend_params_updater,
    resolve_backend_capability,
    resolve_backend_class_capability,
)
from qdash.workflow.backends.factory import create_backend_for_execution
from qdash.workflow.backends.registry import build_backend
from qdash.workflow.calibtasks.instances import generate_task_instances
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded
from qdash.workflow.engine.config import ExecutionConfig
from qdash.workflow.engine.task.results.result_processor import TaskResultProcessor
from qdash.workflow.engine.task.runner import TaskRunner
from qdash.workflow.engine.task.state.state import TaskState
from qdash.workflow.engine.task.types import PostprocessValidationError
from qdash.workflow.engine.task_parameters import resolve_task_instance_params
from tests.compatibility.conftest import (
    FIXTURES,
    HEALTHY,
    HEAVY_MODULE,
    INCOMPATIBLE,
    MALFORMED,
    FrozenEnv,
)

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = Path(__file__).resolve().parent / "plugins" / "sdk_v1_0"
CONTRACTS = Path(__file__).resolve().parent / "contracts" / "scientific_payloads_v1_0.json"
BACKEND = "frozen_lab"
FROZEN_TASKS = ["CheckFrozenAddOn", "CheckFrozenResonator", "CheckFrozenT1"]


def fixture_module(name: str) -> ModuleType:
    return importlib.import_module(f"{FIXTURES}.{name}")


def fixture_attr(module: str, attribute: str) -> Any:
    return getattr(fixture_module(module), attribute)


class StoredCalibration:
    """A ``CalibrationDataProvider`` holding what QDash stored for each qubit."""

    def __init__(self, data: dict[str, dict[str, dict[str, object]]]) -> None:
        self.data = data

    def get_qubit_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return self.data.get(qid, {})

    def get_coupling_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return self.data.get(qid, {})


def connected_backend(calibration: dict[str, dict[str, dict[str, object]]]) -> BaseBackend:
    backend = build_backend(BACKEND, {"chip_id": "frozen-chip"})
    backend.bind_calibration_data_provider(StoredCalibration(calibration))
    backend.connect()
    return backend


def task_runner(env: FrozenEnv) -> TaskRunner:
    return TaskRunner(
        state=TaskState(qids=["0", "9"]),
        calib_dir=str(env.calib_dir),
        execution_id="20260115-001",
        task_manager_id="tm-frozen",
        data_saver=FilesystemCalibDataSaver(str(env.calib_dir)),
    )


def frozen_task(name: str) -> BaseTask:
    ensure_backend_tasks_loaded(BACKEND)
    return BaseTask.registry[BACKEND][name]()


STORED: dict[str, dict[str, dict[str, object]]] = {
    "0": {"legacy_qubit_frequency": {"value": 5.1, "unit": "GHz"}}
}


def test_entry_point_discovery_loads_every_frozen_plugin(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)

    plugins = discover_plugins()

    assert sorted(plugin.id for plugin in plugins) == sorted(HEALTHY)
    assert all(plugin.sdk_api_version == "1.0.0" for plugin in plugins)
    assert get_plugin("frozen-minimal-lab") is fixture_attr("minimal_backend.plugin", "PLUGIN")
    assert get_plugin("frozen-future-major") is None


def test_loading_specs_imports_no_target_module(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)

    discover_plugins()

    for module in ("minimal_backend.backend", "minimal_backend.tasks", "observer.hooks"):
        assert f"{FIXTURES}.{module}" not in sys.modules


@pytest.mark.parametrize("entry_point", sorted(HEALTHY.values()))
def test_frozen_entry_points_import_only_the_plugin_sdk(entry_point: str) -> None:
    module = assert_plugin_entry_point_isolation(
        entry_point,
        extra_forbidden_prefixes=(
            f"{FIXTURES}.minimal_backend.backend",
            f"{FIXTURES}.minimal_backend.tasks",
            f"{FIXTURES}.observer.hooks",
            "numpy",
        ),
    )
    assert isinstance(module.PLUGIN, PluginSpec)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
            found.add(node.module)
    return found


def test_frozen_fixtures_depend_only_on_the_sdk_and_the_standard_library() -> None:
    allowed_roots = {"qdash", "typing_extensions", "tests", *sys.stdlib_module_names}
    for path in sorted(FIXTURE_ROOT.rglob("*.py")):
        for module in _imported_modules(path):
            root = module.split(".")[0]
            assert root in allowed_roots, f"{path.name} imports {module}"
            if root == "qdash":
                assert module.startswith("qdash.plugin_sdk"), f"{path.name} imports {module}"
            if root == "tests":
                assert module.startswith(FIXTURES), f"{path.name} imports {module}"
        source = path.read_text(encoding="utf-8")
        assert "PLUGIN_SDK_API_VERSION" not in source, f"{path.name} must pin a literal version"


def test_backend_builds_without_optional_capabilities(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)

    backend = build_backend(BACKEND, {"chip_id": "frozen-chip", "backend_options": {"a": 1}})

    assert type(backend).__name__ == "FrozenLabBackend"
    assert backend.sdk_api_version == "1.0.0"
    assert vars(backend)["options"] == {"a": 1}
    # The frozen backend declares no capability, so it keeps no notes, files, or wiring.
    assert backend.get_capabilities() == ()
    for capability_type in (
        ConfigTreeSpec,
        CalibrationNoteCapability,
        ConfigSyncCapability,
        ParameterExportCapability,
        SessionModeCapability,
        SharedResourceCapability,
        BeforeTaskRunHook,
        WiringCapability,
    ):
        assert backend.get_capability(capability_type) is None
        assert not backend.has_capability(capability_type)
        assert resolve_backend_capability(backend, capability_type) is None
        assert resolve_backend_class_capability(type(backend), capability_type) is None
    assert backend_params_updater(backend, "frozen-chip") is None
    assert backend_config_sync(type(backend)) is None


@pytest.mark.usefixtures("init_db")
def test_backend_builds_for_an_execution(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    frozen_env.plugins_yaml(
        f"""\
        backends:
          {BACKEND}:
            options:
              shots: 256
        """
    )
    config = ExecutionConfig(
        username="alice",
        chip_id="frozen-chip",
        qids=["0"],
        execution_id="exec-1",
        project_id="project-1",
        backend_name=BACKEND,
    )

    backend = create_backend_for_execution(config, "tm-1")

    assert type(backend).__name__ == "FrozenLabBackend"
    assert vars(backend)["chip_id"] == "frozen-chip"
    assert vars(backend)["options"] == {"shots": 256}
    backend.connect()
    assert vars(backend)["_controller"] is not None
    backend.disconnect()
    assert vars(backend)["calls"] == ["connect", "disconnect"]


def test_worker_loads_backend_and_task_plugin_tasks(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)

    ensure_backend_tasks_loaded(BACKEND)

    assert sorted(BaseTask.registry[BACKEND]) == FROZEN_TASKS


def test_api_lists_backend_and_task_plugin_tasks(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)

    layers = plugin_task_layers(BACKEND)
    catalogs = [layer for layer in layers if isinstance(layer, PluginTaskCatalog)]
    declared = [declared_catalog_tasks(catalog) for catalog in catalogs]
    listed = TaskFileService(extra_paths=[]).list_task_info(BACKEND).tasks

    assert len(catalogs) == 2
    assert (
        sorted(task.name for tasks in declared if tasks is not None for task in tasks)
        == FROZEN_TASKS
    )
    tasks = {task.name: task for task in listed}
    assert sorted(tasks) == FROZEN_TASKS
    t1 = tasks["CheckFrozenT1"]
    assert t1.output_parameters == ["t1", "t1_ns"]
    assert t1.input_parameters["qubit_frequency"]["parameter_aliases"] == ["legacy_qubit_frequency"]
    assert t1.input_parameters["readout_frequency"]["resolution"] == "database_or_default"
    assert t1.run_parameters["shots"]["value"] == 128


@pytest.mark.usefixtures("init_db")
def test_core_task_runner_runs_the_full_task_lifecycle(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    backend = connected_backend(STORED)
    task = frozen_task("CheckFrozenT1")
    received: list[PluginEvent] = []
    get_event_bus().register_hook("lifecycle", received.append, events=("task.completed",))

    _, result = task_runner(frozen_env).execute(task, backend, "0")

    assert result.success, result.message
    assert vars(backend)["calls"] == ["connect", "before_task_run:CheckFrozenT1:0"]
    assert result.output_parameters["t1"].value == 40.0
    assert result.output_parameters["t1_ns"].value == pytest.approx(40000.0)
    assert result.output_parameters["t1"].execution_id == "20260115-001"
    [completed] = received
    assert isinstance(completed, TaskCompletedEvent)
    assert (completed.task_name, completed.qid, completed.backend) == (
        "CheckFrozenT1",
        "0",
        BACKEND,
    )


@pytest.mark.usefixtures("init_db")
def test_parameters_resolve_through_aliases_defaults_units_and_overrides(
    frozen_env: FrozenEnv,
) -> None:
    # Without the observer, whose before-hook would replace the run override.
    frozen_env.install({"frozen-minimal-lab": HEALTHY["frozen-minimal-lab"]})
    backend = connected_backend(STORED)
    # A flow's task_parameters reach the task as the worker builds it.
    params = resolve_task_instance_params(
        "CheckFrozenT1",
        BACKEND,
        default_run_parameters={},
        task_parameters={
            "CheckFrozenT1": {"input": {"readout_frequency": 7.05}, "run": {"shots": 32}}
        },
    )
    task = generate_task_instances(["CheckFrozenT1"], {"CheckFrozenT1": params}, BACKEND)[
        "CheckFrozenT1"
    ]

    task_runner(frozen_env).execute(task, backend, "0")

    qubit_frequency = task.input_parameters["qubit_frequency"]
    assert qubit_frequency.value == 5.1
    assert qubit_frequency.unit == Unit.GHz
    assert task.input_parameters["readout_frequency"].value == 7.05
    assert task.run_parameters["shots"].get_value() == 32
    assert list(task.run_parameters["delays"].get_value()) == [0, 20, 40, 60, 80]
    assert task.output_parameters["t1"].unit == Unit.us
    assert task.output_parameters["t1_ns"].unit == Unit.ns
    spec = type(task).input_spec["qubit_frequency"]
    assert spec.parameter_aliases == ("legacy_qubit_frequency",)


@pytest.mark.usefixtures("init_db")
def test_results_keep_warnings_and_reject_validation_errors(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    backend = connected_backend(STORED)
    run = task_runner(frozen_env)

    _, result = run.execute(frozen_task("CheckFrozenT1"), backend, "0")
    assert result.success
    with pytest.raises(PostprocessValidationError, match="cannot score qubit 9"):
        run.execute(frozen_task("CheckFrozenAddOn"), backend, "9")

    processor = TaskResultProcessor()
    outputs = {"t1": OutputParameterModel(value=41.5, unit=Unit.us)}
    processor.process_output_parameters(outputs, "CheckFrozenT1", "exec-9", "task-9")
    assert (outputs["t1"].execution_id, outputs["t1"].task_id) == ("exec-9", "task-9")


def test_conformance_kit_runs_the_frozen_plugins(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    backend_cls = fixture_attr("minimal_backend.backend", "FrozenLabBackend")

    def factory() -> BaseBackend:
        backend = backend_cls({"chip_id": "frozen-chip", "backend_options": {}})
        assert isinstance(backend, BaseBackend)
        return backend

    backend_report = run_plugin_conformance(
        fixture_attr("minimal_backend.plugin", "PLUGIN"),
        entry_point=HEALTHY["frozen-minimal-lab"],
        backend_factories={BACKEND: factory},
        check_references=True,
    )
    task_report = run_plugin_conformance(
        fixture_attr("task_pack.plugin", "PLUGIN"), backend_factories={BACKEND: factory}
    )

    assert backend_report == ConformanceReport(
        plugin_id="frozen-minimal-lab",
        entry_point_checked=True,
        manifests=(BACKEND,),
        backends=(BACKEND,),
        tasks=((BACKEND, "CheckFrozenResonator"), (BACKEND, "CheckFrozenT1")),
        knowledge=(),
        catalog_tasks=((BACKEND, "CheckFrozenT1"), (BACKEND, "CheckFrozenResonator")),
    )
    assert task_report.tasks == ((BACKEND, "CheckFrozenAddOn"),)


def _contracts() -> dict[str, Any]:
    return json.loads(CONTRACTS.read_text(encoding="utf-8"))


def _assert_superset(current: object, frozen: object, where: str) -> None:
    """``current`` holds every key and value of ``frozen``; new keys are allowed."""
    if isinstance(frozen, dict):
        assert isinstance(current, dict), where
        for key, value in frozen.items():
            assert key in current, f"{where}.{key} disappeared"
            _assert_superset(current[key], value, f"{where}.{key}")
    else:
        assert current == frozen, f"{where}: {current!r} != {frozen!r}"


PAYLOAD_MODELS: dict[str, type[Any]] = {
    "input_parameter_model": InputParameterModel,
    "output_parameter_model": OutputParameterModel,
    "run_parameter_model": RunParameterModel,
    "task_warning": TaskWarning,
    "post_process_result": PostProcessResult,
}


@pytest.mark.parametrize("key", sorted(PAYLOAD_MODELS))
def test_frozen_payloads_load_and_round_trip(key: str) -> None:
    frozen = _contracts()[key]

    loaded = PAYLOAD_MODELS[key].model_validate(frozen)

    _assert_superset(loaded.model_dump(mode="json"), frozen, key)


def test_frozen_task_catalog_payload_is_reproduced(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    frozen = _contracts()["task_catalog"]
    ensure_backend_tasks_loaded(BACKEND)
    catalog = fixture_attr("minimal_backend.tasks", "TASK_CATALOG") + fixture_attr(
        "task_pack.tasks", "TASK_CATALOG"
    )

    current = json.loads(json.dumps(build_plugin_task_catalog(BACKEND, list(catalog)), default=str))
    assert current["version"] == frozen["version"]
    by_name = {entry["name"]: entry for entry in current["backends"][BACKEND]}
    for entry in frozen["backends"][BACKEND]:
        _assert_superset(by_name[entry["name"]], entry, entry["name"])


@pytest.mark.usefixtures("init_db")
def test_task_figures_are_saved_as_png_and_plotly_json(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    backend = connected_backend(STORED)
    task = frozen_task("CheckFrozenT1")
    run_result = task.run(backend, "0")
    figures = task.postprocess(backend, "0", run_result).figures
    [figure] = figures
    assert isinstance(figure, FigureArtifact)

    saver = FilesystemCalibDataSaver(str(frozen_env.calib_dir))
    png_paths, json_paths = saver.save_figures(figures, "CheckFrozenT1", "qubit", "0")

    assert [Path(path).name for path in png_paths] == ["CheckFrozenT1_0_raw_0.png"]
    assert [Path(path).name for path in json_paths] == ["CheckFrozenT1_0_raw_0.json"]
    assert Path(png_paths[0]).read_bytes().endswith(b"frozen-t1")
    plotly = json.loads(Path(json_paths[0]).read_text(encoding="utf-8"))
    assert plotly["layout"]["title"]["text"] == "Q0 T1"


@dataclass(frozen=True, kw_only=True)
class FutureEvent(PluginEvent):
    """An event type QDash may add after SDK API 1.0.0."""

    event_type: ClassVar[str] = "frozen.future_event"
    detail: str = ""


def test_events_reach_hooks_and_exporters(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    started = ExecutionStartedEvent(execution_id="e1", backend=BACKEND, username="alice")

    started_report = emit_event(started)
    future_report = emit_event(FutureEvent(detail="new"))
    received = fixture_attr("observer.hooks", "RECEIVED")

    assert (started_report.invoked, started_report.errors) == (2, ())
    # The recorder filters on SDK 1.0 event types; the exporter takes every event.
    assert (future_report.invoked, future_report.errors) == (1, ())
    assert received == [
        ("recorder", "execution.started"),
        ("exporter", "execution.started"),
        ("exporter", "frozen.future_event"),
    ]


def test_before_hooks_intercept_tasks(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    blocked = fixture_attr("observer.hooks", "BLOCKED_TASK")

    denied = run_before_hooks(BeforeTaskEvent(task_name=blocked, qid="0", backend=BACKEND))
    allowed = run_before_hooks(BeforeTaskEvent(task_name="CheckFrozenT1", qid="0"))

    assert not denied.allow
    assert denied.reason == f"{blocked} is frozen"
    assert allowed.allow
    assert allowed.overrides == {"run": {"shots": 64}}


@pytest.mark.usefixtures("init_db")
def test_before_hook_overrides_reach_the_task_run(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    task = frozen_task("CheckFrozenT1")

    task_runner(frozen_env).execute(task, connected_backend(STORED), "0")

    assert task.run_parameters["shots"].get_value() == 64


def test_capabilities_resolve_for_a_database_only_manifest(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)

    manifest = get_backend_manifest(BACKEND)

    assert isinstance(manifest, BackendManifest)
    assert manifest.capabilities == ()
    assert not manifest.has_capability(ConfigTreeSpec)
    assert manifest.wiring_path("frozen-chip") is None
    topology = load_topology("frozen-2q")
    assert (topology.num_qubits, topology.muxes) == (2, {0: [0, 1]})
    metrics = load_metrics_config().qubit_metrics
    assert metrics["t1"].title == "Core T1"
    assert metrics["frozen_t1"].unit == Unit.us
    assert metrics["frozen_drive_power"].unit == "dBm"


def test_data_only_plugin_contributes_task_knowledge(frozen_env: FrozenEnv) -> None:
    frozen_env.install({"frozen-data": HEALTHY["frozen-data"]})

    knowledge = get_task_knowledge("CheckFrozenT1", backend=BACKEND)

    assert knowledge is not None
    assert knowledge.category == "one_qubit"
    assert "frozen at plugin SDK API 1.0.0" in knowledge.background
    assert iter_backend_specs() == ()


def test_shutdown_disconnects_and_closes_hook_targets(frozen_env: FrozenEnv) -> None:
    frozen_env.install(HEALTHY)
    backend = connected_backend({})
    emit_event(TaskCompletedEvent(task_name="CheckFrozenT1", qid="0"))

    backend.disconnect()
    get_event_bus().close(timeout=1.0)

    assert vars(backend)["_controller"] is None
    received = fixture_attr("observer.hooks", "RECEIVED")
    assert sorted(entry for entry in received if entry[1] == "close") == [
        ("exporter", "close"),
        ("recorder", "close"),
    ]


MALFORMED_VERSION = "frozen-malformed-version"


def test_incompatible_and_malformed_plugins_are_rejected_without_hiding_healthy_ones(
    frozen_env: FrozenEnv,
) -> None:
    frozen_env.install(HEALTHY, INCOMPATIBLE, MALFORMED)

    specs, errors = discover_plugins_with_errors()
    report = collect_plugin_diagnostics(check_modules=True)
    emitted = emit_event(TaskCompletedEvent(task_name="CheckFrozenT1", qid="0"))
    ensure_backend_tasks_loaded(BACKEND)

    assert sorted(spec.id for spec in specs) == sorted(HEALTHY)
    failures = {error.plugin_id: error.error for error in errors}
    assert sorted(failures) == sorted({*INCOMPATIBLE, *MALFORMED})
    assert isinstance(failures["frozen-future-major"], PluginCompatibilityError)
    assert isinstance(failures["frozen-future-minor"], PluginCompatibilityError)
    assert "2.0.0" in str(failures["frozen-future-major"])
    assert PLUGIN_SDK_API_VERSION in str(failures["frozen-future-minor"])
    assert isinstance(failures["frozen-mismatched"], PluginRegistrationError)
    assert isinstance(failures["frozen-not-a-spec"], PluginTargetError)
    # A malformed contract version is a compatibility failure, reported without the version.
    assert isinstance(failures["frozen-malformed-version"], PluginCompatibilityError)

    assert not report.ok
    summaries = {plugin.id: plugin for plugin in report.plugins}
    assert sorted(summaries) == sorted({*HEALTHY, *INCOMPATIBLE, *MALFORMED})
    assert {summaries[name].status for name in HEALTHY} == {"enabled"}
    assert {
        (summaries[name].status, summaries[name].compatibility_status) for name in INCOMPATIBLE
    } == {("incompatible", "incompatible")}
    assert summaries["frozen-future-major"].required_sdk_api_version == "2.0.0"
    assert summaries["frozen-future-minor"].required_sdk_api_version == "1.99.0"
    unloadable = {name: value for name, value in MALFORMED.items() if name != MALFORMED_VERSION}
    assert {summaries[name].status for name in unloadable} == {"failed"}
    malformed_version = summaries[MALFORMED_VERSION]
    assert (malformed_version.status, malformed_version.required_sdk_api_version) == (
        "incompatible",
        None,
    )
    assert not any(summaries[name].enabled for name in (*INCOMPATIBLE, *MALFORMED))
    incompatible = [issue for issue in report.issues if issue.code == "incompatible_plugin"]
    load_errors = [issue for issue in report.issues if issue.code == "plugin_load_error"]
    assert len(incompatible) == len(INCOMPATIBLE) + 1
    assert len(load_errors) == len(unloadable)
    for name, value in INCOMPATIBLE.items():
        assert any(name in issue.message and value in issue.source for issue in incompatible)
    assert any(f"provides API {PLUGIN_SDK_API_VERSION}" in issue.message for issue in incompatible)
    for name, value in unloadable.items():
        assert any(name in issue.message and value in issue.source for issue in load_errors)
    assert any(
        MALFORMED_VERSION in issue.message and "malformed" in issue.message
        for issue in incompatible
    )
    assert [spec.name for _, spec in iter_backend_specs()] == [BACKEND]
    assert sorted(BaseTask.registry[BACKEND]) == FROZEN_TASKS
    assert emitted.invoked == 2
    assert HEAVY_MODULE not in sys.modules


COMPATIBILITY_MATRIX = [
    pytest.param("1.0.0", True, id="1.0.0-original-contract"),
    pytest.param(PLUGIN_SDK_API_VERSION, True, id="current-contract"),
    pytest.param("1.99.0", False, id="future-minor"),
    pytest.param("2.0.0", False, id="future-major"),
    pytest.param("0.9.0", False, id="older-major"),
]


@pytest.mark.parametrize(("required", "accepted"), COMPATIBILITY_MATRIX)
def test_compatibility_matrix(frozen_env: FrozenEnv, required: str, accepted: bool) -> None:
    spec = PluginSpec(id="matrix-lab", name="Matrix", version="1", sdk_api_version=required)

    assert is_sdk_api_compatible(required) is accepted
    if accepted:
        register_plugin(spec)
        assert get_plugin("matrix-lab") is spec
    else:
        with pytest.raises(PluginCompatibilityError, match="matrix-lab"):
            register_plugin(spec)
        assert get_plugin("matrix-lab") is None
    assert frozen_env.installed == {}


STANDALONE_PROBE = """
import importlib.abc
import json
import shutil
import sys
from pathlib import Path

repo_root, sdk_package, example_src, site_dir = (Path(arg) for arg in sys.argv[1:5])
blocked = tuple(json.loads(sys.argv[5]))
environment = Path(sys.prefix).resolve()


def keep(entry):
    path = Path(entry).resolve()
    inside = lambda root: path == root or root in path.parents
    return inside(environment) or not inside(repo_root)


# What the qdash-plugin-sdk wheel ships: qdash/plugin_sdk alone, without qdash/__init__.py.
shutil.copytree(
    sdk_package, site_dir / "qdash" / "plugin_sdk", ignore=shutil.ignore_patterns("__pycache__")
)
sys.path[:] = [str(site_dir), str(example_src), *(e for e in sys.path if e and keep(e))]


class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "qdash.plugin_sdk" or name.startswith("qdash.plugin_sdk."):
            return None
        if name.startswith("qdash.") or any(
            name == module or name.startswith(module + ".") for module in blocked
        ):
            raise ImportError(f"blocked import of {name}")
        return None


sys.meta_path.insert(0, Blocker())

import qdash
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash.plugin_sdk.testing import isolated_task_registry, run_plugin_conformance
from qdash_minimal_lab.backend import MinimalLabBackend
from qdash_minimal_lab.plugin import PLUGIN, REQUIRED_SDK_API_VERSION

with isolated_task_registry("qdash_minimal_lab"):
    report = run_plugin_conformance(
        PLUGIN,
        entry_point="qdash_minimal_lab.plugin:PLUGIN",
        backend_factories={
            "minimal_lab": lambda: MinimalLabBackend({"chip_id": "c", "backend_options": {}})
        },
        check_references=True,
    )
print(json.dumps({
    "plugin": report.plugin_id,
    "tasks": [list(task) for task in report.tasks],
    "required": REQUIRED_SDK_API_VERSION,
    "compatible": is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION),
    "namespace": [str(Path(entry).resolve()) for entry in qdash.__path__],
    "loaded": sorted(
        name for name in sys.modules
        if (name.startswith("qdash.") and not name.startswith("qdash.plugin_sdk"))
        or any(name == module or name.startswith(module + ".") for module in blocked)
    ),
}))
"""

# The QDash server and its heavy dependencies. NumPy is not blocked: the example declares it
# itself to build PreFitRawData, and test_plugin_sdk_isolation keeps the SDK free of it.
STANDALONE_BLOCKED = (
    "fastapi",
    "matplotlib",
    "pendulum",
    "pint",
    "plotly",
    "prefect",
    "pymongo",
    "qibocal",
    "qibolab",
    "qubex",
    "qdash_qubex",
    "qdash_qubex_emulator",
    "qdash_slack",
)


def test_external_plugin_runs_on_the_plugin_sdk_wheel_contents_alone(tmp_path: Path) -> None:
    site_dir = tmp_path / "site"
    site_dir.mkdir()

    completed = subprocess.run(  # noqa: S603 - fixed interpreter and probe source
        [
            sys.executable,
            "-I",
            "-c",
            STANDALONE_PROBE,
            str(REPO_ROOT),
            str(REPO_ROOT / "sdks/plugin-python/src/qdash/plugin_sdk"),
            str(REPO_ROOT / "examples/minimal-backend-plugin/src"),
            str(site_dir),
            json.dumps(STANDALONE_BLOCKED),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {
        "plugin": "minimal-lab",
        "tasks": [["minimal_lab", "CheckT1"]],
        "required": "1.3.0",
        "compatible": True,
        "namespace": [str((site_dir / "qdash").resolve())],
        "loaded": [],
    }
