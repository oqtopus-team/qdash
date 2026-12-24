"""The built-in ``demo_emulator`` plugin: discovery, tasks, and runs through the real engine.

The plugin is found through its real ``qdash.plugins`` entry point in the root project, its
tasks load through the workflow's task loader, and a calibration chain runs through
``ExecutionRunner``, ``TaskExecutor``, ``TaskResultProcessor``, and the repositories on the
in-memory MongoDB of ``tests/conftest.py``. Every stored output is synthetic demo data and
says so.
"""

from __future__ import annotations

import ast
import inspect
import sys
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import clear_plugin_registry_cache, discover_plugins, iter_backend_specs
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BaseTask, FigureArtifact

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_SRC = REPO_ROOT / "src" / "qdash_demo_emulator"
BACKEND = "demo_emulator"
TASKS = ["CheckQubitFrequency", "CheckRabi", "CheckT1", "CheckT2Echo"]
PROJECT_ID = "demo-project"
USERNAME = "admin"
CHIP_ID = "demo-16q"


@pytest.fixture
def plugin_caches() -> Iterator[None]:
    clear_plugin_registry_cache()
    yield
    clear_plugin_registry_cache()


def test_the_root_project_registers_the_plugin_entry_point() -> None:
    [entry_point] = [
        entry_point
        for entry_point in entry_points(group="qdash.plugins")
        if entry_point.name == BACKEND
    ]
    assert entry_point.value == "qdash_demo_emulator.plugin:PLUGIN"


@pytest.mark.usefixtures("plugin_caches")
def test_the_plugin_is_discovered_like_any_external_plugin() -> None:
    from qdash.common.plugins import get_plugin

    assert BACKEND in [plugin.id for plugin in discover_plugins()]
    spec = get_plugin(BACKEND)
    assert spec is not None
    assert "synthetic demo data" in spec.description
    [backend] = [b for _p, b in iter_backend_specs() if b.name == BACKEND]
    assert backend.adapter == "qdash_demo_emulator.backend:DemoEmulatorBackend"
    assert backend.manifest is not None
    assert "synthetic" in backend.manifest.label
    assert backend.manifest.capabilities == ()


def test_the_plugin_declares_the_task_contract_its_tasks_implement() -> None:
    """API 1.2.0 tasks need preprocess and postprocess(backend, execution_id, ...); these don't.

    Declaring 1.2.0 would let discovery accept SDK 1.12.2, whose abstract preprocess then makes
    every demo task fail to instantiate; the published-SDK floor is checked in
    tests/infra/test_qdash_distribution.py.
    """
    from qdash_demo_emulator import plugin, tasks

    assert plugin.REQUIRED_SDK_API_VERSION == PLUGIN_SDK_API_VERSION
    assert plugin.MANIFEST.sdk_api_version == PLUGIN_SDK_API_VERSION
    for task_class in tasks.TASK_CATALOG:
        assert "preprocess" not in vars(task_class)
        params = list(inspect.signature(task_class.postprocess).parameters)
        assert params == ["self", "backend", "qid", "run_result"], task_class.__name__


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
            found.add(node.module)
    return found


def test_the_plugin_imports_only_the_sdk_and_the_standard_library() -> None:
    allowed = {"qdash", "qdash_demo_emulator", "typing_extensions", *sys.stdlib_module_names}
    for path in sorted(PLUGIN_SRC.rglob("*.py")):
        for module in _imports(path):
            root = module.split(".")[0]
            assert root in allowed, f"{path.name} imports {module}"
            if root == "qdash":
                assert module.startswith("qdash.plugin_sdk"), f"{path.name} imports {module}"


def test_core_never_imports_the_plugin() -> None:
    offenders = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in sorted((REPO_ROOT / "src" / "qdash").rglob("*.py"))
        if any(module.startswith("qdash_demo_emulator") for module in _imports(path))
    ]
    assert offenders == []


def test_the_workflow_loader_registers_the_demo_tasks() -> None:
    from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded

    ensure_backend_tasks_loaded(BACKEND)
    registered = BaseTask.registry[BACKEND]
    assert sorted(registered) == TASKS
    for task in registered.values():
        documentation = task.documentation
        assert documentation is not None
        assert "Synthetic demo data" in documentation.description
        for spec in task.output_spec.values():
            assert "synthetic demo data" in spec.description


def test_the_api_lists_the_demo_tasks_from_the_declared_catalog() -> None:
    from qdash.api.services.task_file_service import TaskFileService

    listed = TaskFileService(extra_paths=[]).list_task_info(BACKEND).tasks
    by_name = {task.name: task for task in listed}
    assert sorted(by_name) == TASKS
    assert by_name["CheckRabi"].input_parameters["qubit_frequency"]["resolution"] == (
        "database_required"
    )
    assert by_name["CheckT1"].output_parameters == ["t1"]


def test_the_backend_validates_its_noise_option() -> None:
    from qdash.workflow.backends.registry import build_backend

    backend = build_backend(BACKEND, {"chip_id": CHIP_ID, "backend_options": {"noise": 0.0}})
    backend.connect()
    assert backend.is_connected
    assert "synthetic demo data" in backend.version()
    with pytest.raises(ValueError, match="noise"):
        build_backend(BACKEND, {"chip_id": CHIP_ID, "backend_options": {"noise": 2}})


@pytest.fixture
def demo_chip(init_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The demo chip in an in-memory project, with calibration data under ``tmp_path``."""
    from qdash.api.services.chip.initializer import ChipInitializer
    from qdash.workflow import paths as workflow_paths
    from qdash.workflow.engine import task_runner

    calib = tmp_path / "calib"
    monkeypatch.setattr(
        workflow_paths, "_default_resolver", workflow_paths.PathResolver(calib_data_base=calib)
    )
    # The suite's Prefect stub leaves tasks as plain functions without ``with_options``.
    for run_task in (
        task_runner.execute_dynamic_task_by_qid_service,
        task_runner.execute_dynamic_task_batch_service,
    ):
        monkeypatch.setattr(
            run_task, "with_options", lambda _task=run_task, **_: _task, raising=False
        )
    ChipInitializer.create_chip(
        username=USERNAME,
        chip_id=CHIP_ID,
        size=16,
        project_id=PROJECT_ID,
        topology_id="square-lattice-mux-16",
    )
    return calib


def _runner(execution_id: str, qids: list[str]) -> Any:
    from qdash.workflow.engine.config import CalibConfig
    from qdash.workflow.engine.runner import ExecutionRunner

    config = CalibConfig(
        username=USERNAME,
        chip_id=CHIP_ID,
        qids=qids,
        execution_id=execution_id,
        project_id=PROJECT_ID,
        backend_name=BACKEND,
        flow_name="demo chain",
        enable_github_pull=False,
    )
    runner = ExecutionRunner(config)
    runner.initialize()
    return runner


def test_the_calibration_chain_runs_through_the_workflow_engine(demo_chip: Path) -> None:
    from qdash.dbmodel.qubit import QubitDocument
    from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

    runner = _runner("20261224-001", ["0", "1"])
    outputs: dict[str, dict[str, Any]] = {}
    for task in TASKS:
        for qid in ("0", "1"):
            result = runner.run_task(task, qid)
            outputs.setdefault(qid, {}).update(
                {key: value["value"] for key, value in result.items() if isinstance(value, dict)}
            )
    runner.execution_record.complete()

    assert outputs["0"]["qubit_frequency"] == pytest.approx(7.9, abs=1e-3)
    assert outputs["1"]["qubit_frequency"] == pytest.approx(7.855, abs=1e-3)
    assert outputs["0"]["pi_amplitude"] == pytest.approx(0.38, abs=0.02)
    assert outputs["0"]["t1"] == pytest.approx(32.0, rel=0.1)
    assert outputs["0"]["t2_echo"] == pytest.approx(41.6, rel=0.1)

    histories = TaskResultHistoryDocument.find(
        {"project_id": PROJECT_ID, "execution_id": "20261224-001"}
    ).run()
    assert sorted({(h.name, h.qid, h.status) for h in histories}) == sorted(
        (task, qid, "completed") for task in TASKS for qid in ("0", "1")
    )
    t1 = next(h for h in histories if h.name == "CheckT1" and h.qid == "0")
    assert set(t1.input_parameters) == {"qubit_frequency", "pi_amplitude"}
    assert t1.output_parameters["t1"]["unit"] == "μs"
    assert "synthetic demo data" in t1.output_parameters["t1"]["description"]
    assert t1.figure_path and all(Path(path).is_file() for path in t1.json_figure_path)

    qubit = QubitDocument.find_one({"project_id": PROJECT_ID, "chip_id": CHIP_ID, "qid": "0"}).run()
    assert qubit is not None
    assert qubit.data["t1"]["value"] == pytest.approx(outputs["0"]["t1"])
    assert qubit.data["qubit_frequency"]["value"] == pytest.approx(outputs["0"]["qubit_frequency"])


def test_rabi_records_the_upstream_frequency_as_provenance(demo_chip: Path) -> None:
    from qdash.dbmodel.provenance import ProvenanceRelationDocument

    runner = _runner("20261224-002", ["3"])
    frequency = runner.run_task("CheckQubitFrequency", "3")
    rabi = runner.run_task("CheckRabi", "3")
    runner.execution_record.complete()

    relations = ProvenanceRelationDocument.find(
        {"project_id": PROJECT_ID, "execution_id": "20261224-002"}
    ).run()
    used = [
        relation
        for relation in relations
        if relation.relation_type == "used" and "qubit_frequency" in relation.target_id
    ]
    assert used, [relation.relation_type for relation in relations]
    assert frequency["task_id"] != rabi["task_id"]


def test_a_task_figure_is_labelled_synthetic(demo_chip: Path) -> None:
    from qdash.workflow.backends.registry import build_backend
    from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded

    ensure_backend_tasks_loaded(BACKEND)
    backend = build_backend(BACKEND, {"chip_id": CHIP_ID})
    backend.connect()
    task = BaseTask.registry[BACKEND]["CheckQubitFrequency"]()
    run = task.run(backend, "5")
    assert run.raw_result["synthetic"] is True
    assert run.raw_result["source"] == BACKEND
    [figure] = task.postprocess(backend, "5", run).figures
    assert isinstance(figure, FigureArtifact)
    assert figure.plotly_json is not None
    assert "SYNTHETIC DEMO DATA" in figure.plotly_json["layout"]["title"]["text"]
    assert figure.image_format == "svg"
    assert figure.image_bytes is not None
    assert b"SYNTHETIC DEMO DATA" in figure.image_bytes
